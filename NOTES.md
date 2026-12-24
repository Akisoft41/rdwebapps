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

## 2026-12-06 — login and configuration

### What changed

- `login` implemented: feed, account and password, stored in the keyring and
  in the configuration file.
- `--feed` accepts a host, a `/RDWeb` address or the full feed URL; it is
  normalized to the HTTPS feed URL, and credentials, query strings and
  fragments are rejected.
- Password read with `getpass` on the terminal, or from standard input with
  `--password-stdin`; it is never a command-line argument.
- The secret is read back after storing and compared before the configuration
  is written.
- `config.json` is written atomically, mode `0600`.

### Decisions

- **No `zenity` in `login`.** The core must stay headless; the prompt belongs
  to the terminal, the dialogs to the GUI. The earlier TODO said otherwise
  and was corrected.
- **Domain optional**: `DOMAIN\user` is split, `user@domain` stays whole.
- Keyring attributes include the feed URL, so two servers can share an
  account.
- The feed path is fixed to `/RDWeb/Feed/webfeed.aspx`; a deployment under
  another virtual directory is refused rather than guessed.

### Manual tests

- Normalization: host, `/RDWeb`, `/RDWeb/Feed`, full URL, trailing slash,
  uppercase host with a port; `http://`, userinfo, query and empty input
  rejected with an explicit message.
- Account parsing: `DOMAIN\user`, `user@domain`, bare user, empty user.
- Keyring round trip on a throwaway entry, password containing a space and a
  backslash; the entry was then cleared.
- `login --password-stdin` with a temporary `XDG_CONFIG_HOME`: configuration
  written, mode `0600`, JSON correct, no password inside.
- Non-TTY without `--password-stdin`: explicit failure, exit code 1.

### Next step

`refresh`: NTLM request through `curl -K -`, XML parsing on local names,
generation of `.rdp` files, icons and launchers.

## 2026-12-06 — Keyring inspection note

`secret-tool search` prints the secret in clear, exactly like `lookup`; the
earlier advice to use it for a harmless check was wrong. `notes/configuration.md`
now shows a metadata-only command (`grep -v '^secret = '`) and mentions
Seahorse for a graphical view. No code change.

## 2026-12-06 — refresh, generation and list

### What changed

- `refresh` implemented: NTLM request through `curl -K -`, XML parsing on
  local names (namespace optional), slugs, `.rdp` files, PNG icons, `.desktop`
  launchers, manifest and purge.
- `list` implemented: reads the manifest, prints slug and title.
- A unittest suite (15 tests) runs against a synthetic feed, without network,
  keyring or real user directories.

### Decisions

- **Redirects are followed** (`--location`, https only): the unauthenticated
  request is answered with a 302 toward the feed login page, and the NTLM
  challenge arrives there. Without `--location`, curl would never see it.
- **Launchers use the absolute path of the program** (resolved from
  `sys.argv[0]`) rather than a bare `rdwebapps`, so they work from a checkout
  before the install script exists; every refresh rewrites them.
- **Empty feed is a failure**, not an empty menu: the previous state is kept.
- **PNG icons only**, checked by signature; anything else is ignored with a
  warning rather than written under a false extension.
- **Purge is prefix-scoped**: manifest entries plus orphan
  `rdwebapps-*.desktop` files; nothing else is touched.
- **One refresh at a time**: `flock` on `.refresh.lock`.
- Non-RemoteApp resources (full desktops) are counted and skipped.

### Verification

- 15 unit tests pass: normalization, account parsing, curl escaping, parsing
  with and without namespace, invalid icon, HTML response, slug collisions and
  stability, generation, slug preservation across a title change, purge of
  removed apps and orphan launchers, icon removal, empty-feed safety, `list`
  output.
- The HTTP side (NTLM handshake, 302 toward the login page) has **not** been
  run against a live server yet; it follows the documented behaviour and is
  the first thing to validate on the test deployment.

### Next step

`launch`: read the manifest, rebuild the FreeRDP arguments from the stored
`.rdp` file, pass them through `stdin` with `/cert:tofu`.

## 2026-12-06 — First live run and response diagnostics

The first live `refresh` failed with `invalid feed XML: syntax error: line 1,
column 0`, without saying what the server had actually returned. The error
position points to a body that does not begin with `<`.

### What changed

- `fetch_feed` now returns the HTTP status, content type and effective URL
  along with the body; every parsing error carries that context plus a
  120-byte preview of the response.
- A non-XML body gets its own message instead of a bare Expat error.
- An HTML document, or any root other than `<Workspace>`, is rejected with
  "not an RD Web feed" instead of being reported as an empty feed.
