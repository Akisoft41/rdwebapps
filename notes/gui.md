# Management window

`rdwebapps gui` opens a GTK3 window. GTK is imported inside `run_gui`, so
`login`, `refresh` and `launch` never require PyGObject.

## Layout

- **Toolbar**: Refresh, Account…, and the number of applications on the right.
- **Error bar**: a `Gtk.InfoBar` hidden by default, used for refresh failures,
  launch errors and account validation problems.
- **List**: one row per application from the manifest, with its icon, title and
  slug. Rows are sorted by title.
- **Status line**: the manifest's `refreshed` timestamp, in local time.

`Double-click` or `Enter` on a row launches the application through the same
`launch()` used by the command line. Failures appear in the error bar.

A running session is detected from its marker file (see below): the row then
shows "Running" and a close button that sends `SIGTERM` to the FreeRDP
process. Sessions started from the menu are picked up too, because the marker
is written by `launch()` itself. The state is refreshed every four seconds.

"Running" means *this local client process*, not a server-side session: the
feed does not expose sessions, and several RemoteApps of the same account may
share one Windows session on the server. What closing one client does to the
others is decided by the server policy.

## Window state

Size, position and maximized state are stored in
`~/.config/rdwebapps/window.json` and restored at the next start. A saved
position is only applied when the window would still intersect a monitor, so
unplugging a screen does not leave it off-screen. Geometry is captured from
`configure-event` (client coordinates), because GTK already reports the
default size during `destroy`.

## Sessions

`launch()` records `{"pid": …, "started": …}` in
`~/.local/share/rdwebapps/sessions/<slug>.json` right after starting
FreeRDP. A marker is considered stale and removed when the PID is gone or the
process is not an `xfreerdp` one (checked through `/proc/<pid>/cmdline` then
`/proc/<pid>/comm`), and zombie processes are rejected from their
`/proc/<pid>/stat` state. A process younger than 15 seconds is trusted while
its command line settles.

The FreeRDP child is reaped by a daemon thread, so it does not stay a zombie
while the management window is open. Markers of dead sessions are also pruned
by `refresh()`.

Closing a session sends `SIGTERM` and removes the marker. One session per
application: launching the same application again replaces the marker, and
the previous process becomes untracked.

## Refresh

The refresh runs in a worker thread so the window does not freeze while the
feed and the resource files are downloaded. The button is disabled meanwhile
and the status line shows "Refreshing…". The worker posts its result back to
the interface with `GLib.idle_add`, then the list and the status line are
rebuilt from the manifest.

Two refreshes cannot overlap: the core keeps its `flock` on
`.refresh.lock`, and a second one fails with an explicit message.

## Account dialog

Fields: feed URL or host, account (`user`, `DOMAIN\user` or `user@domain`), an
optional domain, and the password with a "Show password" checkbox. The stored
domain is shown once, in the Domain field: the account field holds the bare
user name, and a domain typed there wins over the Domain field (which is
greyed out in that case).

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
count label `24 applications`. A fake `xfreerdp` process plus its marker makes
the row show "Running"; the close button sends `SIGTERM` and the marker
disappears. Resizing and moving the window writes `window.json`, and the next
start restores the same geometry. The account dialog is opened with a mocked
response to check its fields (account without the domain, domain in its own
field). Interactive behaviour (buttons, launching) is checked by hand; no
display is available in the automated environment.
