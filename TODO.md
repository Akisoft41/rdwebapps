# TODO

Format: `- [ ] YYYY-MM-DD — task (optional context)`

## Core

- [ ] 2026-12-06 — End-to-end test on one published application

## Integration

- [ ] 2026-12-06 — Install script: `~/.local/bin` link, systemd user units,
  timer activation
- [ ] 2026-12-06 — Daily refresh timer, tested after reconnection
- [ ] 2026-12-06 — Speed up refresh: resource files are downloaded one by one
  (about 15 s for 24 applications); consider a small parallel pool
- [ ] 2026-12-06 — Behaviour when the internal certificate changes (tofu:
  new acceptance)
- [ ] 2026-12-06 — Check the purge when an application is removed server-side

## To decide

- [ ] 2026-12-06 — Should full desktops be exposed too when the feed
  publishes them, or RemoteApps only?
- [ ] 2026-12-06 — Support non-PNG icon payloads if a deployment sends them
  (currently ignored with a warning)
- [ ] 2026-12-07 — Investigate server-side session awareness (list open
  sessions, reconnect a locally closed one) through the broker API — later
- [ ] 2026-12-06 — Allow gateway credentials distinct from the account
- [ ] 2026-12-06 — Refresh timer frequency (daily?)
