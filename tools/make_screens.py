"""Make the 3DS app's pictures, font and icon, and the 32-64 px icons. Run after changing art/ or status texts in main.c.

    python tools/make_screens.py [preview.png]
    python tools/make_screens.py --check           only checks that the texts fit; writes nothing

Writes client/data/*.bin, client/icon.png, art/tray-32/48/64.png and art/pocket-monitor.ico.
Stops if a status() text in client/source/main.c wouldn't fit on the 3DS screen. The preview draws every one of them.
Font: Aileron (CC0 public domain, https://dotcolon.net/fonts/aileron, built into Pillow 10.1 or newer).
"""
import os
import re
import sys
import zlib

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ART, DATA = os.path.join(ROOT, "art"), os.path.join(ROOT, "client", "data")
CELL_W, CELL_H, PAD = 24, 24, 2     # same numbers in main.c
SIZES = (14, 18)                    # body, title
fonts = [ImageFont.load_default(s) for s in SIZES]


def framebuffer(im):
    """RGB565, rotated like the 3DS framebuffer. A little dither hides bands in the sky."""
    a = np.asarray(im.convert("RGB"), dtype=np.float32)
    bayer = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) / 16 - 0.47
    d = np.tile(bayer, (a.shape[0] // 4, a.shape[1] // 4))[..., None] * np.array([8, 4, 8])
    a = np.rot90(np.clip(a + d, 0, 255).astype(np.uint16), k=-1)
    return (((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)).astype("<u2").tobytes()


def glyphs():
    """Per size: 95 widths, then 95 cells of 8-bit coverage, for the characters ' ' to '~'."""
    widths, cells = b"", b""
    for f in fonts:
        for c in map(chr, range(32, 127)):
            im = Image.new("L", (CELL_W, CELL_H))
            ImageDraw.Draw(im).text((PAD, 0), c, font=f, fill=255)
            widths += bytes([round(f.getlength(c))])
            cells += im.tobytes()
    return widths, cells


widths, cells = glyphs()


def draw(px, x, y, size, color, text):
    """What draw_text() in main.c does. Returns the right edge of the longest line."""
    x0, right = x, x
    for c in text:
        if c == "\n":
            x, y = x0, y + SIZES[size] + 2
            continue
        g = size * 95 + ord(c) - 32
        a = np.frombuffer(cells, np.uint8, CELL_W * CELL_H, g * CELL_W * CELL_H).reshape(CELL_H, CELL_W, 1) / 255
        part = px[y:y + CELL_H, x - PAD:x - PAD + CELL_W]
        part[:] = part + (np.array(color) - part) * a[:part.shape[0], :part.shape[1]]
        x += widths[g]
        right = max(right, x)
    return right


def screens():
    """Every status() text in main.c, with its %-codes filled in by the longest likely value."""
    src = open(os.path.join(ROOT, "client", "source", "main.c"), encoding="utf-8").read()
    fill = {"%s": "255.255.255.255", "%u": "47172", "%d": "-110", "%lu": "1500", "%08lx": "D8A0A3FF", "%.1f": "59.9"}
    for m in re.finditer(r'\n\s+(?:if \([^\n]*\) )?status\(((?:\s*"(?:[^"\\]|\\.)*")+)', src):
        t = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', m[1])).replace("\\n", "\n").replace("\\'", "'")
        yield re.sub(r"%(?:lu|08lx|\.1f|[sud])", lambda c: fill[c[0]], t.replace("240%s", "240 (wide)"))
    help_text = re.search(r'#define HELP_TEXT ((?:"[^"]*"[\s\\]*)+)', src)[1]
    yield None, "".join(re.findall(r'"([^"]*)"', help_text)).replace("\\n", "\n")


def main():
    top, bottom = (Image.open(os.path.join(ART, f)).convert("RGB") for f in ("3ds-top-400x240.png", "3ds-bottom-320x240.png"))
    bottom.paste("white", (0, 184), Image.new("L", (320, 56), 130))  # lighter strip so the button help is readable
    *texts, (_, help_text) = screens()
    shots, bad = [], []
    for t in texts:
        title, _, body = t.partition("\n")
        px = np.array(bottom, dtype=np.float32)
        right = max(draw(px, 40, 40, 1, (255, 255, 255), title), draw(px, 40, 62, 0, (225, 240, 255), body.rstrip("\n")))
        lines = body.rstrip("\n").count("\n") + 1
        if right > 288 or lines > 7:
            bad.append(f"{title!r}: {right} px wide (288 fits), {lines} lines (7 fit)")
        if draw(px, 12, 188, 0, (10, 58, 117), help_text) > 312 or help_text.count("\n") > 2:
            bad.append("HELP_TEXT is too big")
        shots.append(Image.fromarray(px.clip(0, 255).astype(np.uint8)))
    assert len(texts) >= 15, f"only {len(texts)} texts found in main.c"
    check = "--check" in sys.argv
    if len(sys.argv) > 1 and not check:
        sheet = Image.new("RGB", (4 * 330, (len(shots) + 3) // 4 * 250))
        for i, s in enumerate(shots):
            sheet.paste(s, (i % 4 * 330, i // 4 * 250))
        sheet.save(sys.argv[1])
    if bad:
        sys.exit("Too big for the 3DS screen:\n  " + "\n  ".join(bad))
    if check:
        return print(f"{len(texts)} texts fit")

    os.makedirs(DATA, exist_ok=True)
    for name, raw in (("top", framebuffer(top)), ("bottom", framebuffer(bottom)), ("font", widths + cells)):
        with open(os.path.join(DATA, name + ".bin"), "wb") as f:
            f.write(zlib.compress(raw, 9))
    make_icons()
    print(f"{len(texts)} texts fit; pictures, font and icons written")


def make_icons():
    """Small icons: a closer crop of the 3D render, or the 3DS is too small to see."""
    crop = Image.open(os.path.join(ART, "renders", "final_icon.png")).convert("RGB").crop((190, 150, 860, 820))
    crop.resize((48, 48), Image.LANCZOS).save(os.path.join(ROOT, "client", "icon.png"))  # 3DS icons are square, no see-through
    n = 512
    big, mask = crop.resize((n, n), Image.LANCZOS).convert("RGBA"), Image.new("L", (n, n))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, n - 1, n - 1), n * 0.22, fill=255)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, n - 1, n - 1), n * 0.22, outline="white", width=14)
    big.putalpha(mask)
    icons = {p: Image.open(os.path.join(ART, f"tray-{p}.png")) for p in (16, 24, 128, 256)}
    for p in (32, 48, 64):
        icons[p] = big.resize((p, p), Image.LANCZOS)
        icons[p].save(os.path.join(ART, f"tray-{p}.png"))
    icons[256].save(os.path.join(ART, "pocket-monitor.ico"), sizes=[(p, p) for p in sorted(icons)],
                    append_images=[icons[p] for p in sorted(icons) if p != 256])


main()
