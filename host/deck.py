"""Stream deck for the 3DS bottom screen (v2: glass tiles, colour themes).

The PC draws each page and sends it to the 3DS as one still image (RGB565 in
the framebuffer's rotated layout, zlib-compressed). The 3DS only shows it and
reports touches; hit-testing, actions and drawing all happen here.

deck.json (in %APPDATA%\\3DS Monitor\\ for the tray app):
  theme: color1, color2 (hex), gradient (bool)
  pages: name -> list of up to cols*rows buttons (null = gap). A button:
    {"label": "...", "icon": ICON, "action": ACTION, "accent": true, "repeat": true}
      repeat: act on press and keep repeating while held (default for volume:up/down)
    {"type": "nowplaying"}   now-playing tile (tap = Now Playing page: scrub, +/-10 s)
    {"type": "device"}       3DS battery and Wi-Fi
    {"type": "screen"}       which screen Fullscreen acts on (tap = Auto/3DS/Main)
  ICON:   "@playpause" etc. (built-in drawings, see ICONS)
          "site:youtube.com"   the website's own icon, downloaded once
          "img:C:\\path\\to.png"  any picture
          one character, e.g. "\u2605"  drawn with a Windows font
  ACTION: site:<url>        open in a new window of the default browser on the 3DS screen, full screen
          video:fullscreen  press f in the video's browser window (see Screen tile)
          media:playpause|next|prev          the video playing in the browser
          seek:-10 | seek:+10                jump in the video
          videokey:c                         press keys in the video's window (c = captions)
          volume:up|down|mute                the browser's own volume (not the PC's)
          key:ctrl+shift+esc   launch:<app/file/URI>   url:<link>   window:pull
          page:<name>   page:colors (the colour picker)   mode:touchpad
"""
import colorsys
import json
import math
import os
import subprocess
import threading
import time
import zlib
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import glass
from glass import SS, WHITE

W, H = 320, 240
MARGIN, GAP = 7, 6
REPEAT_DELAY, REPEAT_EVERY = 0.35, 0.12  # hold-to-repeat timing, seconds
DECK_VERSION = 3

DEFAULT_THEME = {"color1": "#7c3aed", "color2": "#0ea5e9", "gradient": True}

DEFAULT_DECK = {
    "version": DECK_VERSION,
    "cols": 4,
    "rows": 3,
    "start_page": "main",
    "theme": dict(DEFAULT_THEME),
    "pages": {
        "main": [
            {"label": "YouTube", "icon": "site:youtube.com", "action": "site:https://www.youtube.com"},
            {"label": "Hulu", "icon": "site:hulu.com", "action": "site:https://www.hulu.com"},
            {"label": "Fullscreen", "icon": "@fullscreen", "action": "video:fullscreen"},
            {"type": "screen"},
            {"label": "Prev", "icon": "@prev", "action": "media:prev"},
            {"label": "Play/Pause", "icon": "@playpause", "action": "media:playpause", "accent": True},
            {"label": "Next", "icon": "@next", "action": "media:next"},
            {"label": "Mute video", "icon": "@mute", "action": "volume:mute"},
            {"label": "Vol -", "icon": "@voldown", "action": "volume:down", "repeat": True},
            {"type": "nowplaying"},
            {"label": "Vol +", "icon": "@volup", "action": "volume:up", "repeat": True},
            {"label": "More", "icon": "@more", "action": "page:more"},
        ],
        "more": [
            {"label": "Task Mgr", "icon": "@taskmgr", "action": "key:ctrl+shift+esc"},
            {"label": "Desktop", "icon": "@desktop", "action": "key:win+d"},
            {"label": "Snip", "icon": "@snip", "action": "key:win+shift+s"},
            {"label": "Alt+Tab", "icon": "@alttab", "action": "key:alt+tab"},
            {"label": "Pull window", "icon": "@pull", "action": "window:pull"},
            {"label": "Colors", "icon": "@palette", "action": "page:colors"},
            {"label": "Back 10s", "icon": "@seekback", "action": "seek:-10"},
            {"label": "Fwd 10s", "icon": "@seekfwd", "action": "seek:+10"},
            {"label": "Captions", "icon": "@captions", "action": "videokey:c"},
            {"label": "Pic-in-Pic", "icon": "@pip", "action": "videokey:ctrl+shift+]"},
            {"type": "device"},
            {"label": "Back", "icon": "@back", "action": "page:main"},
        ],
    },
}

SCREEN_MODES = ["auto", "3ds", "main"]
SCREEN_LABEL = {"auto": "Auto", "3ds": "3DS", "main": "Main"}

# ------------------------------------------------------------------ fonts

_FONT_DIRS = [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
              "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF"]
# for titles in other alphabets
OTHER_FONTS = ("YuGothB.ttc", "malgunbd.ttf", "msyhbd.ttc", "seguiemj.ttf")
LABEL_FONTS = ["segoeuib.ttf", "seguisb.ttf", "DejaVuSans-Bold.ttf"]
TEXT_FONTS = ["segoeui.ttf", "DejaVuSans.ttf"]
SYMBOL_FONTS = ["seguisym.ttf", "seguiemj.ttf", "segoeui.ttf", "DejaVuSans.ttf"]
_font_cache = {}


