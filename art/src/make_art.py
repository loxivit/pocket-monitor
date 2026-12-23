"""Pocket Monitor art — Frutiger Aero / glass style. Original drawing, no Nintendo marks.
Outputs PNGs (and a .ico) into ./out. Run: python3 make_art.py"""
import math, os, random
import cairocffi as cairo
from PIL import Image

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
os.makedirs(OUT, exist_ok=True)
FONT = "Poppins"

# deck tile colours (stream deck default is violet -> sky blue; add aero green + amber)
TILES = [("#7c3aed", "#a78bfa"), ("#0ea5e9", "#7dd3fc"), ("#16a34a", "#86efac"), ("#f59e0b", "#fde68a")]


def rgb(h, a=1.0):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (a,)


def rrect(c, x, y, w, h, r):
    r = min(r, w / 2, h / 2)
    c.new_sub_path()
    c.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    c.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    c.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    c.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    c.close_path()


def lin(x0, y0, x1, y1, stops):
    g = cairo.LinearGradient(x0, y0, x1, y1)
    for off, col in stops:
        g.add_color_stop_rgba(off, *col)
    return g


def sky(c, w, h, hill=True):
    c.set_source(lin(0, 0, 0, h, [(0, rgb("#d9f3ff")), (0.45, rgb("#6cc4ff")), (1, rgb("#1677d2"))]))
    c.rectangle(0, 0, w, h); c.fill()
    # sun glow top-right
    g = cairo.RadialGradient(w * 0.82, h * 0.05, 0, w * 0.82, h * 0.05, max(w, h) * 0.55)
    g.add_color_stop_rgba(0, 1, 1, 1, 0.85); g.add_color_stop_rgba(1, 1, 1, 1, 0)
    c.set_source(g); c.rectangle(0, 0, w, h); c.fill()
    if hill:
        for i, (cx, cy, rx, ry, a, b) in enumerate([
            (w * 0.25, h * 1.18, w * 0.75, h * 0.42, "#b6f07a", "#3e9e2f"),
            (w * 0.85, h * 1.22, w * 0.65, h * 0.40, "#a3e86a", "#2f8a27")]):
            c.save(); c.translate(cx, cy); c.scale(rx, ry)
            c.arc(0, 0, 1, 0, 2 * math.pi); c.restore()
            c.set_source(lin(0, cy - ry, 0, cy, [(0, rgb(a)), (1, rgb(b))])); c.fill()
            # glossy rim on the hill
            c.save(); c.translate(cx, cy); c.scale(rx, ry)
            c.arc(0, 0, 1, math.pi * 1.08, math.pi * 1.92); c.restore()
            c.set_source_rgba(1, 1, 1, 0.35); c.set_line_width(max(1.5, h * 0.008)); c.stroke()


def cloud(c, x, y, s, a=0.85):
    for dx, dy, r in [(0, 0, 1.0), (0.9, -0.35, 1.2), (1.9, 0, 0.95), (0.95, 0.25, 1.05)]:
        g = cairo.RadialGradient(x + dx * s, y + dy * s, 0, x + dx * s, y + dy * s, r * s)
        g.add_color_stop_rgba(0, 1, 1, 1, a); g.add_color_stop_rgba(0.7, 1, 1, 1, a * 0.6)
        g.add_color_stop_rgba(1, 1, 1, 1, 0)
        c.set_source(g); c.arc(x + dx * s, y + dy * s, r * s, 0, 2 * math.pi); c.fill()


