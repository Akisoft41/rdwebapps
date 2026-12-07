# Management window

`rdwebapps gui` opens a GTK3 window. GTK is imported inside `run_gui`, so
`login`, `refresh` and `launch` never require PyGObject.

## Layout

- **Toolbar**: Refresh, Config…, a view selector, and the number of
  applications on the right.
- **Error bar**: a `Gtk.InfoBar` hidden by default, used for refresh failures,
  launch errors and account validation problems.
- **Views**: a `Gtk.Stack` with three pages, all rebuild from the manifest:
  - **List**: full-width rows (icon, title, slug);
  - **Grid**: `Gtk.IconView`, icons at 48 px, titles below, columns fitted to
    the width;
  - **Columns**: `Gtk.FlowBox` of compact cards (icon 24 px, title, slug) of
    fixed width (210 px) with ellipsized titles, packed left to right and
    wrapped into as many columns as the width allows.
- **Status line**: the manifest's `refreshed` timestamp, in local time.

`Double-click` or `Enter` launches the application through the same `launch()`
used by the command line, in every view. Failures appear in the error bar.

The window does not try to show which applications are open. Each launch
starts its own FreeRDP connection, but the server may group several RemoteApps
of the same account in one Windows session, so one connection can display
windows of applications it did not launch, and closing it closes all of them.
Window titles are not a reliable mapping. Closing the management window leaves
the sessions alone.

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

## Verification

The window is built and shown against the real display in a smoke test (timed
main loop): title `RemoteApps`, 24 rows, 24 icons loaded from the PNG files,
count label `24 applications`. Resizing and moving the window writes `window.json`, and the next
start restores the same geometry. All three views are built (24 rows, 24 grid
icons with a pixbuf, 24 cards), the selector switches the stack, and the chosen
view is restored. The configuration dialog is opened with a mocked
response to check its fields (account without the domain, domain in its own
field). Interactive behaviour (buttons, launching) is checked by hand; no
display is available in the automated environment.
