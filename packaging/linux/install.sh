#!/usr/bin/env bash
# Pocket Monitor for Linux (KDE Plasma) - installer. Run:  bash install.sh
# Everything goes in your home folder; no admin password needed.
set -eu
cd "$(dirname "$0")"
APP="$HOME/.local/share/3ds-monitor"
echo
echo " Pocket Monitor installer (Linux)"
echo " --------------------------------"
echo " Installs to: $APP"
echo

# Ubuntu and Debian leave this part of Python out
if [ ! -x "$APP/boot/bin/uv" ] && ! python3 -c "import ensurepip" 2>/dev/null; then
    echo " A part of Python is missing. On Ubuntu, Kubuntu or Debian, run this first:"
    echo "     sudo apt install python3-venv"
    echo " Then run  bash install.sh  again."
    exit 1
fi

while pgrep -u "$(id -u)" -f "$APP/3ds-monitor-linux.py" >/dev/null; do
    echo " Pocket Monitor is running. Right-click its icon by the clock and choose Quit."
    echo " (No icon? In another terminal, run:  pkill -f 3ds-monitor-linux.py )"
    read -r -p " Then press Enter here. " _
done

mkdir -p "$APP"
cp -r app/. "$APP/"
chmod +x "$APP/pwstream"

echo " Setting up Python 3.13 and the video packages (a few minutes the first time)..."
# Bazzite's own Python is very new (3.15); the video packages are built for 3.13,
# so use a private 3.13 fetched by uv. Nothing system-wide changes.
if [ ! -x "$APP/boot/bin/uv" ]; then
    python3 -m venv "$APP/boot"
    "$APP/boot/bin/python" -m pip install -q --disable-pip-version-check uv
fi
# uv's own Python build (includes Tk, needed for the website-buttons editor)
if [ -x "$APP/venv/bin/python" ] && ! "$APP/venv/bin/python" -c "import tkinter" 2>/dev/null; then
    rm -rf "$APP/venv"
fi
if [ ! -x "$APP/venv/bin/python" ]; then
    "$APP/boot/bin/uv" venv -q --python 3.13 --python-preference only-managed "$APP/venv"
fi
"$APP/boot/bin/uv" pip install -q --python "$APP/venv/bin/python" -r "$APP/requirements-linux.txt"

mkdir -p "$HOME/.local/share/applications"
cat > "$HOME/.local/share/applications/3ds-monitor.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Pocket Monitor
Comment=Use a 3DS as a second monitor
Exec="$APP/venv/bin/python" "$APP/3ds-monitor-linux.py"
Icon=$APP/pocket-monitor.png
Terminal=false
Categories=Utility;
EOF
update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true

echo
echo " Installed. Start it from the app menu: Pocket Monitor (it lives in the tray by the clock)"
echo " (or now:  \"$APP/venv/bin/python\" \"$APP/3ds-monitor-linux.py\")"
echo
read -r -p " Start it now? [Y/n] " a
case "${a:-y}" in
    [Nn]*) ;;
    *) nohup "$APP/venv/bin/python" "$APP/3ds-monitor-linux.py" >/dev/null 2>&1 &
       echo " Started: look for the 3DS icon in the tray." ;;
esac
