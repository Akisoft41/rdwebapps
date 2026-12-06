# Journal

## 2026-12-06 — Project created

### Motivation

The machine is a fresh Linux Mint 22.3 installation. Access to RemoteApps is
the first real program to be written for it.

### Findings

- **No official Linux client.** Microsoft's documentation lists Windows,
  macOS, iOS/iPadOS, Android/Chrome OS, the browser and Meta Quest. Linux is
  absent, including for Remote Desktop Services.
- **The web client works**, but launching an application failed with
  "an unexpected server authentication certificate was received". Cause: the
  RD Connection Broker certificate was not imported into RD Web Access
  (`Import-RDWebClientBrokerCert`). It is a server-side problem, not a client
  one.
- **Native feed** at `/RDWeb/Feed/webfeed.aspx`, using NTLM/Negotiate
  (`WWW-Authenticate: NTLM`, `Negotiate`). It exposes the title, the complete
  `.rdp` file and the icon of every resource.
- **FreeRDP 3.33** is installed, with `/app`, `/gateway`, `/load-balance-info`,
  `/args-from: stdin` and `/cert:tofu`.
- **Remote Desktop Manager was set aside**: its RemoteApp entries were tests,
  not the model to follow.

### Decisions

- Python 3 + PyGObject/GTK3, no framework.
- The feed is the source of truth; Remote Desktop Manager is not used.
- Password in gnome-keyring, FreeRDP arguments through `stdin`.
- The desktop menu (`.desktop` launchers plus server icons) is the everyday
  interface; the GTK3 window is for management.
- systemd user timer for refresh.

### Next step

Implement the core in order: `login`, `refresh`, `launch`, then test an
application end to end. See `TODO.md`.

## 2026-12-06 — Prepared for public release

The project is published as open source by an independent developer. The
earlier working context was only a test deployment and must not appear
anywhere.

### Decisions

- **Name: `rdwebapps`**, matching repository, command, module, configuration
  directory, keyring service and launcher prefix. The previous name was tied
  to a single deployment and suggested an affiliation.
- **License: MIT.** A small standard-library + PyGObject tool benefits more
  from permissive reuse and easy distribution than from copyleft.
- **Everything in English**: README, notes, comments and user-facing strings.
- **No deployment-specific references.** The feed URL is configuration only.
  Examples use reserved names (`example.com`, `EXAMPLE\alice`) and generic
  aliases.
- Commit messages in English, consistent with the repository language.
- Launcher purge only ever touches files prefixed `rdwebapps-`.
- **Repository layout**: `Akisoft41/rdwebapps`, public, single initial
  commit. The short design history is not kept; this journal replaces it.

### Open points

- One feed per configuration for now; multiple subscriptions are not
  supported yet.
