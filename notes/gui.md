# Management window

`rdwebapps gui` opens a GTK3 window. GTK is imported inside `run_gui`, so
`login`, `refresh` and `launch` never require PyGObject.

## Layout

- **Title**: `RemoteApps - <feed host>` (for example `RemoteApps -
  rds.vgasp.ch`), taken from the manifest's `feed_url`; plain `RemoteApps`
  before the first refresh.
- **Toolbar**: Refresh, Config…, a view selector, and the number of
  applications on the right.
- **Error bar**: a `Gtk.InfoBar` hidden by default, used for refresh failures,
  launch errors and account validation problems.
- **Views**: a `Gtk.Stack` with three pages, all rebuild from the manifest:
  - **List**: full-width rows (icon, title, slug);
  - **Grid**: `Gtk.FlowBox` of large cells (icon 48 px, title below, 112 px
    wide), packed and wrapped like the columns view;
  - **Columns**: `Gtk.FlowBox` of compact cards (icon 24 px, title, slug) of
    fixed width (210 px) with ellipsized titles, packed left to right and
    wrapped into as many columns as the width allows.

Both flow boxes use `SelectionMode.SINGLE`, so a tile can be selected; the
first child is selected as soon as the window takes focus, as with any
single-selection flow box.

GTK never sets `PRELIGHT` on the children of a flow box — `GtkListBox` does it
itself, a flow box does not — so a `:hover` rule alone does nothing. The
window tracks the child under the pointer on `motion`, `enter` and `leave`,
sets `PRELIGHT` on it and clears it on the previous one. The `app-tile` class
then paints `alpha(@theme_fg_color, 0.05)` on hover, the same tint as a list
row, which follows the theme. A selected tile keeps the theme's selection
colour; under the pointer it switches to
`mix(@theme_selected_bg_color, #000000, 0.1)`, the same darker blue as a
hovered selected row (`#1c8ec8` in Mint-Y). Without that rule the generic
hover would win on specificity and grey out the selection.

Changing the view clears the selection of the three lists, so switching from
one layout to another starts without a highlighted entry.
- **Status line**: the manifest's `refreshed` timestamp, in local time.

`Double-click` or `Enter` launches the application through the same `launch()`
used by the command line, in every view. Failures appear in the error bar.

## Launch indication

While a session starts, a spinner turns over the icon of the clicked
application, on a semi-transparent rounded background so it stays readable on
light icons, and the status line says "Connecting to <name>…". It is only an
indication:

- `launch()` runs in a worker thread, because reading the keyring blocks;
- a failure before FreeRDP starts (missing application, no password, no
  display) removes the spinner at once and shows the message in the error bar;
- once the client runs, its exit code is the only signal;
- after fifteen seconds the spinner and the status are cleared, because
  FreeRDP reports neither the successful connection nor the opening of the
  window. Successes were observed four to ten seconds after the start, so the
  deadline covers them. The process stays watched: a failure that comes later
  is still reported or retried;
- the deadline frees the launch slot — another application can be started
  after fifteen seconds, even if the first attempt is still running;
- the client exits when the session closes, not when it connects, so the
  spinner never follows the session lifetime.

## Retries

When a session ends, the server logs the Windows session off, and the gateway
refuses new connections for one to three minutes (`ConnectLayer
rds.vgasp.ch:443` times out). The client cannot prevent that logoff: the
session is tied to the application.

A failed attempt is therefore retried, but only when it is a connection
failure: the output of that attempt, read from `launch.log` between the offset
recorded at start and the end, must contain `Failed to connect`. This holds
whatever the time of the exit, before or after the fifteen-second deadline. A
rejected password never matches and is reported at once, to avoid tripping an
account lockout. Three retries follow, thirty seconds apart. The status line
counts attempts out of four throughout: "Server busy, retrying (attempt
n/4)…" while waiting for attempt n, then "Connecting to <name>… (attempt
n/4)". The first attempt has no counter. After the fourth failure the error bar
shows the exit code and the log path.

The end of a session is not a failure. Exit code 0, or an output carrying
`ERRINFO_LOGOFF_BY_USER` (the application was closed) or
`ERRINFO_RPC_INITIATED_DISCONNECT` (the server dropped the session), ends it
silently. Any other non-zero exit is reported with the exit code.

A waiting retry does not hold the launch slot: another application can be
started meanwhile. Activating the same application again replaces the pending
retry; if another application is starting when the retry is due, the retry is
skipped and only written to the log.

Only one attempt is indicated at a time. While an indication is up,
activating any application does nothing and shows no message: this prevents
two sessions from a double-click or a second click on another application.

The window does not try to show which applications are open. Each launch
starts its own FreeRDP connection, but the server may group several RemoteApps
of the same account in one Windows session, so one connection can display
windows of applications it did not launch, and closing it closes all of them.
Window titles are not a reliable mapping. Closing the management window leaves
the sessions alone.

## Context menu

