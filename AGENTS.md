# rdwebapps — repository rules

Linux client for RD Web feeds. The general working method is defined outside
the repository; this file only holds the project's technical decisions.

## Documentation

Documentation is part of the change, in the same commit:

- `README.md`: status, architecture, dependencies, usage;
- `NOTES.md`: dated entry — what changed, why, decisions, open points;
- `TODO.md`: what was discussed but not done, with dates;
- `notes/`: procedures and non-obvious technical details.

Everything is written in English.

## Language

Identifiers in English (variables, functions, files). Comments, documentation
and user-facing strings in English. No translation layer yet.

## Technical

- **Python 3**, standard library only. No pip dependency.
- **GTK3 via PyGObject** exclusively. Do not introduce GTK4, libadwaita or
  Qt.
- The **core stays headless**: `login`, `refresh` and `launch` must work
  without a display, for the systemd timer and the launchers.
- The **RD Web feed is the source of truth**. Never hardcode the application
  list.
- **No hardcoded server**: the feed URL comes from the configuration, never
  from the code or the documentation examples.
- **Secrets**: password in gnome-keyring through `secret-tool`, never in a
  file, a log or `argv`. FreeRDP arguments go through `stdin`.
- No imposed test framework; document the manual tests performed.

## Git

Single branch, `main`. Short descriptive commit message in English, then
`git push` immediately.

## Report

Any contradiction between this file, the general method and an explicit
request must be signalled, not silently arbitrated.
