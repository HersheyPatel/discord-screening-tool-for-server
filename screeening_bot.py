"""
Screening bot v2: quarantine + mod review, alt detection (avatar + fuzzy name
matching), rejoin alerts, invite tracking, vouch requirement, keyword alerts,
first-week watch, and an incident log for police.

SETUP
  pip install -U discord.py imagehash Pillow

  Developer Portal -> your app -> Bot, turn ON:
    - Server Members Intent
    - Message Content Intent   (needed for keyword alerts)

  Bot permissions: Manage Roles, Kick Members, Ban Members, Manage Server
  (needed to read invite usage), View Channels, Send Messages, Embed Links,
  Read Message History. Drag the bot's role ABOVE Quarantine / Member /
  New Member in Server Settings -> Roles.

  Roles to create:
    Quarantine  - can only see #waiting-room (and use /vouch there)
    Member      - normal access
    New Member  - same as Member; just a visible tag for the first week

  Fill in CONFIG below, then:  python screening_bot.py
  (or set the DISCORD_TOKEN environment variable instead of pasting the token)

FILES IT CREATES
  screening_data.json - watchlist, denied users, vouches, keywords
  incident_log.csv    - every join, flag, kick, ban, rejoin, keyword hit
                        (hand this to police along with screenshots)
"""

import csv
import difflib
import io
import json
import os
import re
from datetime import datetime, timedelta, timezone

import discord
import imagehash
from discord import app_commands
from discord.ext import tasks
from PIL import Image

# ======================= CONFIG =======================
TOKEN = os.getenv("DISCORD_TOKEN", "PUT_TOKEN_HERE")
GUILD_ID = 0               # your server ID
MOD_LOG_CHANNEL_ID = 0     # private mod-only channel
QUARANTINE_ROLE_ID = 0
MEMBER_ROLE_ID = 0
NEW_MEMBER_ROLE_ID = 0

MIN_ACCOUNT_AGE_DAYS = 90  # accounts younger than this get flagged
NEW_MEMBER_DAYS = 7        # how long the "New Member" tag stays on
REQUIRE_VOUCH = True       # must an existing member vouch before approval?
AVATAR_MATCH_DISTANCE = 8  # 0 = identical image; up to ~10 = same picture re-saved/cropped
NAME_MATCH_RATIO = 0.80    # 0-1; how similar a name must be to a banned name

DATA_FILE = "screening_data.json"
LOG_FILE = "incident_log.csv"
# ======================================================

intents = discord.Intents.default()
intents.members = True
intents.message_content = True


# ---------------- storage ----------------

DEFAULT_DATA = {
    "watch": {},          # user_id -> {names, avatar_hash, reason, added}
    "name_patterns": [],  # regexes
    "keywords": [],       # owner's real name, city, school, etc.
    "denied": {},         # user_id -> {name, reason, time}
    "vouches": {},        # newcomer_id -> voucher_id
    "new_members": {},    # user_id -> approved timestamp
}


def load_data() -> dict:
    data = {}
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE) as f:
            data = json.load(f)
    for key, default in DEFAULT_DATA.items():
        data.setdefault(key, type(default)())
    return data


def save_data(data: dict):
    with open(DATA_FILE, "w") as f:
        json.dump(data, f, indent=2)


def now() -> datetime:
    return datetime.now(timezone.utc)


def log_incident(event: str, user, details: str = ""):
    """Append one row to the CSV evidence log."""
    new_file = not os.path.exists(LOG_FILE)
    with open(LOG_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["time_utc", "event", "user_id", "username", "display_name", "details"])
        w.writerow([
            now().strftime("%Y-%m-%d %H:%M:%S"),
            event,
            getattr(user, "id", user),
            getattr(user, "name", ""),
            getattr(user, "display_name", ""),
            details,
        ])


# ---------------- matching helpers ----------------

LEET = str.maketrans({"4": "a", "@": "a", "3": "e", "1": "i", "!": "i", "|": "i",
                      "0": "o", "5": "s", "$": "s", "7": "t", "8": "b", "9": "g"})


def norm(name: str) -> str:
    """'J4ke_22.x' -> 'jakexx'-style normalized form for comparison."""
    return re.sub(r"[^a-z0-9]", "", name.lower().translate(LEET))


def names_of(user) -> set[str]:
    return {n for n in (user.name, getattr(user, "global_name", None),
                        getattr(user, "display_name", None)) if n}


