# TODO

Format: `- [ ] YYYY-MM-DD — task (optional context)`

## Integration

- [ ] 2026-12-06 — Behaviour when the internal certificate changes (tofu:
  new acceptance)
- [ ] 2026-12-06 — Check the purge when an application is removed server-side
- [ ] 2026-12-24 — Confirm one real server password change end to end
  (`change-password` and the GUI dialog): success response, keyring update
  and login with the new password. Blocked on 2026-12-24 by the domain's
  minimum password age (password changed shortly before); retry the next day

## To decide

- [ ] 2026-12-24 — Keep desktop shortcuts in sync with refresh (update when
  the title or icon changes, remove when the application disappears, or leave
  them as copies created on demand)

- [ ] 2026-12-06 — Should full desktops be exposed too when the feed
  publishes them, or RemoteApps only?
- [ ] 2026-12-06 — Support non-PNG icon payloads if a deployment sends them
  (currently ignored with a warning)
- [ ] 2026-12-07 — Investigate server-side session awareness (list open
  sessions, reconnect a locally closed one) through the broker API — later
- [ ] 2026-12-06 — Allow gateway credentials distinct from the account
