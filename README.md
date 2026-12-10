# discord-screening-tool-for-server

# Screening Bot

A Discord bot that holds every new member in a waiting room until a mod approves them. It flags accounts that look like alts of banned users, requires an existing member to vouch for each newcomer, alerts mods when someone mentions protected personal details, and keeps an incident log you can hand to police.

> **Note:** Discord does not give bots anyone's IP address, location or devices, and this bot does not try to collect them. Police can get that information from Discord with a legal request. Use the incident log and screenshots for that.

---

## Contents

- [How it works](#how-it-works)
- [Features](#features)
- [Requirements](#requirements)
- [Setup](#setup)
- [Configuration](#configuration)
- [Commands](#commands)
- [Files the bot creates](#files-the-bot-creates)
- [Recommended Discord settings](#recommended-discord-settings)
- [Troubleshooting](#troubleshooting)
- [Privacy and security](#privacy-and-security)

---

## How it works

1. Someone joins (after passing Discord's **Apply to Join** application, if you use it).
2. The bot gives them the **Quarantine** role, so they can only see `#waiting-room`.
3. The bot screens the account and posts a review card in your private mod channel. High-risk joins ping `@here`.
4. The newcomer runs `/vouch @member` to name the person who invited them. That member gets a DM asking them to confirm.
5. Once someone has vouched, a mod clicks **Approve**, **Kick**, or **Ban + Watchlist** on the card.
6. Approved members get **Member** and **New Member** roles. The bot removes New Member after 7 days.

Every step is written to `incident_log.csv`.

---

## Features

| Feature | What it does |
|---|---|
| **Quarantine + review** | New members wait in `#waiting-room` until a mod approves them with buttons |
| **Avatar matching** | Saves a fingerprint of each banned account's profile picture and flags new accounts using the same image, even resized or recompressed |
| **Fuzzy name matching** | Catches name variants like `j4ke_22x`, `J.A.K.E 22`, `xXjake22Xx` when `jake22` is banned |
| **Name patterns** | Custom regex patterns for names to flag |
| **Account age check** | Flags accounts younger than 90 days (configurable) |
| **Rejoin alerts** | Flags anyone who was kicked in screening and comes back |
| **Invite tracking** | Shows which invite link each person used and who created it |
| **Vouch requirement** | An existing member must confirm they know the newcomer before a mod can approve them. A "No" alerts mods |
| **Keyword alerts** | Alerts mods when a non-mod mentions protected details (real name, city, school, workplace), including spellings like `cinc1nnati` |
| **Name-change alerts** | Re-screens members who change their nickname |
| **Manual ban capture** | Bans done by hand are also added to the watchlist |
| **First-week tag** | New Member role for 7 days so mods can keep an eye on new accounts |
| **Incident log** | CSV of every join, flag, vouch, kick, ban, rejoin and keyword hit |

### Flag levels

- 🚨 **High risk:** watchlist ID, rejoin, name or avatar match, name pattern, keyword hit, or Discord's spammer flag. Pings `@here`.
- ⚠️ **Worth a look:** new account or no custom avatar.

---

## Requirements

- Python 3.10 or newer
- A Discord application with a bot user ([Developer Portal](https://discord.com/developers/applications))
- Python packages:

```bash
pip install -U discord.py imagehash Pillow
```

---

## Setup

### 1. Create the bot

1. Go to the [Developer Portal](https://discord.com/developers/applications) → **New Application**.
2. Open **Bot** → **Reset Token** and copy the token. Keep it secret.
3. On the same page, under **Privileged Gateway Intents**, turn on:
   - **Server Members Intent**
   - **Message Content Intent** (needed for keyword alerts)

### 2. Invite the bot

Under **OAuth2 → URL Generator**, select the scopes `bot` and `applications.commands`, then these permissions:

- Manage Roles
- Kick Members
- Ban Members
- Manage Server (needed to see which invite was used)
- View Channels
- Send Messages
- Embed Links
- Read Message History

Open the generated URL and add the bot to your server.

### 3. Create roles and channels

| Name | Type | Setup |
|---|---|---|
| `Quarantine` | Role | Can **only** see `#waiting-room`. Must be able to use slash commands there |
| `Member` | Role | Normal server access |
| `New Member` | Role | Same access as Member; a visible tag for the first week |
| `#waiting-room` | Channel | Visible to Quarantine and mods only |
| `#mod-log` | Channel | Visible to mods and the bot only |

Then in **Server Settings → Roles**, drag the bot's role **above** Quarantine, Member and New Member. Otherwise it can't assign them.

Make sure `@everyone` can't see your normal channels, so only the Member role grants access.

### 4. Get the IDs

Turn on **User Settings → Advanced → Developer Mode**. Then right-click the server, each role (in Server Settings → Roles) and the mod-log channel, and choose **Copy ID**.

### 5. Configure and run

Fill in the `CONFIG` section at the top of `screening_bot.py` (see [Configuration](#configuration)). Set the token as an environment variable instead of pasting it into the file:

```bash
# macOS / Linux
export DISCORD_TOKEN="your-token-here"
python screening_bot.py

# Windows (PowerShell)
$env:DISCORD_TOKEN="your-token-here"
python screening_bot.py
```

You should see `Logged in as <bot name>`. Slash commands appear in your server within a few seconds.

### 6. Load the watchlist

Before reopening the server:

```
/watchlist add_id user_id:<ID> reason:known stalker account
```

Run this for **every** account the stalker is known to have used. The bot saves their names and avatar fingerprint right away, so new alts are compared against them.

Then add keywords for the owner's personal details:

```
/watchlist add_keyword keyword:<owner's real name>
/watchlist add_keyword keyword:<city>
/watchlist add_keyword keyword:<school or workplace>
```

Finally, delete old public or permanent invite links and give trusted members their own links.

The bot must stay running to work. To keep it online 24/7, run it on an always-on computer, a Raspberry Pi, or a small VPS.

---

## Configuration

All settings are at the top of `screening_bot.py`.

| Setting | Default | Meaning |
|---|---|---|
| `TOKEN` | env `DISCORD_TOKEN` | Bot token |
| `GUILD_ID` | `0` | Your server ID |
| `MOD_LOG_CHANNEL_ID` | `0` | Private mod channel for review cards and alerts |
| `QUARANTINE_ROLE_ID` | `0` | Quarantine role ID |
| `MEMBER_ROLE_ID` | `0` | Member role ID |
| `NEW_MEMBER_ROLE_ID` | `0` | New Member role ID |
| `MIN_ACCOUNT_AGE_DAYS` | `90` | Accounts younger than this are flagged |
| `NEW_MEMBER_DAYS` | `7` | How long the New Member tag stays |
| `REQUIRE_VOUCH` | `True` | Block approval until someone vouches |
| `AVATAR_MATCH_DISTANCE` | `8` | Avatar difference (0–64) that counts as a match. Lower = stricter |
| `NAME_MATCH_RATIO` | `0.80` | Name similarity (0–1) that counts as a match. Higher = stricter |
| `DATA_FILE` | `screening_data.json` | Where the watchlist and settings are stored |
| `LOG_FILE` | `incident_log.csv` | Where incidents are logged |

---

## Commands

### For newcomers

| Command | Description |
|---|---|
| `/vouch member:@someone` | Name the member who invited you. They get a DM to confirm |

### For mods (requires Ban Members)

| Command | Description |
|---|---|
| `/watchlist add_id user_id reason` | Watch an account and save its names + avatar fingerprint |
| `/watchlist add_name pattern` | Flag names matching a regex (case-insensitive) |
| `/watchlist add_keyword keyword` | Alert when anyone mentions this word or phrase |
| `/watchlist remove_keyword keyword` | Remove a keyword |
| `/watchlist show` | Summary of the watchlist (keywords are hidden) |
| `/screening override_vouch member` | Mark someone as vouched after checking yourself |
| `/screening export_log` | Download `incident_log.csv` |

### Review card buttons

| Button | Action |
|---|---|
| **Approve** | Removes Quarantine, adds Member + New Member. Requires a vouch if `REQUIRE_VOUCH` is on |
| **Kick** | Kicks them and flags them if they rejoin |
| **Ban + Watchlist** | Bans them and saves their names and avatar for alt detection |

The buttons keep working after the bot restarts.

---

## Files the bot creates

| File | Contents |
|---|---|
| `screening_data.json` | Watched accounts, name patterns, keywords, kicked users, vouches, new-member dates |
| `incident_log.csv` | One row per event: time (UTC), event type, user ID, username, display name, details |

### Using the incident log for a police report

The log records user IDs, which never change even when the person changes their name. When you file a report, include:

- `incident_log.csv`, from `/screening export_log`
- Screenshots of messages, with user IDs and dates visible
- A short written timeline of what happened

Police can then request account information from Discord directly. The owner should also report the accounts to Discord at [dis.gd/request](https://dis.gd/request).

---

## Recommended Discord settings

These need no code and work alongside the bot:

- **Verification level → Highest** (Server Settings → Safety Setup). Members need a phone-verified account, which makes alts harder to create.
- **AutoMod keyword rule** for the owner's personal details, to block those messages outright, not just alert.
- **Owner's DMs:** turn off DMs from server members (right-click server → Privacy Settings).
- **Owner's account:** check User Settings → Devices for unknown logins, use a unique password, and turn on 2FA with an authenticator app.
- **Alt detection by connection:** a verification bot like Double Counter can detect accounts from the same connection, which this bot can't.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `PrivilegedIntentsRequired` error | Turn on Server Members and Message Content intents in the Developer Portal |
| `403 Forbidden` when giving roles | Move the bot's role above Quarantine, Member and New Member |
| Slash commands don't show up | Check `GUILD_ID`, make sure the bot was invited with `applications.commands`, restart the bot, then restart Discord |
| "Invite used: Unknown" | Give the bot Manage Server. Vanity URLs and some application joins can't be tracked |
| Keyword alerts don't fire | Turn on Message Content Intent. Messages from mods (Manage Messages) are ignored by design |
| Newcomers can't use `/vouch` | Allow Quarantine to "Use Application Commands" in `#waiting-room` |
| Vouch DM fails | That member has DMs closed. A mod confirms with them, then uses `/screening override_vouch` |
| Too many false name matches | Raise `NAME_MATCH_RATIO` (for example, to `0.88`) |
| Avatar matches missed | Raise `AVATAR_MATCH_DISTANCE` slightly (for example, to `10`) |

---

## Privacy and security

- **Keep `screening_data.json` and `incident_log.csv` private.** They contain the owner's personal keywords and members' information. Don't upload them to GitHub or share them outside the mod team and police.
- **Never commit the bot token.** If it leaks, reset it right away in the Developer Portal.
- If you use git, add this `.gitignore`:

```
screening_data.json
incident_log.csv
.env
```

- Consider telling members in your rules channel that new joins are reviewed and moderation actions are logged.