def name_similarity(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if len(a) < 3 or len(b) < 3:
        return 0.0
    if len(b) >= 4 and (b in a or a in b):
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


async def avatar_hash(user) -> str | None:
    """Perceptual hash of the user's custom avatar (None if default avatar)."""
    if user.avatar is None:
        return None
    try:
        raw = await user.avatar.replace(size=256, static_format="png").read()
        img = Image.open(io.BytesIO(raw)).convert("RGB")  # first frame if animated
        return str(imagehash.phash(img))
    except Exception:
        return None


async def watch_user(user, reason: str):
    """Add a user (and their names + avatar fingerprint) to the watchlist."""
    data = load_data()
    rec = data["watch"].setdefault(str(user.id), {"names": [], "avatar_hash": None,
                                                  "reason": reason, "added": now().isoformat()})
    rec["names"] = sorted(set(rec["names"]) | names_of(user))
    rec["avatar_hash"] = await avatar_hash(user) or rec.get("avatar_hash")
    rec["reason"] = reason
    save_data(data)
    log_incident("watchlisted", user, reason)


async def screen(member: discord.Member) -> list[str]:
    """Return red flags. 🚨 = high risk (pings mods), ⚠️ = worth a look."""
    data = load_data()
    sid = str(member.id)
    flags = []

    if sid in data["watch"]:
        flags.append(f"🚨 USER ID IS ON WATCHLIST ({data['watch'][sid]['reason']})")
    if sid in data["denied"]:
        d = data["denied"][sid]
        flags.append(f"🚨 REJOIN: previously {d['reason']} on {d['time'][:10]}")

    my_names = names_of(member)
    for pattern in data["name_patterns"]:
        if any(re.search(pattern, n, re.IGNORECASE) for n in my_names):
            flags.append(f"🚨 Name matches watchlist pattern `{pattern}`")

    # Fuzzy name match against every watched account
    for wid, rec in data["watch"].items():
        if wid == sid:
            continue
        best = max(((name_similarity(n, wn), n, wn) for n in my_names for wn in rec["names"]),
                   default=(0, "", ""))
        if best[0] >= NAME_MATCH_RATIO:
            flags.append(f"🚨 Name `{best[1]}` resembles watched `{best[2]}` "
                         f"(ID `{wid}`, {best[0]:.0%} similar)")

    # Avatar match against every watched account
    my_hash = await avatar_hash(member)
    if my_hash:
        for wid, rec in data["watch"].items():
            if wid != sid and rec.get("avatar_hash"):
                dist = imagehash.hex_to_hash(my_hash) - imagehash.hex_to_hash(rec["avatar_hash"])
                if dist <= AVATAR_MATCH_DISTANCE:
                    flags.append(f"🚨 Avatar matches watched account `{wid}` "
                                 f"(difference {dist}/64)")

    age_days = (now() - member.created_at).days
    if age_days < MIN_ACCOUNT_AGE_DAYS:
        flags.append(f"⚠️ New account ({age_days} days old)")
    if member.avatar is None:
        flags.append("⚠️ No custom avatar")
    if member.public_flags.spammer:
        flags.append("🚨 Discord flagged this account as a likely spammer")
    return flags


# ---------------- invite tracking ----------------

invite_cache: dict[str, tuple[int, discord.abc.User | None]] = {}


async def refresh_invites(guild: discord.Guild) -> list[discord.Invite]:
    try:
        invites = await guild.invites()
    except discord.Forbidden:
        return []
    invite_cache.clear()
    invite_cache.update({i.code: (i.uses or 0, i.inviter) for i in invites})
    return invites


async def find_used_invite(guild: discord.Guild):
    """Compare invite use counts before/after a join to see which link was used."""
    old = dict(invite_cache)
    new = await refresh_invites(guild)
    for inv in new:
        if inv.code in old and (inv.uses or 0) > old[inv.code][0]:
            return inv.code, inv.inviter
    # A link that hit its max uses disappears right after being used
    gone = [code for code in old if code not in {i.code for i in new}]
    if len(gone) == 1:
        return gone[0], old[gone[0]][1]
    return None, None


# ---------------- mod review card ----------------

def uid_from(interaction: discord.Interaction) -> int:
    return int(interaction.message.embeds[0].footer.text.split(":")[1])


async def finish_card(interaction: discord.Interaction, label: str, color: discord.Color):
    embed = interaction.message.embeds[0]
    embed.color = color
    embed.add_field(name="Decision", value=f"{label} by {interaction.user.mention}", inline=False)
    await interaction.message.edit(embed=embed, view=None)


class ReviewView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)  # persistent across restarts

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.green, custom_id="screen:approve")
    async def approve(self, interaction: discord.Interaction, _):
        uid = uid_from(interaction)
        data = load_data()
        if REQUIRE_VOUCH and str(uid) not in data["vouches"]:
            await interaction.response.send_message(
                "❌ No vouch yet. They need to run `/vouch` in the waiting room and have "
                "that member confirm, or a mod can use `/screening override_vouch`.",
                ephemeral=True)
            return
        member = interaction.guild.get_member(uid)
        if member is None:
            await interaction.response.send_message("They already left the server.", ephemeral=True)
            return
        await member.remove_roles(discord.Object(QUARANTINE_ROLE_ID), reason="Approved")
        await member.add_roles(discord.Object(MEMBER_ROLE_ID), discord.Object(NEW_MEMBER_ROLE_ID),
                               reason=f"Approved by {interaction.user}")
        data["new_members"][str(uid)] = now().isoformat()
        save_data(data)
        log_incident("approved", member, f"by {interaction.user} ({interaction.user.id})")
        await interaction.response.send_message("Approved.", ephemeral=True)
        await finish_card(interaction, "✅ Approved", discord.Color.green())

    @discord.ui.button(label="Kick", style=discord.ButtonStyle.gray, custom_id="screen:kick")
    async def kick(self, interaction: discord.Interaction, _):
        uid = uid_from(interaction)
        member = interaction.guild.get_member(uid)
        data = load_data()
        data["denied"][str(uid)] = {"name": member.name if member else "?",
                                    "reason": "kicked in screening", "time": now().isoformat()}
        save_data(data)
        if member:
            await member.kick(reason=f"Denied in screening by {interaction.user}")
        log_incident("kicked", member or uid, f"by {interaction.user} ({interaction.user.id})")
        await interaction.response.send_message("Kicked. They'll be flagged if they rejoin.", ephemeral=True)
        await finish_card(interaction, "👢 Kicked", discord.Color.orange())

    @discord.ui.button(label="Ban + Watchlist", style=discord.ButtonStyle.red, custom_id="screen:ban")
    async def ban(self, interaction: discord.Interaction, _):
        uid = uid_from(interaction)
        await interaction.response.defer(ephemeral=True)
        user = interaction.guild.get_member(uid) or await interaction.client.fetch_user(uid)
        await watch_user(user, f"banned in screening by {interaction.user}")
        await interaction.guild.ban(discord.Object(uid), reason=f"Banned in screening by {interaction.user}",
                                    delete_message_seconds=0)
        await interaction.followup.send("Banned. Their names and avatar are now on the watchlist.",
                                        ephemeral=True)
        await finish_card(interaction, "⛔ Banned", discord.Color.red())


