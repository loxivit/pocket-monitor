"""Pocket Monitor tray app: runs the host with no console window.

Double-click this file (it runs with pythonw).
Settings, log and deck.json live in %APPDATA%\\3DS Monitor.
"""
import ctypes
import json
import os
import subprocess
import sys
import threading
import traceback

APP = "Pocket Monitor"
KEEP = "3DS Monitor"  # old name of the data folder and startup entry: never rename (loses pairing and settings)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from logfile import VERSION, LogFile  # noqa: E402

DATA = os.path.join(os.environ.get("APPDATA", HERE), KEEP)
os.makedirs(DATA, exist_ok=True)
SETTINGS_PATH = os.path.join(DATA, "settings.json")
LOG_PATH = os.path.join(DATA, "log.txt")
DECK_PATH = os.path.join(DATA, "deck.json")
IS_WIN = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WIN else 0

SETTINGS = {
    "streaming": True,
    "fps": 30,
    "wide": False,
    "cursor": True,
    "vdd": "connected",       # connected | running | off
    "backlight_timeout": 15,  # 0 = never
    "start_bottom": "touchpad",
    "bitrate": 1500,
    "capture": "auto",
    "require_pairing": True,
    "click_sound": True,
    "cursor_speed": "medium",
}


def open_log():
    """pythonw has no console: send print/log output to a file (kept < 1 MB)."""
    try:
        if os.path.getsize(LOG_PATH) > 1_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".old")
    except OSError:
        pass
    sys.stdout = sys.stderr = LogFile(LOG_PATH)


def load_settings():
    s = dict(SETTINGS)
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    return s


def save_settings(s):
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)


def message_box(text):
    if IS_WIN:
        ctypes.windll.user32.MessageBoxW(None, text, APP, 0x40)


# ---------------------------------------------------------------- admin / autostart

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def can_drop_admin():
    """False when Windows has no normal-user mode for this account (admin prompts turned
    off, or the built-in Administrator): a copy we start would be admin again, endlessly."""
    k32, adv = ctypes.windll.kernel32, ctypes.windll.advapi32
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    tok, kind, n = ctypes.c_void_p(), ctypes.c_uint32(), ctypes.c_uint32()
    if not adv.OpenProcessToken(ctypes.c_void_p(k32.GetCurrentProcess()), 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
        return False
    adv.GetTokenInformation(tok, 18, ctypes.byref(kind), 4, ctypes.byref(n))  # 18 = TokenElevationType
    k32.CloseHandle(tok)
    return kind.value == 2  # TokenElevationTypeFull: there is a limited version too


def launch_command():
    """How Windows should start this app: pythonw + this script."""
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pyw):
        exe = pyw
    return f'"{exe}"', f'"{os.path.abspath(__file__)}"'


def run_elevated(args):
    """Start this app again with admin rights (one UAC prompt) and wait for it."""
    import ctypes.wintypes as wt

    class SEI(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wt.HWND),
                    ("lpVerb", wt.LPCWSTR), ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR),
                    ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wt.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY),
                    ("dwHotKey", wt.DWORD), ("hIcon", wt.HANDLE), ("hProcess", wt.HANDLE)]
    exe, script = launch_command()
    sei = SEI(cbSize=ctypes.sizeof(SEI), fMask=0x40, lpVerb="runas", lpFile=exe.strip('"'),
              lpParameters=f"{script} {args}".strip(), lpDirectory=HERE, nShow=0)
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
        return False  # UAC declined
    ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, 60_000)
    ctypes.windll.kernel32.CloseHandle(sei.hProcess)
    return True


def relaunch_unelevated():
    """Start a normal-user copy via Explorer (which isn't elevated). The installed app starts by its
    shortcut: for a .pyw file Windows picks a Python itself, usually one without our packages."""
    target = os.path.abspath(__file__)
    shortcut = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs", APP + ".lnk")
    if sys.executable.lower().startswith(os.path.join(os.path.dirname(HERE), "venv").lower()) and os.path.exists(shortcut):
        target = shortcut
    subprocess.Popen(["explorer.exe", target])


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_enabled():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, KEEP)
            return True
    except OSError:
        return False


