"""Browser windows and website icons for the stream deck (Windows only).
Works with the default browser: Firefox-family or Chrome-family (Chrome, Edge, Brave...).

- open_on_3ds(url): new Firefox window -> moved onto the 3DS monitor -> F11.
- video_keys(mode, keys): press keys (f, c, j/l...) in the Firefox window showing
  the video: on the 3DS screen, the main screen, or (auto) whichever has one.
- IconCache: each site's own icon, downloaded once and kept on disk.
"""
import ctypes
import io
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

IS_WIN = sys.platform == "win32"
VIDEO_TITLES = ("youtube", "hulu")

if IS_WIN:
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (EnumWindowsProc, wintypes.LPARAM)
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsIconic.argtypes = (wintypes.HWND,)
    user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.BringWindowToTop.argtypes = (wintypes.HWND,)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.keybd_event.argtypes = (wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t)


# Any of these browsers works. Firefox-family ones also get picture-in-picture
# (Ctrl+Shift+]); Chrome-family browsers have no keyboard shortcut for it.
GECKO_EXES = {"firefox.exe", "librewolf.exe", "waterfox.exe", "zen.exe", "floorp.exe"}
CHROMIUM_EXES = {"chrome.exe", "msedge.exe", "brave.exe", "opera.exe", "vivaldi.exe",
                 "chromium.exe", "arc.exe", "thorium.exe", "yandex.exe"}
BROWSER_EXES = GECKO_EXES | CHROMIUM_EXES
# words that appear in each browser's Windows media-controls ID
MEDIA_IDS = ("firefox", "mozilla", "librewolf", "waterfox", "zen", "floorp", "chrome", "msedge",
             "edge", "brave", "opera", "vivaldi", "chromium", "arc", "thorium", "yandex")
_exe_cache = {}


def window_exe(hwnd):
    """'chrome.exe' etc. for the process that owns a window ('' if unknown)."""
    if not IS_WIN:
        return ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value in _exe_cache:
        return _exe_cache[pid.value]
    name = ""
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if h:
        buf = ctypes.create_unicode_buffer(520)
        n = wintypes.DWORD(520)
        if k32.QueryFullProcessImageNameW(wintypes.HANDLE(h), 0, buf, ctypes.byref(n)):
            name = os.path.basename(buf.value).lower()
        k32.CloseHandle(wintypes.HANDLE(h))
    if len(_exe_cache) > 500:
        _exe_cache.clear()
    _exe_cache[pid.value] = name
    return name


def _assoc_exe():
    """The program Windows itself runs for https links (AssocQueryString), which
    follows newer Windows 11 mechanisms such as UserChoiceLatest."""
    shlwapi = ctypes.WinDLL("shlwapi")
    f = shlwapi.AssocQueryStringW
    f.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                  wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    f.restype = ctypes.c_long
    n = wintypes.DWORD(1024)
    buf = ctypes.create_unicode_buffer(n.value)
    # ASSOCF_IS_PROTOCOL = 0x1000, ASSOCSTR_EXECUTABLE = 2
    if f(0x1000, 2, "https", "open", buf, ctypes.byref(n)) == 0 and os.path.exists(buf.value):
        return buf.value
    return None


def _registry_exe():
    """Fallback: the https handler's command line from the registry. Windows 11
    keeps the current choice in UserChoiceLatest; the older UserChoice key can be
    stale (still Edge after switching), so read the new one first."""
    import winreg
    base = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https"
    progid = None
    for sub, value in (("UserChoiceLatest\\ProgId", "ProgId"), ("UserChoiceLatest", "ProgId"),
                       ("UserChoice", "ProgId")):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + "\\" + sub) as k:
                progid = winreg.QueryValueEx(k, value)[0]
                break
        except OSError:
            continue
    if not progid:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + r"\shell\open\command") as k:
            cmd = winreg.QueryValue(k, None)
    except OSError:
        return None
    m = re.match(r'\s*"([^"]+)"', cmd) or re.match(r"\s*(\S+\.exe)", cmd, re.I)
    return m.group(1) if m and os.path.exists(m.group(1)) else None


_last_default = [None]


def default_browser():
    """(exe path, exe name) of Windows' default browser for https links, or (None, '')."""
    if not IS_WIN:
        return None, ""
    exe = None
    for how in (_assoc_exe, _registry_exe):
        try:
            exe = how()
        except Exception:
            exe = None
        if exe:
            break
    if not exe:
        return None, ""
    name = os.path.basename(exe).lower()
    if name != _last_default[0]:
        _last_default[0] = name
        print(f"browser: default browser is {name} ({exe})", flush=True)
    return exe, name