Right-clicking an entry in any view opens a menu with **Create desktop
shortcut** and **Details…**.

**Create desktop shortcut** copies the generated launcher
(`~/.local/share/applications/rdwebapps-<slug>.desktop`) to the user's desktop
folder under the same name (`create_desktop_shortcut(slug)`). The folder comes
from `xdg-user-dir DESKTOP` (`~/Bureau` on this machine), with `~/Desktop` as
fallback. The copy is written atomically with mode `0755` and marked with
`gio set <file> metadata::trusted true` so Cinnamon/Nemo starts it without an
untrusted-launcher prompt; a `gio` failure is a warning, the shortcut stays.
An existing shortcut with the same name is replaced. Success appears in the
status line (`Desktop shortcut created: ~/Bureau/rdwebapps-<slug>.desktop`),
failures in the error bar. The copy is frozen at creation: later refreshes do
not update its title or icon, and it stays on the desktop when the application
disappears from the feed.

**Details…** opens a read-only dialog: title, slug, resource ID and type; the
paths of the `.rdp`
file, the icon and the launcher (with `~` for the home directory); and the
main `.rdp` values — full address with port, gateway, program, command line,
load balance. `Command line` is the argument string the server publishes for
the RemoteApp (`RemoteApplicationCmdLine`, for example `/u Vg64_Crf.mdb`); it
is omitted when the file has none.
The values are selectable, so they can be copied; nothing is started or
changed from there.

Rows, cells and cards have no tooltip: it repeated the title and the slug,
already visible. The view selector keeps its own.

## Window state

Size, position, maximized state and the selected view are stored in
`~/.config/rdwebapps/window.json` and restored at the next start. A saved
position is only applied when the window would still intersect a monitor, so
unplugging a screen does not leave it off-screen. Geometry is captured from
`configure-event` (client coordinates), because GTK already reports the
default size during `destroy`.

## Refresh

The refresh runs in a worker thread so the window does not freeze while the
feed and the resource files are downloaded. The button is disabled meanwhile
and the status line shows "Refreshing…". The worker posts its result back to
the interface with `GLib.idle_add`, then the list and the status line are
rebuilt from the manifest.

Two refreshes cannot overlap: the core keeps its `flock` on
`.refresh.lock`, and a second one fails with an explicit message.

## Configuration dialog

Fields: feed URL or host, account (`user`, `DOMAIN\user` or `user@domain`), an
optional domain, and the password with a "Show password" checkbox. The stored
domain is shown once, in the Domain field: the account field holds the bare
user name, and a domain typed there wins over the Domain field (which is
greyed out in that case).

A "Redirections" section edits the same values as `config.json`: clipboard
check box, printer mode (None, Default, All, Custom) with an editable printer
name built from `lpstat -e`, and a shared directory with a folder picker.

- An empty password keeps the secret already stored for that account and feed;
  saving then only rewrites the configuration.
- If only the feed changes and the account stays the same, the stored secret is
  copied to the new feed instead of asking for the password again.
- Any other case stores the password through the same `store_login()` as the
  command line, with the same keyring verification.
- Validation errors are shown **inside the dialog**, which stays open with the
  values intact.
- A successful save triggers a refresh immediately, so a bad credential is
  visible right away instead of at the next manual refresh.

## Server password dialog

The configuration dialog has a **Server password** row with a **Change…**
button. It opens a modal **Change server password** dialog for the configured
account (shown read-only) with:

- **New password** and **Confirm new password** entries, masked, with a
  **Show password** check box that reveals both;
- **Generate…**, which unfolds a **Password generator** panel: length spin
  button (8 to 64, default 20) and check boxes for lowercase, uppercase,
  digits and symbols (defaults: first three on, symbols off). The password is
  generated when the panel opens and again on every option change, fills both
  entries, checks **Show password**, and uses the same core generator as the
  command line;
- **Change password** / **Cancel** buttons and an inline error label.

Empty or mismatching new passwords are rejected in the dialog without a
request. The server call runs in a worker thread while the dialog stays open
and its buttons are disabled. On an error the message stays in the dialog
with the fields intact; the keyring is not changed. On success the dialog
closes and the status line says `Password changed for <account>.`

## Verification

The window is built and shown against the real display in a smoke test (timed
main loop): title `RemoteApps`, 24 rows, 24 icons loaded from the PNG files,
count label `24 applications`. Resizing and moving the window writes `window.json`, and the next
start restores the same geometry. All three views are built (24 rows, 24 grid
cells, 24 cards), the selector switches the stack, and the chosen view is
restored. The launch indication is checked with a fake client: the spinner
shows on all three icons of the clicked application, a second activation is
ignored, a non-zero exit removes it and shows the message, and the ten-second
timer removes it when the client is still running. The configuration dialog is opened with a mocked
response to check its fields (account without the domain, domain in its own
field). Interactive behaviour (buttons, launching) is checked by hand; no
display is available in the automated environment.
