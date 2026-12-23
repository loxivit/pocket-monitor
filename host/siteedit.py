"""Edit the stream deck's website buttons (YouTube, Hulu, ...) without touching JSON.

Opened from the tray menu: one row per website button with its name and address.
- The main page's website buttons can be changed.
- "+ Add site" adds more; they live on a "Sites" page (up to 11), reached from a
  "More sites" tile on the More page (it takes Pull window's spot, which the
  3DS SELECT button already does). Removing every extra site puts it back.
Saving rewrites deck.json; each button's icon follows its site automatically.
"""
import urllib.parse

from deck import load_deck, save_deck

SITES_PAGE = "sites"
MAX_EXTRA = 11  # 12 tiles on a page, one is Back
ENTRY = {"label": "More sites", "icon": "@globe", "action": "page:" + SITES_PAGE}
PULL = {"label": "Pull window", "icon": "@pull", "action": "window:pull"}


def site_tiles(cfg):
    """[(page, index, label, url)] for every website button, main pages first."""
    out = []
    for page, btns in cfg["pages"].items():
        if page == SITES_PAGE:
            continue
        for i, b in enumerate(btns):
            if b and str(b.get("action", "")).startswith("site:"):
                out.append((page, i, b.get("label", ""), b["action"][5:]))
    return out


def extra_sites(cfg):
    """[(label, url)] on the Sites page."""
    return [(b.get("label", ""), b["action"][5:]) for b in cfg["pages"].get(SITES_PAGE, [])
            if b and str(b.get("action", "")).startswith("site:")]


def normalize(url):
    """'netflix.com' -> ('https://netflix.com', 'netflix.com'). Raises ValueError."""
    url = url.strip()
    if not url:
        raise ValueError("an address is empty")
    if "://" not in url:
        url = "https://" + url
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname or "." not in p.hostname or " " in url:
        raise ValueError(f"'{url}' doesn't look like a web address")
    host = p.hostname.lower()
    if host.startswith("www."):
        host = host[4:]
    return url, host


def _tile(label, url, old=None):
    """old: the button as it is now. Same address: keep its icon and anything else set by hand."""
    old = old if old and old["action"] == "site:" + url else {}
    if old and label == old.get("label"):
        return old
    url, host = normalize(url)
    label = label.strip() or host.split(".")[0].capitalize()
    return {"icon": "site:" + host, **old, "label": label[:20], "action": "site:" + url}


def apply(cfg, edits, extras=()):
    """edits: [(page, index, label, url)] for existing buttons;
    extras: [(label, url)] for the Sites page. Updates cfg in place. Raises ValueError."""
    tiles = [(page, i, _tile(label, url, cfg["pages"][page][i])) for page, i, label, url in edits]
    had = {b["action"][5:]: b for b in cfg["pages"].get(SITES_PAGE, [])
           if b and str(b.get("action", "")).startswith("site:")}
    extra = [_tile(label, url, had.get(url)) for label, url in extras if (label.strip() or url.strip())]
    if len(extra) > MAX_EXTRA:
        raise ValueError(f"at most {MAX_EXTRA} extra sites")
    for page, i, t in tiles:  # validate everything first, then change
        cfg["pages"][page][i].update(t)
    more = cfg["pages"].get("more", [])
    entry_at = next((k for k, b in enumerate(more) if b and b.get("action") == ENTRY["action"]), None)
    if extra:
        cfg["pages"][SITES_PAGE] = extra + [None] * (MAX_EXTRA - len(extra)) + [
            {"label": "Back", "icon": "@back", "action": "page:more"}]
        if entry_at is None and "more" in cfg["pages"]:
            spot = next((k for k, b in enumerate(more) if b and b.get("action") == "window:pull"), None)
            if spot is None:
                spot = next((k for k, b in enumerate(more) if not b), None)
            if spot is None:
                raise ValueError("the More page has no free spot for a 'More sites' button")
            while len(more) <= spot:
                more.append(None)
            more[spot] = dict(ENTRY)
    else:
        cfg["pages"].pop(SITES_PAGE, None)
        if entry_at is not None:
            more[entry_at] = dict(PULL)
    return cfg


def open_dialog(deck_path, on_saved=None):
    """Small window (tkinter) to edit the website buttons. Blocks until closed."""
    import tkinter as tk
    from tkinter import messagebox

    cfg = load_deck(deck_path)
    root = tk.Tk()
    root.title("Pocket Monitor - website buttons")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    tk.Label(root, text="Each button opens the site full screen on the 3DS screen.\n"
                        "Address: like netflix.com or https://www.twitch.tv\n"
                        "Extra sites go on a 'Sites' page (More > More sites).",
             justify="left").grid(row=0, column=0, padx=12, pady=(12, 6), sticky="w")
    table = tk.Frame(root)
    table.grid(row=1, column=0, padx=12, sticky="w")
    fixed = [(p, i, tk.StringVar(value=l), tk.StringVar(value=u)) for p, i, l, u in site_tiles(cfg)]
    extras = [(tk.StringVar(value=l), tk.StringVar(value=u)) for l, u in extra_sites(cfg)]

    def draw():
        for w in table.winfo_children():
            w.destroy()
        tk.Label(table, text="Name on the button").grid(row=0, column=1, sticky="w", padx=4)
        tk.Label(table, text="Address").grid(row=0, column=2, sticky="w", padx=4)
        r = 1
        for k, (_, _, lv, uv) in enumerate(fixed):
            tk.Label(table, text=f"Main page {k + 1}").grid(row=r, column=0, sticky="w", pady=2)
            tk.Entry(table, textvariable=lv, width=16).grid(row=r, column=1, padx=4, pady=2)
            tk.Entry(table, textvariable=uv, width=34).grid(row=r, column=2, padx=4, pady=2)
            r += 1
        for k, (lv, uv) in enumerate(extras):
            tk.Label(table, text=f"Sites page {k + 1}").grid(row=r, column=0, sticky="w", pady=2)
            tk.Entry(table, textvariable=lv, width=16).grid(row=r, column=1, padx=4, pady=2)
            tk.Entry(table, textvariable=uv, width=34).grid(row=r, column=2, padx=4, pady=2)
            tk.Button(table, text="Remove", command=lambda k=k: (extras.pop(k), draw())).grid(row=r, column=3, padx=4)
            r += 1
        add.config(state="normal" if len(extras) < MAX_EXTRA else "disabled")

    def add_row():
        extras.append((tk.StringVar(), tk.StringVar()))
        draw()

    def save():
        try:
            apply(cfg, [(p, i, l.get(), u.get()) for p, i, l, u in fixed],
                  [(l.get(), u.get()) for l, u in extras])
        except ValueError as e:
            messagebox.showerror("Pocket Monitor", str(e), parent=root)
            return
        save_deck(deck_path, cfg)
        if on_saved:
            on_saved()
        root.destroy()

    bar = tk.Frame(root)
    bar.grid(row=2, column=0, pady=12, padx=12, sticky="we")
    add = tk.Button(bar, text="+ Add site", width=12, command=add_row)
    add.pack(side="left")
    tk.Button(bar, text="Cancel", width=10, command=root.destroy).pack(side="right", padx=(6, 0))
    tk.Button(bar, text="Save", width=10, command=save, default="active").pack(side="right")
    root.bind("<Return>", lambda e: save())
    root.bind("<Escape>", lambda e: root.destroy())
    draw()
    root.mainloop()


if __name__ == "__main__":  # its own program: see run_editor in deckedit.py
    import sys
    open_dialog(sys.argv[1], on_saved=lambda: print("saved", flush=True))
