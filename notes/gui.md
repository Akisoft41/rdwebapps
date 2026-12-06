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

## Refresh

The refresh runs in a worker thread so the window does not freeze while the
feed and the resource files are downloaded. The button is disabled meanwhile
and the status line shows "Refreshing…". The worker posts its result back to
the interface with `GLib.idle_add`, then the list and the status line are
rebuilt from the manifest.

Two refreshes cannot overlap: the core keeps its `flock` on
`.refresh.lock`, and a second one fails with an explicit message.

## Account dialog

Fields: feed URL or host, account (`DOMAIN\user` or `user@domain`), an
optional domain, and the password with a "Show password" checkbox.

- An empty password keeps the secret already stored for that account and feed;
  saving then only rewrites the configuration.
- Any other case stores the password through the same `store_login()` as the
  command line, with the same keyring verification.
- After saving, the window says "Account saved. Refresh to apply.": the
  existing manifest is kept until the next refresh.

## Verification

The window is built and shown against the real display in a smoke test (timed
main loop): title `RemoteApps`, 24 rows, 24 icons loaded from the PNG files,
count label `24 applications`. Interactive behaviour (buttons, dialog,
launching) is checked by hand; no display is available in the automated
environment.
