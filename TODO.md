# TODO

Format: `- [ ] YYYY-MM-DD — task (optional context)`

## Core

- [ ] 2026-12-06 — `launch`: build the FreeRDP arguments, pass them through
  `stdin`, `/cert:tofu`
- [ ] 2026-12-06 — Validate `refresh` against the live server (NTLM handshake,
  302 toward the feed login page)
- [ ] 2026-12-06 — Diagnose the non-XML answer of the live feed (now reported
  with status, content type and preview)
- [ ] 2026-12-06 — End-to-end test on one published application

## Interface

- [ ] 2026-12-06 — GTK3 window: application list with icons, refresh, last
  synchronization status, account dialog
- [ ] 2026-12-06 — Error banner (rejected credentials, unreachable server)

## Integration

- [ ] 2026-12-06 — Install script: `~/.local/bin` link, systemd user units,
  timer activation
- [ ] 2026-12-06 — Daily refresh timer, tested after reconnection
- [ ] 2026-12-06 — Behaviour when the internal certificate changes (tofu:
  new acceptance)
- [ ] 2026-12-06 — Check the purge when an application is removed server-side

## To decide

- [ ] 2026-12-06 — Should full desktops be exposed too when the feed
  publishes them, or RemoteApps only?
- [ ] 2026-12-06 — Support non-PNG icon payloads if a deployment sends them
  (currently ignored with a warning)
- [ ] 2026-12-06 — Refresh timer frequency (daily?)
