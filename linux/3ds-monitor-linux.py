#!/usr/bin/env python3
"""Pocket Monitor for Linux (KDE Plasma, Wayland). Started from the app menu, it runs
as a tray icon (right-click it for the menu). With --console it runs in a terminal
window instead, printing what happens (for troubleshooting).

Settings, pairing, stream deck layout and log: ~/.config/3ds-monitor/
"""
import os
import shutil
import subprocess
import sys
import time

os.environ["M3DS_LINUX"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
CONF = os.path.join(os.path.expanduser("~"), ".config", "3ds-monitor")
os.makedirs(CONF, exist_ok=True)
LOG = os.path.join(CONF, "log.txt")

import host  # noqa: E402
from logfile import VERSION, LogFile, scrub  # noqa: E402


def to_file(line):
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 1_000_000:
            os.replace(LOG, LOG + ".old")
        with open(LOG, "a") as f:
            f.write(scrub(line) + "\n")
    except OSError:
        pass


host.log_hooks.append(to_file)


def notify(title, text):
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "-a", "Pocket Monitor", "-i",
                          os.path.join(HERE, "pocket-monitor.png"), title, text])


def on_pin(pin):
    if pin:
        print("\n" + "=" * 44 + f"\n   PAIRING PIN:  {pin}   (type it on the 3DS)\n" + "=" * 44 + "\n", flush=True)
        notify("Pair your 3DS", f"Type {pin} on the 3DS")


def on_device(st):
    try:
        if st and st.get("battery") is not None and st["battery"] < 15 and not st.get("charging"):
            notify("3DS battery low", f"{st['battery']}%")
    except Exception:
        pass


def only_copy():
    """False if the app is already running. Two copies fight over the connection."""
    import fcntl
    global _lock  # held until this copy closes, however it closes
    _lock = open(os.path.join(CONF, "lock"), "w")
    try:
        fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError:  # a home folder that can't lock files: start anyway
        pass
    return True


def main():
    if not only_copy():
        notify("Pocket Monitor", "It's already running: look for the 3DS icon in the tray.")
        sys.exit("Pocket Monitor is already running.")
    to_file(f"--- Pocket Monitor {VERSION} starting")
    if "--console" not in sys.argv:
        import linux_tray
        host.log_hooks.remove(to_file)  # output itself goes to the log file now
        sys.stdout = sys.stderr = LogFile(LOG)  # no terminal window: log to the file
        linux_tray.Tray(host).run()
        return
    print("Pocket Monitor (Linux)\n"
          "- Open Pocket Monitor on the 3DS (same Wi-Fi). It finds this PC by itself.\n"
          "- First time: type the PIN shown here on the 3DS.\n"
          "- When the 3DS connects, KDE asks to share the screen: pick 'New Virtual Output',\n"
          "  allow remote control, Share.\n"
          "- Keep this window open while you use it. Log: " + LOG + "\n", flush=True)
    cfg = {"deck_path": os.path.join(CONF, "deck.json"), "vdd": "off", "cursor": False,
           "fps": 30, "start_bottom": "touchpad"}
    server = host.Server(cfg, on_pin=on_pin, on_device=on_device)
    server.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