def set_autostart(on):
    """Start with Windows as the normal user (no admin needed)."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            exe, args = launch_command()
            winreg.SetValueEx(k, KEEP, 0, winreg.REG_SZ, f"{exe} {args}".strip())
        else:
            try:
                winreg.DeleteValue(k, KEEP)
            except OSError:
                pass


def repair_autostart():
    """If "Start with Windows" points at another copy of this app (an old version in
    builds\\, say), point it here. Skipped when running from builds\\ itself, so trying
    an old version never changes what starts with Windows."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            current = winreg.QueryValueEx(k, KEEP)[0]
    except OSError:
        return False  # not set to start with Windows
    want = " ".join(launch_command()).strip()
    if current.lower() == want.lower() or "\\builds\\" in (HERE + "\\").lower():
        return False
    set_autostart(True)
    print(f"Start with Windows pointed at another copy; fixed. It was: {current}", flush=True)
    return True


def admin_setup():
    """Runs with admin rights: create the display on/off tasks, and replace the
    older admin logon task (from the previous version) with a normal startup entry."""
    import vdd
    vdd.create_tasks()
    old = subprocess.run(["schtasks", "/query", "/tn", "3DS Monitor"], capture_output=True,
                         creationflags=NO_WINDOW)
    if old.returncode == 0:
        subprocess.run(["schtasks", "/delete", "/tn", "3DS Monitor", "/f"], capture_output=True,
                       creationflags=NO_WINDOW)
        set_autostart(True)
    print("admin setup done", flush=True)


# ---------------------------------------------------------------- icon

def state_of(status):
    s = status.lower()
    if s.startswith("streaming"):
        return "streaming"
    if s.startswith("waiting"):
        return "waiting"
    if s.startswith("can't") or "error" in s:
        return "error"
    return "stopped"


# ---------------------------------------------------------------- app

