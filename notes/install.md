# Installation

`install.sh` installs the command and the refresh timer for the current user.

## What it does

1. Checks `python3`, `curl`, `secret-tool`, `xfreerdp3` and GTK3/PyGObject.
2. Links `~/.local/bin/rdwebapps` to `src/rdwebapps.py`. A `git pull` updates
   the installed command; nothing is copied.
3. Installs `assets/rdwebapps.svg` as
   `~/.local/share/icons/hicolor/scalable/apps/rdwebapps.svg`, and the menu
   entry and the category point at `Icon=rdwebapps`. The icon is a green
   rounded square with four white tiles, so it stands out among the blue
   icons of the menu.
4. Writes `~/.config/systemd/user/rdwebapps-refresh.service` and
   `.timer`.
5. Writes `~/.local/share/applications/rdwebapps.desktop`, a **RemoteApps
   manager** entry in the Accessories category that runs `rdwebapps gui`.
6. Reloads the user manager, enables the timer and refreshes the desktop
   database.

The units:

```ini
# rdwebapps-refresh.service
[Service]
Type=oneshot
ExecStart=/home/<user>/.local/bin/rdwebapps refresh
TimeoutStartSec=600
```

```ini
# rdwebapps-refresh.timer
[Timer]
OnStartupSec=2min
OnCalendar=*-*-* 08:00:00
Persistent=true
```

`OnStartupSec` refreshes two minutes after the user manager starts (login);
`OnCalendar` refreshes daily at 08:00; `Persistent=true` catches up a missed
run. `TimeoutStartSec` is generous because the feed can be slow and the curl
calls retry.

## Keyring

The service runs outside the graphical session. It still reaches the login
keyring through the user D-Bus session, so the password is available as long
as the keyring is unlocked. If the keyring is locked, `refresh` fails with an
explicit message in the journal.

## Operations

```bash
systemctl --user list-timers 'rdwebapps*'
systemctl --user start rdwebapps-refresh.service
journalctl --user -u rdwebapps-refresh.service
```

`install.sh --uninstall` disables the timer, removes the units, removes the
menu entry and its icon, and removes the command link if it is a symlink. The
configuration in `~/.config/rdwebapps` and the keyring entry are kept.

## Notes

- `~/.local/bin` is not necessarily in `PATH`; the script warns. Launchers use
  absolute paths, so the menu does not depend on `PATH`.
- The service runs as the user and writes the same files as a manual refresh.
