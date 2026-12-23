"""Picture of the stream deck's pages:  python art/src/deck_shot.py host out.png"""
import sys, json, os, tempfile
sys.path.insert(0, sys.argv[1])
import deck
cfg = deck.load_deck(os.path.join(tempfile.mkdtemp(), "deck.json"))
d = deck.Deck(cfg)
out = sys.argv[2]
from PIL import Image
imgs = []
for page in ("grid", "player", "colors"):
    d.page = page if page != "grid" else d.cfg["start_page"]
    try:
        imgs.append(d.render_image())
    except Exception as e:
        print(page, "failed:", repr(e))
sheet = Image.new("RGB", (len(imgs) * 330, 240), (20, 20, 20))
for i, im in enumerate(imgs):
    sheet.paste(im, (i * 330, 0))
sheet.save(out); print("pages", len(imgs))
