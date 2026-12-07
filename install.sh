#!/usr/bin/env bash
# Install the rdwebapps command and its systemd user timer.
set -eu

APP=rdwebapps
SOURCE_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SOURCE=$SOURCE_DIR/src/rdwebapps.py
BIN_DIR=${XDG_BIN_HOME:-$HOME/.local/bin}
UNIT_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
TARGET=$BIN_DIR/$APP
SERVICE=$UNIT_DIR/$APP-refresh.service
TIMER=$UNIT_DIR/$APP-refresh.timer

usage() {
    cat <<EOF
Usage: $(basename "$0") [--uninstall]

Without option, install:
  - the command in $BIN_DIR
  - the systemd user service and timer in $UNIT_DIR
  - an enabled timer: 2 minutes after login, then daily at 08:00

--uninstall removes the command link and the units. The configuration and the
keyring entry are kept.
EOF
}

uninstall() {
    systemctl --user disable --now "$APP-refresh.timer" 2>/dev/null || true
    rm -f "$SERVICE" "$TIMER"
    systemctl --user daemon-reload 2>/dev/null || true
    if [ -L "$TARGET" ]; then
        rm -f "$TARGET"
    elif [ -e "$TARGET" ]; then
        echo "$TARGET is not a symlink; left in place." >&2
    fi
    echo "Removed the command link and the systemd units."
    echo "The configuration and the keyring entry were kept."
}

case ${1:-} in
    "") ;;
    --uninstall) uninstall; exit 0 ;;
    -h | --help) usage; exit 0 ;;
    *)
        echo "Unknown option: $1" >&2
        usage >&2
        exit 2
        ;;
esac

missing=""
for command in python3 curl secret-tool xfreerdp3; do
    if ! command -v "$command" >/dev/null 2>&1; then
        missing="$missing $command"
    fi
done
if ! python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' >/dev/null 2>&1; then
    missing="$missing python3-gi/GTK3"
fi
if [ -n "$missing" ]; then
    echo "Missing dependencies:$missing" >&2
    echo "Install the packages listed in README.md, then run this script again." >&2
    exit 1
fi

mkdir -p "$BIN_DIR" "$UNIT_DIR"
chmod +x "$SOURCE"
ln -sfn "$SOURCE" "$TARGET"

cat >"$SERVICE" <<EOF
[Unit]
Description=Refresh the RemoteApps feed and launchers

[Service]
Type=oneshot
ExecStart=$TARGET refresh
TimeoutStartSec=600
EOF

cat >"$TIMER" <<EOF
[Unit]
Description=Daily refresh of the RemoteApps feed

[Timer]
OnStartupSec=2min
OnCalendar=*-*-* 08:00:00
Persistent=true

[Install]
WantedBy=timers.target
EOF

if systemctl --user daemon-reload 2>/dev/null; then
    systemctl --user enable --now "$APP-refresh.timer"
    echo "Timer enabled: $APP-refresh.timer (2 min after login, then daily at 08:00)."
else
    echo "systemd --user is not reachable; units written but not enabled." >&2
fi

echo
echo "Installed $APP:"
echo "  command  $TARGET -> $SOURCE"
echo "  service  $SERVICE"
echo "  timer    $TIMER"

if [ -f "${XDG_CONFIG_HOME:-$HOME/.config}/$APP/config.json" ]; then
    echo
    echo "Configuration found. Check it with: $APP list"
else
    echo
    echo "No account configured yet. Run: $APP login"
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "Note: $BIN_DIR is not in PATH; add it to run '$APP' directly." ;;
esac