@lru_cache(maxsize=256)
def _linux_font(text):
    """The file fontconfig picks for these characters: every system keeps its fonts elsewhere."""
    chars = " ".join(f"{ord(c):x}" for c in sorted(set(text)))
    try:
        return subprocess.run(["fc-match", "-f", "%{file}", f"sans:bold:color=false:charset={chars}"],
                              capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _fonts(names, size):
    key = (tuple(names), size)
    if key not in _font_cache:
        found = []
        for n in names:
            for d in _FONT_DIRS:
                p = os.path.join(d, n)
                if os.path.isfile(p):
                    try:
                        found.append(ImageFont.truetype(p, size))
                        break
                    except OSError:  # e.g. an emoji font made of fixed-size pictures
                        pass
        if not found and os.name != "nt" and _linux_font("A") not in names:
            found = _fonts((_linux_font("A"),), size)
        _font_cache[key] = found or [ImageFont.load_default(size)]
    return _font_cache[key]


def font(names, px):
    """Font at px (unscaled 3DS pixels)."""
    return _fonts(names, int(px * SS))[0]


def _has_glyph(f, ch):
    try:
        m, miss = f.getmask(ch), f.getmask("\U0010fffd")
        return m.size != (0, 0) and (m.size != miss.size or bytes(m) != bytes(miss))
    except Exception:
        return False


def symbol_font(ch, size):
    """A font that has this symbol, or None."""
    names = SYMBOL_FONTS if os.name == "nt" else SYMBOL_FONTS + [_linux_font(ch)]
    return next((f for f in _fonts(names, size) if _has_glyph(f, ch)), None)


@lru_cache(maxsize=256)
def _readable(names, text):
    """(font names, text): our usual font, or for other alphabets one that can draw most of the text,
    and the text without what it can't draw. Text no font can draw at all is left as it is."""
    def drawn(n):
        f = font(n, 8)
        return "".join(c for c in text if c.isspace() or c not in "\ufe0f\u200d" and _has_glyph(f, c))  # emoji joiners
    best, shown = names, drawn(names)
    missing = "".join(c for c in text if c not in shown)
    if any(c.isalnum() for c in missing) or not shown.strip():  # not for an emoji in a normal title
        others = OTHER_FONTS if os.name == "nt" else (_linux_font(missing),)
        for n in others:
            t = drawn((n,) + names)
            if len(t) > len(shown):
                best, shown = (n,) + names, t
    return best, " ".join(shown.split()) or text


def fit_text(d, text, names, px, minpx, maxw):
    names, text = _readable(tuple(names), text)
    for sz in np.arange(px, minpx - 0.01, -0.5):
        f = font(names, float(sz))
        if d.textlength(text, font=f) <= maxw:
            return text, f
    f = font(names, minpx)
    while len(text) > 1 and d.textlength(text + "\u2026", font=f) > maxw:
        text = text[:-1]
    return text + "\u2026", f


def wrap2(d, text, f, maxw):
    """Up to two lines; the second is cut with an ellipsis if needed."""
    words = text.split()
    lines, cur, used = [], "", 0
    for w in words:
        t = (cur + " " + w).strip()
        if d.textlength(t, font=f) <= maxw or not cur:
            cur = t
            used += 1
        else:
            lines.append(cur)
            cur = w
            used += 1
            if len(lines) == 2:
                break
    if len(lines) < 2 and cur:
        lines.append(cur)
    lines = lines[:2]
    if " ".join(lines) != " ".join(words) or (lines and d.textlength(lines[-1], font=f) > maxw):
        last = lines[-1]
        while last and d.textlength(last + "\u2026", font=f) > maxw:
            last = last[:-1]
        lines[-1] = last.rstrip() + "\u2026"
    return lines


# ------------------------------------------------------------------ icons
# Each draws white shapes centred on (cx, cy); u = one 3DS pixel at render scale.

def _tri(d, cx, cy, s, left=False):
    pts = ([(cx - s * 0.6, cy - s), (cx - s * 0.6, cy + s), (cx + s * 0.9, cy)] if not left else
           [(cx + s * 0.6, cy - s), (cx + s * 0.6, cy + s), (cx - s * 0.9, cy)])
    d.polygon(pts, fill=WHITE)


def _bar(d, x, y, w, h, u):
    d.rounded_rectangle((x, y, x + w, y + h), u, fill=WHITE)


def _speaker(d, cx, cy, s):
    d.polygon([(cx - s, cy - s * 0.4), (cx - s * 0.4, cy - s * 0.4), (cx + s * 0.2, cy - s),
               (cx + s * 0.2, cy + s), (cx - s * 0.4, cy + s * 0.4), (cx - s, cy + s * 0.4)], fill=WHITE)


def _i_playpause(d, cx, cy, u):
    s = 9 * u * 0.85
    _tri(d, cx - 6 * u, cy, s)
    _bar(d, cx + 5 * u, cy - s, 3.2 * u, 2 * s, u)
    _bar(d, cx + 10.5 * u, cy - s, 3.2 * u, 2 * s, u)


def _i_prev(d, cx, cy, u):
    s = 9 * u * 0.8
    _bar(d, cx - 11 * u, cy - s, 3 * u, 2 * s, u)
    _tri(d, cx + 1 * u, cy, s, left=True)


def _i_next(d, cx, cy, u):
    s = 9 * u * 0.8
    _tri(d, cx - 2 * u, cy, s)
    _bar(d, cx + 8 * u, cy - s, 3 * u, 2 * s, u)


def _i_fullscreen(d, cx, cy, u):
    for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
        px, py = cx + sx * 11 * u, cy + sy * 8 * u
        d.line((px, py, px - sx * 6 * u, py), fill=WHITE, width=int(2.4 * u))
        d.line((px, py, px, py - sy * 6 * u), fill=WHITE, width=int(2.4 * u))


def _i_screen(d, cx, cy, u):
    d.rounded_rectangle((cx - 14 * u, cy - 10 * u, cx + 2 * u, cy + 1 * u), 1.5 * u, outline=WHITE,
                        width=int(1.6 * u))
    d.rounded_rectangle((cx + 4 * u, cy - 3 * u, cx + 14 * u, cy + 10 * u), 1.5 * u, outline=WHITE,
                        width=int(1.6 * u))


def _vol(d, cx, cy, u, kind):
    _speaker(d, cx - 4 * u, cy, 9 * u * 0.85)
    w = int(2.5 * u)
    if kind == "mute":
        d.line((cx + 5 * u, cy - 6 * u, cx + 13 * u, cy + 6 * u), fill=WHITE, width=w)
        d.line((cx + 13 * u, cy - 6 * u, cx + 5 * u, cy + 6 * u), fill=WHITE, width=w)
    else:
        d.line((cx + 6 * u, cy, cx + 14 * u, cy), fill=WHITE, width=w)
        if kind == "up":
            d.line((cx + 10 * u, cy - 4 * u, cx + 10 * u, cy + 4 * u), fill=WHITE, width=w)


def _i_more(d, cx, cy, u):
    for k in (-8, 0, 8):
        d.ellipse((cx + k * u - 2.6 * u, cy - 2.6 * u, cx + k * u + 2.6 * u, cy + 2.6 * u), fill=WHITE)


def _i_palette(d, cx, cy, u):
    cols = [(255, 90, 90), (255, 190, 60), (80, 220, 120), (70, 160, 255), (190, 110, 255), (255, 120, 200)]
    for k, c in enumerate(cols):
        a = math.radians(-90 + k * 60)
        x, y = cx + math.cos(a) * 9 * u, cy + math.sin(a) * 9 * u
        d.ellipse((x - 3.6 * u, y - 3.6 * u, x + 3.6 * u, y + 3.6 * u), fill=c + (255,), outline=WHITE,
                  width=max(1, int(u)))


def _i_taskmgr(d, cx, cy, u):
    for k, h in enumerate((7, 12, 9, 15)):
        x = cx - 11 * u + k * 6 * u
        _bar(d, x, cy + 8 * u - h * u, 4 * u, h * u, u * 0.8)


def _i_desktop(d, cx, cy, u):
    d.rounded_rectangle((cx - 13 * u, cy - 10 * u, cx + 13 * u, cy + 6 * u), 2 * u, outline=WHITE,
                        width=int(2 * u))
    d.line((cx, cy + 6 * u, cx, cy + 10 * u), fill=WHITE, width=int(2 * u))
    d.line((cx - 6 * u, cy + 10 * u, cx + 6 * u, cy + 10 * u), fill=WHITE, width=int(2 * u))


def _i_snip(d, cx, cy, u):
    for x0, y0, x1, y1 in ((-13, -10, -6, -10), (-13, -10, -13, -3), (13, -10, 6, -10), (13, -10, 13, -3),
                           (-13, 10, -6, 10), (-13, 10, -13, 3), (13, 10, 6, 10), (13, 10, 13, 3)):
        d.line((cx + x0 * u, cy + y0 * u, cx + x1 * u, cy + y1 * u), fill=WHITE, width=int(2.2 * u))
    d.ellipse((cx - 3 * u, cy - 3 * u, cx + 3 * u, cy + 3 * u), fill=WHITE)


def _i_alttab(d, cx, cy, u):
    d.rounded_rectangle((cx - 13 * u, cy - 10 * u, cx + 3 * u, cy + 2 * u), 1.5 * u, outline=WHITE,
                        width=int(1.8 * u))
    d.rounded_rectangle((cx - 5 * u, cy - 3 * u, cx + 13 * u, cy + 10 * u), 1.5 * u, fill=WHITE)


def _i_pull(d, cx, cy, u):
    d.rounded_rectangle((cx - 2 * u, cy - 10 * u, cx + 14 * u, cy + 10 * u), 2 * u, outline=WHITE,
                        width=int(2 * u))
    d.line((cx - 14 * u, cy, cx + 6 * u, cy), fill=WHITE, width=int(2.4 * u))
    d.polygon([(cx + 8 * u, cy), (cx + 2 * u, cy - 5 * u), (cx + 2 * u, cy + 5 * u)], fill=WHITE)


def _i_back(d, cx, cy, u):
    d.line((cx - 10 * u, cy, cx + 12 * u, cy), fill=WHITE, width=int(2.6 * u))
    d.polygon([(cx - 13 * u, cy), (cx - 5 * u, cy - 7 * u), (cx - 5 * u, cy + 7 * u)], fill=WHITE)


def _i_globe(d, cx, cy, u):
    r = 12 * u
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=WHITE, width=int(2 * u))
    d.ellipse((cx - r * 0.45, cy - r, cx + r * 0.45, cy + r), outline=WHITE, width=int(1.6 * u))
    d.line((cx - r, cy, cx + r, cy), fill=WHITE, width=int(1.6 * u))