def browser_windows():
    """Visible browser windows (any browser above), front-most first:
    [(hwnd, title, (l, t, r, b))]."""
    out = []
    if not IS_WIN:
        return out

    def cb(hwnd, _):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if (cls.value in ("MozillaWindowClass", "Chrome_WidgetWin_1") and user32.IsWindowVisible(hwnd)
                and window_exe(hwnd) in BROWSER_EXES):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                r = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                out.append((hwnd, buf.value, (r.left, r.top, r.right, r.bottom)))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out


def _on_monitor(rect, mon):
    cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
    return mon["left"] <= cx < mon["left"] + mon["width"] and mon["top"] <= cy < mon["top"] + mon["height"]


def focus(hwnd):
    """Bring a window to the front. Windows only allows that to the process that
    sent the last input, so send a key first. F24 (exists on no keyboard, so no
    app reacts to it); Alt would open Firefox's menu bar and swallow the next key.
    Returns True if it worked."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    for _ in range(3):
        user32.keybd_event(0x87, 0, 0, 0)       # F24 down
        user32.keybd_event(0x87, 0, 0x0002, 0)  # F24 up
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.08)
        if user32.GetForegroundWindow() == hwnd:
            return True
    return False


def open_on_3ds(url, mon, tap_key, log):
    """New window of the default browser with url, on the 3DS monitor, full screen (F11)."""
    exe, name = default_browser()
    before = {h for h, _, _ in browser_windows()}
    if name in GECKO_EXES:
        subprocess.Popen([exe, "-new-window", url])
    elif name in CHROMIUM_EXES:
        subprocess.Popen([exe, "--new-window", url])
    else:  # unknown default browser: let Windows open it, then look for a new window
        log(f"browser: default browser {name or '?'} not recognised; opening the link normally")
        os.startfile(url)
    hwnd = None
    t0 = time.time()
    while time.time() - t0 < 12:  # a cold browser start can take a few seconds
        new = [w for w in browser_windows() if w[0] not in before]
        if new:
            hwnd = new[0][0]
            break
        time.sleep(0.2)
    if not hwnd:
        log("browser: the new browser window didn't appear")
        return
    user32.ShowWindow(hwnd, 9)
    user32.SetWindowPos(hwnd, None, mon["left"], mon["top"], mon["width"], mon["height"], 0x0004 | 0x0040)
    time.sleep(0.4)
    if focus(hwnd):
        tap_key(0x7A)  # F11: browser full screen on the monitor it's on
    else:
        log("browser: couldn't bring the new window to the front for F11")


def video_window(mode, mon):
    """The Firefox window showing the video: on the 3DS screen, the main screen,
    or (auto) the 3DS screen first. Windows whose title names a video site win."""
    wins = browser_windows()
    on3 = [w for w in wins if _on_monitor(w[2], mon)]
    main = [w for w in wins if not _on_monitor(w[2], mon)]
    vid = lambda ws: [w for w in ws if any(s in w[1].lower() for s in VIDEO_TITLES)]
    order = {"3ds": [vid(on3), on3], "main": [vid(main), main],
             "auto": [vid(on3), vid(main), on3, main]}[mode]
    return next((g[0] for g in order if g), None)


def video_keys(mode, mon, vks, send_chord, log):
    """Bring the video's window to the front and press keys there
    (f = fullscreen, c = captions, j/l = 10 s back/forward, ...)."""
    target = video_window(mode, mon)
    if not target:
        log(f"browser: no browser window for the video ({mode})")
        return
    if focus(target[0]):
        send_chord(vks)
    else:
        log("browser: couldn't bring the video window to the front")


PIP_KEYS = [0x11, 0x10, 0xDD]  # Ctrl+Shift+]


def _work_area(rect):
    """(l, t, r, b) work area (no taskbar) of the monitor holding most of rect."""
    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
    user32.MonitorFromRect.argtypes = (ctypes.POINTER(wintypes.RECT), wintypes.DWORD)
    user32.MonitorFromRect.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MONITORINFO))
    hmon = user32.MonitorFromRect(ctypes.byref(wintypes.RECT(*rect)), 2)  # NEAREST
    mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
    w = mi.rcWork
    return w.left, w.top, w.right, w.bottom


def picture_in_picture(mode, mon, send_chord, log):
    """Pop the video out (Firefox's Ctrl+Shift+]) and keep the pop-out on the
    screen the video came from: 3DS video -> fills the 3DS screen; a video on
    another monitor -> bottom-right of that monitor. (Firefox on its own opens it
    wherever the last one was.)"""
    src = video_window(mode, mon)
    if not src:
        log(f"browser: no browser window for the video ({mode})")
        return
    if window_exe(src[0]) not in GECKO_EXES:
        log(f"browser: picture-in-picture has no keyboard shortcut in {window_exe(src[0]) or 'this browser'}"
            " (Firefox only); use the browser's own PiP button")
        return
    before = {h for h, _, _ in browser_windows()}
    video_keys(mode, mon, PIP_KEYS, send_chord, log)
    t0 = time.time()
    while time.time() - t0 < 3:
        new = [w for w in browser_windows() if w[0] not in before]
        if new:  # prefer the one titled Picture-in-Picture (English Firefox)
            hwnd, title, r = next((w for w in new if "picture" in w[1].lower()), new[0])
            if _on_monitor(src[2], mon):
                x, y, w, h = mon["left"], mon["top"], mon["width"], mon["height"]
                where = "the 3DS screen"
            else:
                l, t, rt, b = _work_area(src[2])
                w = min(r[2] - r[0], (rt - l) // 2)   # keep Firefox's size, at most half the screen
                h = min(r[3] - r[1], (b - t) // 2)
                x, y = rt - w - 16, b - h - 16
                where = "the video's monitor"
            user32.SetWindowPos(hwnd, None, x, y, w, h, 0x0004 | 0x0040)  # NOZORDER | SHOWWINDOW
            log(f"browser: picture-in-picture placed on {where}")
            return
        time.sleep(0.1)
    log("browser: no picture-in-picture window appeared (pressing it again closes one)")


class IconCache:
    """Site icons: downloaded once in the background, kept as PNG files."""
    UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"

    def __init__(self, folder, log, on_change=None):
        self.folder, self.log = folder, log
        self.on_change = on_change or (lambda: None)
        os.makedirs(folder, exist_ok=True)
        self.mem, self.busy, self.failed = {}, set(), {}
        self.lock = threading.Lock()

    def _file(self, domain):
        return os.path.join(self.folder, re.sub(r"[^a-z0-9.-]", "_", domain.lower()) + ".png")

    def get(self, domain):
        from PIL import Image
        with self.lock:
            if domain in self.mem:
                return self.mem[domain]
            p = self._file(domain)
            if os.path.exists(p):
                try:
                    img = Image.open(p).convert("RGBA")
                    self.mem[domain] = img
                    return img
                except OSError:
                    pass
            if domain in self.busy or time.time() - self.failed.get(domain, 0) < 600:
                return None
            self.busy.add(domain)
        threading.Thread(target=self._fetch, args=(domain,), daemon=True).start()
        return None

    def _get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": self.UA})
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.read(2_000_000), r.geturl()

    def _candidates(self, domain):
        """Icons the site declares (biggest first), then common fallbacks."""
        urls = []
        for page in (f"https://www.{domain}/", f"https://{domain}/"):
            try:
                html, final = self._get(page)
                html = html.decode("utf-8", "ignore")
                found = []
                for tag in re.findall(r"<link\b[^>]*>", html, re.I):
                    rel = re.search(r'rel=["\']?([^"\'>]+)', tag, re.I)
                    href = re.search(r'href=["\']?([^"\'\s>]+)', tag, re.I)
                    if not rel or not href or "icon" not in rel.group(1).lower():
                        continue
                    size = re.search(r'sizes=["\']?(\d+)x', tag, re.I)
                    score = int(size.group(1)) if size else (180 if "apple" in rel.group(1).lower() else 16)
                    found.append((score, urllib.parse.urljoin(final, href.group(1).replace("&amp;", "&"))))
                urls += [u for _, u in sorted(found, reverse=True)]
                break
            except Exception:
                continue
        urls += [f"https://www.{domain}/apple-touch-icon.png", f"https://www.{domain}/favicon.ico",
                 f"https://www.google.com/s2/favicons?domain={domain}&sz=128"]
        return urls

    def _fetch(self, domain):
        from PIL import Image
        best = None
        try:
            for url in self._candidates(domain):
                try:
                    data, _ = self._get(url)
                    img = Image.open(io.BytesIO(data))
                    img.load()
                    img = img.convert("RGBA")
                    if best is None or img.width > best.width:
                        best = img
                    if best.width >= 96:
                        break
                except Exception:
                    continue
        finally:
            with self.lock:
                self.busy.discard(domain)
                if best is not None:
                    best.save(self._file(domain))
                    self.mem[domain] = best
                else:
                    self.failed[domain] = time.time()
        if best is not None:
            self.log(f"icon for {domain}: {best.width}x{best.height}")
            self.on_change()
        else:
            self.log(f"icon for {domain}: couldn't download (will retry in 10 min)")


if sys.platform.startswith("linux") and os.environ.get("M3DS_LINUX") == "1":
    # KDE/Wayland: windows are found and moved with KWin scripts instead
    from linux_desktop import open_on_3ds, video_keys, picture_in_picture  # noqa: F401,F811
