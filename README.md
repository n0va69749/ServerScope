# ServerScope

ServerScope is a Discord server configuration audit tool. The score is a heuristic indicator, not a security guarantee.

## Phase 1 — deterministic audit engine

- Detects selected elevated role permissions.
- Reviews explicit `@everyone` channel visibility grants.
- Reports duplicate visible channel names as informational findings.
- Marks incomplete collection and suppresses the score when coverage is partial.

## Phase 2 — Discord bot adapter

The bot converts Discord server metadata into the normalized audit snapshot and exposes the `/serverscope-audit` application command. The command is restricted to members with **Manage Server** permission and responds ephemerally.

### Requirements

- Python 3.11+
- A Discord application and bot token
- Bot invited with the `bot` and `applications.commands` scopes
- Minimum intended bot permissions: View Channels and Send Messages (plus Embed Links). Do not grant Administrator.
- Give the bot access only to channels intended to be included in the audit.

### Run locally

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Set the `DISCORD_TOKEN` environment variable, then run:

```bash
python bot.py
```

On Windows PowerShell:

```powershell
$env:DISCORD_TOKEN = "YOUR_BOT_TOKEN"
python bot.py
```

Do not commit your token or put it in source code.

### Privacy and coverage

The adapter reads server metadata and permission configuration only. It does not read message contents. Channels the bot cannot view are excluded and listed as coverage limitations; the report will not show a score when collection is incomplete.

## Current limitations

- Effective permissions across combined role/member overwrites are not fully resolved yet.
- Threads and all Discord security settings are not covered.
- This is not a complete security audit and does not make changes to the server.
- No web dashboard, database, subscriptions, or hosted service is included yet.

## Tests

```bash
python -m unittest discover -s tests -v
```