class TrayApp:
    def __init__(self):
        import host
        import pystray
        from glass import tray_icon
        self.tray_icon = tray_icon
        self.host, self.pystray = host, pystray
        self.settings = load_settings()
        self.server = None
        self.lock = threading.Lock()
        self.editing = threading.Lock()  # held while an editor window is open
        self.autostart = autostart_enabled() if IS_WIN else False
        self.pin = None             # pairing PIN being shown
        self.device = None          # 3DS battery / Wi-Fi
        self.low_warned = False
        self.quitting = False
        item, menu = pystray.MenuItem, pystray.Menu

        def radio(label, key, value):
            return item(label, lambda i, it: self.set(key, value),
                        checked=lambda it: self.settings[key] == value, radio=True)

        def toggle(label, key):
            return item(label, lambda i, it: self.set(key, not self.settings[key]),
                        checked=lambda it: bool(self.settings[key]))

        self.icon = pystray.Icon(
            "3ds-monitor", tray_icon("stopped"), APP,
            menu=menu(
                item(lambda it: self.status_text(), None, enabled=False),
                item(lambda it: f"Pairing PIN: {self.pin}  (type it on the 3DS)", None,
                     visible=lambda it: self.pin is not None),
                item(lambda it: self.device_text(), None, enabled=False,
                     visible=lambda it: self.device is not None),
                menu.SEPARATOR,
                item("Edit stream deck...", lambda i, it: self.run_editor("deckedit.py")),
                item("Edit website buttons...", lambda i, it: self.run_editor("siteedit.py")),
                menu.SEPARATOR,
                item("Streaming", lambda i, it: self.set("streaming", not self.settings["streaming"]),
                     checked=lambda it: self.settings["streaming"]),
                item("Frame rate", menu(radio("30 fps", "fps", 30), radio("60 fps", "fps", 60))),
                toggle("Wide mode (experimental)", "wide"),
                toggle("Show mouse cursor", "cursor"),
                item("Circle pad mouse speed", menu(
                    radio("Slow", "cursor_speed", "slow"), radio("Medium", "cursor_speed", "medium"),
                    radio("Fast", "cursor_speed", "fast"))),
                item("Bottom screen starts as", menu(
                    radio("Touchpad", "start_bottom", "touchpad"),
                    radio("Stream deck", "start_bottom", "deck"))),
                item("Battery saver (bottom screen)", menu(
                    radio("Off", "backlight_timeout", 0), radio("15 s", "backlight_timeout", 15),
                    radio("30 s", "backlight_timeout", 30), radio("60 s", "backlight_timeout", 60))),
                item("Virtual display", menu(
                    radio("On only while the 3DS is connected", "vdd", "connected"),
                    radio("On while this app runs", "vdd", "running"),
                    radio("Don't touch it", "vdd", "off"))),
                toggle("Click sound on deck presses", "click_sound"),
                item("Paired 3DS", menu(
                    item(lambda it: f"{self.paired_count()} paired", None, enabled=False),
                    toggle("Require pairing (PIN)", "require_pairing"),
                    item("Forget all paired 3DS", lambda i, it: self.forget_paired()))),
                item("Start with Windows", lambda i, it: self.toggle_autostart(),
                     checked=lambda it: self.autostart),
                menu.SEPARATOR,
                item("Edit stream deck file (advanced)", lambda i, it: self.edit(DECK_PATH)),
                item("Open log", lambda i, it: self.edit(LOG_PATH)),
                item(f"Version {VERSION}", None, enabled=False),
                item("Quit", lambda i, it: self.quit()),
            ))

    def status_text(self):
        s = self.server.status if self.server else "stopped"
        return ("Status: " + s)[:100]

    def device_text(self):
        d = self.device or {}
        bat = d.get("battery")
        return (f"3DS battery {bat}%{' (charging)' if d.get('charging') else ''}"
                f" · Wi-Fi {d.get('wifi', 0)}/3")

    def paired_count(self):
        try:
            with open(os.path.join(DATA, "pairing.json"), encoding="utf-8") as f:
                return len(json.load(f).get("paired", {}))
        except (OSError, ValueError):
            return 0

    def forget_paired(self):
        if self.server:
            self.server.forget_paired()
        else:
            try:
                os.remove(os.path.join(DATA, "pairing.json"))
            except OSError:
                pass
        message_box("Forgot all paired 3DS. Each will ask for a new PIN next time it connects.")
        self.icon.update_menu()

    def on_pin(self, pin):
        self.pin = pin
        try:
            if pin:
                self.icon.notify(f"Type {pin} on the 3DS to pair it.", "Pair your 3DS")
            else:
                self.icon.remove_notification()
            self.icon.update_menu()
        except Exception:
            traceback.print_exc()

    def on_device(self, st):
        self.device = st
        try:
            if st and st.get("battery", 100) < 15 and not st.get("charging") and not self.low_warned:
                self.low_warned = True
                self.icon.notify(f"3DS battery at {st['battery']}%. Plug it in soon.", "3DS battery low")
            if st and (st.get("charging") or st.get("battery", 0) >= 20):
                self.low_warned = False
            self.icon.update_menu()
        except Exception:
            traceback.print_exc()

    def watchdog(self):
        """If the streaming server ever dies, start it again."""
        import time
        while not self.quitting:
            time.sleep(5)
            if self.quitting or not self.settings["streaming"]:
                continue
            srv = self.server
            if srv is not None and not srv.running and not self.lock.locked():
                print("watchdog: the server stopped unexpectedly; restarting it", flush=True)
                threading.Thread(target=self.apply, daemon=True).start()

    def cfg(self):
        keys = ("fps", "wide", "cursor", "vdd", "backlight_timeout", "start_bottom", "bitrate", "capture",
                "require_pairing", "click_sound", "cursor_speed")
        c = {k: self.settings[k] for k in keys}
        c["deck_path"] = DECK_PATH
        return c

    def on_status(self, status):
        try:
            self.icon.icon = self.tray_icon(state_of(status))
            self.icon.title = f"{APP}: {status}"[:127]
            self.icon.update_menu()
        except Exception:
            traceback.print_exc()

    def apply(self):
        """(Re)start or stop the server to match the settings. Runs off the UI thread."""
        with self.lock:
            if self.server:
                self.server.stop()
                self.server = None
            if self.settings["streaming"]:
                self.server = self.host.Server(self.cfg(), on_status=self.on_status,
                                               on_pin=self.on_pin, on_device=self.on_device)
                try:
                    self.server.start()
                except OSError as e:
                    print(f"can't start: {e}", flush=True)
                    self.on_status(f"can't start: {e}")
            else:
                self.on_status("stopped")

    def set(self, key, value):
        self.settings[key] = value
        save_settings(self.settings)
        self.icon.update_menu()
        threading.Thread(target=self.apply, daemon=True).start()

    def toggle_autostart(self):
        try:
            set_autostart(not self.autostart)
            self.autostart = not self.autostart
        except Exception as e:
            message_box(f"Couldn't change Start with Windows:\n{e}")
        self.icon.update_menu()

    def edit(self, path):
        if path == DECK_PATH and not os.path.exists(path):
            from deck import load_deck
            load_deck(path)  # writes the default deck
        subprocess.Popen(["notepad.exe", path])

    def run_editor(self, script):
        def run():
            if not self.editing.acquire(blocking=False):  # two would overwrite each other's changes
                message_box("An editor window is already open.")
                return
            try:
                import deckedit
                if not deckedit.run_editor(script, DECK_PATH, lambda: self.server and self.server.reload_deck()):
                    message_box("The editor stopped unexpectedly. Details are in:\n" + LOG_PATH)
            except Exception:
                traceback.print_exc()
                message_box("Couldn't open the editor. Details are in:\n" + LOG_PATH)
            finally:
                self.editing.release()
        threading.Thread(target=run, daemon=True).start()

    def quit(self):
        self.quitting = True

        def _q():
            with self.lock:
                if self.server:
                    self.server.stop()
            self.icon.stop()
        threading.Thread(target=_q, daemon=True).start()

    def run(self):
        def setup(icon):
            icon.visible = True
            self.apply()
            threading.Thread(target=self.watchdog, daemon=True).start()
        self.icon.run(setup=setup)


