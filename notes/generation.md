# Generation, manifest and purge

`refresh` turns a feed into files. Everything below is written by that
command only.

## Manifest

`~/.local/share/rdwebapps/manifest.json` (or under `$XDG_DATA_HOME`), mode
`0644`. It records what was generated, so `list` and `launch` work without
fetching the feed again, and so a later refresh knows what to remove.

```json
{
  "feed_url": "https://rds.example.com/RDWeb/Feed/webfeed.aspx",
  "refreshed": "2026-12-06T20:15:00+00:00",
  "resources": [
    {
      "id": "0f2c...",
      "slug": "accounting",
      "title": "Accounting",
      "type": "Microsoft.RemoteApp",
      "rdp_file": "accounting.rdp",
      "icon_file": "icons/accounting.png",
      "desktop_file": "rdwebapps-accounting.desktop"
    }
  ]
}
```

A missing or unreadable manifest is not fatal: it is ignored with a warning
and everything is regenerated from the feed.

## Slugs

- Derived from the title: NFKD, non-ASCII removed, lowercase, runs of other
  characters replaced by `-`, trimmed, at most 48 characters.
- **Stable while the resource keeps its server ID**: a renamed application
  keeps its slug, so the launcher identity does not move.
- Collisions across resources get `-2`, `-3`, …
- A title with no ASCII alphanumerics (for example Japanese) falls back to
  `app`, then `app-2`, …

## Files

Per RemoteApp:

| File | Content |
|---|---|
| `<slug>.rdp` | `RDPFileContents` as published, trailing newline ensured |
| `icons/<slug>.png` | `IconContents` decoded, only if it carries a PNG signature |
| `rdwebapps-<slug>.desktop` | launcher, template below |

Launcher template:

```ini
[Desktop Entry]
Type=Application
Name=Accounting
Comment=RemoteApp published by rds.example.com
Exec="/home/alice/rdwebapps/src/rdwebapps.py" launch accounting
Icon=/home/alice/.local/share/rdwebapps/icons/accounting.png
Terminal=false
Categories=Network;
StartupNotify=true
StartupWMClass=rdwebapps-accounting
X-RDWebApps-ResourceId=0f2c...
```

`Exec` uses the **absolute path of the running program**, resolved from
`sys.argv[0]`. Launchers therefore work from a source checkout as well as
after installation, and a moved checkout is fixed by the next refresh.
`Name`, `Comment` and `Exec` are escaped according to the Desktop Entry
specification. The `Icon=` line is omitted when the feed has no usable icon.

`StartupWMClass` matches the `/wm-class:` value passed to FreeRDP
(`wm_class(slug)`), so the shell identifies the window as this launcher and
uses its icon in the taskbar.

All files are written atomically (temporary file, `fsync`, `os.replace`), so
an interrupted refresh never leaves a truncated launcher.

## Downloads

The feed itself is one request: 15 s to connect, 60 s total, up to three
retries (`FEED_REQUEST`). Its failure is fatal.

The `.rdp` files and icons that the feed only references are fetched by a pool
of four workers (`RESOURCE_DOWNLOAD_WORKERS`), one task per application, with
a shorter budget (`RESOURCE_REQUEST`: 8 s to connect, 20 s total, one retry).
The manifest order is preserved.

A resource download that still fails is a warning, not an error: the
application keeps the `.rdp` and icon recorded in the previous manifest when
they are still on disk, so a network hiccup does not remove its launcher. Only
a resource with no previous copy is dropped. If no resource survives, the
refresh fails before writing anything.

Measured on the test feed: 25 applications in 12.7 s, against 2 to 4 minutes
before, when 48 files were downloaded one after another with up to 60 s each.

## Menu category

Cinnamon builds its category list from the XDG menu tree, not from
`Categories=` alone. The system menu file uses `<DefaultMergeDirs/>`, so a
merge fragment is the supported hook:

- `~/.config/menus/cinnamon-applications-merged/rdwebapps.menu` adds a
  top-level menu named `RDWebApps` that includes the same category;
- `~/.local/share/desktop-directories/rdwebapps.directory` supplies the
  display name (the `category` value) and the icon.

Launchers carry `Categories=RDWebApps;`. With an empty `category`, the two
files are removed and launchers use `Categories=Network;`.

The menu name (`RDWebApps`) is fixed on purpose: the label can contain spaces,
accents or capitals without affecting the include. Renaming the category is
one configuration edit and a refresh.

Verified by loading `/etc/xdg/menus/cinnamon-applications.menu` with `CMenu`:
the tree contains a top-level `RDWebApps` directory labelled `RemoteApps`
holding the 24 entries. The running menu applet may need a reopen (or
`cinnamon --replace`) to show a newly created category.

## Purge

Two passes, both limited to what this program generated:

1. **Manifest**: every resource present in the previous manifest and absent
   from the new feed loses its `.rdp`, icon and `.desktop` file.
2. **Orphans**: any `rdwebapps-*.desktop` in the applications directory that
   is not part of the new manifest is removed. This covers a lost manifest and
   interrupted runs; the prefix keeps user-made launchers out of reach.

`IconContents` disappearing from the feed also removes the stale icon file.

A feed carrying **no RemoteApp at all** is an error: the command fails before
touching anything, so a permission regression or a login page cannot empty the
menu.

## Concurrency

`~/.local/share/rdwebapps/.refresh.lock` is held with `flock` for the whole
refresh. A second refresh (timer and manual run) fails immediately instead of
interleaving writes.

## Skipped resources

Resources whose type is not `Microsoft.RemoteApp` (full desktops) are counted
and reported, then ignored. See the open question in `TODO.md`.