def bubble(c, x, y, r):
    g = cairo.RadialGradient(x, y, r * 0.2, x, y, r)
    g.add_color_stop_rgba(0, 1, 1, 1, 0.02); g.add_color_stop_rgba(0.8, 1, 1, 1, 0.10)
    g.add_color_stop_rgba(1, 1, 1, 1, 0.55)
    c.set_source(g); c.arc(x, y, r, 0, 2 * math.pi); c.fill()
    c.set_source_rgba(1, 1, 1, 0.7); c.set_line_width(max(0.6, r * 0.05))
    c.arc(x, y, r * 0.98, 0, 2 * math.pi); c.stroke()
    # specular
    c.save(); c.translate(x - r * 0.38, y - r * 0.42); c.rotate(-0.6); c.scale(r * 0.28, r * 0.14)
    c.arc(0, 0, 1, 0, 2 * math.pi); c.restore()
    c.set_source_rgba(1, 1, 1, 0.9); c.fill()


def gloss(c, x, y, w, h, r, strength=0.55):
    """white sheen over the top ~half of a rounded shape"""
    c.save(); rrect(c, x, y, w, h, r); c.clip()
    c.set_source(lin(0, y, 0, y + h * 0.55, [(0, (1, 1, 1, strength)), (1, (1, 1, 1, 0.04))]))
    c.save(); c.translate(x + w / 2, y - h * 0.15); c.scale(w * 0.62, h * 0.62)
    c.arc(0, 0, 1, 0, 2 * math.pi); c.restore(); c.fill()
    c.restore()


def glass_panel(c, x, y, w, h, r, tint=("#ffffff", 0.18), border=0.75, lw=1.5):
    c.set_source_rgba(*rgb(tint[0], tint[1])); rrect(c, x, y, w, h, r); c.fill()
    gloss(c, x, y, w, h, r, 0.5)
    c.set_source_rgba(1, 1, 1, border); c.set_line_width(lw); rrect(c, x + lw / 2, y + lw / 2, w - lw, h - lw, r); c.stroke()


def tile(c, x, y, s, cols, lw):
    a, b = cols
    rrect(c, x, y, s, s, s * 0.24)
    c.set_source(lin(0, y, 0, y + s, [(0, rgb(b)), (1, rgb(a))])); c.fill()
    gloss(c, x, y, s, s, s * 0.24, 0.6)
    c.set_source_rgba(1, 1, 1, 0.8); c.set_line_width(lw); rrect(c, x + lw / 2, y + lw / 2, s - lw, s - lw, s * 0.24); c.stroke()


def mini_scene(c, x, y, w, h, r):
    """what's 'on' the top screen: a tiny sky + window, so it reads as a monitor"""
    c.save(); rrect(c, x, y, w, h, r); c.clip()
    c.set_source(lin(0, y, 0, y + h, [(0, rgb("#e9f8ff")), (1, rgb("#58b8ff"))])); c.rectangle(x, y, w, h); c.fill()
    c.save(); c.translate(x + w * 0.5, y + h * 1.25); c.scale(w * 0.75, h * 0.55); c.arc(0, 0, 1, 0, 2 * math.pi); c.restore()
    c.set_source(lin(0, y + h * 0.7, 0, y + h, [(0, rgb("#a8ec6f")), (1, rgb("#3f9f30"))])); c.fill()
    # a little app window
    wx, wy, ww, wh = x + w * 0.16, y + h * 0.16, w * 0.52, h * 0.5
    c.set_source_rgba(1, 1, 1, 0.92); rrect(c, wx, wy, ww, wh, h * 0.06); c.fill()
    c.set_source(lin(0, wy, 0, wy + wh * 0.22, [(0, rgb("#5ec2ff")), (1, rgb("#1f86e0"))]))
    rrect(c, wx, wy, ww, wh * 0.22, h * 0.06); c.fill()
    c.set_source_rgba(*rgb("#1f86e0", 0.55))
    c.move_to(wx + ww * 0.42, wy + wh * 0.42); c.line_to(wx + ww * 0.42, wy + wh * 0.82)
    c.line_to(wx + ww * 0.66, wy + wh * 0.62); c.close_path(); c.fill()  # play triangle
    c.restore()


