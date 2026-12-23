#!/usr/bin/env bash
# Linux tray test without Plasma: prints the tray's menu and clicks a few items.
#   bash tests/linux/run_tray.sh        (needs dbus-run-session; PY=... as in run_e2e.sh)
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(cd "$HERE/../.." && pwd)"; PY="${PY:-python3}"
if [ -z "${IN_BUS:-}" ]; then IN_BUS=1 exec dbus-run-session -- bash "$0" "$@"; fi
T="$(mktemp -d)"; export HOME="$T/home"; mkdir -p "$HOME" "$T/app"
cp "$ROOT"/host/*.py "$ROOT"/host/*.png "$ROOT"/linux/*.py "$ROOT"/linux/pwstream "$T/app/"
trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$T"' EXIT
"$PY" "$HERE/fakewatcher.py" & W=$!; sleep 1
"$PY" "$T/app/3ds-monitor-linux.py" & sleep 0.1
wait $W
echo "--- settings"; cat "$HOME/.config/3ds-monitor/settings.json"; echo
echo "--- start at login"; ls "$HOME/.config/autostart/" 2>&1
echo "--- log"; tail -5 "$HOME/.config/3ds-monitor/log.txt"
