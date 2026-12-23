"""3DS Monitor on Linux (KDE Plasma, Wayland). Everything Windows-specific in the
host has a counterpart here:

- Virtual screen + capture + mouse/keyboard: the desktop's screen-sharing portal
  (RemoteDesktop + ScreenCast "New Virtual Output"). KDE makes that screen
  1920x1080; we set it to 240% scale so it lays out like an 800x450 desktop
  (readable on the 3DS), and the bundled `pwstream` shrinks it to 800x480.
- Media controls: MPRIS (the browser's play/pause/seek/title).
- Browser-only volume: pactl on the browser's sound stream.
- Opening sites / moving windows: KWin scripts.

All D-Bus work runs on one background asyncio loop.
"""
import asyncio
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import typing

# dbus-next imports typing.no_type_check_decorator (removed in Python 3.15); it is
# only a no-op decorator there.
if not hasattr(typing, "no_type_check_decorator"):
    typing.no_type_check_decorator = lambda decorator: decorator

from dbus_next import BusType, Message, MessageType, Variant  # noqa: E402
from dbus_next.aio import MessageBus  # noqa: E402

import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(os.path.expanduser("~"), ".config", "3ds-monitor")
os.makedirs(CONFIG, exist_ok=True)
TOKEN_FILE = os.path.join(CONFIG, "portal-token.txt")
PD, PP = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop"
RD, SC = "org.freedesktop.portal.RemoteDesktop", "org.freedesktop.portal.ScreenCast"

_log = print


def set_logger(fn):
    global _log
    _log = fn


# ---------------------------------------------------------------- bus loop
class _Loop:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="dbus", daemon=True).start()
        self.bus = self.run(self._connect(), 10)

    async def _connect(self):
        return await MessageBus(bus_type=BusType.SESSION, negotiate_unix_fd=True).connect()

    def run(self, coro, timeout=30):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def fire(self, coro):
        asyncio.run_coroutine_threadsafe(coro, self.loop)


_bus = None
_bus_lock = threading.Lock()


def bus():
    global _bus
    with _bus_lock:
        if _bus is None:
            _bus = _Loop()
        return _bus


async def _call(dest, path, iface, member, sig="", body=None):
    r = await bus().bus.call(Message(destination=dest, path=path, interface=iface, member=member,
                                     signature=sig, body=body or []))
    if r.message_type == MessageType.ERROR:
        raise RuntimeError(f"{iface}.{member}: {r.error_name} {r.body}")
    return r


