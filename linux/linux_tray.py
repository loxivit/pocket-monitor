"""Pocket Monitor tray icon for Linux (KDE Plasma and other desktops with a
StatusNotifier tray). Same menu as the Windows tray, minus the Windows-only items.
Speaks the tray protocols directly over D-Bus (StatusNotifierItem + dbusmenu),
so nothing extra needs installing.

Settings, pairing, deck layout and log: ~/.config/3ds-monitor/
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback

from dbus_next import Variant
from dbus_next.service import PropertyAccess, ServiceInterface, dbus_property, method, signal

import linux_desktop as LD
from logfile import VERSION

APP = "Pocket Monitor"
HERE = os.path.dirname(os.path.abspath(__file__))
ICON = os.path.join(HERE, "pocket-monitor.png")  # put there by build_zips.py
CONF = LD.CONFIG
SETTINGS_PATH = os.path.join(CONF, "settings.json")
DECK_PATH = os.path.join(CONF, "deck.json")
LOG_PATH = os.path.join(CONF, "log.txt")
AUTOSTART = os.path.join(os.path.expanduser("~"), ".config", "autostart", "3ds-monitor.desktop")
APP_ENTRY = os.path.join(os.path.expanduser("~"), ".local", "share", "applications", "3ds-monitor.desktop")

SETTINGS = {
    "streaming": True,
    "fps": 30,
    "backlight_timeout": 15,   # 0 = never
    "start_bottom": "touchpad",
    "bitrate": 1500,
    "require_pairing": True,
    "click_sound": True,
    "cursor_speed": "medium",
}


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


def notify(title, text):
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "-a", APP, "-i", ICON, title, text])


def open_file(path):
    subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def state_of(status):
    s = status.lower()
    if s.startswith("streaming"):
        return "streaming"
    if s.startswith("waiting"):
        return "waiting"
    if s.startswith("can't") or "error" in s:
        return "error"
    return "stopped"


def icon_pixmaps(state):
    """The same icon as on Windows, as tray pixmaps (ARGB32, big-endian)."""
    from PIL import Image
    from glass import tray_icon
    img = tray_icon(state)
    out = []
    for size in (22, 32, 64):
        im = img.resize((size, size), Image.LANCZOS)
        r, g, b, a = im.split()
        argb = Image.merge("RGBA", (a, r, g, b)).tobytes()
        out.append([size, size, argb])
    return out


# ---------------------------------------------------------------- D-Bus objects
class Item(ServiceInterface):
    """org.kde.StatusNotifierItem: the icon itself."""

    def __init__(self, tray):
        super().__init__("org.kde.StatusNotifierItem")
        self.tray = tray

    @dbus_property(access=PropertyAccess.READ)
    def Category(self) -> "s":
        return "ApplicationStatus"

    @dbus_property(access=PropertyAccess.READ)
    def Id(self) -> "s":
        return "3ds-monitor"

    @dbus_property(access=PropertyAccess.READ)
    def Title(self) -> "s":
        return APP

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> "s":
        return "Active"

    @dbus_property(access=PropertyAccess.READ)
    def IconName(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def IconPixmap(self) -> "a(iiay)":
        return self.tray.pixmaps

    @dbus_property(access=PropertyAccess.READ)
    def ToolTip(self) -> "(sa(iiay)ss)":
        return ["", [], APP, self.tray.status_text()]

    @dbus_property(access=PropertyAccess.READ)
    def ItemIsMenu(self) -> "b":
        return True

    @dbus_property(access=PropertyAccess.READ)
    def Menu(self) -> "o":
        return "/MenuBar"

    @method()
    def Activate(self, x: "i", y: "i"):
        pass

    @method()
    def SecondaryActivate(self, x: "i", y: "i"):
        pass

    @method()
    def ContextMenu(self, x: "i", y: "i"):
        pass

    @method()
    def Scroll(self, delta: "i", orientation: "s"):
        pass

    @signal()
    def NewIcon(self):
        pass

    @signal()
    def NewToolTip(self):
        pass


class Menu(ServiceInterface):
    """com.canonical.dbusmenu: the right-click menu."""

    def __init__(self, tray):
        super().__init__("com.canonical.dbusmenu")
        self.tray = tray
        self.revision = 1

    def _node(self, item):
        props = {k: Variant(t, v) for k, (t, v) in item["props"].items()}
        kids = [Variant("(ia{sv}av)", self._node(c)) for c in item.get("children", [])]
        return [item["id"], props, kids]

    def _find(self, item, id_):
        if item["id"] == id_:
            return item
        for c in item.get("children", []):
            f = self._find(c, id_)
            if f:
                return f
        return None

    @dbus_property(access=PropertyAccess.READ)
    def Version(self) -> "u":
        return 3

    @dbus_property(access=PropertyAccess.READ)
    def TextDirection(self) -> "s":
        return "ltr"

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> "s":
        return "normal"

    @dbus_property(access=PropertyAccess.READ)
    def IconThemePath(self) -> "as":
        return []

    @method()
    def GetLayout(self, parent: "i", depth: "i", names: "as") -> "u(ia{sv}av)":
        root = self.tray.build_menu()
        node = self._find(root, parent) or root
        return [self.revision, self._node(node)]

    @method()
    def GetGroupProperties(self, ids: "ai", names: "as") -> "a(ia{sv})":
        root = self.tray.build_menu()
        out = []
        for i in ids:
            it = self._find(root, i)
            if it:
                out.append([i, {k: Variant(t, v) for k, (t, v) in it["props"].items()}])
        return out

    @method()
    def GetProperty(self, id_: "i", name: "s") -> "v":
        it = self._find(self.tray.build_menu(), id_)
        if it and name in it["props"]:
            t, v = it["props"][name]
            return Variant(t, v)
        return Variant("s", "")

    @method()
    def Event(self, id_: "i", event: "s", data: "v", timestamp: "u"):
        if event == "clicked":
            self.tray.clicked(id_)

    @method()
    def EventGroup(self, events: "a(isvu)") -> "ai":
        for id_, event, _data, _ts in events:
            if event == "clicked":
                self.tray.clicked(id_)
        return []

    @method()
    def AboutToShow(self, id_: "i") -> "b":
        return False

    @method()
    def AboutToShowGroup(self, ids: "ai") -> "aiai":
        return [[], []]

    @signal()
    def LayoutUpdated(self) -> "ui":
        return [self.revision, 0]

    @signal()
    def ItemsPropertiesUpdated(self) -> "a(ia{sv})a(ias)":
        return [[], []]


# ---------------------------------------------------------------- the tray app
class Tray:
    def __init__(self, host):
        self.host = host
        self.settings = load_settings()
        self.server = None
        self.lock = threading.Lock()
        self.editing = threading.Lock()  # held while an editor window is open
        self.pin = None
        self.device = None
        self.low_warned = False
        self.quitting = False
        self.status = "stopped"
        self.pixmaps = icon_pixmaps("stopped")
        self.actions = {}
        self.item = Item(self)
        self.menu = Menu(self)
        self.registered = False

    # --- menu model (rebuilt on every request, so it's always current)
    def build_menu(self):
        self.actions = {}
        n = [0]

        def mk(label, action=None, **kw):
            n[0] += 1
            props = {"label": ("s", label)}
            if action is None and not kw.get("children"):
                props["enabled"] = ("b", False)
            if "check" in kw:
                props["toggle-type"] = ("s", "radio" if kw.get("radio") else "checkmark")
                props["toggle-state"] = ("i", 1 if kw["check"] else 0)
            if kw.get("children"):
                props["children-display"] = ("s", "submenu")
            if action:
                self.actions[n[0]] = action
            return {"id": n[0], "props": props, "children": kw.get("children", [])}

        def sep():
            n[0] += 1
            return {"id": n[0], "props": {"type": ("s", "separator")}}

        def radio(label, key, value):
            return mk(label, lambda: self.set(key, value), check=self.settings[key] == value, radio=True)

        def toggle(label, key):
            return mk(label, lambda: self.set(key, not self.settings[key]), check=bool(self.settings[key]))

        s = self.settings
        items = [mk(self.status_text())]
        if self.pin:
            items.append(mk(f"Pairing PIN: {self.pin}  (type it on the 3DS)"))
        if self.device:
            items.append(mk(self.device_text()))
        items += [
            sep(),
            mk("Edit stream deck...", lambda: self.run_editor("deckedit.py")),
            mk("Edit website buttons...", lambda: self.run_editor("siteedit.py")),
            sep(),
            mk("Streaming", lambda: self.set("streaming", not s["streaming"]), check=s["streaming"]),
            mk("Frame rate", children=[radio("30 fps", "fps", 30), radio("60 fps", "fps", 60)]),
            mk("Bottom screen starts as", children=[radio("Touchpad", "start_bottom", "touchpad"),
                                                    radio("Stream deck", "start_bottom", "deck")]),
            mk("Battery saver (bottom screen)", children=[
                radio("Off", "backlight_timeout", 0), radio("15 s", "backlight_timeout", 15),
                radio("30 s", "backlight_timeout", 30), radio("60 s", "backlight_timeout", 60)]),
            mk("Circle pad mouse speed", children=[radio("Slow", "cursor_speed", "slow"),
                                                   radio("Medium", "cursor_speed", "medium"),
                                                   radio("Fast", "cursor_speed", "fast")]),
            toggle("Click sound on deck presses", "click_sound"),
            mk("Paired 3DS", children=[mk(f"{self.paired_count()} paired"),
                                       toggle("Require pairing (PIN)", "require_pairing"),
                                       mk("Forget all paired 3DS", self.forget_paired)]),
            mk("Start at login", self.toggle_autostart, check=os.path.exists(AUTOSTART)),
            sep(),
            mk("Edit stream deck file (advanced)", self.edit_deck),
            mk("Open log", lambda: open_file(LOG_PATH)),
            mk(f"Version {VERSION}"),
            mk("Quit", self.quit),
        ]
        return {"id": 0, "props": {"children-display": ("s", "submenu")}, "children": items}

    def clicked(self, id_):
        act = self.actions.get(id_)
        if act:
            threading.Thread(target=self._run_action, args=(act,), daemon=True).start()

    def _run_action(self, act):
        try:
            act()
        except Exception:
            traceback.print_exc()
        self.refresh()

    def refresh(self):
        """Tell the tray host that the menu, icon and tooltip changed."""
        def emit():
            self.menu.revision += 1
            self.menu.LayoutUpdated()
            self.item.NewIcon()
            self.item.NewToolTip()
        try:
            LD.bus().loop.call_soon_threadsafe(emit)
        except Exception:
            pass

    # --- texts
    def status_text(self):
        return ("Status: " + self.status)[:100]

    def device_text(self):
        d = self.device or {}
        return (f"3DS battery {d.get('battery')}%{' (charging)' if d.get('charging') else ''}"
                f" · Wi-Fi {d.get('wifi', 0)}/3")

    def paired_count(self):
        try:
            with open(os.path.join(CONF, "pairing.json"), encoding="utf-8") as f:
                return len(json.load(f).get("paired", {}))
        except (OSError, ValueError):
            return 0

    # --- server callbacks
    def on_status(self, status):
        self.status = status
        self.pixmaps = icon_pixmaps(state_of(status))
        self.refresh()

    def on_pin(self, pin):
        self.pin = pin
        if pin:
            notify("Pair your 3DS", f"Type {pin} on the 3DS")
        self.refresh()

    def on_device(self, st):
        self.device = st
        if st and st.get("battery", 100) < 15 and not st.get("charging") and not self.low_warned:
            self.low_warned = True
            notify("3DS battery low", f"{st['battery']}%. Plug it in soon.")
        if st and (st.get("charging") or st.get("battery", 0) >= 20):
            self.low_warned = False
        self.refresh()

    # --- actions
    def cfg(self):
        c = {k: self.settings[k] for k in ("fps", "backlight_timeout", "start_bottom", "bitrate",
                                            "require_pairing", "click_sound", "cursor_speed")}
        c.update({"deck_path": DECK_PATH, "vdd": "off", "cursor": False})
        return c

    def apply(self):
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
        threading.Thread(target=self.apply, daemon=True).start()

    def forget_paired(self):
        if self.server:
            self.server.forget_paired()
        else:
            try:
                os.remove(os.path.join(CONF, "pairing.json"))
            except OSError:
                pass
        notify(APP, "Forgot all paired 3DS. Each will ask for a new PIN next time.")

    def toggle_autostart(self):
        if os.path.exists(AUTOSTART):
            os.remove(AUTOSTART)
        else:
            os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
            if os.path.exists(APP_ENTRY):
                shutil.copy(APP_ENTRY, AUTOSTART)
            else:
                with open(AUTOSTART, "w") as f:
                    f.write(f"[Desktop Entry]\nType=Application\nName={APP}\n"
                            f"Exec=\"{sys.executable}\" \"{os.path.join(HERE, '3ds-monitor-linux.py')}\"\n"
                            f"Icon={ICON}\nTerminal=false\n")

    def edit_deck(self):
        if not os.path.exists(DECK_PATH):
            from deck import load_deck
            load_deck(DECK_PATH)  # writes the default deck
        open_file(DECK_PATH)

    def run_editor(self, script):
        if not self.editing.acquire(blocking=False):  # two would overwrite each other's changes
            notify(APP, "An editor window is already open.")
            return
        try:
            import deckedit
            if not deckedit.run_editor(script, DECK_PATH, lambda: self.server and self.server.reload_deck()):
                notify(APP, "The editor stopped unexpectedly. Details are in the log.")
        except Exception:
            traceback.print_exc()
            notify(APP, "Couldn't open the editor. Details are in the log.")
        finally:
            self.editing.release()

    def quit(self):
        self.quitting = True
        with self.lock:
            if self.server:
                self.server.stop()
        os._exit(0)

    def watchdog(self):
        while not self.quitting:
            time.sleep(5)
            srv = self.server
            if self.settings["streaming"] and srv is not None and not srv.running and not self.lock.locked():
                print("watchdog: the server stopped unexpectedly; restarting it", flush=True)
                threading.Thread(target=self.apply, daemon=True).start()

    # --- start
    async def _export(self):
        b = LD.bus().bus
        b.export("/StatusNotifierItem", self.item)
        b.export("/MenuBar", self.menu)
        name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        await b.request_name(name)
        await LD._call("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
                       "org.kde.StatusNotifierWatcher", "RegisterStatusNotifierItem", "s", [name])

    def run(self):
        try:
            LD.bus().run(self._export(), 10)
            self.registered = True
        except Exception as e:
            print(f"tray icon unavailable ({e}); running without it", flush=True)
            notify(APP, "Running, but the tray icon isn't available on this desktop.")
        self.apply()
        threading.Thread(target=self.watchdog, daemon=True).start()
        while not self.quitting:
            time.sleep(1)