def _i_music(d, cx, cy, u):
    d.ellipse((cx - 10 * u, cy + 3 * u, cx - 2 * u, cy + 10 * u), fill=WHITE)
    d.ellipse((cx + 4 * u, cy + 1 * u, cx + 12 * u, cy + 8 * u), fill=WHITE)
    d.line((cx - 2.6 * u, cy + 6 * u, cx - 2.6 * u, cy - 10 * u), fill=WHITE, width=int(2.4 * u))
    d.line((cx + 11.4 * u, cy + 4 * u, cx + 11.4 * u, cy - 12 * u), fill=WHITE, width=int(2.4 * u))
    d.polygon([(cx - 3.8 * u, cy - 10 * u), (cx + 12.6 * u, cy - 12 * u), (cx + 12.6 * u, cy - 7 * u),
               (cx - 3.8 * u, cy - 5 * u)], fill=WHITE)


def _i_seek(d, cx, cy, u, back):
    r = 11 * u
    box = (cx - r, cy - r, cx + r, cy + r)
    if back:
        d.arc(box, 200, 120, fill=WHITE, width=int(2.4 * u))
        tip = (cx + r * math.cos(math.radians(200)), cy + r * math.sin(math.radians(200)))
        d.polygon([(tip[0] - 4 * u, tip[1] - 1 * u), (tip[0] + 4 * u, tip[1] - 5 * u), (tip[0] + 3 * u, tip[1] + 4 * u)],
                  fill=WHITE)
    else:
        d.arc(box, 60, 340, fill=WHITE, width=int(2.4 * u))
        tip = (cx + r * math.cos(math.radians(340)), cy + r * math.sin(math.radians(340)))
        d.polygon([(tip[0] + 4 * u, tip[1] - 1 * u), (tip[0] - 4 * u, tip[1] - 5 * u), (tip[0] - 3 * u, tip[1] + 4 * u)],
                  fill=WHITE)
    d.text((cx, cy + 0.5 * u), "10", font=font(LABEL_FONTS, 8), fill=WHITE, anchor="mm")


def _i_captions(d, cx, cy, u):
    d.rounded_rectangle((cx - 14 * u, cy - 9 * u, cx + 14 * u, cy + 9 * u), 3 * u, outline=WHITE, width=int(2.2 * u))
    d.text((cx, cy + 0.5 * u), "CC", font=font(LABEL_FONTS, 9), fill=WHITE, anchor="mm")


def _i_pip(d, cx, cy, u):
    d.rounded_rectangle((cx - 14 * u, cy - 10 * u, cx + 14 * u, cy + 10 * u), 2 * u, outline=WHITE, width=int(2 * u))
    d.rounded_rectangle((cx + 1 * u, cy + 1 * u, cx + 11 * u, cy + 7 * u), 1 * u, fill=WHITE)


def battery_icon(d, cx, cy, u, level, charging):
    w, h = 24 * u, 12 * u
    x0, y0 = cx - w / 2, cy - h / 2
    d.rounded_rectangle((x0, y0, x0 + w, y0 + h), 2 * u, outline=WHITE, width=int(1.8 * u))
    d.rectangle((x0 + w, cy - 3 * u, x0 + w + 2.5 * u, cy + 3 * u), fill=WHITE)
    if level is not None:
        col = (255, 90, 80) if level < 15 and not charging else WHITE
        fw = (w - 5 * u) * max(0.0, min(1.0, level / 100))
        if fw > 0:
            d.rectangle((x0 + 2.5 * u, y0 + 2.5 * u, x0 + 2.5 * u + fw, y0 + h - 2.5 * u), fill=col)
    if charging:
        d.polygon([(cx + 1 * u, cy - 8 * u), (cx - 4 * u, cy + 1 * u), (cx, cy + 1 * u), (cx - 1 * u, cy + 8 * u),
                   (cx + 4 * u, cy - 1 * u), (cx, cy - 1 * u)], fill=(255, 214, 10), outline=(0, 0, 0))