- The request sends `Accept: application/xml, text/xml`.

### Open point

The cause of the non-XML answer is not known yet; the next run will show its
status, content type and beginning. Resolved in the next entry.

## 2026-12-06 — Live feed: login token and referenced resources

### Findings

- The feed is reached in three steps: `302` to
  `/RDWeb/FeedLogin/WebFeedLogin.aspx`, `401` with NTLM there, then `200` with
  `Content-Type: application/x-msts-webfeed-login` and a token in the body.
  That token is the `.ASPXAUTH` cookie value, required again for the feed and
  for every resource file.
- The live document is a `ResourceCollection` with a UTF-8 BOM, no
  `Workspace` wrapper, `Title` and `Type` as **attributes**, and **addresses**
  instead of inline content: `ResourceFile/@URL` for the `.rdp`,
  `Icons/Icon32/@FileURL` for the PNG. `Type` is `RemoteApp` or `Desktop`.

### What changed

- `FeedSession` keeps the login cookie across requests; `fetch_feed` remains a
  small wrapper.
- `parse_feed` handles both schemas (`Workspace` with inline content,
  `ResourceCollection` with addresses), both roots, and a leading BOM.
- `materialize_resources` downloads the missing `.rdp` and icon files; it
  refuses addresses outside the feed's origin and decodes `.rdp` text as UTF-8,
  UTF-16 or CP1252 depending on the bytes.
- ICO icons are ignored; PNG icons are checked by signature.

### Verification

- Live refresh: 24 RemoteApps, 24 icons, 1 full desktop skipped, about 15
  seconds (one request per file).
- 27 unit tests pass.
- Launchers, icons and manifest written into the real user directories;
  `list` shows the 24 applications with their titles.

### Security

The login token is only ever sent back to the feed's own origin; scheme and
host are checked before any download. It never reaches the manifest, the
generated files or the messages.

### Next step

`launch`: read the manifest, parse the stored `.rdp` file, build the FreeRDP
arguments and pass them through `stdin` with `/cert:tofu`.

## 2026-12-06 — launch

### What changed

- `launch` implemented: manifest → `.rdp` file → FreeRDP arguments, piped
  through `/args-from:stdin`.
- `.rdp` parser for `key:type:value` lines; the value is taken after the
  second colon.
- The FreeRDP child runs in a new session and is not waited for, so a launcher
  returns immediately.
- Mapping table and quirks: `notes/launch.md`.

### Decisions

- The gateway reuses the account credentials; a deployment with distinct
  gateway credentials would need a configuration field (see `TODO.md`).
- `usage-method` is passed as the number found in the `.rdp` file instead of
  translating it to `direct`/`detect`.
- `launch` refuses to start when `DISPLAY` is unset.

### Findings

- FreeRDP 3.33 removed `/g:`, `/gu:`, `/gp:` and `/lb:`: the combined
  `/gateway:` option and `/load-balance-info:` are the only forms.
