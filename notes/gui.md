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
light icons. It is only an indication:

- `launch()` runs in a worker thread, because reading the keyring blocks;
- a failure before FreeRDP starts (missing application, no password, no
  display) removes the spinner at once and shows the message in the error bar;
- once the client runs, its exit code is the only signal. A non-zero exit
  within the ten-second window removes the spinner and shows "Connection
  failed: xfreerdp exited with code N";
- after ten seconds the spinner is removed regardless, because FreeRDP reports
  neither the successful connection nor the opening of the window;
- the client exits when the session closes, not when it connects, so the
  spinner never follows the session lifetime.

Only one session starts at a time. While a spinner is up, activating any
application does nothing and shows no message: this prevents two sessions from
a double-click or a second click on another application.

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
cells, 24 cards), the selector switches the stack, and the chosen view is
restored. The launch indication is checked with a fake client: the spinner
shows on all three icons of the clicked application, a second activation is
ignored, a non-zero exit removes it and shows the message, and the ten-second
timer removes it when the client is still running. The configuration dialog is opened with a mocked
response to check its fields (account without the domain, domain in its own
field). Interactive behaviour (buttons, launching) is checked by hand; no
display is available in the automated environment.