def wifi_bars(d, x, y, u, strength):
    for k in range(3):
        h = (4 + 3 * k) * u
        col = WHITE if strength is not None and k < strength else (255, 255, 255, 70)
        d.rectangle((x + k * 4 * u, y - h, x + k * 4 * u + 2.5 * u, y), fill=col)


ICONS = {
    "playpause": _i_playpause, "prev": _i_prev, "next": _i_next, "fullscreen": _i_fullscreen,
    "screen": _i_screen, "mute": lambda d, x, y, u: _vol(d, x, y, u, "mute"),
    "voldown": lambda d, x, y, u: _vol(d, x, y, u, "down"),
    "volup": lambda d, x, y, u: _vol(d, x, y, u, "up"), "more": _i_more, "palette": _i_palette,
    "taskmgr": _i_taskmgr, "desktop": _i_desktop, "snip": _i_snip, "alttab": _i_alttab,
    "pull": _i_pull, "back": _i_back, "globe": _i_globe, "music": _i_music,
    "seekback": lambda d, x, y, u: _i_seek(d, x, y, u, True),
    "seekfwd": lambda d, x, y, u: _i_seek(d, x, y, u, False),
    "captions": _i_captions, "pip": _i_pip,
}


# ------------------------------------------------------------------ output

def to_framebuffer(img):
    """PIL 320x240 -> zlib(RGB565 LE) in the 3DS framebuffer layout
    (rotated 90 deg clockwise, same transform as the top-screen video)."""
    a = np.asarray(img.convert("RGB"), dtype=np.uint16)
    a = np.rot90(a, k=-1)
    px = ((a[:, :, 0] >> 3) << 11) | ((a[:, :, 1] >> 2) << 5) | (a[:, :, 2] >> 3)
    return zlib.compress(np.ascontiguousarray(px).astype("<u2").tobytes(), 6)


def load_deck(path):
    """Read deck.json; write the default if missing. An older (v1) file is kept
    as deck.v1.json and replaced, since its buttons used the old actions."""
    d = None
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
        except ValueError as e:
            raise ValueError(f"deck.json isn't valid JSON: {e}")
        if d.get("version", 1) < DECK_VERSION:
            old_theme = d.get("theme")
            os.replace(path, os.path.splitext(path)[0] + ".v%d.json" % d.get("version", 1))
            d = json.loads(json.dumps(DEFAULT_DECK))
            if isinstance(old_theme, dict):
                d["theme"].update(old_theme)  # keep the colours you picked
            save_deck(path, d)
    if d is None:
        d = json.loads(json.dumps(DEFAULT_DECK))
        save_deck(path, d)
    d.setdefault("cols", 4)
    d.setdefault("rows", 3)
    d.setdefault("theme", dict(DEFAULT_THEME))
    for k, v in DEFAULT_THEME.items():
        d["theme"].setdefault(k, v)
    if not d.get("pages"):
        raise ValueError("deck.json has no pages")
    d.setdefault("start_page", next(iter(d["pages"])))
    return d


def save_deck(path, d):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def save_theme(path, theme):
    """Save only the colours: the file may have been edited since it was loaded."""
    d = load_deck(path)
    d["theme"] = dict(theme)
    save_deck(path, d)


class NullServices:
    """What the deck asks the PC for. host.py supplies the real one."""
    def run(self, action): pass
    def now_playing(self): return None        # {"title","artist","playing","thumb": PIL|None}
    def volume(self): return None              # (0..1, muted)
    def site_icon(self, domain): return None   # PIL image once downloaded, else None
    def screen_mode_changed(self, mode): pass
    def click(self): pass                      # stream-deck press sound on the 3DS
    def timeline(self): return None            # (position s, duration s, can_seek)
    def device_status(self): return None       # {"battery": %, "charging": bool, "wifi": 0-3}


# ------------------------------------------------------------------ the deck

