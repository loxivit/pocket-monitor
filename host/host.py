"""3ds-monitor host: streams one Windows monitor to a New 3DS (XL) top screen.

Pipeline per frame:
  capture (mss, the virtual monitor's rect)
  -> resize to 400x240 (or 800x240 wide mode)
  -> rotate 90 deg clockwise (3DS framebuffer is column-major, so the 3DS
     hardware decoder can write straight into it with no CPU rotation)
  -> H.264 baseline, no B-frames (libx264 or h264_nvenc via PyAV)
  -> TCP, one NAL unit per packet, each NAL prefixed with 00 00 01

Input coming back from the 3DS (bottom-screen touch, buttons) is turned into
Windows mouse / keyboard events aimed at the 3DS monitor.

Protocol (both directions): [u32 LE length][u8 type][payload], length counts
type+payload. See ../PROTOCOL.md.
"""

import argparse
import ctypes
import json
import math
import os
import socket
import struct
import sys
import threading
import time
from fractions import Fraction

# COM (used by dxcam, pycaw and winrt) in one mode everywhere: multithreaded.
# comtypes reads this when it is first imported.
sys.coinit_flags = 0

import av
import cv2
import numpy as np

import pairing

IS_WIN = sys.platform == "win32"
# Linux (KDE Plasma, Wayland): the launcher sets M3DS_LINUX=1; see linux_desktop.py
IS_LINUX = sys.platform.startswith("linux") and os.environ.get("M3DS_LINUX") == "1"

PROTO_VERSION = 1
BEACON_PORT = 47171
DEFAULT_TCP_PORT = 47172
BEACON_MAGIC = b"3DSMON1"

T_HELLO, T_NAL, T_BOTTOM_IMAGE, T_BOTTOM_CONSOLE, T_CONFIG = 0x01, 0x02, 0x03, 0x04, 0x05
T_TOUCH, T_BUTTONS, T_IDR_REQ, T_ACK = 0x10, 0x11, 0x12, 0x13
T_SOUND, T_STATUS = 0x08, 0x17
T_FPS = 0x09  # PC: pictures per second to expect, so the 3DS can space them evenly
T_FILL = 0x0A  # PC: means nothing; see the send loop
T_STICK, T_HELD = 0x19, 0x1A  # 3DS: circle pad/C-stick (4 x s16); held A/L mask

# libctru key bits
KEY_A, KEY_B, KEY_SELECT, KEY_START = 1 << 0, 1 << 1, 1 << 2, 1 << 3
KEY_DRIGHT, KEY_DLEFT, KEY_DUP, KEY_DDOWN = 1 << 4, 1 << 5, 1 << 6, 1 << 7
KEY_R, KEY_L, KEY_X, KEY_Y = 1 << 8, 1 << 9, 1 << 10, 1 << 11

TOUCH_W, TOUCH_H = 320, 240


log_hooks = []  # the tray app registers a callable(str) here


def log(*a):
    line = " ".join(str(x) for x in a)
    print(time.strftime("%H:%M:%S"), line, flush=True)
    for h in log_hooks:
        try:
            h(line)
        except Exception:
            pass


# --------------------------------------------------------------------------
# Windows input injection (no-ops elsewhere so the host can be tested on Linux)
# --------------------------------------------------------------------------
if IS_WIN:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    wintypes.UINT)

    INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
    MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x1, 0x2, 0x4
    MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x8, 0x10
    MOUSEEVENTF_WHEEL, MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x800, 0x4000, 0x8000
    KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x1, 0x2
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79

    def _set_dpi_aware():
        # Physical pixels everywhere, so capture rects and mouse coords agree.
        try:
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
            return
        except Exception:
            pass
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            user32.SetProcessDPIAware()

    def _send(*inputs):
        arr = (INPUT * len(inputs))(*inputs)
        n = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
        if n != len(inputs):
            log("SendInput failed, err", ctypes.get_last_error())
        return n

    def _mouse(flags, dx=0, dy=0, data=0):
        return INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=MOUSEINPUT(
            dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0, dwExtraInfo=0)))

    def _key(vk, up=False, extended=False):
        f = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if extended else 0)
        return INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=KEYBDINPUT(
            wVk=vk, wScan=0, dwFlags=f, time=0, dwExtraInfo=0)))

    def _abs(x, y):
        vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = max(2, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        vh = max(2, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        return ((x - vx) * 65535 // (vw - 1), (y - vy) * 65535 // (vh - 1))

    def mouse_move(x, y, extra_flags=0):
        ax, ay = _abs(x, y)
        _send(_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK | extra_flags, ax, ay))

    def mouse_button(down_flag, up_flag):
        _send(_mouse(down_flag), _mouse(up_flag))

    def tap_key(vk, extended=False):
        _send(_key(vk, False, extended), _key(vk, True, extended))

    def send_chord(vks):
        """Press keys in order, release in reverse (e.g. ctrl, shift, esc)."""
        ext = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C,
               0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3, 0xA6}
        downs = [_key(v, False, v in ext) for v in vks]
        ups = [_key(v, True, v in ext) for v in reversed(vks)]
        return _send(*downs, *ups), len(downs) + len(ups)

    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))

    def front_window():
        """'class [admin?]' of the window in front, for the log (no title: private). Never raises."""
        try:
            return _front_window()
        except Exception as e:
            return f"(unknown: {e})"

    def _front_window():
        h = user32.GetForegroundWindow()
        if not h:
            return "(none)"
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(h, cls, 256)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        k32, adv = ctypes.windll.kernel32, ctypes.windll.advapi32
        k32.OpenProcess.restype = wintypes.HANDLE
        ph = k32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
        admin = "?"
        if ph:
            tok = wintypes.HANDLE()
            if adv.OpenProcessToken(wintypes.HANDLE(ph), 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
                elev, ret = wintypes.DWORD(), wintypes.DWORD()
                if adv.GetTokenInformation(tok, 20, ctypes.byref(elev), 4, ctypes.byref(ret)):  # TokenElevation
                    admin = "admin" if elev.value else "normal"
                k32.CloseHandle(tok)
            else:
                admin = "admin? (token denied)"
            k32.CloseHandle(wintypes.HANDLE(ph))
        return f'{cls.value} [{admin}]'

    def wheel(clicks):
        _send(_mouse(MOUSEEVENTF_WHEEL, data=120 * clicks))

    def wheel_units(units):
        """Smooth scroll: 120 units = one notch; apps that support it scroll by less."""
        _send(_mouse(MOUSEEVENTF_WHEEL, data=int(units)))

    user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)

    def mouse_rel(dx, dy):
        """Move the cursor by (dx, dy) physical pixels, kept inside the desktop."""
        pt = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return
        vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
        x = min(max(pt.x + dx, vx), vx + vw - 1)
        y = min(max(pt.y + dy, vy), vy + vh - 1)
        mouse_move(x, y)

    class CURSORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("hCursor", wintypes.HANDLE), ("ptScreenPos", wintypes.POINT)]

    def cursor_state():
        """((x, y), hcursor) in physical desktop pixels, or None if hidden."""
        ci = CURSORINFO(cbSize=ctypes.sizeof(CURSORINFO))
        if not user32.GetCursorInfo(ctypes.byref(ci)) or not (ci.flags & 1):  # CURSOR_SHOWING
            return None
        return (ci.ptScreenPos.x, ci.ptScreenPos.y), (ci.hCursor or 0)

    # --- rendering the real cursor image -----------------------------------
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class ICONINFO(ctypes.Structure):
        _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD),
                    ("yHotspot", wintypes.DWORD), ("hbmMask", wintypes.HBITMAP),
                    ("hbmColor", wintypes.HBITMAP)]

    class BITMAP(ctypes.Structure):
        _fields_ = [("bmType", wintypes.LONG), ("bmWidth", wintypes.LONG),
                    ("bmHeight", wintypes.LONG), ("bmWidthBytes", wintypes.LONG),
                    ("bmPlanes", wintypes.WORD), ("bmBitsPixel", wintypes.WORD),
                    ("bmBits", ctypes.c_void_p)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    user32.GetIconInfo.argtypes = (wintypes.HICON, ctypes.POINTER(ICONINFO))
    user32.DrawIconEx.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.HICON,
                                  ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.HBRUSH,
                                  wintypes.UINT)
    gdi32.GetObjectW.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p)
    gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateDIBSection.argtypes = (wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
                                       ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE,
                                       wintypes.DWORD)
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
    gdi32.DeleteDC.argtypes = (wintypes.HDC,)

    def render_cursor(hcur):
        """Draw the cursor on black and on white. Returns (black, white, hotspot)
        as HxWx3 uint8 arrays; cursor_sprite() turns them into alpha + color."""
        ii = ICONINFO()
        if not user32.GetIconInfo(hcur, ctypes.byref(ii)):
            raise OSError(f"GetIconInfo failed ({ctypes.get_last_error()})")
        try:
            bm = BITMAP()
            src = ii.hbmColor or ii.hbmMask
            if not gdi32.GetObjectW(src, ctypes.sizeof(bm), ctypes.byref(bm)):
                raise OSError("GetObject failed")
            w = bm.bmWidth
            h = bm.bmHeight if ii.hbmColor else bm.bmHeight // 2  # mono: AND+XOR stacked
            hot = (ii.xHotspot, ii.yHotspot)
        finally:
            if ii.hbmMask:
                gdi32.DeleteObject(ii.hbmMask)
            if ii.hbmColor:
                gdi32.DeleteObject(ii.hbmColor)
        out = []
        for bg in (0, 255):
            bmi = BITMAPINFO()
            hd = bmi.bmiHeader
            hd.biSize, hd.biWidth, hd.biHeight = ctypes.sizeof(BITMAPINFOHEADER), w, -h  # top-down
            hd.biPlanes, hd.biBitCount, hd.biCompression = 1, 32, 0  # BI_RGB
            bits = ctypes.c_void_p()
            hdc = gdi32.CreateCompatibleDC(None)
            hbmp = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            if not hbmp or not bits.value:
                gdi32.DeleteDC(hdc)
                raise OSError("CreateDIBSection failed")
            old = gdi32.SelectObject(hdc, hbmp)
            try:
                ctypes.memset(bits.value, bg, w * h * 4)
                if not user32.DrawIconEx(hdc, 0, 0, hcur, w, h, 0, None, 3):  # DI_NORMAL
                    raise OSError("DrawIconEx failed")
                gdi32.GdiFlush()
                buf = (ctypes.c_uint8 * (w * h * 4)).from_address(bits.value)
                out.append(np.frombuffer(buf, np.uint8).reshape(h, w, 4)[:, :, :3].copy())
            finally:
                gdi32.SelectObject(hdc, old)
                gdi32.DeleteObject(hbmp)
                gdi32.DeleteDC(hdc)
        return out[0], out[1], hot

    def fullscreen_window_on(mon):
        """Is the front window covering the whole 3DS monitor (full-screen video)?"""
        h = user32.GetForegroundWindow()
        if not h:
            return False
        r = wintypes.RECT()
        user32.GetWindowRect(h, ctypes.byref(r))
        return (r.left <= mon["left"] and r.top <= mon["top"] and
                r.right >= mon["left"] + mon["width"] and r.bottom >= mon["top"] + mon["height"])

    _EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (_EnumProc, wintypes.LPARAM)
    for _f in (user32.IsWindowVisible, user32.IsIconic, user32.GetWindowTextLengthW,
               user32.SetForegroundWindow):
        _f.argtypes = (wintypes.HWND,)

    def open_windows():
        """Windows that aren't minimised, front-most first."""
        out = []

        def add(h, _):
            cls, hidden = ctypes.create_unicode_buffer(64), wintypes.DWORD()
            user32.GetClassNameW(h, cls, 64)
            ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(h), 14, ctypes.byref(hidden), 4)  # DWMWA_CLOAKED
            if (user32.IsWindowVisible(h) and not user32.IsIconic(h) and not hidden.value
                    and user32.GetWindowTextLengthW(h) and cls.value not in DESKTOP):
                out.append(h)
            return True
        user32.EnumWindows(_EnumProc(add), 0)
        return out

    def bring_back(windows):
        """If Win+D left them minimised, show these windows again. Returns how many."""
        left = [h for h in windows if user32.IsIconic(h)]
        for h in reversed(left):  # back-most first, so they stack as before
            user32.ShowWindowAsync(h, 4)  # SW_SHOWNOACTIVATE
            user32.SetWindowPos(h, None, 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x4000)  # to the top, same place, no focus
        if left:
            user32.SetForegroundWindow(left[0])
        return len(left)

    def pull_foreground_window(mon):
        h = user32.GetForegroundWindow()
        if not h:
            return
        # Async: a program that hangs must not block us (this runs on the thread that hears the 3DS)
        user32.ShowWindowAsync(h, 9)  # SW_RESTORE
        user32.SetWindowPos(h, None, mon["left"], mon["top"], mon["width"], mon["height"],
                            0x0004 | 0x4000)  # NOZORDER | ASYNCWINDOWPOS
        user32.ShowWindowAsync(h, 3)  # SW_MAXIMIZE -> maximizes on the monitor it now sits on
