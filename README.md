# rdwebapps

Linux launchers for RemoteApps published through an RD Web feed.

The tool subscribes to a feed, lists the published applications, writes a
`.desktop` launcher and an icon for each one into the desktop menu, and
refreshes them automatically. Every application opens in its own window
through FreeRDP, with the launcher icon in the taskbar.

**Status: feature complete for daily use.** `login`, `change-password`,
`refresh`, `list`, `launch` and `gui` are implemented, with the install script
and the systemd timer. The feed side is verified against a live deployment;
the first remote desktop connection still has to be confirmed. The password
change page was checked against a live deployment; one real password change
still has to be confirmed end to end.

## Background

- Microsoft ships **no Linux client** for RemoteApp or Remote Desktop feeds:
  Windows App covers Windows, macOS, iOS/iPadOS, Android/Chrome OS, the
  browser and Meta Quest.
- The **web client** works in a browser but depends on server-side
  configuration (the broker certificate must be imported into RD Web Access).
- The **native feed** is `https://<server>/RDWeb/Feed/webfeed.aspx`, using
  Windows authentication (NTLM/Negotiate). For each resource it contains the
  title, the complete `.rdp` file and the icon.
- **FreeRDP 3** supports RemoteApp (`/app`), the gateway (`/g`) and load
  balancing (`/lb`).
- Behaviour described in these documents was verified against a live RD Web
  deployment.

## Architecture

| Item | Location |
|---|---|
| Program | `src/rdwebapps.py` |
| Configuration (account, feed URL) | `~/.config/rdwebapps/config.json` |
| Menu category | XDG menu merge fragment and `.directory` file |
| Password | gnome-keyring, service `rdwebapps` |
| `.rdp` files | `~/.local/share/rdwebapps/*.rdp` |
| Manifest | `~/.local/share/rdwebapps/manifest.json` |
| Icons | `~/.local/share/rdwebapps/icons/` |
| Menu icon | `~/.local/share/icons/hicolor/scalable/apps/rdwebapps.svg` |
| Launchers | `~/.local/share/applications/rdwebapps-*.desktop` |
| Refresh | systemd user timer |

The core (feed, generation, launching) stays usable without a display. The
GTK3 window is only a management front-end.

## Dependencies

Present or available in APT on Debian/Ubuntu derivatives:

`curl`, `freerdp3-x11`, `libsecret-tools`, `zenity`, `python3-gi`,
`gir1.2-gtk-3.0`.

## Installation

From the checkout:

```bash
./install.sh
```

The script checks the dependencies, links `rdwebapps` into `~/.local/bin`,
writes the systemd user units under `~/.config/systemd/user/`, adds a
**RemoteApps manager** entry to the menu (Accessories), and enables the refresh
timer: two minutes after login, then daily at 08:00, with a missed run caught
up (`Persistent=true`).

The service runs `refresh` without a display and needs the login keyring
unlocked. `journalctl --user -u rdwebapps-refresh` shows its output.

Uninstall with `./install.sh --uninstall`; the configuration and the keyring
entry are kept.

## Usage

```bash
rdwebapps login --feed rds.example.com --user 'EXAMPLE\alice'
rdwebapps login --feed https://rds.example.com/RDWeb/Feed/webfeed.aspx
rdwebapps change-password    # change the account password on the server
rdwebapps refresh            # fetch the feed and write the launchers
rdwebapps list               # known applications
rdwebapps launch accounting  # opens the RemoteApp in its own window
rdwebapps gui                # GTK3 management window
```

`login` asks for what is missing and reads the password on the terminal.
`--password-stdin` reads it from standard input instead, for scripts. The
password is never a command-line argument.

### Changing the password on the server

`rdwebapps change-password` changes the configured account's Windows password
through the RD Web portal's password page, derived from the feed address
(`/RDWeb/Pages/en-US/password.aspx`, same HTTPS origin). It asks for the new
password twice on the terminal, or reads one line with `--password-stdin`.
The current password comes from the keyring, and every password stays out of
`argv`, logs and the configuration file.

The page is called once: a refused current password counts as a failed logon
on the domain and is not retried automatically. The server's message is shown
as is (wrong current password, domain rules, password change not allowed). The
domain rules message covers length, complexity, history and minimum password
age; a password changed fewer than the minimum age ago cannot be changed
again. The keyring is updated only after the server accepts the change, then
read back to catch a broken keyring. The page must be enabled on the server
(`PasswordChangeEnabled` in the RDWeb application settings).

Each attempt is recorded in `~/.local/share/rdwebapps/password.log` (mode
0600, rotated at 1 MB): password metadata (length, number of lowercase,
uppercase, digits and symbols, never a character), page address, HTTP status,
redirect, visible server rows and result. Passwords and request bodies are
never logged.

In the management window, the configuration dialog has a **Server password**
row with a **Change…** button for the same operation. The dialog asks for the
new password and its confirmation, and offers **Generate…**: a panel with a
length (8 to 64, default 20) and check boxes for lowercase, uppercase, digits
and symbols (defaults: lowercase, uppercase and digits; symbols off). The
password is generated with `secrets`, with at least one character of each
checked category; symbols are ASCII without spaces, quotes, backslash or
apostrophe. **Show password** is checked automatically to read the generated
password. Changing an option regenerates the password. Nothing is stored
before **Change password** is confirmed.

Details: [`notes/configuration.md`](notes/configuration.md).