class Deck:
    # colour picker layout, in 3DS pixels
    PK = {"cx": 92, "cy": 124, "r": 82, "x0": 192, "x1": 313,
          "c1": (10, 36), "c2": (42, 68), "slider": (84, 104), "toggle": (104, 120),
          "preview": (138, 192), "done": (204, 232)}

    def __init__(self, cfg, services=None, save=None, on_change=None):
        self.cfg = cfg
        self.svc = services or NullServices()
        self.save = save or (lambda cfg: None)
        self.on_change = on_change or (lambda: None)
        self.cols, self.rows = int(cfg["cols"]), int(cfg["rows"])
        p = cfg.get("start_page")
        self.page = p if p in cfg["pages"] else next(iter(cfg["pages"]))
        self.pressed = None
        self.screen_mode = "auto"
        self.dynamic_key = None
        self.prev_page = "more"  # where Done in the colour picker returns to
        self.active = 1          # which colour the picker is editing
        self.drag = None
        self._rep_gen = 0      # bumped to stop the current hold-to-repeat
        self._inside = False   # stylus still on the pressed tile?
        self.p_pressed = None  # Now Playing page: pressed button
        self.scrub = None      # Now Playing page: 0..1 while dragging the scrub bar

    # --- geometry -------------------------------------------------------
    def _cell(self, i):
        cw = (W - 2 * MARGIN - (self.cols - 1) * GAP) / self.cols
        ch = (H - 2 * MARGIN - (self.rows - 1) * GAP) / self.rows
        c, r = i % self.cols, i // self.cols
        x0, y0 = MARGIN + c * (cw + GAP), MARGIN + r * (ch + GAP)
        return x0, y0, x0 + cw, y0 + ch

    def _buttons(self):
        btns = list(self.cfg["pages"].get(self.page, []))[: self.cols * self.rows]
        return btns + [None] * (self.cols * self.rows - len(btns))

    def hit(self, x, y):
        for i, b in enumerate(self._buttons()):
            if b:
                x0, y0, x1, y1 = self._cell(i)
                if x0 <= x < x1 and y0 <= y < y1:
                    return i
        return None

    # --- theme ----------------------------------------------------------
    def colors(self):
        t = self.cfg["theme"]
        c1 = glass.hex_to_rgb(t["color1"])
        c2 = glass.hex_to_rgb(t["color2"]) if t.get("gradient") else c1
        return c1, c2

    def tile_color(self, i, b):
        c1, c2 = self.colors()
        c, r = i % self.cols, i // self.cols
        t = (c / max(1, self.cols - 1)) * 0.6 + (r / max(1, self.rows - 1)) * 0.4
        col = glass.mix(c1, c2, t)
        if b and b.get("accent"):
            col = glass.lighten(col, 0.18)
        return col

    # --- dynamic content ------------------------------------------------
    def refresh(self):
        """Called about once a second: redraw if now-playing, volume or a
        downloaded site icon changed on the current page."""
        if self.page == "colors":
            return
        parts = []
        if self.page == "player":
            info = self.svc.now_playing() or {}
            tl = self.svc.timeline()
            v = self.svc.volume()
            parts.append((info.get("title"), info.get("playing"), id(info.get("thumb")),
                          tl and int(tl[0]), tl and int(tl[1]), v and round(v[0], 2), v and v[1]))
        for b in self._buttons() if self.page != "player" else []:
            if not b:
                continue
            if b.get("type") == "nowplaying":
                info = self.svc.now_playing() or {}
                v = self.svc.volume()
                parts.append((info.get("title"), info.get("playing"), id(info.get("thumb")),
                              v and round(v[0], 2), v and v[1]))
            if b.get("type") == "device":
                st = self.svc.device_status() or {}
                parts.append((st.get("battery"), st.get("charging"), st.get("wifi")))
            icon = b.get("icon") or ""
            if icon.startswith("site:"):
                parts.append(self.svc.site_icon(icon[5:]) is not None)
        key = tuple(parts)
        if key != self.dynamic_key:
            self.dynamic_key = key
            self.on_change()

    # --- drawing ----------------------------------------------------------
    def render(self):
        return to_framebuffer(self.render_image())

    def render_image(self):
        if self.page == "colors":
            img = self._render_picker()
        elif self.page == "player":
            img = self._render_player()
        else:
            img = self._render_grid()
        return img.resize((W, H), Image.LANCZOS).convert("RGB")

    def _render_grid(self):
        c1, c2 = self.colors()
        img = glass.background(W * SS, H * SS, c1, c2)
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        u = SS
        for i, b in enumerate(self._buttons()):
            if not b:
                continue
            x0, y0, x1, y1 = (int(v * SS) for v in self._cell(i))
            w, h, r = x1 - x0, y1 - y0, 11 * SS
            sh, pad = glass.drop_shadow(w, h, r)
            img.alpha_composite(sh, (x0 - pad, y0 - pad))
            img.alpha_composite(glass.glass_tile(w, h, self.tile_color(i, b), r, i == self.pressed), (x0, y0))
            cx, cy = x0 + w / 2, y0 + h * 0.42
            kind = b.get("type")
            if kind == "nowplaying":
                self._draw_nowplaying(img, d, x0, y0, w, h, r)
                continue
            if kind == "device":
                st = self.svc.device_status() or {}
                bat = st.get("battery")
                battery_icon(d, cx - 4 * u, cy, u, bat, st.get("charging"))
                wifi_bars(d, cx + 13 * u, cy + 6 * u, u, st.get("wifi"))
                txt = "3DS --" if bat is None else f"3DS {bat}%"
                lab, f = fit_text(d, txt, LABEL_FONTS, 8.5, 6.5, w - 6 * SS)
                d.text((cx, y1 - 10 * SS), lab, font=f, fill=WHITE, anchor="mm")
                continue
            label, icon = b.get("label") or "", b.get("icon") or ""
            if kind == "screen":
                icon, label = "@screen", "Screen: " + SCREEN_LABEL[self.screen_mode]
            self._draw_icon(img, d, icon, cx, cy, u)
            lab, f = fit_text(d, label, LABEL_FONTS, 8.5, 6.5, w - 6 * SS)
            d.text((cx, y1 - 10 * SS), lab, font=f, fill=WHITE, anchor="mm")
        img.alpha_composite(glass.with_shadow(layer))
        return img

    def _draw_icon(self, img, d, icon, cx, cy, u):
        if icon.startswith("@") and icon[1:] in ICONS:
            ICONS[icon[1:]](d, cx, cy, u)
        elif icon.startswith(("site:", "img:")):
            pic = None
            if icon.startswith("site:"):
                pic = self.svc.site_icon(icon[5:])
            else:
                try:
                    pic = Image.open(icon[4:]).convert("RGBA")
                except OSError:
                    pic = None
            if pic is None:
                ICONS["globe"](d, cx, cy, u)
                return
            s = int(30 * u)
            pic = pic.convert("RGBA").resize((s, s), Image.LANCZOS)
            plate = Image.new("RGBA", (s, s), (255, 255, 255, 255))
            plate.alpha_composite(pic)  # transparent icons sit on white, like app icons
            plate.putalpha(glass.rrect_mask(s, s, int(7 * u)))
            sh, pad = glass.drop_shadow(s, s, int(7 * u), 90)
            img.alpha_composite(sh, (int(cx - s / 2) - pad, int(cy - s / 2) - pad))
            img.alpha_composite(plate, (int(cx - s / 2), int(cy - s / 2)))
        elif icon:
            f = symbol_font(icon, int(24 * u))
            if f:
                d.text((cx, cy), icon, font=f, fill=WHITE, anchor="mm")

    def _draw_nowplaying(self, img, d, x0, y0, w, h, r):
        info = self.svc.now_playing() or {}
        vol = self.svc.volume()
        thumb = info.get("thumb")
        u = SS
        if thumb is not None:
            t = thumb.convert("RGB")
            sc = max(w / t.width, h / t.height)
            t = t.resize((max(1, int(t.width * sc)), max(1, int(t.height * sc))), Image.LANCZOS)
            lx, ty = (t.width - w) // 2, (t.height - h) // 2
            t = t.crop((lx, ty, lx + w, ty + h)).convert("RGBA")
            # darken (more towards the bottom) so the text stays readable
            g = (np.linspace(0.35, 0.8, h)[:, None] * 255).astype(np.uint8)
            t = Image.composite(Image.new("RGBA", (w, h), (0, 0, 0, 255)), t,
                                Image.fromarray(np.repeat(g, w, 1), "L"))
            t.putalpha(glass.rrect_mask(w, h, r))
            img.alpha_composite(t, (x0, y0))
            rim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            ImageDraw.Draw(rim).rounded_rectangle((0, 0, w - 1, h - 1), r, outline=(255, 255, 255, 90), width=SS)
            img.alpha_composite(rim, (x0, y0))
        title = info.get("title") or ""
        if title:
            names, title = _readable(tuple(LABEL_FONTS), title)
            f = font(names, 7.5)
            for k, line in enumerate(wrap2(d, title, f, w - 8 * u)):
                d.text((x0 + 4 * u, y0 + 5 * u + k * 9.5 * u), line, font=f, fill=WHITE)
            if not info.get("playing"):  # small pause badge
                _bar(d, x0 + w - 13 * u, y0 + h - 31 * u, 2.6 * u, 8 * u, u * 0.5)
                _bar(d, x0 + w - 9 * u, y0 + h - 31 * u, 2.6 * u, 8 * u, u * 0.5)
        else:
            ICONS["music"](d, x0 + w / 2, y0 + h * 0.36, u)
            d.text((x0 + w / 2, y0 + h * 0.64), "Nothing playing", font=font(TEXT_FONTS, 7),
                   fill=WHITE, anchor="mm")
        # Firefox volume along the bottom
        bx0, bx1, by = x0 + 6 * u, x0 + w - 6 * u, y0 + h - 12 * u
        level, muted = vol if vol else (None, False)
        d.rounded_rectangle((bx0, by, bx1, by + 4 * u), 2 * u, fill=(0, 0, 0, 110))
        if level is not None:
            fill_to = bx0 + (bx1 - bx0) * (0 if muted else min(1, level))
            if fill_to > bx0 + 2 * u:
                d.rounded_rectangle((bx0, by, fill_to, by + 4 * u), 2 * u, fill=WHITE)
            d.text((bx1, by - 2 * u), "muted" if muted else f"{round(level * 100)}%",
                   font=font(TEXT_FONTS, 6.5), fill=WHITE, anchor="rb")

    # --- Now Playing page --------------------------------------------------------
    SCRUB = (16, 304, 100)  # x0, x1, y of the scrub bar (3DS pixels)

    def _player_buttons(self):
        """(key, rect, icon, action, accent, repeat) for the Now Playing page."""
        out, y0, y1 = [], 128, 176
        w = (304 - 4 * 6) / 5
        for k, (key, icon, act) in enumerate((("b10", "@seekback", "seek:-10"), ("prev", "@prev", "media:prev"),
                                               ("pp", "@playpause", "media:playpause"), ("next", "@next", "media:next"),
                                               ("f10", "@seekfwd", "seek:+10"))):
            x = 8 + k * (w + 6)
            out.append((key, (x, y0, x + w, y1), icon, act, key == "pp", False))
        w = (304 - 3 * 6) / 4
        for k, (key, icon, act, rep_) in enumerate((("back", "@back", "page:back", False),
                                                    ("mute", "@mute", "volume:mute", False),
                                                    ("vdn", "@voldown", "volume:down", True),
                                                    ("vup", "@volup", "volume:up", True))):
            x = 8 + k * (w + 6)
            out.append((key, (x, 184, x + w, 232), icon, act, False, rep_))
        return out

    @staticmethod
    def _fmt(sec):
        sec = int(sec)
        return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"

    def _render_player(self):
        P = lambda v: int(v * SS)
        u = SS
        c1, c2 = self.colors()
        img = glass.background(W * SS, H * SS, c1, c2)
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        info = self.svc.now_playing() or {}
        # thumbnail
        tx0, ty0, tw, th = P(8), P(8), P(128), P(72)
        sh, pad = glass.drop_shadow(tw, th, P(8))
        img.alpha_composite(sh, (tx0 - pad, ty0 - pad))
        thumb = info.get("thumb")
        if thumb is not None:
            t = thumb.convert("RGB")
            sc = max(tw / t.width, th / t.height)
            t = t.resize((max(1, int(t.width * sc)), max(1, int(t.height * sc))), Image.LANCZOS)
            lx, ty = (t.width - tw) // 2, (t.height - th) // 2
            t = t.crop((lx, ty, lx + tw, ty + th)).convert("RGBA")
            t.putalpha(glass.rrect_mask(tw, th, P(8)))
            img.alpha_composite(t, (tx0, ty0))
        else:
            img.alpha_composite(glass.glass_tile(tw, th, glass.mix(c1, c2, 0.3), P(8)), (tx0, ty0))
            ICONS["music"](d, tx0 + tw / 2, ty0 + th / 2, u)
        # title / artist / volume
        names, title = _readable(tuple(LABEL_FONTS), info.get("title") or "Nothing playing")
        f = font(names, 9)
        lines = wrap2(d, title, f, P(168))
        for k, line in enumerate(lines):
            d.text((P(144), P(10) + k * P(12)), line, font=f, fill=WHITE)
        if info.get("artist"):
            a, fa = fit_text(d, info["artist"], TEXT_FONTS, 7.5, 6.5, P(168))
            d.text((P(144), P(10) + len(lines) * P(12) + P(2)), a, font=fa, fill=(220, 225, 240))
        vol = self.svc.volume()
        if vol:
            d.text((P(312), P(78)), "muted" if vol[1] else f"vol {round(vol[0] * 100)}%",
                   font=font(TEXT_FONTS, 7), fill=(220, 225, 240), anchor="rb")
        # scrub bar
        x0, x1, y = (P(v) for v in self.SCRUB)
        tl = self.svc.timeline()
        dur = tl[1] if tl else 0
        can = bool(tl and tl[2] and dur)
        pos = (self.scrub * dur) if (self.scrub is not None and dur) else (tl[0] if tl else 0)
        d.rounded_rectangle((x0, y - P(3), x1, y + P(3)), P(3), fill=(0, 0, 0, 120))
        if dur:
            fx = x0 + (x1 - x0) * min(1.0, pos / dur)
            d.rounded_rectangle((x0, y - P(3), max(x0 + P(3), fx), y + P(3)), P(3), fill=WHITE)
            if can:
                d.ellipse((fx - P(7), y - P(7), fx + P(7), y + P(7)), fill=WHITE, outline=(0, 0, 0, 120), width=u)
            ft = font(TEXT_FONTS, 7)
            d.text((x0, y + P(10)), self._fmt(pos), font=ft, fill=WHITE, anchor="lm")
            d.text((x1, y + P(10)), self._fmt(dur), font=ft, fill=WHITE, anchor="rm")
        elif tl:
            d.text(((x0 + x1) / 2, y + P(10)), "live", font=font(TEXT_FONTS, 7), fill=WHITE, anchor="mm")
        # buttons
        for key, (bx0, by0, bx1, by1), icon, act, accent, _ in self._player_buttons():
            bx0, by0, bx1, by1 = (P(v) for v in (bx0, by0, bx1, by1))
            w, h = bx1 - bx0, by1 - by0
            col = glass.mix(c1, c2, (bx0 / (W * SS)) * 0.6 + (by0 / (H * SS)) * 0.4)
            if accent:
                col = glass.lighten(col, 0.18)
            sh, pad = glass.drop_shadow(w, h, P(10))
            img.alpha_composite(sh, (bx0 - pad, by0 - pad))
            img.alpha_composite(glass.glass_tile(w, h, col, P(10), key == self.p_pressed), (bx0, by0))
            if key == "pp" and not info.get("playing"):
                _tri(d, bx0 + w / 2, by0 + h / 2, 9 * u)
            else:
                ICONS[icon[1:]](d, bx0 + w / 2, by0 + h / 2, u)
        img.alpha_composite(glass.with_shadow(layer))
        return img

    def _player_touch(self, state, x, y):
        x0, x1, sy = self.SCRUB
        if state:
            if self.p_pressed is None and self.scrub is None:
                tl = self.svc.timeline()
                if sy - 14 <= y <= sy + 16 and x0 - 8 <= x <= x1 + 8 and tl and tl[2] and tl[1]:
                    self.svc.click()
                    self.scrub = 0.0
                else:
                    for key, (bx0, by0, bx1, by1), icon, act, _, rep_ in self._player_buttons():
                        if bx0 <= x < bx1 and by0 <= y < by1:
                            self.p_pressed, self._inside = key, True
                            self.svc.click()
                            if rep_:
                                self.svc.run(act)
                                self._rep_gen += 1
                                threading.Thread(target=self._repeat_player, args=(key, self._rep_gen, act),
                                                 daemon=True).start()
                            break
            if self.scrub is not None:
                self.scrub = min(1.0, max(0.0, (x - x0) / (x1 - x0)))
            elif self.p_pressed is not None:
                hit = next((k for k, (bx0, by0, bx1, by1), *_ in self._player_buttons()
                            if bx0 <= x < bx1 and by0 <= y < by1), None)
                self._inside = hit == self.p_pressed
            self.on_change()
            return
        if self.scrub is not None:
            tl = self.svc.timeline()
            if tl and tl[1]:
                self.svc.run(f"seekto:{self.scrub * tl[1]:.1f}")
            self.scrub = None
        elif self.p_pressed is not None:
            key, self.p_pressed = self.p_pressed, None
            self._rep_gen += 1
            for k, (bx0, by0, bx1, by1), icon, act, _, rep_ in self._player_buttons():
                if k == key and not rep_ and bx0 <= x < bx1 and by0 <= y < by1:
                    if act == "page:back":
                        self.page = self.prev_page if self.prev_page in self.cfg["pages"] else self.cfg["start_page"]
                    else:
                        self.svc.run(act)
        self.on_change()

    def _repeat_player(self, key, gen, action):
        time.sleep(REPEAT_DELAY)
        while self._rep_gen == gen and self.p_pressed == key:
            if self._inside:
                self.svc.run(action)
            time.sleep(REPEAT_EVERY)

    # --- colour picker page --------------------------------------------------
    def _active_hsv(self):
        c = glass.hex_to_rgb(self.cfg["theme"]["color%d" % self.active])
        return colorsys.rgb_to_hsv(*(v / 255 for v in c))

    def _set_active(self, h=None, s=None, v=None):
        oh, os_, ov = self._active_hsv()
        c = glass.hsv(oh if h is None else h, os_ if s is None else s, ov if v is None else v)
        self.cfg["theme"]["color%d" % self.active] = glass.rgb_to_hex(c)

    def _render_picker(self):
        P = lambda v: int(v * SS)
        k, t = self.PK, self.cfg["theme"]
        on = bool(t.get("gradient"))
        c1, c2 = glass.hex_to_rgb(t["color1"]), glass.hex_to_rgb(t["color2"])
        img = Image.new("RGBA", (W * SS, H * SS), (14, 16, 22, 255))
        d = ImageDraw.Draw(img)
        _, _, val = self._active_hsv()
        R = P(k["r"])
        wheel = glass.color_wheel(2 * R, round(max(val, 0.25), 2))
        sh, pad = glass.drop_shadow(2 * R, 2 * R, R, 120)
        img.alpha_composite(sh, (P(k["cx"]) - R - pad, P(k["cy"]) - R - pad))
        img.alpha_composite(wheel, (P(k["cx"]) - R, P(k["cy"]) - R))
        d.text((P(k["cx"]), P(16)), "Tap or drag on the wheel", font=font(TEXT_FONTS, 7.5),
               fill=(200, 205, 220), anchor="mm")
        for idx, col in ((1, c1), (2, c2)):
            if idx == 2 and not on:
                continue
            hh, ss, _ = colorsys.rgb_to_hsv(*(v / 255 for v in col))
            a = hh * 2 * math.pi
            x, y = P(k["cx"]) + math.cos(a) * ss * R, P(k["cy"]) - math.sin(a) * ss * R
            rr = P(8 if idx == self.active else 6.5)
            d.ellipse((x - rr, y - rr, x + rr, y + rr), fill=col, outline=WHITE, width=P(2))
            d.text((x, y), str(idx), font=font(LABEL_FONTS, 7), fill=WHITE, anchor="mm")
        X0, X1 = P(k["x0"]), P(k["x1"])

        def pill(rng, col, text, active=False, dim=False):
            y0, y1 = P(rng[0]), P(rng[1])
            img.alpha_composite(glass.glass_tile(X1 - X0, y1 - y0, glass.shade(col, 0.45) if dim else col, P(8)),
                                (X0, y0))
            if active:
                d.rounded_rectangle((X0 - P(2), y0 - P(2), X1 + P(2), y1 + P(2)), P(10), outline=WHITE, width=P(2))
            d.text(((X0 + X1) / 2, (y0 + y1) / 2), text, font=font(LABEL_FONTS, 8.5),
                   fill=(170, 170, 180) if dim else WHITE, anchor="mm")

        pill(k["c1"], c1, "Color 1", active=self.active == 1)
        pill(k["c2"], c2, "Color 2" if on else "Color 2 (gradient off)", active=self.active == 2 and on, dim=not on)
        # brightness of the colour being edited
        d.text((X0, P(74)), "Brightness", font=font(TEXT_FONTS, 7), fill=(200, 205, 220))
        hh, ss, vv = self._active_hsv()
        sw = X1 - X0
        ramp = np.repeat(np.array([glass.hsv(hh, ss, v) for v in np.linspace(0, 1, sw)], np.uint8)[None], P(10), 0)
        img.alpha_composite(Image.fromarray(ramp, "RGB").convert("RGBA"), (X0, P(86)))
        kx = X0 + sw * vv
        d.ellipse((kx - P(6), P(91) - P(6), kx + P(6), P(91) + P(6)), fill=WHITE, outline=(0, 0, 0), width=SS)
        # gradient switch
        d.text((X0, P(112)), "Gradient", font=font(TEXT_FONTS, 7.5), fill=(200, 205, 220), anchor="lm")
        tx = X1 - P(30)
        d.rounded_rectangle((tx, P(106), X1, P(118)), P(6), fill=(52, 199, 89) if on else (80, 84, 92))
        kx = X1 - P(12) if on else tx + P(1)
        d.ellipse((kx, P(107), kx + P(11), P(117)), fill=WHITE)
        # preview
        d.text((X0, P(126)), "Preview", font=font(TEXT_FONTS, 7), fill=(200, 205, 220))
        pw, ph = X1 - X0, P(k["preview"][1] - k["preview"][0])
        grad = np.linspace(0, 1, pw)[None, :, None]
        body = (np.array(c1, float) * (1 - grad) + np.array(c2 if on else c1, float) * grad) * np.ones((ph, 1, 1))
        gt = np.asarray(glass.glass_tile(pw, ph, (128, 128, 128), P(10))).astype(float)
        prev = Image.fromarray(np.dstack([np.clip(body * gt[..., :3] / 128.0, 0, 255), gt[..., 3:4]])
                               .astype(np.uint8), "RGBA")
        sh, pad = glass.drop_shadow(pw, ph, P(10))
        img.alpha_composite(sh, (X0 - pad, P(k["preview"][0]) - pad))
        img.alpha_composite(prev, (X0, P(k["preview"][0])))
        pv = Image.new("RGBA", img.size, (0, 0, 0, 0))
        _i_playpause(ImageDraw.Draw(pv), (X0 + X1) / 2, P((k["preview"][0] + k["preview"][1]) / 2), SS)
        img.alpha_composite(glass.with_shadow(pv))
        pill(k["done"], (52, 199, 89), "Done")
        return img

    def _picker_touch(self, state, x, y):
        k, t = self.PK, self.cfg["theme"]
        inside = lambda rng: k["x0"] <= x <= k["x1"] and rng[0] <= y <= rng[1]
        if state:
            if self.drag is None:  # what did the stylus land on?
                self.svc.click()
                if math.hypot(x - k["cx"], y - k["cy"]) <= k["r"] + 6:
                    self.drag = "wheel"
                elif inside(k["slider"]):
                    self.drag = "slider"
                elif inside(k["c1"]):
                    self.active, self.drag = 1, "none"
                elif inside(k["c2"]):
                    if t.get("gradient"):
                        self.active = 2
                    self.drag = "none"
                elif inside(k["toggle"]):
                    t["gradient"] = not t.get("gradient")
                    if not t["gradient"]:
                        self.active = 1
                    self.drag = "none"
                elif inside(k["done"]):
                    self.drag = "done"
                else:
                    self.drag = "none"
            if self.drag == "wheel":
                h, s = glass.wheel_pick(x - k["cx"], y - k["cy"], k["r"])
                self._set_active(h, s, max(self._active_hsv()[2], 0.25))
            elif self.drag == "slider":
                self._set_active(v=min(1.0, max(0.15, (x - k["x0"]) / (k["x1"] - k["x0"]))))
            self.on_change()
            return
        if self.drag == "done" and inside(k["done"]):
            self.save(self.cfg)
            self.page = self.prev_page if self.prev_page in self.cfg["pages"] else self.cfg["start_page"]
        self.drag = None
        self.on_change()

    # --- touches on the grid --------------------------------------------------
    @staticmethod
    def _repeatable(b):
        return bool(b and b.get("action")) and bool(b.get("repeat", b.get("action") in ("volume:up", "volume:down")))

    def _repeat(self, i, gen, action):
        """While the tile is held: wait REPEAT_DELAY, then act every REPEAT_EVERY."""
        time.sleep(REPEAT_DELAY)
        while self._rep_gen == gen and self.pressed == i:
            if self._inside:
                self.svc.run(action)
            time.sleep(REPEAT_EVERY)

    def touch(self, state, x, y):
        if self.page == "colors":
            return self._picker_touch(state, x, y)
        if self.page == "player":
            return self._player_touch(state, x, y)
        if state:
            if self.pressed is None:
                i = self.hit(x, y)
                if i is not None:
                    self.pressed, self._inside = i, True
                    self.svc.click()
                    b = self._buttons()[i]
                    if self._repeatable(b):  # act right away, then repeat while held
                        self.svc.run(b["action"])
                        self._rep_gen += 1
                        threading.Thread(target=self._repeat, args=(i, self._rep_gen, b["action"]),
                                         daemon=True).start()
                    self.on_change()
            else:
                self._inside = self.hit(x, y) == self.pressed  # slid off = pause repeating
            return
        if self.pressed is None:
            return
        i, self.pressed = self.pressed, None
        self._rep_gen += 1  # stop repeating
        b = self._buttons()[i] or {}
        if self._repeatable(b):  # already acted on press
            self.on_change()
            return
        if self.hit(x, y) == i:  # released on the same tile: do it
            if b.get("type") == "screen":
                self.screen_mode = SCREEN_MODES[(SCREEN_MODES.index(self.screen_mode) + 1) % 3]
                self.svc.screen_mode_changed(self.screen_mode)
            elif b.get("type") == "nowplaying":
                self.prev_page, self.page = self.page, "player"
            elif b.get("type") == "device":
                pass
            else:
                action = b.get("action") or ""
                if action == "page:colors":
                    self.prev_page, self.page, self.active = self.page, "colors", 1
                elif action.startswith("page:"):
                    if action[5:] in self.cfg["pages"]:
                        self.page = action[5:]
                else:
                    self.svc.run(action)
        self.on_change()