else:
    _fake_cursor = None  # tests can set this to (x, y)
    def cursor_state(): return None if _fake_cursor is None else (_fake_cursor, 1)
    def render_cursor(hcur): raise OSError("no Windows cursor API here")
    def fullscreen_window_on(mon): return False
    def _set_dpi_aware(): pass
    def mouse_move(x, y, extra_flags=0): pass
    def mouse_button(d, u): pass
    def tap_key(vk, extended=False): pass
    def send_chord(vks): return 0, 0
    def front_window(): return "(not Windows)"
    def wheel(c): pass
    def wheel_units(u): pass
    def mouse_rel(dx, dy): pass
    def pull_foreground_window(mon): pass
    MOUSEEVENTF_LEFTDOWN = MOUSEEVENTF_LEFTUP = MOUSEEVENTF_RIGHTDOWN = MOUSEEVENTF_RIGHTUP = 0
    if IS_LINUX:
        import linux_desktop as LD
        LD.set_logger(lambda *a: log(*a))
        MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = LD.DOWN_L, LD.UP_L
        MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = LD.DOWN_R, LD.UP_R
        def mouse_move(x, y, extra_flags=0): LD.mouse_move(x, y, extra_flags)
        mouse_button, tap_key, send_chord, wheel = LD.mouse_button, LD.tap_key, LD.send_chord, LD.wheel
        mouse_rel, wheel_units = LD.mouse_rel, LD.wheel_units
        def pull_foreground_window(mon): LD.pull_foreground_window(mon)

VK_LEFT, VK_RIGHT, VK_F = 0x25, 0x27, 0x46
DESKTOP = ("Progman", "WorkerW")  # window classes of the Windows desktop itself
_put_away = []                    # windows that were open when Win+D was last pressed

_VK_NAMES = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "esc": 0x1B, "escape": 0x1B, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pgup": 0x21, "pageup": 0x21, "pgdn": 0x22, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "printscreen": 0x2C,
    "playpause": 0xB3, "next": 0xB0, "prev": 0xB1, "stop": 0xB2,
    "volup": 0xAF, "voldown": 0xAE, "mute": 0xAD,
}
_VK_NAMES.update({f"f{i}": 0x6F + i for i in range(1, 25)})
# US-layout punctuation (VK_OEM_*); "plus" because "+" separates keys
_VK_NAMES.update({"]": 0xDD, "[": 0xDB, ";": 0xBA, "=": 0xBB, "plus": 0xBB, ",": 0xBC,
                  "-": 0xBD, "minus": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0, "\\": 0xDC, "'": 0xDE})


def parse_keys(combo):
    """'ctrl+shift+esc' -> [0x11, 0x10, 0x1B]. Raises ValueError on unknown keys."""
    vks = []
    for part in combo.lower().replace(" ", "").split("+"):
        if part in _VK_NAMES:
            vks.append(_VK_NAMES[part])
        elif len(part) == 1 and part.isalnum():
            vks.append(ord(part.upper()))
        else:
            raise ValueError(f"unknown key '{part}' in '{combo}'")
    return vks


def launch(target):
    """Open an app / file / folder / URL / URI. Goes through explorer.exe so it
    starts as the normal user even when this host runs as administrator."""
    if IS_WIN:
        import subprocess
        subprocess.Popen(["explorer.exe", target])
    elif IS_LINUX:
        LD.launch(target)
    else:
        log("launch (not on Windows):", target)


def run_action(action, mon):
    """Run one stream-deck action string. Returns 'touchpad' for mode:touchpad."""
    kind, _, arg = action.partition(":")
    try:
        if kind == "key":
            vks = parse_keys(arg)
            if not IS_WIN:
                send_chord(vks)
                return None
            before = front_window()
            back = []
            if vks == [0x5B, 0x44]:  # Win+D: Windows 10 may not bring the windows back at the second press
                if before.startswith(DESKTOP + ("Shell_", "(none)")):  # Shell_: the taskbar
                    back = [h for h in _put_away if user32.IsIconic(h)]
                _put_away[:] = [] if back else open_windows()
            sent, total = send_chord(vks)
            log(f"deck key {arg}: front was {before}, Windows took {sent}/{total} key events")

            def after():  # did the key actually change anything?
                time.sleep(0.4)
                n = 0 if _put_away else bring_back(back)  # filled again: a newer press hid them
                if n:
                    log(f"deck key {arg}: Windows left {n} windows minimised, brought them back")
                log(f"deck key {arg}: front now {front_window()}")
            threading.Thread(target=after, daemon=True).start()
        elif kind in ("launch", "url"):
            launch(arg)
        elif kind == "window" and arg == "pull":
            pull_foreground_window(mon)
        elif kind == "mode" and arg == "touchpad":
            return "touchpad"
        elif action:
            log(f"deck: unknown action '{action}'")
    except (KeyError, ValueError) as e:
        log(f"deck: bad action '{action}': {e}")
    return None


def media_key(name):
    """Plain Windows media key: only used if the media-session API is missing."""
    vk = {"playpause": 0xB3, "next": 0xB0, "prev": 0xB1, "stop": 0xB2}.get(name)
    if vk:
        send_chord([vk])


