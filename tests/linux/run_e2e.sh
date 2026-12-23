#!/usr/bin/env bash
# Linux end-to-end test without KDE: fake screen + fake portal -> pwstream -> host -> fake 3DS.
# Needs: pipewire (+ pw-link), dbus-run-session, gcc, libpipewire-0.3-dev, and a Python with
# linux/requirements-linux.txt installed (set PY=/path/to/python if it isn't "python3").
#   bash tests/linux/run_e2e.sh
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(cd "$HERE/../.." && pwd)"; PY="${PY:-python3}"
if [ -z "${IN_BUS:-}" ]; then IN_BUS=1 exec dbus-run-session -- bash "$0" "$@"; fi
T="$(mktemp -d)"; export INPUT_LOG="$T/input.log" HOME="$T/home"; mkdir -p "$HOME" "$T/app"
export XDG_RUNTIME_DIR="$T/run"; mkdir -m 700 "$XDG_RUNTIME_DIR"
cp "$ROOT"/host/*.py "$ROOT"/host/*.png "$ROOT"/linux/*.py "$ROOT"/linux/pwstream "$T/app/"; chmod +x "$T/app/pwstream"
gcc -O2 "$HERE/fakescreen.c" -o "$T/fakescreen" $(pkg-config --cflags --libs libpipewire-0.3) || exit 1
trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$T"' EXIT
pipewire >"$T/pw.log" 2>&1 & sleep 1
"$T/fakescreen" >"$T/fs.out" 2>/dev/null & sleep 1
export NODE=$(grep -oE "NODE [0-9]+" "$T/fs.out" | head -1 | cut -d' ' -f2)
"$PY" "$HERE/mockportal.py" >"$T/portal.log" 2>&1 & sleep 1.5
# no session manager here, so connect the screen to pwstream by hand
( for i in $(seq 80); do IN=$(pw-link -i | grep -i pwstream | head -1)
    [ -n "$IN" ] && pw-link fakescreen:capture_1 "$IN" && break; sleep 0.25; done ) &
M3DS_LINUX=1 "$PY" "$T/app/host.py" --port 47873 --no-beacon --deck "$T/deck.json" --max-seconds 14 >"$T/host.log" 2>&1 &
sleep 3
"$PY" "$T/app/fake_client.py" --host 127.0.0.1 --port 47873 --seconds 6 --identity "$T/id.json" \
    --pin-from-log "$T/host.log" --save "$ROOT/tests/linux/last-frame.png" | grep -E "AUTH: paired|decoded [0-9]"
echo "--- host log"; grep -vE "fps sent" "$T/host.log" | tail -15; grep "fps sent" "$T/host.log" | head -2
echo "--- mouse requests that reached the desktop (touch centre should be 960 540)"; sort "$INPUT_LOG" 2>/dev/null | uniq -c | head
