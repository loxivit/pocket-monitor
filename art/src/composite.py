"""Turn the 3D renders into the final asset set (2D layout + text on top of the renders)."""
import sys, os, math
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cairocffi as cairo
from PIL import Image, ImageFilter
from make_art import rgb, rrect, lin, gloss, tile, TILES, fit_size

H = os.path.join(HERE, "..", "renders", "")
OUT = os.path.join(HERE, "..", "")
os.makedirs(OUT, exist_ok=True)
NAVY, NAVY2 = "#0a3a75", "#13508f"


def pil_to_surface(im):
    im = im.convert("RGBA")
    r, g, b, a = im.split()
    data = bytearray(Image.merge("RGBA", (b, g, r, a)).tobytes())
    return cairo.ImageSurface.create_for_data(data, cairo.FORMAT_ARGB32, im.width, im.height), data


def surface_to_pil(s):
    w, h = s.get_width(), s.get_height()
    b, g, r, a = Image.frombuffer("RGBA", (w, h), bytes(s.get_data()), "raw", "RGBA", 0, 1).split()
    return Image.merge("RGBA", (r, g, b, a))


def title(c, text, cx, y, size, max_w, sub=None, sub_ratio=0.32):
    size = fit_size(c, text, size, max_w, cairo.FONT_WEIGHT_BOLD)
    c.select_font_face("Poppins", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    c.set_font_size(size)
    w = c.text_extents(text)[4]
    x = cx - w / 2
    # soft white glow behind navy text (aero 'bloom'), then the text
    for r_, a_ in ((size * 0.16, 0.10), (size * 0.09, 0.18), (size * 0.04, 0.35)):
        c.move_to(x, y); c.text_path(text)
        c.set_source_rgba(1, 1, 1, a_); c.set_line_width(r_ * 2); c.set_line_join(cairo.LINE_JOIN_ROUND); c.stroke()
    c.move_to(x, y); c.text_path(text)
    c.set_source(lin(0, y - size * 0.8, 0, y, [(0, rgb("#1d6fc4")), (1, rgb(NAVY))])); c.fill()
    if sub:
        ss = fit_size(c, sub, size * sub_ratio, max_w, cairo.FONT_WEIGHT_NORMAL)
        c.select_font_face("Poppins", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        c.set_font_size(ss)
        sw = c.text_extents(sub)[4]
        sy = y + size * 0.55
        c.move_to(cx - sw / 2, sy); c.text_path(sub)
        c.set_source_rgba(1, 1, 1, 0.55); c.set_line_width(ss * 0.18); c.stroke()
        c.move_to(cx - sw / 2, sy); c.set_source_rgba(*rgb(NAVY2)); c.show_text(sub)


def compose(base, fn, name):
    surf, keep = pil_to_surface(base)
    c = cairo.Context(surf)
    fn(c, base.width, base.height)
    surf.flush()
    im = surface_to_pil(surf).convert("RGB")
    im.save(OUT + name)
    return im


TAG = "Your 3DS as a real second monitor + stream deck"

# ---- social preview 1280x640 ----
hero = Image.open(H + "final_hero.png").convert("RGB")
soc = hero.resize((1280, 640), Image.LANCZOS)
compose(soc, lambda c, w, h: title(c, "Pocket Monitor", w / 2, h * 0.17, h * 0.15, w * 0.6, TAG), "social-preview-1280x640.png")

# ---- README header 1600x480: blurred scene fill, hero on the right (faded edge), title on the left ----
fill = hero.resize((1600, 800), Image.LANCZOS).crop((0, 160, 1600, 640)).filter(ImageFilter.GaussianBlur(28))
right = hero.resize((960, 480), Image.LANCZOS)
mask = Image.new("L", (960, 480), 255)
for x in range(220):
    for y in range(480):
        mask.putpixel((x, y), int(255 * (x / 220) ** 1.5))
fill.paste(right, (640, 0), mask)
compose(fill, lambda c, w, h: title(c, "Pocket Monitor", w * 0.24, h * 0.52, h * 0.20, w * 0.42, "Your 3DS as a real second monitor + stream deck", 0.30), "readme-header.png")

# ---- 3DS top screen 400x240 ----
top = Image.open(H + "final_top.png").convert("RGB").resize((400, 240), Image.LANCZOS)
compose(top, lambda c, w, h: title(c, "Pocket Monitor", w / 2, h * 0.18, h * 0.14, w * 0.7), "3ds-top-400x240.png")

# ---- 3DS bottom screen 320x240: blurred scene + dark glass card for status/PIN text ----
bot = hero.crop((int(hero.width * 0.45), int(hero.height * 0.25), int(hero.width * 0.45) + 960, int(hero.height * 0.25) + 720))
bot = bot.resize((320, 240), Image.LANCZOS).filter(ImageFilter.GaussianBlur(6))


def card(c, w, h):
    x, y, cw, ch, r = w * 0.07, h * 0.14, w * 0.86, h * 0.62, 14
    c.set_source_rgba(*rgb("#062a57", 0.62)); rrect(c, x, y, cw, ch, r); c.fill()
    gloss(c, x, y, cw, ch, r, 0.28)
    c.set_source_rgba(1, 1, 1, 0.7); c.set_line_width(1.5); rrect(c, x + 0.75, y + 0.75, cw - 1.5, ch - 1.5, r); c.stroke()


compose(bot, card, "3ds-bottom-320x240.png")

# ---- app icon: rounded-square crop of the icon render + glass rim ----
ic = Image.open(H + "final_icon.png").convert("RGB")


def icon_from_render(px):
    S = 512
    base = ic.resize((S, S), Image.LANCZOS)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, S, S)
    c = cairo.Context(surf)
    src, keep = pil_to_surface(base)
    r = S * 0.22
    rrect(c, 0, 0, S, S, r); c.clip()
    c.set_source_surface(src, 0, 0); c.paint()
    c.reset_clip()
    gloss(c, 0, 0, S, S, r, 0.30)
    c.set_source_rgba(1, 1, 1, 0.85); c.set_line_width(S * 0.018); rrect(c, S * 0.009, S * 0.009, S * 0.982, S * 0.982, r); c.stroke()
    surf.flush()
    return surface_to_pil(surf).resize((px, px), Image.LANCZOS)


def icon_small(px):
    """hand-simplified icon for 16-24 px: sky square + white clamshell silhouette + one bright tile"""
    S = px * 8
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, S, S)
    c = cairo.Context(surf)
    r = S * 0.22
    rrect(c, 0, 0, S, S, r)
    c.set_source(lin(0, 0, 0, S, [(0, rgb("#7fd3ff")), (1, rgb("#0d6fd6"))])); c.fill()
    # lid (monitor)
    c.set_source_rgba(1, 1, 1, 1); rrect(c, S * 0.17, S * 0.14, S * 0.66, S * 0.40, S * 0.07); c.fill()
    c.set_source(lin(0, S * 0.2, 0, S * 0.5, [(0, rgb("#2aa7ff")), (1, rgb("#0b5cc0"))])); rrect(c, S * 0.24, S * 0.21, S * 0.52, S * 0.26, S * 0.03); c.fill()
    # base
    c.set_source_rgba(1, 1, 1, 1); rrect(c, S * 0.20, S * 0.58, S * 0.60, S * 0.28, S * 0.07); c.fill()
    tile(c, S * 0.40, S * 0.63, S * 0.20, TILES[3], S * 0.015)
    surf.flush()
    return surface_to_pil(surf).resize((px, px), Image.LANCZOS)


for px in (16, 24, 128, 256):
    (icon_small(px) if px <= 24 else icon_from_render(px)).save(OUT + f"tray-{px}.png")
# 32-64 px, the .ico and the 3DS app's pictures: run tools/make_screens.py next
print("done")
