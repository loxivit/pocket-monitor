"""Static 'liquid glass' drawing for the stream deck.

Everything here runs on the PC, once per change; the 3DS only receives the
finished picture, so none of this costs it anything. Drawn at 2x and scaled
down for smooth edges.
"""
import colorsys
import math
import os
from functools import lru_cache

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

SS = 2  # supersampling factor
WHITE = (255, 255, 255)


def mix(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def shade(c, f):
    return tuple(max(0, min(255, int(v * f))) for v in c)


def lighten(c, t):
    return mix(c, WHITE, t)


def hex_to_rgb(h, default=(124, 58, 237)):
    try:
        h = h.lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


def rgb_to_hex(c):
    return "#%02x%02x%02x" % tuple(c)


def hsv(h, s, v):
    return tuple(int(round(x * 255)) for x in colorsys.hsv_to_rgb(h % 1.0, s, v))


def rrect_mask(w, h, r):
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w - 1, h - 1), r, fill=255)
    return m


HERE = os.path.dirname(os.path.abspath(__file__))
TILE_MAP = os.path.join(HERE, "glass_tile.png")        # 3D-rendered neutral glass tile (Blender, see art/maps.py)
MAP_CORNER = 0.27   # fraction of the tile map that holds the rounded corner + bevel (kept unstretched)


@lru_cache(maxsize=1)
def _tile_map():
    """(luminance float array, alpha uint8 array, size) of the rendered tile, or None if it's missing."""
    try:
        im = Image.open(TILE_MAP).convert("RGBA")
    except Exception:
        return None
    a = np.asarray(im).astype(np.float32)
    lum = (0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2]) / 255.0
    alpha = a[..., 3]
    mid = float(np.median(lum[alpha > 250]))        # the face's resting tone = the user's colour exactly
    return lum, alpha, im.width, mid


def _nine_slice(arr, w, h, c_src, c_dst):
    """Resize a square map to w x h keeping the four corners undistorted (c_src px -> c_dst px)."""
    img = Image.fromarray(arr)
    S = arr.shape[0]
    out = Image.new(img.mode, (w, h))
    xs_src = [0, c_src, S - c_src, S]
    xs_dst = [0, c_dst, w - c_dst, w]
    ys_dst = [0, c_dst, h - c_dst, h]
    for i in range(3):
        for j in range(3):
            sw, dw = xs_src[i + 1] - xs_src[i], xs_dst[i + 1] - xs_dst[i]
            sh_, dh = xs_src[j + 1] - xs_src[j], ys_dst[j + 1] - ys_dst[j]
            if dw <= 0 or dh <= 0 or sw <= 0 or sh_ <= 0:
                continue
            piece = img.crop((xs_src[i], xs_src[j], xs_src[i + 1], xs_src[j + 1])).resize((dw, dh), Image.LANCZOS)
            out.paste(piece, (xs_dst[i], ys_dst[j]))
    return np.asarray(out)


