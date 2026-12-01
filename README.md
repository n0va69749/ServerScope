# ServerScope — Phase 1

A deterministic audit engine for normalized Discord server snapshots.

## Scope

- Detects roles with elevated permissions.
- Reviews explicit `@everyone` channel visibility grants.
- Detects duplicate visible channel names as informational findings.
- Flags disabled moderation 2FA requirement when that setting is supplied.
- Marks reports as partial when collection coverage is incomplete.
- Avoids claiming that a numeric score is a security guarantee.

## Run tests

```bash
python -m unittest discover -s tests -v
```

## Design

The audit engine is deliberately independent of `discord.py`. A later Discord adapter will convert Discord API objects into the dataclasses in `serverscope.models`. This separation makes the rules deterministic and testable without a live server.

## Important limitations

This first phase does not yet calculate effective permissions across role/member overwrites, inspect all Discord security settings, connect to Discord, or provide a web dashboard. It must not be marketed as a complete security audit yet.

The initial rules are conservative heuristics. Public `@everyone` visibility is reported as low-severity review guidance, not automatically treated as a vulnerability.