class DeckServices:
    """Everything the stream deck asks the PC for (see deck.NullServices)."""

    def __init__(self, server, mon, session):
        self.server, self.mon, self.session = server, mon, session
        self.screen_mode = "auto"

    def _bg(self, fn, *a):
        threading.Thread(target=fn, args=a, daemon=True).start()

    def video_keys(self, combo):
        """Press keys in the video's browser window (picked by the Screen tile)."""
        import browser
        self._bg(browser.video_keys, self.screen_mode, self.mon, parse_keys(combo), send_chord, log)

    def run(self, action):
        kind, _, arg = action.partition(":")
        if kind in ("media", "volume", "seek", "seekto"):
            if self.server.media:
                self.server.media.do(action)
            elif kind == "media":
                media_key(arg)
            elif kind == "seek":  # no media API: YouTube/Hulu keys (j/l = 10 s)
                self.video_keys("l" if float(arg) > 0 else "j")
        elif kind == "site":
            import browser
            self._bg(browser.open_on_3ds, arg, self.mon, lambda vk: send_chord([vk]), log)
        elif kind == "video" and arg == "fullscreen":
            self.video_keys("f")
        elif kind == "videokey":
            try:
                parse_keys(arg)
            except ValueError as e:
                log(f"deck: {e}")
                return
            if parse_keys(arg) == [0x11, 0x10, 0xDD]:  # Ctrl+Shift+]: Firefox PiP
                import browser
                self._bg(browser.picture_in_picture, self.screen_mode, self.mon, send_chord, log)
            else:
                self.video_keys(arg)
        elif run_action(action, self.mon) == "touchpad":
            self.session.set_mode("touchpad")

    def click(self):
        self.session.click()

    def timeline(self):
        return self.server.media.timeline() if self.server.media else None

    def device_status(self):
        return self.session.status

    def now_playing(self):
        return self.server.media.state["now"] if self.server.media else None

    def volume(self):
        return self.server.media.state["volume"] if self.server.media else None

    def site_icon(self, domain):
        return self.server.icons.get(domain) if self.server.icons else None

    def screen_mode_changed(self, mode):
        self.screen_mode = mode


VK_BROWSER_BACK, VK_MEDIA_NEXT, VK_MEDIA_PLAY_PAUSE = 0xA6, 0xB0, 0xB3


CURSOR_SPEEDS = {"slow": 0.55, "medium": 1.0, "fast": 1.7}
STICK_DEAD, STICK_MAX = 18.0, 150.0   # circle pad reports about +-156
CURSOR_PX_S = 2200.0                  # full push at "medium": pixels per second
SCROLL_NOTCH_S = 14.0                 # full C-stick push: wheel notches per second


def _stick_amount(v):
    """0..1 past the dead zone, curved so small pushes are precise and full pushes fast."""
    return min(1.0, max(0.0, (abs(v) - STICK_DEAD) / (STICK_MAX - STICK_DEAD))) ** 2.0