@lru_cache(maxsize=256)
def glass_tile(w, h, color, r, pressed=False):
    """A glossy tile. Uses the 3D-rendered lighting map (real bevel, sheen reflection, one shared light)
    tinted with the tile's colour; falls back to the drawn version if the map file is missing.
    Cached per (size, colour) so redraws are cheap."""
    m = _tile_map()
    if m is None:
        return _flat_glass_tile(w, h, color, r, pressed)
    lum, alpha, S, mid = m
    color = tuple(color)
    if pressed:
        color = lighten(color, 0.22)
    c_dst = max(2, min(int(r * 1.45), w // 2, h // 2))
    c_src = int(S * MAP_CORNER)
    L = _nine_slice((lum * 255).astype(np.uint8), w, h, c_src, c_dst).astype(np.float32) / 255.0
    A = _nine_slice(alpha.astype(np.uint8), w, h, c_src, c_dst)
    col = np.array(color, np.float32)
    shade_ = np.clip(L / mid, 0, 1)[..., None]                    # darker than rest -> shaded colour
    lift = np.clip((L - mid) / (1 - mid), 0, 1)[..., None] ** 0.9  # brighter -> toward white (highlights)
    rgb = np.clip(col * shade_ + (255.0 - col * shade_) * lift * 0.72, 0, 255)
    # outline: same radius as the drop shadow and the old tile, anti-aliased by the render's alpha
    A = np.minimum(A.astype(np.float32), np.asarray(_aa_rrect(w, h, r)).astype(np.float32))
    out = Image.fromarray(np.dstack([rgb, A]).astype(np.uint8), "RGBA")
    # thin light rim (glass edge catching light), same as the drawn tile had
    rim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle((0, 0, w - 1, h - 1), r, outline=(255, 255, 255, 80), width=SS)
    rim.putalpha(ImageChops.multiply(rim.split()[3], Image.fromarray(A.astype(np.uint8), "L")))
    return Image.alpha_composite(out, rim)


@lru_cache(maxsize=64)
def _aa_rrect(w, h, r):
    k = 4
    m = Image.new("L", (w * k, h * k), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w * k - 1, h * k - 1), r * k, fill=255)
    return m.resize((w, h), Image.LANCZOS)


def _flat_glass_tile(w, h, color, r, pressed=False):
    """The original drawn tile (used only if glass_tile.png is missing)."""
    color = tuple(color)
    if pressed:
        color = lighten(color, 0.22)
    y = np.linspace(0, 1, h)[:, None, None]
    top = np.array(lighten(color, 0.25), float)
    bot = np.array(shade(color, 0.72), float)
    body = (top * (1 - y) + bot * y) * np.ones((1, w, 1))
    tile = Image.fromarray(body.astype(np.uint8), "RGB").convert("RGBA")
    # shine across the top, fading out by ~55% of the height
    g = Image.new("L", (w, h), 0)
    ImageDraw.Draw(g).rounded_rectangle((int(w * 0.06), int(h * 0.04), int(w * 0.94), int(h * 0.55)),
                                        max(1, int(r * 0.8)), fill=255)
    fade = (np.clip(1 - np.linspace(0, 1, h) / 0.55, 0, 1) ** 1.6 * (80 if pressed else 110))
    fade = (fade.astype(np.uint8)[:, None] * np.ones((1, w), np.uint8))
    g = ImageChops.multiply(g, Image.fromarray(fade, "L")).filter(ImageFilter.GaussianBlur(1.2 * SS))
    tile = Image.composite(Image.new("RGBA", (w, h), WHITE + (255,)), tile, g)
    # soft light pooling at the bottom
    b = Image.new("L", (w, h), 0)
    ImageDraw.Draw(b).ellipse((int(w * 0.15), int(h * 0.78), int(w * 0.85), int(h * 1.15)), fill=60)
    b = b.filter(ImageFilter.GaussianBlur(4 * SS))
    tile = Image.composite(Image.new("RGBA", (w, h), lighten(color, 0.6) + (255,)), tile, b)
    # rim
    rim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rim)
    rd.rounded_rectangle((0, 0, w - 1, h - 1), r, outline=(255, 255, 255, 90), width=SS)
    rd.rounded_rectangle((SS, SS, w - 1 - SS, h - 1 - SS), max(1, r - SS),
                         outline=(255, 255, 255, 35), width=SS)
    tile = Image.alpha_composite(tile, rim)
    tile.putalpha(rrect_mask(w, h, r))
    return tile


@lru_cache(maxsize=64)
def drop_shadow(w, h, r, alpha=110):
    pad = 6 * SS
    s = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    ImageDraw.Draw(s).rounded_rectangle((pad, pad + 2 * SS, w + pad, h + pad + 2 * SS), r,
                                        fill=(0, 0, 0, alpha))
    return s.filter(ImageFilter.GaussianBlur(3 * SS)), pad


