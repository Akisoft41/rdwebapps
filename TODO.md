# TODO

Format: `- [ ] YYYY-MM-DD — task (optional context)`

## Core

- [ ] 2026-12-06 — `login`: prompt for account and feed URL (zenity), store
  the password in gnome-keyring, write `~/.config/rdwebapps/config.json`
- [ ] 2026-12-06 — `refresh`: NTLM request for the feed through `curl -K -`,
  XML parsing, extraction of `Title`, `RDPFileContents`, `IconContents`
- [ ] 2026-12-06 — Generation: `.rdp` files, PNG icons, `.desktop` entries,
  manifest, purge of applications that disappeared
- [ ] 2026-12-06 — `launch`: build the FreeRDP arguments, pass them through
  `stdin`, `/cert:tofu`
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

## Maintenance

- [ ] 2026-12-06 — Rename the GitHub repository to `rdwebapps` and update the
  remote URL

## To decide

- [ ] 2026-12-06 — Should full desktops be exposed too when the feed
  publishes them, or RemoteApps only?
- [ ] 2026-12-06 — Refresh timer frequency (daily?)