### Feed address

`--feed` accepts the host alone (`rds.example.com`), a `/RDWeb` address, or
the full `.../RDWeb/Feed/webfeed.aspx` URL; it is normalized to the full
HTTPS URL. HTTPS is required, and credentials are rejected in the address.

### Configuration

`~/.config/rdwebapps/config.json` (mode `0600`, `XDG_CONFIG_HOME` honoured)
holds only the feed and the account:

```json
{
  "feed_url": "https://rds.example.com/RDWeb/Feed/webfeed.aspx",
  "domain": "EXAMPLE",
  "username": "alice",
  "category": "RemoteApps",
  "redirections": {
    "clipboard": true,
    "printers": "none",
    "printer_name": "",
    "directory": null
  }
}
```

The password lives in gnome-keyring under the service `rdwebapps`, in a
single entry. The secret is read back after storing, so a broken keyring fails
at login instead of at the first refresh.

`category` is the name of the menu category created for the applications
(default `RemoteApps`). An empty string keeps them in the standard `Network`
category and removes the custom one. The category is added through the XDG
menu merge directory that Cinnamon reads, so renaming it is only a
configuration change followed by a refresh.

`redirections` decides what is shared with the remote session: the clipboard,
the printers (`none`, `default`, `all` or `custom` with `printer_name`) and one
local `directory`, shared as a drive. The `.rdp` file's own redirection keys
are ignored. Details: [`notes/configuration.md`](notes/configuration.md).

### Generated files

`refresh` writes, per RemoteApp: `<slug>.rdp`, `icons/<slug>.png` when the
feed provides one, and `rdwebapps-<slug>.desktop` in the applications
directory. The feed either carries the `.rdp` and icon inline or points to
them; in the latter case each file is downloaded with the same login cookie,
four at a time. A file that cannot be fetched is a warning: the application
keeps its previous `.rdp` and icon when they are still on disk, so a slow
network does not empty the menu. It also writes the menu category, then
removes the launchers of applications that disappeared. Only files prefixed
`rdwebapps-` are ever deleted.

Slugs are derived from the title and stay stable while the resource keeps its
server ID. A feed without any RemoteApp is treated as an error: the previous
state is left untouched rather than emptying the menu.

Details: [`notes/generation.md`](notes/generation.md).

### Launching

`launch` starts `xfreerdp3 /args-from:stdin` and writes the arguments there,
so the password lives only in the pipe and in FreeRDP's memory. It needs a
graphical session and refuses to start when `DISPLAY` is unset. Clipboard,
printers and a shared directory come from the `redirections` configuration,
not from the `.rdp` defaults. Every launch is logged to
`~/.local/share/rdwebapps/launch.log`, with the client's output and exit code.
Details: [`notes/launch.md`](notes/launch.md).

### Management window

`rdwebapps gui` opens a GTK3 window listing the applications from the
manifest, with a refresh button, a configuration dialog, the time of the last
refresh and an error bar. The list can be shown as rows, as an icon grid or as
wrapping cards; double-clicking an entry launches the application, with a
spinner over its icon while the session starts. The window remembers its size,
position and view. The title shows the feed host. Right-clicking an entry
opens a menu to create a desktop shortcut or show a technical details dialog.
A shortcut is a copy of the generated launcher in the user's desktop folder
(`~/Bureau` here), executable and marked as trusted; existing shortcuts are
replaced, but later refreshes do not update or remove them. GTK is imported
only for this command, so the core stays usable without PyGObject. Details:
[`notes/gui.md`](notes/gui.md).

## Decisions

- **Python 3** (standard library) + **PyGObject/GTK3**, no framework.
- The **feed** is the source of truth; the application list is never
  hardcoded.
- The **feed URL** comes from configuration; no server is built in. It is
  accepted as a host or a full address and normalized, HTTPS only.
- The **password** lives in the keyring, never in a file or in `argv`. The
  keyring entry holds the password alone; the account and feed stay in the
  configuration.
- The **server password change** uses the RD Web password page on the feed's
  own HTTPS origin, with one attempt and no automatic retry; the keyring is
  updated only after the server accepts the change. The generator uses
  `secrets` and keeps at least one character of each selected category.
- FreeRDP receives its arguments through `stdin` (`/args-from: stdin`), which
  keeps the password out of the process list.
- RemoteApps are launched with `/cert:tofu` for the internal broker
  certificate; the certificate is pinned after the first acceptance.
- The feed login token (`.ASPXAUTH`) is only ever sent back to the feed's own
  origin, never to another host.
- Menu entries are grouped under a category whose name comes from the
  configuration, through the XDG menu merge directory.

Technical details: [`notes/rdweb-feed.md`](notes/rdweb-feed.md).

## Tests

```bash
python3 -m unittest discover -s tests
```

No network, no keyring and no real user directory: the tests redirect every
generated path to a temporary directory.

## Documentation

- `NOTES.md` — decision log
- `TODO.md` — remaining work
- `notes/configuration.md` — configuration file and keyring layout
- `notes/generation.md` — slug, files, launchers and purge
- `notes/gui.md` — management window behaviour
- `notes/install.md` — install script, systemd units and timer
- `notes/launch.md` — .rdp mapping and FreeRDP invocation
- `notes/rdweb-feed.md` — feed, format, FreeRDP arguments

## License

MIT. See [LICENSE](LICENSE).