# ---------------------------------------------------------------- portal session
class Portal:
    """One RemoteDesktop+ScreenCast session with a virtual screen."""

    def __init__(self):
        self.session = None
        self.node = None
        self.size = (1920, 1080)
        self.output = None          # KDE output name of the virtual screen
        self.logical = None         # its size in desktop coordinates (after scaling)
        self.devices = 0
        self._tok = 0
        self._waiting = {}
        self._handler = False

    def _on_msg(self, m):
        if m.message_type == MessageType.SIGNAL and m.member == "Response" and m.path in self._waiting:
            fut = self._waiting.pop(m.path)
            if not fut.done():
                fut.set_result(m.body)
        return None

    async def _request(self, iface, member, sig, body_fn, timeout=180):
        b = bus().bus
        if not self._handler:
            b.add_message_handler(self._on_msg)
            self._handler = True
        self._tok += 1
        t = f"m3ds{os.getpid()}_{self._tok}"
        path = f"{PP}/request/{b.unique_name[1:].replace('.', '_')}/{t}"
        await _call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s",
                    [f"type='signal',interface='org.freedesktop.portal.Request',member='Response',path='{path}'"])
        fut = asyncio.get_running_loop().create_future()
        self._waiting[path] = fut
        await _call(PD, PP, iface, member, sig, body_fn(t))
        code, results = await asyncio.wait_for(fut, timeout)
        if code != 0:
            raise RuntimeError(f"{member}: {'cancelled in the KDE popup' if code == 1 else 'refused'}")
        return results

    async def _start(self):
        token = ""
        try:
            token = open(TOKEN_FILE).read().strip()
        except OSError:
            pass
        r = await self._request(RD, "CreateSession", "a{sv}", lambda t: [{
            "handle_token": Variant("s", t), "session_handle_token": Variant("s", t + "s")}])
        self.session = r["session_handle"].value
        dev_opts = lambda t: {"handle_token": Variant("s", t), "types": Variant("u", 3),
                              "persist_mode": Variant("u", 2)}
        if token:
            o = dev_opts
            dev_opts = lambda t: {**o(t), "restore_token": Variant("s", token)}
        await self._request(RD, "SelectDevices", "oa{sv}", lambda t: [self.session, dev_opts(t)])
        await self._request(SC, "SelectSources", "oa{sv}", lambda t: [self.session, {
            "handle_token": Variant("s", t), "types": Variant("u", 4), "multiple": Variant("b", False),
            "cursor_mode": Variant("u", 2)}])
        _log("screen sharing: if KDE asks, pick 'New Virtual Output' and allow remote control")
        res = await self._request(RD, "Start", "osa{sv}", lambda t: [self.session, "", {
            "handle_token": Variant("s", t)}])
        if "restore_token" in res:
            try:
                with open(TOKEN_FILE, "w") as f:
                    f.write(res["restore_token"].value)
            except OSError:
                pass
        self.devices = res["devices"].value if "devices" in res else 0
        streams = res["streams"].value if "streams" in res else []
        if not streams:
            raise RuntimeError("the screen share started without a screen")
        self.node, props = streams[0]
        props = {k: v.value for k, v in props.items()}
        if "size" in props:
            self.size = tuple(props["size"])
        self.output = props.get("mapping_id")
        r = await _call(PD, PP, SC, "OpenPipeWireRemote", "oa{sv}", [self.session, {}])
        return r.unix_fds[r.body[0]] if r.unix_fds else r.body[0]

    def start(self):
        fd = bus().run(self._start(), 240)
        _log(f"screen sharing: virtual screen {self.size[0]}x{self.size[1]} ({self.output}), "
             f"input {'ok' if self.devices & 3 == 3 else 'NOT granted'}")
        self._scale()
        return fd

    def _scale(self):
        """Make the 1920x1080 virtual screen lay out like ~800x450 (240%).
        kscreen-doctor splits its arguments on dots and the screen's name has dots
        in it (...org.kde.konsole), so address it by uuid or number instead."""
        self.logical = self.size
        if not self.output or not shutil.which("kscreen-doctor"):
            return
        ids = []
        try:
            out = subprocess.run(["kscreen-doctor", "-o"], capture_output=True, text=True, timeout=10).stdout
            out = re.sub(r"\x1b\[[0-9;]*m", "", out)
            for m in re.finditer(r"Output:\s+(\d+)\s+(\S+)(?:\s+([0-9a-fA-F-]{36}))?", out):
                if m.group(2) == self.output:
                    ids = [i for i in (m.group(3), m.group(1)) if i]
        except Exception as e:
            _log(f"virtual screen scale: couldn't list screens: {e}")
        want = round(self.size[0] / 800, 2)
        last = ""
        for scale in (want, 2):
            for ident in ids:
                r = subprocess.run(["kscreen-doctor", f"output.{ident}.scale.{scale}"],
                                   capture_output=True, text=True, timeout=10)
                last = (r.stdout + r.stderr).strip()[:200]
                time.sleep(0.5)
                geo = output_geometry(self.output)
                if geo and geo[2] < self.size[0]:
                    self.logical = (geo[2], geo[3])
                    _log(f"virtual screen scale {scale}: ok (desktop size {geo[2]}x{geo[3]})")
                    return
        _log(f"virtual screen scale: not applied (text will be small). ids={ids} {last}")

    def close(self):
        if self.session:
            s, self.session = self.session, None
            try:
                bus().run(_call(PD, s, "org.freedesktop.portal.Session", "Close"), 5)
            except Exception:
                pass

    # input, in the stream's desktop coordinates
    def _fire(self, member, sig, body):
        if self.session:
            bus().fire(_call(PD, PP, RD, member, sig, [self.session, {}] + body))

    def pointer_rel(self, dx, dy):
        self._fire("NotifyPointerMotion", "oa{sv}dd", [float(dx), float(dy)])

    def pointer(self, x, y):
        self._fire("NotifyPointerMotionAbsolute", "oa{sv}udd", [self.node, float(x), float(y)])

    def button(self, code, down):
        self._fire("NotifyPointerButton", "oa{sv}iu", [code, 1 if down else 0])

    def scroll(self, steps):
        self._fire("NotifyPointerAxisDiscrete", "oa{sv}ui", [0, int(steps)])

    def key(self, code, down):
        self._fire("NotifyKeyboardKeycode", "oa{sv}iu", [code, 1 if down else 0])