- Quoting a value after a prefix in `/app:` or `/gateway:` triggers "Invalid
  quoted argument"; spaces need no quotes because each argument is one argv
  element. Gateway values escape `,`, `"` and `\`, and FreeRDP unescapes them.
- `/app:` values cannot contain commas.

### Verification

- 35 unit tests pass.
- The real `.rdp` from the live feed was converted and piped to `xfreerdp3`
  without a display: no command-line error, FreeRDP stopped exactly at the
  expected "cannot open display" step.
- The graphical connection itself was not run by the agent; it needs the
  user's session.

### Next step

GTK3 management window.

## 2026-12-06 — Custom menu category

### What changed

- `category` added to `config.json`: the display name of the menu category,
  default `RemoteApps`, empty string to fall back to `Network`.
- `refresh` writes the XDG menu merge fragment
  `~/.config/menus/cinnamon-applications-merged/rdwebapps.menu` and the
  descriptor `~/.local/share/desktop-directories/rdwebapps.directory`, and
  launchers use `Categories=RDWebApps;`.
- `login` now keeps unknown configuration keys instead of rewriting the file.

### Findings

- Cinnamon takes its categories from the XDG menu tree, not from the
  `Categories=` key: an unknown category alone lands in "Other".
- `cinnamon-applications.menu` uses `<DefaultMergeDirs/>`, so
  `~/.config/menus/cinnamon-applications-merged/*.menu` is the supported
  extension point. A Citrix fragment was already using it on this machine.
- The displayed label comes from the `.directory` file, the menu id from
  `<Name>`. The id stays `RDWebApps` so the label can be any text.

### Verification

- 40 unit tests pass.
- Live refresh wrote both files and switched the 24 launchers to
  `Categories=RDWebApps;`.
- Loading the menu with `CMenu` shows a top-level `RDWebApps` directory,
  labelled `RemoteApps`, containing the 24 entries.

### Next step

GTK3 management window.

## 2026-12-06 — GTK3 management window

### What changed

- `gui` implemented: toolbar with Refresh and Account, application list with
  icons, last refresh time, error bar; a row launches the application.
- GTK is imported inside `run_gui` only, so the core still runs without
  PyGObject.
- Core split for reuse: `refresh()` returns a `RefreshResult`, `launch(slug)`
  and `store_login()` are callable without the command line. Errors now raise
  `AppError`; `main()` turns it into the usual `rdwebapps: …` message.

### Decisions

- Refresh runs in a worker thread; results come back through `GLib.idle_add`.
- An empty password in the account dialog keeps the stored secret; saving only
  rewrites the configuration in that case.
- Row activation launches; no per-row buttons.
- The window is deliberately not a hidden refresh daemon: the timer will do
  that part.

### Verification

- 42 unit tests pass.
- The window was constructed against display `:0` with a timed main loop:
  title `RemoteApps`, 24 rows, 24 icons with a pixbuf, count label
  `24 applications`.
- Interactive checks (Refresh, Account dialog, launching) remain manual; the
  automated environment has no display.

### Next step

Install script: `~/.local/bin` link, systemd user units, timer activation.

## 2026-12-06 — Account dialog, window state and sessions

### Bug fixed

Changing the feed or the account in the Account dialog with an empty password
failed, and the error was only shown on the main window behind the dialog:
the keyring entry is keyed by feed and account, so the lookup found nothing.
The dialog now shows validation errors inside itself and stays open with the
values, and a successful save triggers a refresh immediately.

### What changed

- Account dialog widened (`700` px), validation in the dialog, automatic
  refresh after save.
- Window size, position and maximized state saved in
  `~/.config/rdwebapps/window.json`; the position is ignored when it would
  land outside every monitor.
- `launch()` records the FreeRDP PID in
  `~/.local/share/rdwebapps/sessions/<slug>.json`; rows show "Session open"
  and a close button that sends `SIGTERM`. Stale markers are detected through
  `/proc` and removed; the list polls every four seconds.

### Decisions

- Geometry is captured from `configure-event`: GTK reports the default size
  during `destroy`, so saving there is wrong.
- A 15-second grace period trusts a marker whose process command line is still
  settling (fork/exec window).
- One session per application; relaunching replaces the marker.

### Verification

- 48 unit tests pass, including a real process whose `argv[0]` is `xfreerdp`
  (detected, `SIGTERM` sent, marker removed) and the account-save branches.
- Display smoke test: 720×620 at (60,60) saved and restored; a fake session
  shows the close button and disappears after closing.

### Next step

Install script and timer.

## 2026-12-07 — Account dialog and session tracking refinements

### Fixed

- **Stale "Running" row**: a FreeRDP child that exited while the management
  window was open stayed a zombie, and the PID check considered it alive.
  Zombies are now rejected from their `/proc/<pid>/stat` state, the child is
  reaped by a daemon thread, and `refresh()` prunes dead markers.
- **Domain shown twice**: the Account field held `DOMAIN\user` while the
  Domain field repeated the domain. Account now holds the bare user name; a
  domain typed in the Account field wins and greys out the Domain field.
- **Password when only the feed changes**: the stored secret is copied to the
  new feed when the account is unchanged, instead of asking for the password
  again.

### Open point

Closing one application reportedly closes the other window too. The client
starts one FreeRDP connection per application; if both windows disappear, the
server is hosting both connections in a single Windows session and ends it.
The client has **no server-side session information**: the feed only publishes
resources, and querying sessions would require the broker's administrative
API. Markers track local client processes only.

### Verification

- 50 unit tests, including a real zombie process named `xfreerdp3`.
- GUI smoke test: account dialog fields (account without domain, domain in its
  own field), "Running" label and close button, window geometry restore.

## 2026-12-07 — Session indicators removed

The per-application "Connected" indicator and its close button are removed.
They tracked the local `xfreerdp` process, but the server hosts several
RemoteApps of the same account in **one Windows session**: a single connection
can display windows of applications it did not launch, and closing it closes
all of them. The published title and the window title differ, so mapping rows
to windows is not reliable either.

Rather than ship a misleading indicator, the management window now only deals
with the feed, the launchers and the account. The limitation is recorded in
`notes/gui.md`. The FreeRDP child is still reaped by a daemon thread so it
does not linger as a zombie, and `launch` is unchanged otherwise.

## 2026-12-07 — Password-only keyring and redirections

### What changed

- The keyring holds a **single entry** (`service=rdwebapps`) containing the
  password alone. The account and feed stay in `config.json`, so changing
  either keeps the password; the previous "copy the secret to the new feed"
  branch is gone. Entries keyed by account and feed are migrated on first
  lookup: the secret is copied under the single key and the old entry cleared.
- `launch` forwards the redirections found in the `.rdp`: clipboard
  (`+clipboard`, or `-clipboard` when `0`), default printer (`/printer`) and
  local drives (`+drives` for all mount points, `+home-drive` otherwise).

### Notes

- Server-side session awareness (list open sessions, reconnect a locally
  closed one) is possible in principle through broker APIs — the Windows
  clients do it — but is out of scope for now and recorded in `TODO.md`.

### Verification

- 48 unit tests, including the legacy keyring migration with a fake
  `secret-tool` and the three credential branches.
- The generated argument list parses in `xfreerdp3` without a display.

### Follow-up

The first refresh after the keyring change hit intermittent connect timeouts
(`curl (28)`) on the feed and on resource downloads, while the same requests
succeeded moments later. The curl configuration now retries transient errors
three times, two seconds apart (`retry`, `retry-delay`, `retry-connrefused`,
`retry-max-time`). The next refresh completed (24 applications, 24 icons,
about 45 s because of the retries).

## 2026-12-07 — Redirections configured by the user

### What changed

- `redirections` in `config.json`: `clipboard` (bool), `printers`
  (`none`/`default`/`all`/`custom`), `printer_name`, and one `directory`.
- `launch` no longer follows the `.rdp` redirection keys: the published file
  describes what the collection allows, the client now decides.
- The Account dialog gained a "Redirections" section: clipboard check box,
  printer mode list, editable printer name populated from `lpstat -e`, and a
  shared directory with a folder picker.
- CUPS helpers run `lpstat` with `LC_ALL=C`: default printer, existence check
  and printer list.
- Behaviour: `default` without a CUPS default redirects nothing; `custom` with
  a missing or invalid name redirects nothing and warns; the directory must be
  absolute, exist and contain no comma.

### Verification

- 56 unit tests, including the redirection parsing and the saved values.
- GUI smoke test: custom printer prefilled and enabled in the dialog.
- Real `.rdp` with the three configurations: defaults give `+clipboard`, "all"
  plus `/tmp` give `/printer` and `/drive:shared,/tmp`, the custom printer is
  detected by `lpstat`. The arguments parse in `xfreerdp3` without a display.

## 2026-12-07 — Account button renamed

The toolbar button and dialog are now called "Config…" / "Configuration",
since the dialog holds the account, the feed and the redirections.

## 2026-12-07 — Application views

The management window can show the applications in three layouts, chosen from
a selector in the toolbar:

- **List**: the existing full-width rows.
- **Grid**: a `Gtk.IconView` with 48 px icons and titles below, columns fitted
  to the width.
- **Columns**: a `Gtk.FlowBox` of compact cards (icon, title, slug) that wraps.

All three are rebuilt from the manifest on each refresh and live in a
`Gtk.Stack`; activation launches the application in every view. The selected
view is saved in `window.json` with the geometry. Feed icons are 32×32, so the
grid scales them to 48 px.

### Follow-up — columns layout

The first columns layout used homogeneous, stretched cards: two very wide
entries per row with a large empty area. Cards now have a fixed width
(210 px), their titles and slugs are ellipsized, and the flow box is not
homogeneous: at the default window width three compact columns fit, and the
number follows the window width. A screenshot check showed the cards aligned
on the icon and the rows compact.

## 2026-12-07 — Installation and refresh timer

### What changed

- `install.sh`: checks the dependencies, links `~/.local/bin/rdwebapps` to
  `src/rdwebapps.py`, writes the systemd user service and timer, enables the
  timer. `--uninstall` removes the link and the units but keeps the
  configuration and the keyring entry.
- Timer: two minutes after login, then daily at 08:00, `Persistent=true`.
  Service `TimeoutStartSec=600` because the feed can be slow.

### Verification

- Install ran; the symlink and both units are in place.
- Timer enabled and active, next elapse 08:00.
- The first run (triggered by `OnStartupSec`) ended with status 0 and
  `Refreshed 24 applications … 24 icons`; the keyring is reachable from the
  service. It took about 2.5 minutes because of the retries on the flaky
  network, hence the 600 s timeout.

### Note

`~/.local/bin` is not in `PATH` on this machine; the script warns. The
launchers use absolute paths, so the menu works regardless.

The install script also writes `~/.local/share/applications/rdwebapps.desktop`
so the management window has a menu entry, "RemoteApps manager" under
Accessories, instead of requiring a terminal. `desktop-file-validate` accepts
it; `--uninstall` removes it.

## 2026-12-09 — Launch indication

Double-clicking an application now shows a spinner over its icon while the
session starts.

### What changed

- `launch()` returns the `Popen` of the client; the command line ignores it.
- The window runs `launch()` in a worker thread (the keyring read blocks) and
  polls the process every 250 ms. A non-zero exit within ten seconds removes
  the spinner and shows "Connection failed: xfreerdp exited with code N". The
  spinner is removed after ten seconds otherwise.
- The grid view moved from `Gtk.IconView` to a `Gtk.FlowBox` of large cells,
  because an icon view cannot carry a widget over a single cell. All three
  views now share the same `ApplicationIcon` overlay.
- A second activation of the same application is ignored while its spinner is
  up.

### Why ten seconds

FreeRDP does not report the successful connection. The only "Successfully
connected" message in the library belongs to the HTTP proxy, and the client
exits when the session closes, not when it connects. The exit code is the only
usable signal, and fast failures (refused connection, bad credentials) appear
well within ten seconds; slower network failures fall outside the window. The
spinner is an indication, not a state.

### Fixed on the way

`Gtk.Widget.show_all()` does not show a widget whose `no-show-all` is set, so
the error bar had never appeared since it was introduced; the spinner overlay
had the same problem. Both clear `no-show-all` around `show_all()`.

### Verification

- 57 unit tests pass.
- With a fake client on the real display: 24 rows, 24 grid cells, 24 cards;
  spinner visible on the three icons of the clicked application; a second
  activation spawns nothing; exit code 1 removes the spinner and shows the
  message (info bar visible); the ten-second timer removes the spinner when
  the client keeps running. A screenshot confirms the spinner over the grid
  icon.

## 2026-12-09 — Hover, selection and one launch at a time

- Grid cells and column cards now carry an `app-tile` style class with
  `background-color: alpha(@theme_fg_color, 0.05)` on `:hover`, the same tint
  as a list row. The theme does not define a hover for `flowboxchild`.
- Both flow boxes use `SelectionMode.NONE`: a single-selection flow box
  selects its first child as soon as the window takes focus, which highlighted
  the first application. Activation is independent of selection (GTK emits
  `child-activated` from the double-click handler, before any selection).
- Only one session may start at a time: while a spinner is up, activating any
  application is ignored, silently, to avoid two sessions started in parallel.

Verified on the real display: 24 children in each flow box, no selected child
at start, the `app-tile` class present, forced `PRELIGHT` showing the tint on a
grid cell and a card, and a second activation ignored while the first is busy.

### Follow-up — selection and a real hover

The first attempt removed selection and relied on `:hover`, without testing a
real pointer: only a forced `PRELIGHT` state was checked, which proves the CSS
but not that GTK ever sets the state. With a warped pointer nothing happened.
`GtkListBox` maintains prelight itself (`gtk_list_box_update_prelight`);
`GtkFlowBox` has no such code, so a flow box child never gets `:hover`.

Selection is restored (`SelectionMode.SINGLE`, so tiles can be selected), and
the window now tracks the child under the pointer on `motion`, `enter` and
`leave` and sets or clears `PRELIGHT`, like the list box does. The `app-tile`
CSS rule is unchanged.

Verified with the real pointer (Xlib `warp_pointer`, moving between cells,
leaving the window, and in the columns view): the tile under the pointer gets
`PRELIGHT`, the previous one loses it, leaving clears it, and a selected child
is reported by `get_selected_children`. Note for future scripts:
`Gdk.Window.get_origin()` returns a three-value struct whose last two values
are the x and y, not a plain pair.

### Follow-up — selected hover and view switching

- A selected tile under the pointer now uses
  `mix(@theme_selected_bg_color, #000000, 0.1)`. Without it, `.app-tile:hover`
  outranks the theme's `flowbox flowboxchild:selected` (two classes against
  one class and two types) and the tile turned grey instead of a darker blue.
  The mix resolves to `#1c8ec8`, exactly the colour Mint-Y uses for a hovered
  selected row.
- Changing the view in the selector calls `unselect_all()` on the list, the
  grid and the columns, so a layout switch starts with nothing selected.

Verified: with a tile selected and under a warped pointer, the resolved
background is `(28, 142, 200)` before and after a 500 ms wait, and a
screenshot shows the darker blue with white text; after switching to List and
back to Grid, `get_selected_children()` is 0 both times.

## 2026-12-09 — Refresh speed and resilience

A single slow resource download used to abort the whole refresh: `curl_get`
raised on any error, and 48 files were fetched one after another with 60 s and
three retries each. A refresh could therefore take minutes, and one bad icon
was enough to fail it.

- Downloads of `.rdp` files and icons now run in a pool of four workers, one
  task per application, with the manifest order preserved.
- The feed keeps its budget (15 s connect, 60 s total, three retries); the
  resource files get a shorter one (8 s connect, 20 s total, one retry).
- A failed resource download is a warning: the application keeps the `.rdp`
  and icon from the previous manifest when they are still on disk, so a
  network hiccup does not remove its launcher. A resource with no previous
  copy is dropped, and a feed where nothing survives still fails before
  writing.

Measured: 25 applications in 12.7 s, against 1 min 57 s for the same command
earlier today and 2 min 31 s for the previous run. The refresh also picked up
the new "Explorateur de fichiers" application published in the feed.

## 2026-12-10 — Launch log

A launch that failed left no trace: the window starts `xfreerdp3` without
capturing its output, and when it is started from the menu there is no
terminal to receive it. `~/.xsession-errors` contained no `xfreerdp` line.

`launch.log` now records, for each launch: a `requested` line, a `start` line
with the slug, the client's stdout and stderr, and an `exit <code> after <n>s`
line. A failure before spawning is logged as `failed: <reason>`. The file is
mode `0600` and rotates to `launch.log.1` past 1 MB. The arguments are not
logged because they carry the password.

Verified with a real launch from the window: the log shows the request, the
start, the client output, and the exit. Two test launches failed to reach the
gateway; the log made the cause visible (see below).

### Follow-up — gateway usage method

The launch log showed the failure: FreeRDP reaches the gateway, receives the
redirection to the internal target, then its fallback connection to
`rds.vgasp.ch:443` times out after 15 s. The `.rdp` asks for
`gatewayusagemethod:i:2` ("detect"), so FreeRDP tries the target locally first
— impossible here, the internal names do not resolve.

Compared on the same machine: `usage-method:2` with `/timeout:45000` still
fails after 45 s; `usage-method:1` (always use the gateway) connects at once.
`build_launch_args` now sends `1` when the `.rdp` says `2`; `0` and `1` are
kept as published.

Verified: a real `launch cmd` opened the RemoteApp window
(`C:\Windows\System32\cmd.exe`) with no failed attempt before it.

## 2026-12-10 — Status line, longer indication, retries

The spinner was removed after ten seconds, but successes were measured four to
ten seconds after the client started (one at exactly ten), so the indication
could vanish just before the window appeared.

- The status line now says "Connecting to <name>…" from the activation.
- The spinner and the status last until the client exits, capped at thirty
  seconds; a failure before that is reported (or retried), and after thirty
  seconds the attempt is considered running and the indication is cleared.
- A connection failure is retried three times, thirty seconds apart. Only
  connection failures: the output of the attempt must contain
  `Failed to connect`, which a rejected password does not produce.
- `run_rdp_client` records the log offset of each attempt on the process, so
  the window can inspect that attempt's output alone.

Verified with a fake client: connection failure → "Server busy, retrying
(1/3)…" with the spinner off and no error; retry → "Connecting… (attempt
2/4)"; thirty-second deadline → status back to the refresh time; credential
failure → error bar at once, no retry. 64 unit tests pass.

### Follow-up — indication cap

The indication now lasts fifteen seconds instead of thirty. Successes were
measured four to ten seconds after the start, so fifteen covers them, and a
second launch is no longer blocked for half a minute. The retry delay stays at
thirty seconds. A failing attempt exits at about twenty-two seconds, so its
status briefly returns to the refresh time before the error or the retry
appears.

## 2026-12-10 — Window title, tooltips and context menu

- The title is now `RemoteApps - <feed host>` (`RemoteApps - rds.vgasp.ch`),
  taken from the manifest's `feed_url` at each reload; `RemoteApps` alone
  before the first refresh.
- The row and tile tooltips were removed: they repeated the title and the
  slug, which are already displayed. The view selector tooltip stays.
- Right-clicking an entry in the list, the grid or the columns opens a menu
  with **Details…**. The dialog shows title, slug, resource ID, type, the
  `.rdp`, icon and launcher paths (with `~`), and the main `.rdp` values: full
  address with port, gateway, program, load balance. Values are selectable.

Verified on the real display: title correct, row tooltip absent, the dialog
listed the expected fields, and the menu opened on a grid cell and a column
card as well as a list row. 65 unit tests pass (`application_details`).

### Follow-up — command-line arguments

The details dialog now also shows `Command line`, the RemoteApp argument
string published by the server (`remoteapplicationcmdline`, for example
`/u Vg64_Crf.mdb`), right after `Program`. It is shown as published and
omitted when the `.rdp` has none (an empty value, as for `cmd`).

Verified against the live manifest: `commandes-aux-fournisseurs` reports
`/u Vg64_Crf.mdb` and `cmd` reports nothing.

## 2026-12-10 — Late failures were never seen

A real launch failed after 20.5 s (`getaddrinfo(rds.vgasp.ch)` returned "name
not known"), and the window showed nothing: no error, no retry, and the
application started only on a second click. The fifteen-second deadline called
`finish_launch`, which removed the launch state, so `launch_poll` stopped on
its next tick. Any failure after the deadline was silently lost — exactly the
usual case, since connection failures exit at 15–22 s. The previous entry
wrongly said the error appeared after the deadline.

The deadline now only drops the indication and frees the launch slot; the
process stays watched until it exits. A new click on the same application gets
a serial number, so the pending callbacks of the replaced attempt are ignored.

The exit is classified from the output of that attempt (`exit_outcome`):

- code 0, `ERRINFO_LOGOFF_BY_USER`, `ERRINFO_RPC_INITIATED_DISCONNECT` — the
  session ended normally (application closed, session dropped): nothing is
  shown. The last two were observed as exit codes 12 and 1;
- `Failed to connect` — the client never reached the server: retry, whatever
  the exit time, or show the error after the fourth attempt;
- anything else — show the error.

A waiting retry no longer holds the launch slot. If another application is
starting when it is due, the retry is skipped and logged; a click on the same
application replaces it.

Verified with a fake client: a connection failure at 17 s now shows "Server
busy, retrying (1/3)…", the retry starts at 47 s, and a normal close (exit 12
with the logoff line) ends without a message; an unexplained failure at 17 s
shows the error bar; a retry due while another application starts is skipped
and logged. The real launch log of the incident reproduces the failure this
fix now catches. 72 unit tests pass (`exit_outcome`).

## 2026-12-10 — Attempt counter and a green icon

The status line mixed two scales: "retrying (1/3)…" counted retries, then
"Connecting… (attempt 2/4)" counted attempts, for the same upcoming try. It
now counts attempts out of four everywhere ("Server busy, retrying (attempt
2/4)…"); the first attempt keeps no counter.

The manager had the blue `applications-internet` icon. It now uses
`assets/rdwebapps.svg`: a green rounded square (`#43a047`) with four white
tiles. `install.sh` copies it to the user hicolor theme, the menu entry and
the generated category (`.directory`) use `Icon=rdwebapps`, and the window
falls back to `applications-internet` when the theme does not have it yet.

Verified after running `install.sh`: the icon is in the theme and the window,
the launcher and the category file point at it, and the tests pass.

## 2026-12-10 — Taskbar icon of the application windows

The taskbar icon of a RemoteApp window was the one the server sends over RAIL
(the feed icon for most apps, the app's own icon for others), so it could
differ from the launcher and show a generic logo or a black icon. On Windows
the server provides the same icon, which is why the behaviour was identical.

The window now carries `/wm-class:rdwebapps-<slug>`, and the generated launcher
sets `StartupWMClass` to the same value (`wm_class()`). The shell associates
the window with the launcher and uses the launcher icon in the taskbar.

Verified on Cinnamon with a temporary launcher whose icon was a red square:
after `/wm-class:rdwebapps-cmd`, the window (`WM_CLASS = "RAIL",
"rdwebapps-cmd"`) appeared in the panel with the red launcher icon, not the
VisualGest icon carried by the window. The taskbar and the menu now show the
same icon. The icon content itself is unchanged: the feed publishes the same
logo for 14 applications, and `cmd` publishes a black console.

## 2026-12-24 — Change the account password on the server

### What changed

- `rdwebapps change-password` changes the configured account's Windows
  password through the RD Web portal page, using the stored account and
  current password (keyring). The new password is asked twice on the terminal
  or read once from standard input with `--password-stdin`; it never appears
  in `argv`, logs or the configuration file.
- The portal page address is derived from the configured feed URL: the
  `/Feed/webfeed.aspx` suffix becomes `/RDWeb/Pages/en-US/password.aspx`. A
  feed outside a `/RDWeb` virtual directory is refused. The POST goes only to
  that HTTPS origin; a redirect to another host is refused.
- One POST is sent, with the portal fields `DomainUserName`, `UserPass`,
  `NewUserPass` and `ConfirmNewUserPass`. There is no automatic retry: a
  refused current password is a failed logon on the domain.
- The response is interpreted from the page: a visible success row (`tr1`) or
  `Error=PasswordSuccess` means success; visible error rows and
  `Error=` codes (refused credentials, complexity, mismatch, blank password,
  not allowed, generic) are reported with explicit messages. An unrecognized
  page is an error.
- The keyring is updated only after the server accepts the change, then read
  back to verify it. The keyring still holds a single entry.
- The GUI configuration dialog has a **Server password** row with a
  **Change…** button that opens a dedicated dialog. The server call runs in a
  worker thread so the window stays responsive; validation and server errors
  stay in the dialog without changing the keyring.
- The dialog has **Generate…** with a panel like `pass-popup`: length 8 to 64
  (default 20) and lowercase, uppercase, digits and symbols (defaults: first
  three on, symbols off), regenerated on every option change. The generator
  is in the core (`generate_password`), uses `secrets`, guarantees at least
  one character from each selected category and uses ASCII symbols without
  space, quotes, backslash or apostrophe. Both entries are filled and
  **Show password** is checked automatically.
- The README status line was corrected while documenting the command: the
  install script and the systemd timer are present, not missing.

### Verification

- 105 unit tests pass, including the generator bounds and categories, the
  portal URL derivation, form fields, redirect and error handling, keyring
  update order and the CLI input paths. The network is mocked.
- Read-only checks against the live portal: `password.aspx` under
  `/RDWeb/Pages/en-US/` answers 200 with the four fields; an empty POST is
  answered by a redirect to `?Error=FailedLogon`. No real credentials were
  sent, so the success path has not been exercised end to end yet; this is
  recorded in `TODO.md`.

### Open points

- A real password change remains to be confirmed (success page, keyring
  update, login with the new password).
- The page path assumes the default `en-US` RD Web portal folder.

## 2026-12-24 — Password change log and domain rules

### What changed

- `password.log` (mode 0600, rotated above 1 MB) records each password change
  attempt: account, page address, new password metadata (length, per-category
  counts, number of classes, same-as-current flag), HTTP status, `Location`,
  body length, visible page rows with their warning text, `Error=` code,
  result and keyring update. No password character, hash, POST body or cookie
  is written. The GUI and the CLI share the log.
- The domain rules error message now names all the covered rules: length,
  complexity, history and minimum password age.

### Findings

- A real attempt with a generated 20-character password (lowercase, uppercase,
  digits) was refused with `Error=ComplexityFailed`. A second attempt with
  20 characters and all four classes (symbols included) was refused the same
  way.
- Pascal confirmed his domain password had been changed shortly before: the
  domain's minimum password age (often one day) blocks a new change until it
  has passed. The password was left unchanged and the keyring was not
  touched. The success path remains to be confirmed once the minimum age has
  elapsed (`TODO.md`).

### Verification

- 108 unit tests pass, including that the log contains metadata and server
  rows but no password value.

## 2026-12-24 — Desktop shortcut from the context menu

### What changed

- The right-click menu of an application (list, grid and columns) gained
  **Create desktop shortcut** next to **Details…**.
- `create_desktop_shortcut(slug)` copies the generated launcher
  `~/.local/share/applications/rdwebapps-<slug>.desktop` to the user's desktop
  folder under the same name. The folder is read from `xdg-user-dir DESKTOP`
  (`~/Bureau` here), falling back to `~/Desktop` when the command is missing
  or fails. The copy is written atomically with mode `0755`, then marked with
  `gio set <file> metadata::trusted true`; a missing or failing `gio` only
  warns, the shortcut remains. An existing shortcut is replaced.
- Success is shown in the status line with the `~`-shortened path, errors in
  the error bar. Missing manifest entry, launcher or desktop folder are
  explicit errors.

### Decisions

- The shortcut is a copy of the existing launcher, so it carries the same
  command, icon and `StartupWMClass` without rebuilding them.
- Copies are frozen at creation: refresh neither updates their title/icon nor
  removes them when an application disappears. Noted in `TODO.md`.

### Verification

- 119 unit tests pass, including the desktop directory lookup and fallback,
  the `gio` call and its warnings, and shortcut creation, mode, trust call,
  replacement and error paths.
- `desktop_directory()` returns `/home/pascal/Bureau` on this machine and
  `gio` is installed. The context menu entry was not clicked on the live
  display; the GUI part is compile-checked only.