# ---------------- vouching ----------------

class VouchView(discord.ui.View):
    """Sent by DM to the member the newcomer named. Only they can press it."""

    def __init__(self, newcomer: discord.Member, voucher_id: int):
        super().__init__(timeout=60 * 60 * 24)
        self.newcomer = newcomer
        self.voucher_id = voucher_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.voucher_id

    async def _done(self, interaction, text):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(content=text, view=self)

    @discord.ui.button(label="Yes, I know them", style=discord.ButtonStyle.green)
    async def yes(self, interaction: discord.Interaction, _):
        data = load_data()
        data["vouches"][str(self.newcomer.id)] = self.voucher_id
        save_data(data)
        log_incident("vouched", self.newcomer, f"by {interaction.user} ({interaction.user.id})")
        await bot.get_channel(MOD_LOG_CHANNEL_ID).send(
            f"✅ {interaction.user.mention} vouched for {self.newcomer.mention} (`{self.newcomer.id}`).")
        await self._done(interaction, f"Thanks — you vouched for **{self.newcomer}**.")

    @discord.ui.button(label="No, I don't know them", style=discord.ButtonStyle.red)
    async def no(self, interaction: discord.Interaction, _):
        log_incident("vouch_denied", self.newcomer, f"{interaction.user} says they don't know them")
        await bot.get_channel(MOD_LOG_CHANNEL_ID).send(
            f"🚨 @here {interaction.user.mention} says they do **NOT** know "
            f"{self.newcomer.mention} (`{self.newcomer.id}`), who claimed to be invited by them.")
        await self._done(interaction, "Got it — the mods have been told.")


# ---------------- bot ----------------

class ScreeningBot(discord.Client):
    def __init__(self):
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_view(ReviewView())
        guild = discord.Object(GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)


bot = ScreeningBot()


def mod_channel():
    return bot.get_channel(MOD_LOG_CHANNEL_ID)


@bot.event
async def on_ready():
    guild = bot.get_guild(GUILD_ID)
    if guild:
        await refresh_invites(guild)
    if not expire_new_members.is_running():
        expire_new_members.start()
    print(f"Logged in as {bot.user}")