class InputMapper:
    """Bottom-screen touch = absolute pointer on the 3DS monitor (drag works).
    Circle pad = relative mouse over the whole PC; A = left button (hold to drag);
    C-stick (New 3DS) = smooth scroll."""

    def __init__(self, mon, cursor_speed="medium"):
        self.mon = mon
        self.down = False
        self.speed = CURSOR_SPEEDS.get(cursor_speed, 1.0)
        self.has_held = False   # the 3DS app reports held buttons (newer app): A press/release
        self.a_down = False
        self._t = 0.0
        self._fx = self._fy = self._scroll = 0.0

    def stick(self, x, y, cx, cy):
        now = time.perf_counter()
        dt = min(0.05, now - self._t) if self._t else 1 / 60
        self._t = now if (x or y or cx or cy) else 0.0
        if not (x or y):
            self._fx = self._fy = 0.0
        elif not self.down:   # a finger on the touchscreen wins
            mag = math.hypot(x, y)
            v = self.speed * CURSOR_PX_S * _stick_amount(mag) * dt
            self._fx += x / mag * v
            self._fy -= y / mag * v   # stick up = screen up
            ix, iy = int(self._fx), int(self._fy)
            if ix or iy:
                self._fx -= ix
                self._fy -= iy
                mouse_rel(ix, iy)
        if not cy:
            self._scroll = 0.0
        else:
            self._scroll += math.copysign(_stick_amount(cy), cy) * SCROLL_NOTCH_S * 120 * dt
            u = int(self._scroll / 30) * 30   # quarter-notch steps
            if u:
                self._scroll -= u
                wheel_units(u)

    def held(self, mask):
        self.has_held = True
        a = bool(mask & KEY_A)
        if a != self.a_down:
            self.a_down = a
            if a:
                mouse_button(MOUSEEVENTF_LEFTDOWN, 0)
            else:
                mouse_button(0, MOUSEEVENTF_LEFTUP)

    def _map(self, x, y):
        m = self.mon
        x = min(max(x, 0), TOUCH_W - 1)
        y = min(max(y, 0), TOUCH_H - 1)
        return (m["left"] + x * m["width"] // TOUCH_W,
                m["top"] + y * m["height"] // TOUCH_H)

    def touch(self, state, x, y):
        px, py = self._map(x, y)
        if state and not self.down:
            mouse_move(px, py, MOUSEEVENTF_LEFTDOWN)
            self.down = True
        elif state:
            mouse_move(px, py)
        elif self.down:
            mouse_move(px, py, MOUSEEVENTF_LEFTUP)
            self.down = False

    def buttons(self, kdown):
        if kdown & KEY_A and not self.has_held:  # older 3DS app: click on press
            mouse_button(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
        if kdown & KEY_L: mouse_button(MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
        if kdown & KEY_B: tap_key(VK_BROWSER_BACK, True)
        if kdown & KEY_X: tap_key(VK_F)
        if kdown & KEY_Y: tap_key(VK_MEDIA_PLAY_PAUSE, True)
        if kdown & KEY_DUP: wheel(1)
        if kdown & KEY_DDOWN: wheel(-1)
        if kdown & KEY_DLEFT: tap_key(VK_LEFT, True)
        if kdown & KEY_DRIGHT: tap_key(VK_RIGHT, True)
        if kdown & KEY_SELECT: pull_foreground_window(self.mon)

    def release(self):
        if self.down or self.a_down:
            mouse_button(0, MOUSEEVENTF_LEFTUP)
            self.down = self.a_down = False


# --------------------------------------------------------------------------
# Capture sources
# --------------------------------------------------------------------------
def _mss():
    import mss
    return mss.MSS() if hasattr(mss, "MSS") else mss.mss()


class MssSource:
    """GDI capture. Works everywhere, but slow on some setups."""
    name = "mss"
    poll_s = None  # no change notification: grab once per frame period
    new = True

    def __init__(self, mon):
        self.sct = _mss()
        self.mon = mon

    def grab(self):
        img = np.asarray(self.sct.grab(self.mon))  # BGRA
        return img[:, :, :3]

    def close(self):
        try:
            self.sct.close()
        except Exception:
            pass


class DxcamSource:
    """DXGI Desktop Duplication (what OBS/Sunshine use). grab() is cheap when
    nothing changed: dxcam returns None and we reuse the last frame."""
    name = "dxcam"
    poll_s = 0.002  # cheap to ask "anything new?", so ask often: lower latency

    def __init__(self, mon):
        import re
        import dxcam
        _dxcam_refresh(dxcam)
        info = dxcam.output_info()
        hits = [(int(d), int(o)) for d, o, w, h in
                re.findall(r"Device\[(\d+)\] Output\[(\d+)\]: Res:\((\d+), (\d+)\)", info)
                if int(w) == mon["width"] and int(h) == mon["height"]]
        if not hits:
            raise RuntimeError(f"dxcam sees no {mon['width']}x{mon['height']} output:\n{info}")
        d, o = hits[0]
        self.d, self.o, self.mon = d, o, mon
        self.cam = dxcam.create(device_idx=d, output_idx=o, output_color="BGR")
        self.last = None
        t0 = time.time()
        while self.last is None and time.time() - t0 < 3:
            self.last = self.cam.grab()
            time.sleep(0.02)
        if self.last is None:
            # Static desktop: duplication only reports changes. Start black;
            # the first change (or cursor overlay) fills it in.
            self.last = np.zeros((mon["height"], mon["width"], 3), np.uint8)
        self.new = True
        log(f"dxcam: device {d} output {o}")

    def grab(self):
        try:
            f = self.cam.grab()
        except Exception as e:
            # Windows took the desktop away (UAC prompt, lock screen, display
            # change, full-screen game: "access lost"). The camera never comes
            # back by itself, so rebuild it; keep showing the last frame meanwhile.
            self.errors = getattr(self, "errors", 0) + 1
            if self.errors == 1:
                log(f"dxcam: capture lost ({e.__class__.__name__}); rebuilding it")
            self.new = False
            time.sleep(0.2)
            if self.errors % 3 == 0:
                self._rebuild()
            return self.last
        if getattr(self, "errors", 0):
            log(f"dxcam: capture back after {self.errors} failed grabs")
            self.errors = 0
        self.new = f is not None
        if self.new:
            self.last = f
        return self.last

    def _rebuild(self):
        import dxcam
        try:
            self.cam.release()
        except Exception:
            pass
        try:
            _dxcam_refresh(dxcam)
            self.cam = dxcam.create(device_idx=self.d, output_idx=self.o, output_color="BGR")
        except Exception as e:
            if self.errors >= 15:  # ~3 s of failing: use the slower but sturdier GDI capture
                log(f"dxcam: can't rebuild ({e.__class__.__name__}: {e}); switching to GDI capture (mss)")
                self.fallback = MssSource(self.mon)
                self.grab = self._grab_fallback

    def _grab_fallback(self):
        # the send loop still polls at dxcam's rate (every 2 ms); GDI capture is
        # too slow for that, so grab at most 60 times a second
        now = time.perf_counter()
        if now - getattr(self, "_fb_t", 0) < 1 / 60:
            self.new = False
            return self.last
        self._fb_t = now
        self.last = self.fallback.grab()
        self.new = True
        return self.last

    def close(self):
        try:
            self.cam.release()
        except Exception:
            pass
        if getattr(self, "fallback", None):
            self.fallback.close()


def _dxcam_refresh(dxcam):
    """dxcam lists monitors once, at import. The virtual display may have been
    switched on since, so rebuild its (private) factory. Written against
    dxcam 0.3.0 (pinned in requirements.txt); any failure falls back to mss."""
    fac = dxcam.__dict__["__factory"]
    fac.clean_up()
    cls = type(fac)
    type(cls)._instances.pop(cls, None)  # Singleton metaclass cache
    dxcam.__dict__["__factory"] = cls()


def make_source(kind, mon):
    if IS_LINUX:
        return LD.PortalSource(mon)
    if kind in ("auto", "dxcam"):
        try:
            return DxcamSource(mon)
        except Exception as e:
            if kind == "dxcam":
                raise
            log(f"dxcam unavailable ({e.__class__.__name__}: {e}); falling back to mss")
    return MssSource(mon)


def cursor_sprite(black, white):
    """From the cursor drawn on black and on white, recover what Windows does
    per pixel: premultiplied color + alpha, plus pixels that invert the screen
    (the text I-beam and some resize cursors use XOR)."""
    b = black.astype(np.float32)
    w = white.astype(np.float32)
    diff = (w - b).mean(axis=2)                 # 255 = transparent, 0 = opaque
    invert = diff < -128                        # white on black, black on white
    alpha = np.clip(255.0 - diff, 0, 255) / 255.0
    alpha[invert] = 0.0
    pre = b.copy()                              # on black, color * alpha
    pre[invert] = 0.0
    return pre, alpha, invert.astype(np.float32)


def _fallback_arrow():
    """Classic arrow at normal desktop cursor size (32x32), as black/white renders."""
    pts = np.array([(0, 0), (0, 26), (6, 20), (12, 31), (16, 29), (10, 18), (19, 18)], np.int32)
    black = np.zeros((32, 32, 3), np.uint8)
    cv2.fillPoly(black, [pts], (255, 255, 255), cv2.LINE_AA)
    cv2.polylines(black, [pts], True, (0, 0, 0), 2, cv2.LINE_AA)
    mask = np.zeros((32, 32), np.uint8)
    cv2.fillPoly(mask, [pts], 255, cv2.LINE_AA)
    cv2.polylines(mask, [pts], True, 255, 2, cv2.LINE_AA)
    white = black.copy()
    white[mask == 0] = 255
    return black, white, (0, 0)


class CursorOverlay:
    """Desktop capture never includes the mouse. Draw Windows' own cursor image
    (cached per cursor handle) at its position, scaled like the rest of the frame."""

    def __init__(self, mon):
        self.mon = mon
        self.cache = {}
        self.warned = False

    IDLE_HIDE = 3.0  # seconds still before the cursor hides over full-screen video

    def state(self):
        """Hashable cursor state; when it changes, the frame must be resent."""
        st = cursor_state()
        if st is None:
            return None
        (x, y), h = st
        if not h:  # the app under it hides the cursor (e.g. a playing video)
            return None
        m = self.mon
        if not (m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]):
            return None
        now = time.monotonic()
        if (x, y) != getattr(self, "_last_pos", None):
            self._last_pos, self._moved_at = (x, y), now
        elif now - self._moved_at > self.IDLE_HIDE and fullscreen_window_on(m):
            return None
        return st

    def _sprite(self, hcur, fx, fy):
        key = (hcur, fx, fy)
        if key not in self.cache:
            try:
                black, white, hot = render_cursor(hcur)
            except Exception as e:
                if not self.warned:
                    log(f"cursor image unavailable ({e}); using a plain arrow")
                    self.warned = True
                black, white, hot = _fallback_arrow()
            pre, alpha, inv = cursor_sprite(black, white)
            h, w = alpha.shape
            sw, sh = max(1, round(w * fx)), max(1, round(h * fy))
            pre = cv2.resize(pre, (sw, sh), interpolation=cv2.INTER_AREA)
            alpha = cv2.resize(alpha, (sw, sh), interpolation=cv2.INTER_AREA)[:, :, None]
            # XOR lines are often 1 px; averaging them while shrinking would turn
            # "invert" into flat grey, so keep any pixel that was mostly inverting
            inv = (cv2.resize(inv, (sw, sh), interpolation=cv2.INTER_AREA) >= 0.25)
            inv = inv.astype(np.float32)[:, :, None]
            self.cache[key] = (pre, alpha, inv, hot[0] * fx, hot[1] * fy)
        return self.cache[key]

    def draw(self, small, st):
        if st is None:
            return
        (x, y), hcur = st
        h, w = small.shape[:2]
        fx, fy = w / self.mon["width"], h / self.mon["height"]
        pre, alpha, inv, hx, hy = self._sprite(hcur, fx, fy)
        ch, cw = alpha.shape[:2]
        x0 = int(np.floor((x - self.mon["left"]) * fx - hx))
        y0 = int(np.floor((y - self.mon["top"]) * fy - hy))
        # clip the sprite to the frame
        sx0, sy0 = max(0, -x0), max(0, -y0)
        sx1, sy1 = min(cw, w - x0), min(ch, h - y0)
        if sx1 <= sx0 or sy1 <= sy0:
            return
        roi = small[y0 + sy0:y0 + sy1, x0 + sx0:x0 + sx1].astype(np.float32)
        a = alpha[sy0:sy1, sx0:sx1]
        v = inv[sy0:sy1, sx0:sx1]
        roi = roi * (1.0 - a) + pre[sy0:sy1, sx0:sx1]
        roi = roi * (1.0 - v) + (255.0 - roi) * v
        small[y0 + sy0:y0 + sy1, x0 + sx0:x0 + sx1] = np.clip(roi + 0.5, 0, 255).astype(np.uint8)


class TestPatternSource:
    """Moving pattern + counter, for testing without Windows / a display."""
    name = "test-pattern"
    poll_s = None
    new = True

    def __init__(self, mon):
        self.w, self.h = mon["width"], mon["height"]
        self.n = 0
        yy, xx = np.mgrid[0:self.h, 0:self.w]
        self.base = np.dstack([(xx * 255 // self.w), (yy * 255 // self.h),
                               np.full_like(xx, 96)]).astype(np.uint8)

    def close(self):
        pass

    def grab(self):
        self.n += 1
        img = self.base.copy()
        x = (self.n * 8) % self.w
        cv2.rectangle(img, (x, 40), (x + 60, 100), (255, 255, 255), -1)
        cv2.putText(img, f"frame {self.n}", (20, self.h - 30), cv2.FONT_HERSHEY_SIMPLEX,
                    1.5, (0, 0, 0), 3, cv2.LINE_AA)
        return img


def find_monitor(cfg, quiet=False):
    """The monitor to stream: by number if cfg['monitor'], else the first one
    whose size matches cfg width x height. Raises RuntimeError if none."""
    if cfg.get("test_pattern"):
        return {"left": 0, "top": 0, "width": cfg["width"], "height": cfg["height"]}
    if IS_LINUX:
        return LD.monitor()  # the portal's virtual screen, shown as 800x480
    with _mss() as s:  # unclosed, each look leaks 2 of the 10,000 drawing handles Windows allows
        mons = s.monitors[1:]
    if not quiet:
        log("Monitors seen by Windows: " + ", ".join(
            f"[{i}] {m['width']}x{m['height']} at ({m['left']},{m['top']})"
            for i, m in enumerate(mons, 1)))
    if cfg.get("monitor"):
        if not 1 <= cfg["monitor"] <= len(mons):
            raise RuntimeError(f"monitor {cfg['monitor']} doesn't exist")
        return mons[cfg["monitor"] - 1]
    hits = [m for m in mons if m["width"] == cfg["width"] and m["height"] == cfg["height"]]
    if not hits:
        raise RuntimeError(f"no {cfg['width']}x{cfg['height']} display (is the virtual display on "
                           f"and set to that resolution?)")
    return hits[0]


def wait_for_monitor(cfg, timeout, cancelled=lambda: False, extend=None):
    """extend: called if the screen isn't there after 3 s, until it works once."""
    t0 = time.time()
    while True:
        if cancelled():
            raise ConnectionError("cancelled while connecting")
        try:
            return find_monitor(cfg, quiet=True)
        except RuntimeError:
            if time.time() - t0 > timeout:
                raise
            if extend and time.time() - t0 > 3 and extend():
                log("the 3DS screen wasn't in use: chose Extend in Windows")
                extend = None
            time.sleep(0.25)


# --------------------------------------------------------------------------
# Encoder
# --------------------------------------------------------------------------
def split_annexb(data):
    """Yield NAL units (without start code) from an Annex-B byte string."""
    i, n, starts = 0, len(data), []
    while True:
        j = data.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        starts.append(j + 3)
        i = j + 3
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else n
        nal = data[s:e]
        # a 4-byte start code leaves one trailing zero on the previous NAL
        if k + 1 < len(starts) and nal.endswith(b"\x00"):
            nal = nal[:-1]
        if nal:
            yield nal


class Encoder:
    def __init__(self, width, height, fps, kbps, which):
        self.fps = fps
        self.n = 0
        self.ctx = None
        order = [which] if which != "auto" else ["h264_nvenc", "libx264"]
        last_err = None
        for name in order:
            try:
                self.ctx = self._open(name, width, height, fps, kbps)
                self.name = name
                break
            except Exception as e:  # nvenc missing / no NVIDIA driver, etc.
                last_err = e
                log(f"encoder {name} unavailable: {e}")
        if self.ctx is None:
            raise RuntimeError(f"no usable H.264 encoder: {last_err}")
        log(f"encoder: {self.name} {width}x{height} @ {fps} fps, {kbps} kbps")

    @staticmethod
    def _open(name, w, h, fps, kbps):
        ctx = av.CodecContext.create(name, "w")
        ctx.width, ctx.height = w, h
        ctx.pix_fmt = "yuv420p"
        ctx.time_base = Fraction(1, fps)
        ctx.framerate = Fraction(fps, 1)
        ctx.bit_rate = kbps * 1000
        ctx.gop_size = fps * 4
        ctx.max_b_frames = 0
        vbv = max(kbps // 2, 64)  # ~0.5 s buffer: caps bursts on Wi-Fi
        if name == "libx264":
            ctx.options = {
                # superfast at 1500 kbps looks like ultrafast at 2500 in fast motion, for ~0.3 ms
                "preset": "superfast", "tune": "zerolatency", "profile": "baseline",
                "forced-idr": "1",
                "x264-params": (f"keyint={fps * 4}:min-keyint={fps * 4}:scenecut=0:bframes=0:"
                                # exactly one slice per frame: the 3DS renders on each
                                # completed slice, so sliced threads would show half-frames
                                f"ref=1:repeat-headers=1:threads=1:sliced-threads=0:slices=1:aud=0"),
                # not in x264-params: there, x264 ignores later bit_rate changes
                "bufsize": f"{vbv}k", "maxrate": f"{kbps}k",
            }
        else:  # h264_nvenc
            ctx.options = {
                "preset": "p1", "tune": "ll", "profile": "baseline", "zerolatency": "1",
                "rc": "cbr", "forced-idr": "1", "bf": "0", "delay": "0",
                "bufsize": f"{vbv}k", "maxrate": f"{kbps}k",
            }
        ctx.open()
        return ctx

    def encode(self, rgb_rotated, force_idr):
        frame = av.VideoFrame.from_ndarray(rgb_rotated, format="bgr24")
        frame.pts = self.n
        self.n += 1
        if force_idr:
            frame.pict_type = av.video.frame.PictureType.I
        out = []
        for pkt in self.ctx.encode(frame):
            out.extend(split_annexb(bytes(pkt)))
        return out


class Quality:
    """Lowers the bitrate, then the frame rate, while the 3DS can't keep up."""
    STEPS = [(1.0, 1.0), (0.65, 1.0), (0.4, 1.0), (0.4, 0.5)]  # share of (bitrate, fps)

    LATE = (0.06, 0.06, 0.12, 0)  # seconds, for each step down; half speed needs a really slow link

    def __init__(self):
        self.level = self.bad = self.good = 0
        self.wait = 5           # clean seconds before trying a step up
        self.raised = False

    def second(self, sent, skipped, lag=1.0):
        """Call once a second. True if the level changed. One bad second is just
        a Wi-Fi hiccup; two in a row (over a fifth of the pictures skipped) count.
        lag: the middle picture's. Low means the link keeps up and single packets got
        lost: a lower quality doesn't help that, and half speed looks choppy."""
        old = self.level
        if lag > self.LATE[self.level] and skipped > 2 and skipped * 5 > sent + skipped:
            self.bad, self.good = self.bad + 1, 0
            if self.bad >= 2 and self.level < len(self.STEPS) - 1:
                self.level, self.bad = self.level + 1, 0
                if self.raised:  # the last step up was too much: wait longer next time
                    self.wait, self.raised = min(self.wait * 2, 60), False
        else:
            self.bad, self.good = 0, self.good + 1
            if self.level and self.good >= self.wait:
                self.level, self.good, self.raised = self.level - 1, 0, True
            elif self.good >= 60:
                self.wait, self.raised = 5, False
        return self.level != old


class Mpeg1Encoder:
    """For the original 3DS / 2DS (no hardware H.264 decoder): MPEG-1, which it
    can decode in software. One packet per picture, no B-frames, a sequence
    header on every keyframe so the 3DS can (re)start at any keyframe."""
    raw = True  # packets go out as-is (no H.264 NAL splitting)

    def __init__(self, width, height, fps, kbps):
        self.n = 0
        ctx = av.CodecContext.create("mpeg1video", "w")
        ctx.width, ctx.height = width, height
        ctx.pix_fmt = "yuv420p"
        # MPEG-1 allows only a few frame rates; the label doesn't matter (the 3DS
        # shows frames as they arrive and the host paces sending), so use 25.
        ctx.time_base = Fraction(1, 25)
        ctx.framerate = Fraction(25, 1)
        ctx.bit_rate = kbps * 1000
        ctx.gop_size = fps * 10  # keyframes are big (lag spikes on the slow Wi-Fi); the 3DS asks for one after errors
        ctx.max_b_frames = 0
        ctx.options = {"maxrate": f"{kbps * 2}k", "bufsize": f"{kbps}k"}
        ctx.thread_count = 1  # frame threading would hold back another frame
        from collections import deque
        self._flags = deque()  # show/hide flag of each frame still inside the encoder
        ctx.open()
        self.ctx = ctx
        self.name = "mpeg1video"
        log(f"encoder: mpeg1video (original 3DS) {width}x{height} @ {fps} fps, {kbps} kbps")

    def encode(self, rgb_rotated, force_idr):
        """-> [(show, packet), ...]. FFmpeg's MPEG-1 encoder always holds one frame
        back. To get this frame out now, feed it a second time: the real frame
        comes out, and the copy (an almost-empty "nothing changed" picture) comes
        out next time. The 3DS decodes copies to stay in step but doesn't draw them."""
        out = []
        for show in (True, False):
            frame = av.VideoFrame.from_ndarray(rgb_rotated, format="bgr24")
            frame.pts = self.n
            self.n += 1
            if show and force_idr:
                frame.pict_type = av.video.frame.PictureType.I
            self._flags.append(show)
            for pkt in self.ctx.encode(frame):
                # the 3DS's decoder drops the end of a picture that has under 23 bits left to read
                out.append((self._flags.popleft(), bytes(pkt) + b"\0\0\0"))
        return out


# --------------------------------------------------------------------------
# Networking
# --------------------------------------------------------------------------
def pack(t, payload=b""):
    return struct.pack("<IB", len(payload) + 1, t) + payload


def beacon_loop(port, stop):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    msg = BEACON_MAGIC + struct.pack("<H", port)
    failing = False
    while not stop.is_set():
        try:
            s.sendto(msg, ("255.255.255.255", BEACON_PORT))
            failing = False
        except OSError as e:
            if not failing:  # once, not every second while the PC is offline
                log("beacon send failed (no network?):", e)
            failing = True
        stop.wait(1.0)
    s.close()


def tcp_resends(sock):
    """(bytes sent again, times Windows waited out its slow timer) on this connection, or None."""
    if not IS_WIN:
        return None
    ver, info, got = wintypes.DWORD(0), (ctypes.c_uint32 * 64)(), wintypes.DWORD()
    r = ctypes.windll.ws2_32.WSAIoctl(ctypes.c_size_t(sock.fileno()), 0xD8000027, ctypes.byref(ver), 4,  # SIO_TCP_INFO
                                      info, ctypes.sizeof(info), ctypes.byref(got), None, None)
    return (info[17], info[20]) if r == 0 else None  # TCP_INFO_v0: BytesRetrans, TimeoutEpisodes


def recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("client closed")
        buf += chunk
    return buf


def recv_packet(sock):
    ln, t = struct.unpack("<IB", recv_exact(sock, 5))
    if ln < 1 or ln > 4096:
        raise ConnectionError(f"bad packet length {ln}")
    return t, recv_exact(sock, ln - 1)


def send_packet(sock, t, payload=b""):
    sock.sendall(pack(t, payload))


class Connecting:
    """A 3DS that logged in but isn't streaming yet. kill() and done work like Session's."""
    def __init__(self):
        self.killed = False
        self.done = threading.Event()

    def kill(self):
        self.killed = True


class Session:
    def __init__(self, sock, addr, cfg, mon, deck_cfg, server=None):
        self.sock, self.addr, self.cfg, self.mon = sock, addr, cfg, mon
        self.alive = True
        self.idr_requested = threading.Event()
        self.idr_requested.set()  # first frame is always IDR
        self.input = InputMapper(mon, cfg.get("cursor_speed", "medium"))
        self.send_lock = threading.Lock()
        # latency: frame number -> perf_counter() when its slice was sent.
        # The 3DS acks each slice after showing it (or failing to).
        self.sent_at = {}
        self.lat_lock = threading.Lock()
        self.latencies = []
        self.recent = []        # the same, for the last second
        self.mode = "touchpad"  # bottom screen: touchpad or deck
        self.deck = None
        self.server = server
        self.done = threading.Event()        # set once this session has fully cleaned up
        self.last_rx = time.monotonic()      # last time the 3DS said anything
        self.status = None                   # 3DS battery / Wi-Fi
        self.services = None
        self.deck_dirty = threading.Event()
        if deck_cfg:
            from deck import Deck
            self.services = DeckServices(server, mon, self) if server else None
            self.deck = Deck(deck_cfg, self.services,
                             save=self.save_colors,
                             on_change=self.deck_dirty.set)
        mem = server.recall() if server else {}
        self.start_mode = mem.get("mode") or cfg["start_bottom"]
        if self.deck:
            if mem.get("page") in deck_cfg["pages"]:
                self.deck.page = mem["page"]
            if mem.get("screen_mode") in ("auto", "3ds", "main"):
                self.deck.screen_mode = mem["screen_mode"]
                self.services.screen_mode = mem["screen_mode"]

    def save_colors(self, deck_cfg):
        from deck import save_theme
        try:
            save_theme(self.cfg["deck_path"], deck_cfg["theme"])
        except Exception as e:  # e.g. a typo in a hand-edited deck.json: leave that file alone
            log(f"deck: colours not saved: {e}")

    def send(self, data):
        with self.send_lock:
            self.sock.sendall(data)

    def kill(self):
        """End this session now (also unblocks any stuck send/recv)."""
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def watchdog(self):
        """The 3DS acknowledges every frame (at least one a second even when the
        screen is still). Silence means it slept, closed or lost Wi-Fi.
        Also follows our screen when Windows or the user moves it: pointer, touch and
        browser windows need its position (self.mon is shared with all of them)."""
        limit = self.cfg["silence_timeout"]
        while self.alive:
            time.sleep(1)
            if time.monotonic() - self.last_rx > limit:
                log(f"the 3DS went quiet for {limit} s (asleep or out of range); dropping it")
                self.kill()
            if IS_WIN and not self.cfg.get("test_pattern"):
                try:
                    new = find_monitor(self.cfg, quiet=True)
                except Exception:  # gone for a moment while Windows rearranges the screens
                    continue
                if (new["left"], new["top"]) != (self.mon["left"], self.mon["top"]):
                    self.mon.update(left=new["left"], top=new["top"])
                    log(f"the 3DS screen moved to ({new['left']},{new['top']})")

    def click(self):
        if self.cfg["click_sound"]:
            try:
                self.send(pack(T_SOUND, b"\x01"))
            except OSError:
                pass

    # --- bottom screen ------------------------------------------------------
    def set_mode(self, mode):
        if mode == "deck" and not self.deck:
            return
        self.input.release()
        self.mode = mode
        if mode == "deck":
            self.deck.pressed = None
            self.deck_dirty.set()  # the pusher thread draws and sends it
        else:
            self.send(pack(T_BOTTOM_CONSOLE))

    def deck_pusher(self):
        """Draws the deck off the input thread, at most ~20 times a second, and
        checks the live tiles (now playing, volume, site icons) once a second."""
        if self.server:
            self.server.deck_listeners.add(self.deck_dirty.set)
        try:
            while self.alive:
                if not self.deck_dirty.wait(1.0):
                    if self.mode == "deck":
                        self.deck.refresh()  # sets deck_dirty if something changed
                    continue
                self.deck_dirty.clear()
                if self.mode != "deck":
                    continue
                try:
                    img = self.deck.render()
                except Exception as e:
                    log(f"deck: drawing failed: {e.__class__.__name__}: {e}")
                    time.sleep(1)
                    continue
                self.send(pack(T_BOTTOM_IMAGE, b"\x01" + img))
                time.sleep(0.05)
        except (ConnectionError, OSError):
            pass
        finally:
            if self.server:
                self.server.deck_listeners.discard(self.deck_dirty.set)

    def on_touch(self, st, x, y):
        if self.mode == "deck":
            self.deck.touch(st, x, y)
        else:
            self.input.touch(st, x, y)

    def on_buttons(self, kdown):
        if kdown & KEY_R:
            self.set_mode("touchpad" if self.mode == "deck" else "deck")
        if kdown & KEY_Y and self.services:  # play/pause the browser video, like the deck
            self.services.run("media:playpause")
            kdown &= ~KEY_Y
        self.input.buttons(kdown & ~KEY_R)

    def has_room(self, limit):
        """Latency control: at most `limit` frames on their way to the 3DS. When
        Wi-Fi or the 3DS falls behind, skip to the newest picture instead of
        queueing old ones (a queue is what made the lag climb to 1-1.5 s).
        Frames unacked for over 0.3 s stop counting, so after a lost packet we
        keep sending, which also makes TCP resend quickly (was 1 s: ~1 s freezes).
        At most 2 * limit in any second, or a very slow link builds up lag again.
        They stay in sent_at for 5 s so the log still measures real lag."""
        now = time.perf_counter()
        with self.lat_lock:
            for k in [k for k, t in self.sent_at.items() if now - t > 5.0]:
                del self.sent_at[k]
            ages = [now - t for t in self.sent_at.values()]
        return sum(a <= 0.3 for a in ages) < limit and sum(a <= 1.0 for a in ages) < 2 * limit

    def on_ack(self, n):
        now = time.perf_counter()
        with self.lat_lock:
            t = self.sent_at.pop(n, None)
            for k in [k for k in self.sent_at if k < n]:  # anything older is settled
                del self.sent_at[k]
            if t is not None:
                self.latencies.append(now - t)
                self.recent.append(now - t)

    def reader(self):
        try:
            while self.alive:
                ln, t = struct.unpack("<IB", recv_exact(self.sock, 5))
                if ln < 1 or ln > 4096:
                    raise ConnectionError(f"bad packet length {ln}")
                p = recv_exact(self.sock, ln - 1)
                self.last_rx = time.monotonic()
                if t == T_STATUS and len(p) >= 3:
                    self.status = {"battery": p[0], "charging": bool(p[1]), "wifi": p[2]}
                    if self.server:
                        self.server.device_status = self.status
                        self.server.on_device(self.status)
                    if self.deck:
                        self.deck_dirty.set()
                elif t == T_TOUCH and len(p) >= 5:
                    self.on_touch(*struct.unpack("<BHH", p[:5]))
                elif t == T_BUTTONS and len(p) >= 4:
                    self.on_buttons(struct.unpack("<I", p[:4])[0])
                elif t == T_HELD and len(p) >= 4:
                    self.input.held(struct.unpack("<I", p[:4])[0])
                elif t == T_STICK and len(p) >= 8:
                    self.input.stick(*struct.unpack("<hhhh", p[:8]))
                elif t == T_IDR_REQ:
                    self.idr_requested.set()
                elif t == T_ACK and len(p) >= 4:
                    self.on_ack(struct.unpack("<I", p[:4])[0])
        except (ConnectionError, OSError) as e:
            if self.alive:
                log("client input ended:", e)
        finally:
            self.alive = False
            self.input.release()

    def run(self, source):
        c = self.cfg
        if getattr(self, "old3ds", False):
            # original 3DS: software MPEG-1, 400x240, at most 20 fps
            out_w = 400
            c = {**c, "fps": min(c["fps"], 20), "wide": False}
            enc = Mpeg1Encoder(240, out_w, c["fps"], max(c["bitrate"], 1000))
            log("this is an original 3DS: software video mode (MPEG-1, up to 20 fps)")
        else:
            out_w = 800 if c["wide"] else 400
            enc = Encoder(240, out_w, c["fps"], c["bitrate"], c["encoder"])  # rotated: 240 wide
        self.send(pack(T_HELLO, struct.pack("<HHBB", out_w, 240, 1 if c["wide"] else 0, PROTO_VERSION)))
        self.send(pack(T_CONFIG, struct.pack("<H", int(c["backlight_timeout"]))))
        self.send(pack(T_FPS, bytes([min(c["fps"], 255)])))
        threading.Thread(target=self.reader, daemon=True).start()
        threading.Thread(target=self.watchdog, daemon=True).start()
        if self.deck:
            threading.Thread(target=self.deck_pusher, daemon=True).start()
        if self.start_mode == "deck":
            self.set_mode("deck")
        cursor = CursorOverlay(self.mon) if c["cursor"] else None

        # never send faster than fps (5% slack so timer jitter doesn't skip ticks)
        min_gap = 0.95 / c["fps"]
        poll = source.poll_s or 1.0 / c["fps"]      # how often to look for changes
        prev = None
        pending = True                              # something changed since the last send
        last_cur = None
        last_send = 0.0
        slices_sent = 0
        max_inflight = max(2, c["fps"] // 20)       # 60 fps: 3 frames (~50 ms), 30 fps: 2
        held = 0                                    # pictures never sent because the 3DS was behind
        last_fill, fills = 0.0, 0
        resends = tcp_resends(self.sock)
        blocked = False                             # the pending picture is waiting for the 3DS
        # the original 3DS's encoder can't change bitrate while running
        quality = None if getattr(enc, "raw", False) else Quality()
        q_t, q_frames, q_held = time.perf_counter(), 0, 0
        stats_t = time.perf_counter()
        stats_frames = stats_bytes = stats_polls = 0
        ms = {"grab": 0.0, "scale": 0.0, "encode": 0.0, "send": 0.0}  # summed per 5 s window
        while self.alive:
            t0 = time.perf_counter()
            img = source.grab()
            t1 = time.perf_counter()
            ms["grab"] += t1 - t0
            stats_polls += 1
            cur = cursor.state() if cursor else None
            if source.new and blocked:              # replaces a picture that was still waiting
                held += 1
                q_held += 1
            if source.new or cur != last_cur:
                pending = True
            force = self.idr_requested.is_set()
            keepalive = t1 - last_send >= 1.0
            ready = (pending or force or keepalive) and t1 - last_send >= min_gap
            if ready and not force and not self.has_room(max_inflight):
                ready = False
                blocked = pending
                # Waiting on a late picture: probably a lost packet. The 3DS only reports a gap when
                # something arrives after it, and without that Windows waits 0.3 s to resend.
                if fills < 5 and t1 - last_send > 0.04 and t1 - last_fill > 0.01:
                    last_fill, fills = t1, fills + 1
                    self.send(pack(T_FILL))
            if ready:
                blocked, fills = False, 0
                small = cv2.resize(img, (out_w, 240), interpolation=cv2.INTER_AREA)
                if cursor:
                    cursor.draw(small, cur)
                t2 = time.perf_counter()
                ms["scale"] += t2 - t1
                pending, last_cur = False, cur
                if force or keepalive or prev is None or not np.array_equal(small, prev):
                    prev = small
                    rot = np.ascontiguousarray(cv2.rotate(small, cv2.ROTATE_90_CLOCKWISE))
                    if force:
                        self.idr_requested.clear()
                    nals = enc.encode(rot, force)
                    t3 = time.perf_counter()
                    if getattr(enc, "raw", False):  # original 3DS: MPEG-1 pictures
                        for show, pic in nals:
                            if show:  # the 3DS acks only the pictures it draws
                                slices_sent += 1
                                with self.lat_lock:
                                    self.sent_at[slices_sent] = time.perf_counter()
                            data = (b"\x01" if show else b"\x00") + pic
                            self.send(pack(T_NAL, data))
                            stats_bytes += len(data)
                        nals = [n for n in nals if n[0]]
                    for nal in ([] if getattr(enc, "raw", False) else nals):
                        t = nal[0] & 0x1F
                        if t in (6, 9):  # SEI, AUD: not needed by the decoder
                            continue
                        if t in (1, 5):  # a picture slice: one per frame
                            slices_sent += 1
                            with self.lat_lock:
                                self.sent_at[slices_sent] = time.perf_counter()
                        data = b"\x00\x00\x01" + nal
                        self.send(pack(T_NAL, data))
                        stats_bytes += len(data)
                    t4 = time.perf_counter()
                    ms["encode"] += t3 - t2
                    ms["send"] += t4 - t3
                    if nals:
                        stats_frames += 1
                        q_frames += 1
                        last_send = t1
            now = time.perf_counter()
            if quality and now - q_t >= 1:
                with self.lat_lock:
                    recent, self.recent = sorted(self.recent), []
                if quality.second(q_frames, q_held, recent[len(recent) // 2] if recent else 1.0):
                    rate, speed = quality.STEPS[quality.level]
                    enc.ctx.bit_rate = int(c["bitrate"] * rate) * 1000
                    min_gap = 0.95 / (c["fps"] * speed)
                    self.send(pack(T_FPS, bytes([min(int(c["fps"] * speed), 255)])))
                    log(f"quality: {c['bitrate'] * rate:.0f} kbps, up to {c['fps'] * speed:.0f} fps")
                q_t, q_frames, q_held = now, 0, 0
            if now - stats_t >= 5:
                dt = now - stats_t
                with self.lat_lock:
                    lat, self.latencies = self.latencies, []
                per = lambda k, n: f"{ms[k] * 1000 / max(n, 1):4.1f}"
                lat_s = (f" | 3DS shown+ack: avg {1000 * sum(lat) / len(lat):3.0f} ms, "
                         f"max {1000 * max(lat):3.0f} ms" if lat else "")
                was, resends = resends, tcp_resends(self.sock)
                again = resends and was and (resends[0] - was[0], resends[1] - was[1])
                log(f"{stats_frames / dt:5.1f} fps sent, {stats_bytes * 8 / dt / 1000:5.0f} kbps | "
                    f"ms: grab {per('grab', stats_polls)} scale {per('scale', stats_frames)} "
                    f"encode {per('encode', stats_frames)} send {per('send', stats_frames)}{lat_s}"
                    + (f" | skipped {held} (3DS behind)" if held else "")
                    + (f" | resent {again[0]} bytes, {again[1]} slow" if again and any(again) else ""))
                stats_t, stats_frames, stats_bytes, stats_polls, held = now, 0, 0, 0, 0
                ms = dict.fromkeys(ms, 0.0)
            delay = poll - (time.perf_counter() - t0)
            if delay > 0:
                time.sleep(delay)


DEFAULTS = {
    "width": 800, "height": 480, "monitor": 0, "wide": False, "fps": 30, "bitrate": 1500,
    "encoder": "libx264", "port": DEFAULT_TCP_PORT, "beacon": True, "test_pattern": False,
    "capture": "auto", "cursor": True, "sndbuf": 16384,
    "vdd": "off",               # virtual display: off (don't touch) | connected | running
    "backlight_timeout": 15,    # seconds idle before the 3DS bottom backlight turns off; 0 = never
    "deck_path": os.path.join(os.path.dirname(os.path.abspath(__file__)), "deck.json"),
    "start_bottom": "touchpad",  # or "deck" (first connection; later ones resume where you left off)
    "require_pairing": True,     # only paired 3DS consoles may connect (PIN once per 3DS)
    "click_sound": True,         # 3DS plays a click on stream-deck presses
    "silence_timeout": 5,        # seconds without a word from the 3DS before dropping it
    "cursor_speed": "medium",    # circle pad mouse: slow | medium | fast
}


class Server:
    """Listens for the 3DS, one session at a time. start()/stop() can be called
    repeatedly (the tray app's Streaming toggle). Settings in self.cfg are read
    at each new connection."""

    def __init__(self, cfg=None, on_status=None, on_pin=None, on_device=None):
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.on_status = on_status or (lambda s: None)
        self.on_pin = on_pin or (lambda pin: None)          # pairing PIN to show (None = done)
        self.on_device = on_device or (lambda st: None)     # 3DS battery/Wi-Fi updates
        self.device_status = None
        self.pairing = pairing.PairingStore(os.path.join(os.path.dirname(self.cfg["deck_path"]),
                                                         "pairing.json"))
        self._sess_lock = threading.Lock()
        self._old3ds = {}  # ip -> True if that 3DS is an original 3DS/2DS
        self._active = None
        self.status = "stopped"
        self._stop = threading.Event()
        self._thread = None
        self._srv = None
        self._vdd_on = None
        self.media = None
        self.icons = None
        self.deck_listeners = set()  # sessions' "redraw the deck" callbacks
        _set_dpi_aware()

    def _fallback_seek(self, delta):
        with self._sess_lock:
            sess = self._active
        if isinstance(sess, Session) and sess.services:
            sess.services.video_keys("l" if delta > 0 else "j")

    def _deck_changed(self):
        for cb in list(self.deck_listeners):
            cb()

    def _set_status(self, s):
        self.status = s
        log(s)
        self.on_status(s)

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def _vdd(self, on):
        if self.cfg["vdd"] == "off" or self.cfg["test_pattern"] or self._vdd_on == on:
            return
        try:
            import vdd
            vdd.set_enabled(on)
            self._vdd_on = on
            log(f"virtual display {'on' if on else 'off'}")
        except Exception as e:
            log(f"virtual display: couldn't turn {'on' if on else 'off'}: {e}")

    def start(self):
        if self.running:
            return
        self._stop.clear()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if not IS_WIN:  # on Windows this lets a second copy share the port; elsewhere it only speeds up restarts
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.cfg["port"]))
        srv.listen(1)
        srv.settimeout(0.5)
        self._srv = srv
        if self.cfg["beacon"]:
            threading.Thread(target=beacon_loop, args=(self.cfg["port"], self._stop),
                             daemon=True).start()
        if self.cfg["vdd"] == "running":
            self._vdd(True)
        elif IS_WIN and self.cfg["vdd"] == "connected":
            import vdd
            if vdd.is_on():  # left on when the PC lost power: windows would get lost on it
                self._vdd(False)
        if IS_LINUX and self.media is None:
            try:
                self.media = LD.MediaService(log, on_change=self._deck_changed)
            except Exception as e:
                log(f"media service unavailable: {e}")
        if IS_WIN and self.media is None:
            try:
                from media import MediaService
                self.media = MediaService(log, on_change=self._deck_changed, fallback_key=media_key,
                                          fallback_seek=self._fallback_seek)
            except Exception as e:
                log(f"media service unavailable: {e}")
        if self.icons is None:
            from browser import IconCache
            self.icons = IconCache(os.path.join(os.path.dirname(self.cfg["deck_path"]), "icons"), log,
                                   on_change=self._deck_changed)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        with self._sess_lock:
            act = self._active
        if act:
            act.kill()
            act.done.wait(5)
        if self._thread:
            self._thread.join(timeout=10)
        if self._srv:
            self._srv.close()
            self._srv = None
        if self.media:
            self.media.stop()
            self.media = None
        self._vdd(False)
        self._set_status("stopped")

    def forget_paired(self):
        """Forget every 3DS, and disconnect the one that's connected."""
        self.pairing.forget_all()
        with self._sess_lock:
            act = self._active
        if act:
            act.kill()

    def _loop(self):
        """Accept connections; each one is handled on its own thread, so a
        3DS that went silent can never block a new connection."""
        self._set_status(f"waiting for the 3DS (TCP {self.cfg['port']})")
        while not self._stop.is_set():
            try:
                sock, addr = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(sock, addr[0]), daemon=True).start()

    def _handle(self, sock, ip):
        try:
            self._handle_inner(sock, ip)
        except Exception:  # never let one bad connection take the server down
            import traceback
            log("connection crashed:\n" + traceback.format_exc())
            try:
                sock.close()
            except OSError:
                pass

    def _authenticate(self, sock, ip):
        """True if this 3DS may connect. Also notes its model (self._old3ds[ip]):
        byte 17 of the hello is 1 on an original 3DS/2DS."""
        def note(t, p):
            if t == pairing.T_AUTH_REQ:
                self._old3ds[ip] = len(p) >= 18 and p[17] == 1
            return t, p
        if not self.cfg["require_pairing"]:
            # Still read the 3DS hello so the protocol stays in step.
            sock.settimeout(15)
            t, _ = note(*recv_packet(sock))
            if t != pairing.T_AUTH_REQ:
                log("note: this 3DS is running an older Pocket Monitor app; please update it")
            if t == pairing.T_AUTH_REQ:
                send_packet(sock, pairing.T_CHALLENGE, b"\x00" * 32 + b"\x02")  # 2 = no check
            return True
        return pairing.handshake(sock, ip, self.pairing, lambda: note(*recv_packet(sock)),
                                 lambda t, p: send_packet(sock, t, p), self.on_pin, log)

    def _handle_inner(self, sock, ip):
        c = self.cfg
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            ok = self._authenticate(sock, ip)
        except (ConnectionError, OSError, struct.error) as e:
            log(f"{ip}: handshake failed: {e}")
            ok = False
        if not ok:
            sock.close()
            return
        sock.settimeout(None)
        # Keep only a little data queued in Windows: if Wi-Fi stalls, sendall()
        # blocks early and the next frame we capture is fresh, instead of the
        # 3DS slowly working through a backlog of old frames.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, c["sndbuf"])
        # A newer connection replaces the current one (e.g. the 3DS woke from
        # sleep and reconnected before the old link was noticed as dead).
        with self._sess_lock:
            old = self._active
            setup = self._active = Connecting()
        if old is not None:
            log("a new connection from the 3DS replaces the old one")
            old.kill()
            old.done.wait(15)
        log("3DS connected from", ip)
        source = sess = None

        def cancelled():  # replaced by a newer connection, streaming switched off, or forgotten
            return setup.killed or self._stop.is_set()
        try:
            if cancelled():
                raise ConnectionError("cancelled while connecting")
            if c["vdd"] == "connected":
                self._vdd(True)
            extend = None
            if IS_WIN and c["vdd"] != "off":
                from vdd import extend
            mon = wait_for_monitor(c, timeout=12 if c["vdd"] != "off" else 0, cancelled=cancelled, extend=extend)
            log(f"streaming monitor {mon['width']}x{mon['height']} at ({mon['left']},{mon['top']})")
            source = TestPatternSource(mon) if c["test_pattern"] else make_source(c["capture"], mon)
            log(f"capture: {source.name}")
            deck_cfg = None
            try:
                from deck import load_deck
                deck_cfg = load_deck(c["deck_path"])
            except Exception as e:
                log(f"stream deck disabled: {e}")
            new = Session(sock, (ip, 0), c, mon, deck_cfg, server=self)
            new.old3ds = self._old3ds.get(ip, False)
            with self._sess_lock:
                if cancelled() or self._active is not setup:
                    raise ConnectionError("cancelled while connecting")
                self._active = sess = new
            self._set_status(f"streaming to the 3DS at {ip}")
            sess.run(source)
        except RuntimeError as e:
            self._set_status(f"can't stream: {e}")
            self._stop.wait(2)  # the 3DS reconnects on its own; don't spin
        except (ConnectionError, OSError) as e:
            log("stream ended:", e)
        finally:
            if sess:
                sess.kill()
                sess.input.release()
                self.remember(sess)
            try:
                sock.close()
            except OSError:
                pass
            if source:
                source.close()
            with self._sess_lock:
                still_mine = self._active is (sess or setup)
                if still_mine:
                    self._active = None
            if still_mine:
                self.device_status = None
                self.on_device(None)
                if c["vdd"] == "connected":
                    self._vdd(False)
                if not self._stop.is_set():
                    self._set_status("waiting for the 3DS")
            setup.done.set()  # last: whoever waits for this may now use the display
            if sess:
                sess.done.set()

    def reload_deck(self):
        """deck.json changed (e.g. website buttons edited): update the 3DS now."""
        with self._sess_lock:
            sess = self._active
        if isinstance(sess, Session) and sess.deck:
            from deck import load_deck
            try:
                cfg = load_deck(self.cfg["deck_path"])
            except Exception as e:
                log(f"deck reload failed: {e}")
                return
            sess.deck.cfg = cfg
            if sess.deck.page not in cfg["pages"] and sess.deck.page not in ("colors", "player"):
                sess.deck.page = cfg["start_page"]
            sess.deck_dirty.set()

    # --- remembered between connections (bottom-screen mode, deck page) -------
    def _state_path(self):
        return os.path.join(os.path.dirname(self.cfg["deck_path"]), "state.json")

    def recall(self):
        try:
            with open(self._state_path(), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def remember(self, sess):
        st = {"mode": sess.mode}
        if sess.deck:
            st["page"] = sess.deck.page if sess.deck.page not in ("colors", "player") else sess.deck.prev_page
            st["screen_mode"] = sess.deck.screen_mode
        try:
            with open(self._state_path(), "w", encoding="utf-8") as f:
                json.dump(st, f)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser(description="Stream a Windows monitor to a New 3DS XL")
    ap.add_argument("--width", type=int, default=800, help="virtual monitor width to look for")
    ap.add_argument("--height", type=int, default=480, help="virtual monitor height to look for")
    ap.add_argument("--monitor", type=int, default=0, help="pick monitor by number instead")
    ap.add_argument("--wide", action="store_true", help="800x240 wide mode on the 3DS (experimental)")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--bitrate", type=int, default=1500, help="kbps")
    ap.add_argument("--encoder", default="libx264", choices=["libx264", "h264_nvenc", "auto"])
    ap.add_argument("--port", type=int, default=DEFAULT_TCP_PORT)
    ap.add_argument("--no-beacon", action="store_true")
    ap.add_argument("--test-pattern", action="store_true", help="send a test pattern, no capture")
    ap.add_argument("--capture", default="auto", choices=["auto", "dxcam", "mss"],
                    help="auto = dxcam (fast), falling back to mss")
    ap.add_argument("--no-cursor", action="store_true", help="don't draw the mouse cursor")
    ap.add_argument("--sndbuf", type=int, default=16384,
                    help="TCP send buffer bytes (smaller = less lag build-up)")
    ap.add_argument("--vdd", default="off", choices=["off", "connected", "running"],
                    help="switch the virtual display on: only while the 3DS is connected, "
                         "while this runs, or never touch it (needs admin)")
    ap.add_argument("--backlight-timeout", type=int, default=15,
                    help="3DS bottom backlight off after N idle seconds (0 = never)")
    ap.add_argument("--deck", default=DEFAULTS["deck_path"], help="stream deck config file")
    ap.add_argument("--start-deck", action="store_true", help="bottom screen starts as the deck")
    ap.add_argument("--no-pairing", action="store_true", help="let any 3DS connect without a PIN")
    ap.add_argument("--no-click", action="store_true", help="no click sound on deck presses")
    ap.add_argument("--max-seconds", type=float, default=0, help="exit after N s (testing)")
    a = ap.parse_args()
    cfg = {"width": a.width, "height": a.height, "monitor": a.monitor, "wide": a.wide,
           "fps": a.fps, "bitrate": a.bitrate, "encoder": a.encoder, "port": a.port,
           "beacon": not a.no_beacon, "test_pattern": a.test_pattern, "capture": a.capture,
           "cursor": not a.no_cursor, "sndbuf": a.sndbuf, "vdd": a.vdd,
           "backlight_timeout": a.backlight_timeout, "deck_path": a.deck,
           "start_bottom": "deck" if a.start_deck else "touchpad",
           "require_pairing": not a.no_pairing, "click_sound": not a.no_click}
    if not a.test_pattern and cfg["vdd"] == "off":
        try:
            find_monitor(cfg)  # fail early with a clear message when run by hand
        except RuntimeError as e:
            sys.exit(str(e))
    server = Server(cfg)
    server.start()
    try:
        if a.max_seconds:
            time.sleep(a.max_seconds)
            log("max-seconds reached")
        else:
            while True:
                time.sleep(3600)
    except KeyboardInterrupt:
        pass
    server.stop()


if __name__ == "__main__":
    main()