def main():
    open_log()
    print(f"--- {APP} {VERSION} starting (admin={is_admin()})", flush=True)
    print(f"running from {HERE}", flush=True)
    if "--setup" in sys.argv:  # the elevated one-time setup started below
        admin_setup()
        return
    settings = load_settings()
    if IS_WIN and is_admin():
        # Started as admin (e.g. by the old logon task): finish setup, then
        # continue as a normal user so Firefox windows we open aren't admin.
        try:
            admin_setup()
        except Exception:
            traceback.print_exc()
        if can_drop_admin():
            relaunch_unelevated()
            return
        print("no normal-user mode on this PC; carrying on as admin", flush=True)
    if IS_WIN and settings["vdd"] != "off":
        import vdd
        ready = vdd.tasks_exist(current=True)
        if not ready:
            try:
                vdd.device_id()
            except Exception as e:  # nothing to switch yet: don't ask for admin
                ready = True
                print(f"virtual display: {e}", flush=True)
                message_box("The extra monitor isn't installed on this PC, so the 3DS has nothing to show.\n\n"
                            "Quit Pocket Monitor and run install.bat again.")
        if not ready:
            print("one-time setup: asking for admin to create the display tasks", flush=True)
            if not run_elevated("--setup") and not vdd.tasks_exist():
                message_box("Without the one-time admin approval, Pocket Monitor can't switch the virtual "
                            "display on and off. It will still stream if you turn the display on yourself.")
    if IS_WIN:
        try:
            repair_autostart()
        except Exception:
            traceback.print_exc()
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\3DSMonitorTray")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            message_box("Pocket Monitor is already running (look in the system tray).")
            return
    try:
        TrayApp().run()
    except Exception:
        traceback.print_exc()
        message_box("Pocket Monitor crashed. Details are in:\n" + LOG_PATH)


if __name__ == "__main__":
    main()