def device(c, cx, cy, s, detail=True):
    """the Pocket Monitor mark: a glass clamshell — monitor on top, deck tiles below. s = overall height"""
    lw = max(1.0, s * 0.018)
    tw, th = s * 1.0, s * 0.58          # top shell
    bw, bh = s * 0.86, s * 0.40         # bottom shell
    gap = s * 0.02
    tx, ty = cx - tw / 2, cy - (th + gap + bh) / 2
    bx, by = cx - bw / 2, ty + th + gap
    # soft drop shadow
    c.save(); c.translate(cx, by + bh + s * 0.05); c.scale(s * 0.5, s * 0.06); c.arc(0, 0, 1, 0, 2 * math.pi); c.restore()
    c.set_source_rgba(0, 0.15, 0.35, 0.25); c.fill()
    for (x, y, w, h) in ((tx, ty, tw, th), (bx, by, bw, bh)):
        c.set_source(lin(0, y, 0, y + h, [(0, rgb("#ffffff", 0.55)), (1, rgb("#bfe6ff", 0.35))]))
        rrect(c, x, y, w, h, s * 0.09); c.fill()
        c.set_source_rgba(1, 1, 1, 0.95); c.set_line_width(lw); rrect(c, x + lw / 2, y + lw / 2, w - lw, h - lw, s * 0.09); c.stroke()
    # top screen
    m = s * 0.07
    mini_scene(c, tx + m, ty + m, tw - 2 * m, th - 2 * m, s * 0.04)
    c.set_source_rgba(*rgb("#0b4f8f", 0.5)); c.set_line_width(lw * 0.8)
    rrect(c, tx + m, ty + m, tw - 2 * m, th - 2 * m, s * 0.04); c.stroke()
    # bottom: deck tiles
    n = 2 if not detail else 4
    pad = s * 0.06
    avail_w, avail_h = bw - 2 * pad, bh - 2 * pad
    rows = 1
    ts = min(avail_h, (avail_w - (n - 1) * pad * 0.6) / n)
    ox = bx + (bw - (n * ts + (n - 1) * pad * 0.6)) / 2
    oy = by + (bh - ts) / 2
    for i in range(n):
        tile(c, ox + i * (ts + pad * 0.6), oy, ts, TILES[i % 4], max(0.8, lw * 0.7))
    # whole-device sheen
    gloss(c, tx, ty, tw, th, s * 0.09, 0.35)


def surface(w, h):
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    return s, cairo.Context(s)


def save(surf, name, size=None):
    p = os.path.join(OUT, name)
    surf.write_to_png(p)
    if size:
        Image.open(p).resize(size, Image.LANCZOS).save(p)
    return p


def orb_icon(px, detail=True):
    """rounded-square aqua orb app icon"""
    S = px * 4
    surf, c = surface(S, S)
    r = S * 0.22
    rrect(c, 0, 0, S, S, r); c.clip()
    sky(c, S, S)
    if detail:
        cloud(c, S * 0.08, S * 0.22, S * 0.09, 0.8)
        bubble(c, S * 0.86, S * 0.30, S * 0.07)
        bubble(c, S * 0.12, S * 0.62, S * 0.045)
    device(c, S * 0.5, S * 0.52, S * (0.62 if detail else 0.80), detail)
    c.reset_clip()
    gloss(c, 0, 0, S, S, r, 0.45)
    c.set_source_rgba(1, 1, 1, 0.85); c.set_line_width(S * 0.02); rrect(c, S * 0.01, S * 0.01, S * 0.98, S * 0.98, r); c.stroke()
    return surf


def fit_size(c, text, size, max_w, weight):
    c.select_font_face(FONT, cairo.FONT_SLANT_NORMAL, weight)
    c.set_font_size(size)
    w = c.text_extents(text)[4]
    return size * min(1.0, max_w / w)