def output_geometry(name):
    """(x, y, w, h) of a KDE output in desktop coordinates, or None."""
    try:
        j = json.loads(subprocess.run(["kscreen-doctor", "-j"], capture_output=True, text=True,
                                      timeout=10).stdout)
        for o in j.get("outputs", []):
            if o.get("name") == name:
                p, s, sc = o.get("pos", {}), o.get("size", {}), float(o.get("scale") or 1)
                return (p.get("x", 0), p.get("y", 0), round(s.get("width", 0) / sc), round(s.get("height", 0) / sc))
    except Exception:
        pass
    return None


PORTAL = None


def start_portal():
    global PORTAL
    if PORTAL is None or PORTAL.session is None:
        p = Portal()
        try:
            p.fd = p.start()
        except Exception:
            p.close()  # e.g. Cancel in KDE's popup: keep nothing, so the next try asks again
            raise
        PORTAL = p
    return PORTAL


# ---------------------------------------------------------------- capture
class PortalSource:
    """Frames of the virtual screen, shrunk to the 3DS monitor size by pwstream.
    If KDE's stream doesn't start delivering pictures (seen on reconnects: the
    3DS stayed black), close the screen share, open a fresh one and try again."""
    name = "pipewire"
    poll_s = 0.004
    TRIES = 3
    WAIT_S = 4.0

    def __init__(self, mon):
        self.w, self.h = mon["width"], mon["height"]
        self.last = np.zeros((self.h, self.w, 3), np.uint8)
        self.count = self.seen = 0
        self.new = True
        self.proc = self.ended = None
        for attempt in range(1, self.TRIES + 1):
            self._start()
            if self.got_size.wait(self.WAIT_S):
                return
            _log(f"capture: no picture from KDE after {self.WAIT_S:.0f} s (try {attempt} of {self.TRIES}); "
                 "reopening the screen share")
            self._stop()
            if PORTAL:
                PORTAL.close()
        _log("capture: KDE never started the screen stream; the 3DS will stay black. "
             "Reconnect the 3DS to try again, and send this log.")

    def _start(self):
        p = start_portal()
        exe = os.path.join(HERE, "pwstream")
        self.got_size = threading.Event()
        self.proc = subprocess.Popen([exe, str(p.fd), str(p.node), str(self.w), str(self.h)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(p.fd,))
        try:
            os.close(p.fd)  # pwstream has its own copy now
        except OSError:
            pass
        p.fd = None
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        threading.Thread(target=self._errs, args=(self.proc, self.got_size), daemon=True).start()

    def _read(self, proc):
        n = self.w * self.h * 3
        f = proc.stdout
        while True:
            buf = f.read(n)
            if not buf or len(buf) < n:
                break
            if proc is self.proc:
                self.last = np.frombuffer(buf, np.uint8).reshape(self.h, self.w, 3)
                self.count += 1
        if proc is self.proc:
            _log("capture: the screen stream ended")
            self.ended = proc

    def _errs(self, proc, got_size):
        for line in proc.stderr:
            line = line.decode(errors="replace").strip()
            if line.startswith("SIZE"):
                got_size.set()
            if line.startswith(("SIZE", "STATE")):
                _log("capture:", line)

    def _stop(self):
        proc, self.proc = self.proc, None
        if proc:
            try:
                proc.terminate()
                proc.wait(3)
            except Exception:
                pass

    def grab(self):
        if self.proc and self.ended is self.proc:  # end the session, so the 3DS connects again
            raise RuntimeError("KDE ended the screen share")
        self.new = self.count != self.seen
        self.seen = self.count
        return self.last

    def close(self):
        self._stop()
        if PORTAL:
            PORTAL.close()


def monitor():
    return {"left": 0, "top": 0, "width": 800, "height": 480}


# ---------------------------------------------------------------- input
# Windows virtual-key codes (what the host and deck use) -> Linux key codes
VK_TO_EV = {
    0x11: 29, 0x10: 42, 0x12: 56, 0x5B: 125, 0x1B: 1, 0x0D: 28, 0x09: 15, 0x20: 57, 0x08: 14,
    0x2E: 111, 0x2D: 110, 0x24: 102, 0x23: 107, 0x21: 104, 0x22: 109, 0x25: 105, 0x26: 103,
    0x27: 106, 0x28: 108, 0x2C: 99, 0xB3: 164, 0xB0: 163, 0xB1: 165, 0xB2: 166, 0xAF: 115,
    0xAE: 114, 0xAD: 113, 0xA6: 158, 0xDD: 27, 0xDB: 26, 0xBA: 39, 0xBB: 13, 0xBC: 51, 0xBD: 12,
    0xBE: 52, 0xBF: 53, 0xC0: 41, 0xDC: 43, 0xDE: 40,
}
for _i, _c in enumerate((59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 87, 88), 1):
    VK_TO_EV[0x6F + _i] = _c                       # F1-F12
for _i in range(13, 25):
    VK_TO_EV[0x6F + _i] = 183 + (_i - 13)          # F13-F24
for _ch, _c in zip("1234567890", (2, 3, 4, 5, 6, 7, 8, 9, 10, 11)):
    VK_TO_EV[ord(_ch)] = _c
for _ch, _c in zip("QWERTYUIOP", (16, 17, 18, 19, 20, 21, 22, 23, 24, 25)):
    VK_TO_EV[ord(_ch)] = _c
for _ch, _c in zip("ASDFGHJKL", (30, 31, 32, 33, 34, 35, 36, 37, 38)):
    VK_TO_EV[ord(_ch)] = _c
for _ch, _c in zip("ZXCVBNM", (44, 45, 46, 47, 48, 49, 50)):
    VK_TO_EV[ord(_ch)] = _c

BTN_LEFT, BTN_RIGHT = 0x110, 0x111
DOWN_L, UP_L, DOWN_R, UP_R = 1, 2, 4, 8  # host's mouse flags on Linux


def _to_stream(x, y, mon):
    """3DS-monitor pixel (800x480, with black bars) -> virtual screen coordinates."""
    p = PORTAL
    if not p:
        return None
    lw, lh = p.logical or p.size
    ch = round(mon["width"] * lh / lw)               # content height inside 800x480
    cy = (mon["height"] - ch) // 2
    sx = min(max(x - mon["left"], 0), mon["width"] - 1) * lw / mon["width"]
    sy = min(max(y - mon["top"] - cy, 0), ch - 1) * lh / ch
    return sx, sy


def mouse_move(x, y, flags=0, mon=None):
    p = PORTAL
    pt = _to_stream(x, y, mon or monitor())
    if not p or not pt:
        return
    p.pointer(*pt)
    if flags & DOWN_L:
        p.button(BTN_LEFT, True)
    if flags & UP_L:
        p.button(BTN_LEFT, False)


def mouse_button(down_flag, up_flag):
    p = PORTAL
    if not p:
        return
    for f, code, down in ((DOWN_L, BTN_LEFT, True), (DOWN_R, BTN_RIGHT, True)):
        if down_flag & f:
            p.button(code, down)
    for f, code in ((UP_L, BTN_LEFT), (UP_R, BTN_RIGHT)):
        if up_flag & f:
            p.button(code, False)


def wheel(clicks):
    if PORTAL:
        PORTAL.scroll(-clicks)  # portal: positive = down


def mouse_rel(dx, dy):
    """Move by (dx, dy) desktop pixels (circle pad mouse)."""
    if PORTAL:
        PORTAL.pointer_rel(dx, dy)


_wheel_acc = [0]


def wheel_units(units):
    """Windows-style wheel units (120 = one notch); the portal only takes whole steps."""
    _wheel_acc[0] += units
    steps = int(_wheel_acc[0] / 120)
    if steps:
        _wheel_acc[0] -= steps * 120
        wheel(steps)


# Windows shortcuts the deck uses -> the KDE equivalent
KDE_CHORDS = {(0x11, 0x10, 0x1B): (0x11, 0x1B)}  # Ctrl+Shift+Esc (Task Manager) -> Ctrl+Esc (System Monitor)


def send_chord(vks):
    vks = list(KDE_CHORDS.get(tuple(vks), vks))
    p = PORTAL
    codes = [VK_TO_EV.get(v) for v in vks]
    if not p or None in codes:
        return 0, len(vks) * 2

    def press():
        for c in codes:
            p.key(c, True)
        for c in reversed(codes):
            p.key(c, False)

    async def show_desktop():
        try:
            await _call("org.kde.kglobalaccel", "/component/kwin", "org.kde.kglobalaccel.Component",
                        "invokeShortcut", "s", ["Show Desktop"])
        except Exception as e:
            _log(f"KDE's Show Desktop failed ({e}); pressing Meta+D instead")
            press()
    if vks == [0x5B, 0x44]:  # as keys, a text window that gets the keyboard back meanwhile can keep repeating one
        bus().fire(show_desktop())
    else:
        press()
    return len(codes) * 2, len(codes) * 2


def tap_key(vk, extended=False):
    send_chord([vk])


# ---------------------------------------------------------------- KWin scripts
def kwin(script, name="m3ds"):
    """Run a KWin JavaScript snippet (moving/activating windows). Best effort."""
    path = os.path.join(tempfile.gettempdir(), f"3ds-monitor-{name}.js")
    with open(path, "w") as f:
        f.write(script)

    async def go():
        K = "org.kde.KWin"
        try:
            await _call(K, "/Scripting", "org.kde.kwin.Scripting", "unloadScript", "s", [name])
        except Exception:
            pass
        r = await _call(K, "/Scripting", "org.kde.kwin.Scripting", "loadScript", "ss", [path, name])
        sid = r.body[0]
        try:
            await _call(K, f"/Scripting/Script{sid}", "org.kde.kwin.Script", "run")
        except RuntimeError:
            await _call(K, f"/{sid}", "org.kde.kwin.Script", "run")  # older KWin path
        await asyncio.sleep(0.3)
        await _call(K, "/Scripting", "org.kde.kwin.Scripting", "unloadScript", "s", [name])

    try:
        bus().run(go(), 10)
        return True
    except Exception as e:
        _log(f"window control (KWin script) failed: {e}")
        return False


_JS_HELPERS = """
function outputByName(n) { var s = workspace.screens; for (var i = 0; i < s.length; i++) if (s[i].name == n) return s[i]; return null; }
function isBrowser(w) { var c = (w.resourceClass + " " + w.desktopFileName).toLowerCase(); return w.normalWindow && /%s/.test(c); }
function onOutput(w, o) { var g = w.frameGeometry, r = o.geometry; var cx = g.x + g.width / 2, cy = g.y + g.height / 2;
  return cx >= r.x && cx < r.x + r.width && cy >= r.y && cy < r.y + r.height; }
"""
BROWSER_RE = "firefox|librewolf|waterfox|zen|floorp|chrom|brave|edge|vivaldi|opera"


def _js(body):
    out = PORTAL.output if PORTAL else ""
    return (_JS_HELPERS % BROWSER_RE) + f"var OUT = outputByName({json.dumps(out)});\n" + body


def pull_foreground_window(mon=None):
    kwin(_js("""var w = workspace.activeWindow;
if (w && OUT) { w.setMaximize(false, false); w.frameGeometry = OUT.geometry; w.setMaximize(true, true); }"""), "pull")


# ---------------------------------------------------------------- browser
def default_browser():
    """(desktop id, command to open a new window) of the default browser."""
    try:
        did = subprocess.run(["xdg-settings", "get", "default-web-browser"], capture_output=True,
                             text=True, timeout=5).stdout.strip()
    except Exception:
        did = ""
    base = did[:-8] if did.endswith(".desktop") else did
    gecko = any(k in base.lower() for k in ("firefox", "librewolf", "waterfox", "zen", "floorp"))
    flag = "-new-window" if gecko else "--new-window"
    if base and shutil.which("flatpak") and subprocess.run(
            ["flatpak", "info", base], capture_output=True, timeout=5).returncode == 0:
        return did, ["flatpak", "run", base, flag], gecko
    exe = shutil.which(base) or shutil.which(base.split(".")[-1])
    return did, ([exe, flag] if exe else None), gecko


def open_on_3ds(url, mon=None, tap=None, log=None):
    did, cmd, _ = default_browser()
    if cmd:
        subprocess.Popen(cmd + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        _log(f"browser: default browser {did or '?'} not found; opening the link normally")
        subprocess.Popen(["xdg-open", url])
    time.sleep(2.5)  # let the window appear
    ok = kwin(_js("""var w = workspace.activeWindow;
if (!(w && isBrowser(w))) { var l = workspace.stackingOrder; for (var i = l.length - 1; i >= 0; i--) if (isBrowser(l[i])) { w = l[i]; break; } }
if (w && OUT) { w.setMaximize(false, false); w.frameGeometry = OUT.geometry; workspace.activeWindow = w; }"""), "open")
    if ok:
        time.sleep(0.4)
        tap_key(0x7A)  # F11: browser full screen


def _activate_video(mode):
    """Bring the browser window with the video to the front (3DS screen first)."""
    order = {"3ds": "[on3]", "main": "[off3]", "auto": "[on3, off3]"}.get(mode, "[on3, off3]")
    return kwin(_js(f"""var l = workspace.stackingOrder, on3 = [], off3 = [];
for (var i = l.length - 1; i >= 0; i--) if (isBrowser(l[i])) (OUT && onOutput(l[i], OUT) ? on3 : off3).push(l[i]);
function pick(ws) {{ for (var i = 0; i < ws.length; i++) if (/youtube|hulu|netflix|twitch|video/i.test(ws[i].caption)) return ws[i]; return ws[0]; }}
var groups = {order}, w = null;
for (var g = 0; g < groups.length && !w; g++) if (groups[g].length) w = pick(groups[g]);
if (w) workspace.activeWindow = w;"""), "video")


def video_keys(mode, mon, vks, send=None, log=None):
    if _activate_video(mode):
        time.sleep(0.15)
        send_chord(vks)


def picture_in_picture(mode, mon, send=None, log=None):
    _, _, gecko = default_browser()
    if not gecko:
        _log("browser: picture-in-picture has no keyboard shortcut in this browser (Firefox only); "
             "use the browser's own PiP button")
        return
    video_keys(mode, mon, [0x11, 0x10, 0xDD])


def launch(target):
    subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- media (MPRIS) + volume
class MediaService:
    """Same interface as media.MediaService on Windows."""
    P = "/org/mpris/MediaPlayer2"
    PI = "org.mpris.MediaPlayer2.Player"

    def __init__(self, log, on_change=None, fallback_key=None, fallback_seek=None):
        self.log = log
        self.on_change = on_change or (lambda: None)
        self.state = {"now": None, "volume": None, "timeline": None}
        self.available = {"media": True, "volume": bool(shutil.which("pactl"))}
        self._jobs = queue.Queue()
        self._stop = threading.Event()
        self._thumb_key = self._thumb = None
        threading.Thread(target=self._run, name="media", daemon=True).start()

    def do(self, action):
        self._jobs.put(action)

    def stop(self):
        self._stop.set()
        self._jobs.put(None)

    def timeline(self):
        tl = self.state.get("timeline")
        if not tl:
            return None
        pos = tl["pos"] + (time.monotonic() - tl["at"] if tl["playing"] else 0)
        return (min(max(0.0, pos), tl["dur"]) if tl["dur"] else max(0.0, pos)), tl["dur"], tl["can_seek"]

    # --- MPRIS helpers (run on the bus loop)
    async def _players(self):
        r = await _call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames")
        return [n for n in r.body[0] if n.startswith("org.mpris.MediaPlayer2.")
                and re.search(BROWSER_RE, n.lower())]

    async def _get(self, name, prop, iface=None):
        r = await _call(name, self.P, "org.freedesktop.DBus.Properties", "Get", "ss", [iface or self.PI, prop])
        return r.body[0].value

    async def _player(self):
        ps = await self._players()
        for p in ps:
            try:
                if await self._get(p, "PlaybackStatus") == "Playing":
                    return p
            except Exception:
                pass
        return ps[0] if ps else None

    async def _do_async(self, action):
        kind, _, arg = action.partition(":")
        if kind == "volume":
            return self._volume(arg)
        p = await self._player()
        if not p:
            self.log("media: nothing is playing in the browser")
            return
        if kind == "media":
            m = {"playpause": "PlayPause", "next": "Next", "prev": "Previous"}.get(arg)
            if m:
                await _call(p, self.P, self.PI, m)
        elif kind == "seek":
            await _call(p, self.P, self.PI, "Seek", "x", [int(float(arg) * 1_000_000)])
        elif kind == "seekto":
            md = await self._get(p, "Metadata")
            tid = md.get("mpris:trackid")
            tid = tid.value if tid is not None else "/org/mpris/MediaPlayer2/TrackList/NoTrack"
            await _call(p, self.P, self.PI, "SetPosition", "ox", [tid, int(float(arg) * 1_000_000)])

    async def _poll_async(self):
        p = await self._player()
        now = tl = None
        if p:
            md = await self._get(p, "Metadata")
            g = lambda k: md[k].value if k in md else None
            title = g("xesam:title") or ""
            artist = g("xesam:artist") or []
            playing = (await self._get(p, "PlaybackStatus")) == "Playing"
            art = g("mpris:artUrl") or ""
            if art != self._thumb_key:
                self._thumb_key, self._thumb = art, self._read_thumb(art)
            now = {"title": title, "artist": ", ".join(artist) if isinstance(artist, list) else str(artist),
                   "playing": playing, "thumb": self._thumb}
            try:
                pos = (await self._get(p, "Position")) / 1e6
                dur = (g("mpris:length") or 0) / 1e6
                can = bool(await self._get(p, "CanSeek"))
                tl = {"pos": pos, "at": time.monotonic(), "playing": playing, "dur": dur, "can_seek": can}
            except Exception:
                tl = None
        return now, tl

    def _read_thumb(self, url):
        if not url.startswith("file://"):
            return None
        try:
            from PIL import Image
            return Image.open(url[7:]).convert("RGB")
        except Exception:
            return None  # e.g. a Flatpak browser keeps it in its own /tmp

    # --- browser volume through PulseAudio/PipeWire
    def _streams(self):
        try:
            j = json.loads(subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True,
                                          text=True, timeout=5).stdout or "[]")
        except Exception:
            return []
        out = []
        for s in j:
            pr = s.get("properties", {})
            who = " ".join(str(pr.get(k, "")) for k in ("application.name", "application.process.binary",
                                                         "application.id", "pipewire.access.portal.app_id"))
            if re.search(BROWSER_RE, who.lower()):
                out.append(s)
        return out

    def _volume(self, arg):
        ss = self._streams()
        if not ss:
            self.log("media: the browser isn't playing sound, nothing to change")
            return
        mute = "0" if all(s.get("mute") for s in ss) else "1"
        for s in ss:
            i = str(s["index"])
            if arg == "mute":
                subprocess.run(["pactl", "set-sink-input-mute", i, mute], timeout=5)
            else:
                step = f"+{max(0, min(5, 100 - self._percent(s)))}%" if arg == "up" else "-5%"
                subprocess.run(["pactl", "set-sink-input-volume", i, step], timeout=5)

    @staticmethod
    def _percent(s):
        return max([int(str(c.get("value_percent", "0")).rstrip("%")) for c in s.get("volume", {}).values()] or [0])

    def _vol_state(self):
        ss = self._streams()
        if not ss:
            return None
        return (max(self._percent(s) for s in ss) / 100, all(s.get("mute") for s in ss))

    def _run(self):
        last = 0.0
        while not self._stop.is_set():
            try:
                job = self._jobs.get(timeout=max(0.05, 1.0 - (time.time() - last)))
            except queue.Empty:
                job = None
            if self._stop.is_set():
                break
            ran = False
            while job:
                try:
                    bus().run(self._do_async(job), 10)
                except Exception as e:
                    self.log(f"media: {job} failed: {e}")
                ran = True
                try:
                    job = self._jobs.get_nowait()
                except queue.Empty:
                    job = None
            if ran or time.time() - last >= 1.0:
                last = time.time()
                try:
                    now, tl = bus().run(self._poll_async(), 10)
                except Exception:
                    now, tl = None, None
                vol = self._vol_state() if self.available["volume"] else None
                old = self.state
                changed = ((now or {}).get("title") != (old["now"] or {}).get("title")
                           or (now or {}).get("playing") != (old["now"] or {}).get("playing")
                           or vol != old["volume"])
                self.state = {"now": now, "volume": vol, "timeline": tl}
                if changed:
                    self.on_change()