@bot.event
async def on_invite_create(invite):
    invite_cache[invite.code] = (invite.uses or 0, invite.inviter)


@bot.event
async def on_invite_delete(invite):
    invite_cache.pop(invite.code, None)


@bot.event
async def on_member_join(member: discord.Member):
    if member.guild.id != GUILD_ID or member.bot:
        return
    await member.add_roles(discord.Object(QUARANTINE_ROLE_ID), reason="Pending screening")

    flags = await screen(member)
    code, inviter = await find_used_invite(member.guild)
    high_risk = any(f.startswith("🚨") for f in flags)

    embed = discord.Embed(
        title="🚨 HIGH-RISK JOIN" if high_risk else "New member awaiting review",
        color=discord.Color.red() if high_risk else discord.Color.blurple(),
        timestamp=now(),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="User", value=f"{member.mention}\n`{member.name}`", inline=True)
    embed.add_field(name="User ID", value=f"`{member.id}`", inline=True)
    embed.add_field(name="Account created", value=discord.utils.format_dt(member.created_at, "F"), inline=False)
    embed.add_field(name="Invite used",
                    value=f"`{code}` from {inviter.mention if inviter else 'unknown'}" if code
                    else "Unknown (vanity link, application, or missing Manage Server permission)",
                    inline=False)
    embed.add_field(name="Flags", value="\n".join(flags)[:1024] or "None", inline=False)
    if REQUIRE_VOUCH:
        embed.add_field(name="Vouch", value="⏳ Waiting for `/vouch`", inline=False)
    embed.set_footer(text=f"uid:{member.id}")

    await mod_channel().send(content="@here" if high_risk else None, embed=embed, view=ReviewView())
    log_incident("join", member, f"invite={code} inviter={getattr(inviter, 'id', None)}; "
                                 + ("; ".join(flags) or "no flags"))


@bot.event
async def on_member_ban(guild: discord.Guild, user: discord.User):
    # Catches bans done by hand too, not just via the button
    if guild.id == GUILD_ID:
        await watch_user(user, "banned")


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if after.guild.id != GUILD_ID or before.display_name == after.display_name:
        return
    flags = [f for f in await screen(after) if f.startswith("🚨")]
    if flags:
        await mod_channel().send(
            f"🚨 {after.mention} (`{after.id}`) changed name to `{after.display_name}`:\n" + "\n".join(flags))
        log_incident("flagged_name_change", after, "; ".join(flags))


@bot.event
async def on_message(message: discord.Message):
    if not message.guild or message.guild.id != GUILD_ID or message.author.bot:
        return
    if message.author.guild_permissions.manage_messages:
        return  # don't alert on mods
    data = load_data()
    text, ntext = message.content.lower(), norm(message.content)
    hits = [kw for kw in data["keywords"]
            if kw.lower() in text or (len(norm(kw)) >= 4 and norm(kw) in ntext)]
    if not hits:
        return
    sid = str(message.author.id)
    is_new = sid in data["new_members"] or any(r.id == QUARANTINE_ROLE_ID for r in message.author.roles)
    embed = discord.Embed(title="🚨 Keyword alert" + (" — NEW MEMBER" if is_new else ""),
                          color=discord.Color.red(), timestamp=now())
    embed.add_field(name="User", value=f"{message.author.mention} (`{message.author.id}`)", inline=False)
    embed.add_field(name="Matched", value=", ".join(f"`{h}`" for h in hits), inline=False)
    embed.add_field(name="Message", value=message.content[:1000] or "(empty)", inline=False)
    embed.add_field(name="Link", value=message.jump_url, inline=False)
    await mod_channel().send(content="@here", embed=embed)
    log_incident("keyword_hit", message.author,
                 f"matched={hits} channel=#{message.channel} link={message.jump_url} text={message.content!r}")


@tasks.loop(hours=1)
async def expire_new_members():
    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        return
    data = load_data()
    cutoff = now() - timedelta(days=NEW_MEMBER_DAYS)
    for sid, ts in list(data["new_members"].items()):
        if datetime.fromisoformat(ts) < cutoff:
            member = guild.get_member(int(sid))
            if member:
                await member.remove_roles(discord.Object(NEW_MEMBER_ROLE_ID), reason="First week over")
            del data["new_members"][sid]
    save_data(data)


# ---------------- slash commands ----------------