def wordmark(c, x, y, size, align="left", sub=None, max_w=None):
    if max_w:
        size = fit_size(c, "Pocket Monitor", size, max_w, cairo.FONT_WEIGHT_BOLD)
    c.select_font_face(FONT, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    c.set_font_size(size)
    text = "Pocket Monitor"
    ext = c.text_extents(text)
    if align == "center":
        x -= ext[4] / 2
    # shadow
    c.move_to(x + size * 0.03, y + size * 0.05); c.text_path(text)
    c.set_source_rgba(0, 0.2, 0.45, 0.35); c.fill()
    # glossy fill
    c.move_to(x, y); c.text_path(text)
    c.set_source(lin(0, y - size * 0.8, 0, y, [(0, rgb("#ffffff")), (0.55, rgb("#f2fbff")), (0.56, rgb("#cdeeff")), (1, rgb("#ffffff"))]))
    c.fill_preserve(); c.set_source_rgba(*rgb("#0d5fa8", 0.65)); c.set_line_width(size * 0.025); c.stroke()
    if sub:
        c.select_font_face(FONT, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        c.set_font_size(fit_size(c, sub, size * 0.34, ext[4], cairo.FONT_WEIGHT_NORMAL))
        se = c.text_extents(sub)
        sx = x if align == "left" else x + ext[4] / 2 - se[4] / 2
        c.move_to(sx, y + size * 0.62); c.set_source_rgba(1, 1, 1, 0.95); c.show_text(sub)


def scatter_bubbles(c, w, h, n, seed, rmin, rmax, avoid=None):
    rnd = random.Random(seed)
    for _ in range(n):
        x, y = rnd.uniform(0, w), rnd.uniform(0, h * 0.85)
        if avoid and avoid[0] < x < avoid[2] and avoid[1] < y < avoid[3]:
            continue
        bubble(c, x, y, rnd.uniform(rmin, rmax))


def banner(w, h, sub, seed=7):
    surf, c = surface(w, h)
    sky(c, w, h)
    cloud(c, w * 0.05, h * 0.18, h * 0.08)
    cloud(c, w * 0.62, h * 0.12, h * 0.06, 0.7)
    cloud(c, w * 0.80, h * 0.40, h * 0.05, 0.6)
    scatter_bubbles(c, w, h, 14, seed, h * 0.015, h * 0.06, avoid=(w * 0.1, h * 0.2, w * 0.42, h * 0.85))
    device(c, w * 0.26, h * 0.5, h * 0.62)
    wordmark(c, w * 0.47, h * 0.53, h * 0.16, "left", sub, max_w=w * 0.49)
    return surf


def screen(w, h, top, seed):
    surf, c = surface(w, h)
    sky(c, w, h)
    cloud(c, w * 0.06, h * 0.16, h * 0.07, 0.75)
    cloud(c, w * 0.70, h * 0.10, h * 0.05, 0.6)
    scatter_bubbles(c, w, h, 7, seed, h * 0.02, h * 0.06)
    if top:
        device(c, w * 0.5, h * 0.36, h * 0.40)
        wordmark(c, w * 0.5, h * 0.72, h * 0.11, "center", max_w=w * 0.8)
    else:
        # glass card where the status / PIN text goes
        glass_panel(c, w * 0.08, h * 0.18, w * 0.84, h * 0.58, h * 0.07, lw=1.5)
    return surf


if __name__ == "__main__":
    files = []
    files.append(save(orb_icon(48), "icon-48.png", (48, 48)))          # 3DS homebrew icon (SMDH)
    for px in (16, 24, 32, 48, 64, 128, 256):
        files.append(save(orb_icon(px, detail=px >= 32), f"tray-{px}.png", (px, px)))
    Image.open(os.path.join(OUT, "tray-256.png")).save(
        os.path.join(OUT, "pocket-monitor.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    files.append(save(banner(1280, 640, "your 3DS as a real second monitor + stream deck"), "social-preview-1280x640.png"))
    files.append(save(banner(1600, 480, "your 3DS as a real second monitor + stream deck", seed=11), "readme-header.png"))
    files.append(save(screen(400, 240, True, 3), "3ds-top-400x240.png"))
    files.append(save(screen(320, 240, False, 5), "3ds-bottom-320x240.png"))
    print("\n".join(files))