def with_shadow(layer, strength=0.45):
    """White icons/text get a soft dark shadow so they read on any colour."""
    a = layer.split()[3]
    sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    sh.putalpha(a.point(lambda v: int(v * strength)))
    sh = sh.filter(ImageFilter.GaussianBlur(1.5 * SS))
    out = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    out.alpha_composite(sh, (0, int(1.2 * SS)))
    out.alpha_composite(layer)
    return out


def background(w, h, c1, c2):
    yy, xx = np.mgrid[0:h, 0:w]
    t = ((xx / w) * 0.6 + (yy / h) * 0.4)[..., None]
    bg = np.array(shade(c1, 0.22), float) * (1 - t) + np.array(shade(c2, 0.22), float) * t
    # soft light from the top-left (the same side the tiles are lit from)
    glow = np.clip(1 - np.hypot(xx / w - 0.15, yy / h + 0.1) / 0.9, 0, 1)[..., None] ** 2
    bg = bg + (np.array(lighten(c1, 0.5), float) - bg) * glow * 0.22
    return Image.fromarray(np.clip(bg, 0, 255).astype(np.uint8), "RGB").convert("RGBA")


@lru_cache(maxsize=8)
def color_wheel(d, value):
    """Hue around, saturation outwards, at the given brightness."""
    r = d / 2
    yy, xx = np.mgrid[0:d, 0:d]
    dx, dy = xx - r + 0.5, yy - r + 0.5
    s = np.clip(np.hypot(dx, dy) / r, 0, 1)
    h = (np.degrees(np.arctan2(-dy, dx)) % 360) / 60.0
    i = np.floor(h).astype(int) % 6
    f = h - np.floor(h)
    v = np.full_like(s, value)
    p, q, t = v * (1 - s), v * (1 - s * f), v * (1 - s * (1 - f))
    rgb = np.zeros((d, d, 3))
    for k, (a, b, c) in enumerate([(v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q)]):
        m = i == k
        rgb[m] = np.stack([a[m], b[m], c[m]], -1)
    img = Image.fromarray((rgb * 255).astype(np.uint8), "RGB").convert("RGBA")
    img.putalpha(_circle_mask(d))
    return img


@lru_cache(maxsize=8)
def _circle_mask(d):
    m = Image.new("L", (d, d), 0)
    ImageDraw.Draw(m).ellipse((0, 0, d - 1, d - 1), fill=255)
    return m


def wheel_pick(dx, dy, r):
    """Point relative to wheel centre -> (hue, saturation)."""
    h = (math.degrees(math.atan2(-dy, dx)) % 360) / 360
    s = min(1.0, math.hypot(dx, dy) / r)
    return h, s


def tray_icon(state):
    """The app's little clamshell on a coloured square. green = streaming, blue = waiting,
    red = problem, grey = stopped."""
    col = {"streaming": (40, 185, 95), "waiting": (30, 135, 230),
           "error": (225, 65, 55)}.get(state, (130, 135, 142))
    n = 256
    img = Image.new("RGBA", (n, n))
    top, low = np.array(lighten(col, 0.35)), np.array(shade(col, 0.8))
    ramp = np.linspace(0, 1, n)[:, None, None]
    img.paste(Image.fromarray(np.broadcast_to(top + (low - top) * ramp, (n, n, 3)).astype(np.uint8)),
              (0, 0), rrect_mask(n, n, n * 0.22))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((38, 34, 218, 138), 18, fill=WHITE)            # lid
    d.rounded_rectangle((58, 54, 198, 118), 8, fill=shade(col, 0.75))  # its screen
    d.rounded_rectangle((48, 150, 208, 222), 18, fill=WHITE)           # base
    d.rounded_rectangle((103, 164, 153, 208), 10, fill=(255, 170, 40))
    return img.resize((64, 64), Image.LANCZOS)