@bot.tree.command(name="vouch", description="Name the member who invited you so they can confirm")
async def vouch(interaction: discord.Interaction, member: discord.Member):
    me = interaction.user
    if not any(r.id == QUARANTINE_ROLE_ID for r in me.roles):
        await interaction.response.send_message("You're already through screening.", ephemeral=True)
        return
    if member.id == me.id or member.bot or not any(r.id == MEMBER_ROLE_ID for r in member.roles):
        await interaction.response.send_message("Pick an existing member of the server.", ephemeral=True)
        return
    log_incident("vouch_requested", me, f"named {member} ({member.id})")
    try:
        await member.send(f"**{me}** (`{me.id}`) is waiting to join **{interaction.guild.name}** "
                          f"and says you invited them. Do you know them?",
                          view=VouchView(me, member.id))
        await interaction.response.send_message(f"Asked {member.display_name} to confirm. "
                                                "A mod will review you after that.", ephemeral=True)
        await mod_channel().send(f"⏳ {me.mention} says they were invited by {member.mention}. Waiting on confirmation.")
    except discord.Forbidden:
        await interaction.response.send_message(f"{member.display_name} has DMs closed — please ask a mod.",
                                                ephemeral=True)
        await mod_channel().send(f"⏳ {me.mention} named {member.mention} as their inviter, "
                                 f"but I couldn't DM them. Confirm with them, then use `/screening override_vouch`.")


mod_perms = discord.Permissions(ban_members=True)
watch = app_commands.Group(name="watchlist", description="Manage the watchlist", default_permissions=mod_perms)
screening = app_commands.Group(name="screening", description="Screening tools", default_permissions=mod_perms)


@watch.command(name="add_id", description="Watch a user ID (saves their names + avatar fingerprint)")
async def add_id(interaction: discord.Interaction, user_id: str, reason: str = "known stalker account"):
    await interaction.response.defer(ephemeral=True)
    try:
        user = await bot.fetch_user(int(user_id))
    except (ValueError, discord.NotFound):
        await interaction.followup.send("Couldn't find that user ID.", ephemeral=True)
        return
    await watch_user(user, reason)
    await interaction.followup.send(f"Watching `{user}` (`{user.id}`).", ephemeral=True)


@watch.command(name="add_name", description="Add a name pattern (regex, case-insensitive)")
async def add_name(interaction: discord.Interaction, pattern: str):
    try:
        re.compile(pattern)
    except re.error:
        await interaction.response.send_message("That isn't a valid pattern.", ephemeral=True)
        return
    data = load_data()
    data["name_patterns"].append(pattern)
    save_data(data)
    await interaction.response.send_message(f"Added pattern `{pattern}`.", ephemeral=True)


@watch.command(name="add_keyword", description="Alert when anyone says this (owner's real name, city, school...)")
async def add_keyword(interaction: discord.Interaction, keyword: str):
    data = load_data()
    data["keywords"].append(keyword)
    save_data(data)
    await interaction.response.send_message("Keyword added.", ephemeral=True)


@watch.command(name="remove_keyword", description="Remove a keyword alert")
async def remove_keyword(interaction: discord.Interaction, keyword: str):
    data = load_data()
    data["keywords"] = [k for k in data["keywords"] if k.lower() != keyword.lower()]
    save_data(data)
    await interaction.response.send_message("Keyword removed.", ephemeral=True)


@watch.command(name="show", description="Summary of the watchlist")
async def show(interaction: discord.Interaction):
    data = load_data()
    lines = [f"**Watched accounts ({len(data['watch'])}):**"]
    lines += [f"`{uid}` — {', '.join(r['names'])} ({r['reason']})" for uid, r in data["watch"].items()]
    lines += [f"**Name patterns:** {', '.join(f'`{p}`' for p in data['name_patterns']) or 'none'}",
              f"**Keywords:** {len(data['keywords'])} set (not shown here)",
              f"**Denied/kicked:** {len(data['denied'])}"]
    await interaction.response.send_message("\n".join(lines)[:1990], ephemeral=True)


@screening.command(name="override_vouch", description="Mark someone as vouched (after you've checked yourself)")
async def override_vouch(interaction: discord.Interaction, member: discord.Member):
    data = load_data()
    data["vouches"][str(member.id)] = interaction.user.id
    save_data(data)
    log_incident("vouch_override", member, f"by mod {interaction.user} ({interaction.user.id})")
    await interaction.response.send_message(f"{member.mention} marked as vouched.", ephemeral=True)


@screening.command(name="export_log", description="Get the incident log as a file (for police)")
async def export_log(interaction: discord.Interaction):
    if not os.path.exists(LOG_FILE):
        await interaction.response.send_message("No incidents logged yet.", ephemeral=True)
        return
    await interaction.response.send_message(file=discord.File(LOG_FILE), ephemeral=True)


bot.tree.add_command(watch)
bot.tree.add_command(screening)

if __name__ == "__main__":
    bot.run(TOKEN)
