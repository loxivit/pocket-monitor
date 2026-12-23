"""Edit the stream deck in a window: click a button on the picture, change it on the right.

The tray menu starts this as a program of its own (run_editor), because tkinter windows
opened inside the tray app can bring it down, and the stream with it, when they close.
"""
import copy
import os
import shutil
import subprocess
import sys

import deck
from host import _VK_NAMES, parse_keys
from siteedit import normalize

IS_WIN = sys.platform == "win32"
KINDS = {
    "empty": "Nothing (empty spot)",
    "site": "Open a website",
    "key": "Press a keyboard shortcut",
    "launch": "Open an app, file or folder" if IS_WIN else "Open a file or folder",
    "video": "Control the video or its sound",
    "page": "Go to another page",
    "pull": "Pull the front PC window here",
    "touchpad": "Switch to the touchpad",
    "live": "Live tile",
    "custom": "Something else (advanced)",
}
LIVE = {"nowplaying": "Now playing", "device": "3DS battery and Wi-Fi", "screen": "Which screen Fullscreen uses"}
FIXED = {"pull": "window:pull", "touchpad": "mode:touchpad"}
# the buttons of the default deck give each action its usual name and icon
USUAL = {b["action"]: b for page in deck.DEFAULT_DECK["pages"].values() for b in page if b.get("action")}
VIDEO = {a: b["label"] for a, b in USUAL.items() if a.split(":")[0] in ("video", "media", "seek", "volume", "videokey")}
CUSTOM = ("video", "media", "seek", "seekto", "volume", "videokey", "key", "launch", "url", "window", "page", "mode", "site")
MODS = ("win", "ctrl", "alt", "shift")  # in the order the default deck writes them
KEY_NAME = {ord(c): c for c in "abcdefghijklmnopqrstuvwxyz0123456789".upper()}
for _n, _vk in _VK_NAMES.items():
    if _n not in MODS and _n != "control":
        KEY_NAME.setdefault(_vk, _n)
KEY_NAME = {vk: n.lower() for vk, n in KEY_NAME.items()}


# ---------------------------------------------------------------- the deck, without the window

def describe(b):
    """(kind, value) of a button, as the right-hand side shows it."""
    if not b:
        return "empty", ""
    if b.get("type") in LIVE:
        return "live", b["type"]
    action = b.get("action") or ""
    if action in VIDEO:
        return "video", action
    for kind, a in FIXED.items():
        if action == a:
            return kind, ""
    kind, _, arg = action.partition(":")
    if kind in ("site", "launch", "page") or (kind == "key" and split_keys(arg)):
        return kind, arg
    return "custom", action


def split_keys(combo):
    """'ctrl+shift+s' -> (['ctrl', 'shift'], 's'), or None if it isn't modifiers and one key."""
    parts = combo.lower().replace(" ", "").replace("control", "ctrl").split("+")
    mods, keys = [p for p in parts if p in MODS], [p for p in parts if p not in MODS]
    return (mods, "".join(keys)) if len(keys) < 2 else None


def action_for(kind, value):
    """The action string for deck.json. Raises ValueError, in words for the owner."""
    value = value.strip()
    if kind in FIXED:
        return FIXED[kind]
    if kind == "video":
        return value
    if not value:
        raise ValueError({"site": "Type a web address.", "key": "Choose a key.", "page": "Choose a page.",
                          "launch": "Choose a file."}.get(kind, "Type an action."))
    if kind == "site":
        return "site:" + normalize(value)[0]
    if kind == "key":
        parse_keys(value)
    elif kind == "launch":
        value = value.strip('"')  # Windows' "Copy as path" adds quotes
        if os.path.isabs(value) and not os.path.exists(value):
            raise ValueError("There is no file at that address.")
    elif kind == "custom":
        what, _, arg = value.partition(":")
        if what not in CUSTOM or not arg:
            raise ValueError("An action looks like  key:ctrl+c  or  videokey:m")
        if what in ("key", "videokey"):
            parse_keys(arg)
        return value
    return f"{kind}:{value}"


def usual_look(action):
    """(name, icon) a button gets when none was chosen by hand."""
    if action in USUAL:
        return USUAL[action]["label"], USUAL[action]["icon"]
    kind, _, arg = action.partition(":")
    if kind == "site":
        host = normalize(arg)[1]
        return host.split(".")[0].capitalize(), "site:" + host
    if kind == "launch":
        return os.path.splitext(os.path.basename(arg.rstrip("\\/")))[0][:20] or arg[:20], "@desktop"
    if kind == "page":
        return arg.capitalize()[:20], "@more"
    if kind == "mode":
        return "Touchpad", "@screen"
    if kind in ("key", "videokey"):
        return "+".join(p.capitalize() for p in arg.split("+"))[:20], "\u2328"
    return "Button", "@more"


def changed(b, kind, value):
    """Button b, now doing (kind, value). A name or icon chosen by hand stays."""
    if kind == "empty":
        return None
    if kind == "live":
        return {"type": value}
    action, b = action_for(kind, value), dict(b or {})
    b.pop("type", None)
    old = b.get("action")
    if action == old:
        return b
    try:
        was = dict(zip(("label", "icon"), usual_look(old or "")))
    except ValueError:
        was = {}
    for key, new in zip(("label", "icon"), usual_look(action)):
        if not b.get(key) or b[key] == was.get(key):
            b[key] = new
    b.pop("repeat", None)
    b["action"] = action
    return b


def add_page(cfg, name, back_to):
    """A new page with only a Back button. Returns its name. Raises ValueError."""
    name = name.strip()
    if not name or name.lower() in [p.lower() for p in cfg["pages"]] + ["colors", "player"]:
        raise ValueError("That name is empty or already used.")
    cells = int(cfg["cols"]) * int(cfg["rows"])
    cfg["pages"][name] = [None] * (cells - 1) + [{"label": "Back", "icon": "@back", "action": "page:" + back_to}]
    return name


def remove_page(cfg, name):
    """Take a page away, and the buttons that led to it."""
    del cfg["pages"][name]
    for btns in cfg["pages"].values():
        btns[:] = [None if b and b.get("action") == "page:" + name else b for b in btns]


def save(path, cfg):
    """Keeps the colours on disk (they are picked on the 3DS) and, the first time, a copy of the old deck."""
    keep = os.path.splitext(path)[0] + ".backup.json"
    if not os.path.exists(keep):
        shutil.copyfile(path, keep)
    deck.save_deck(path, {**cfg, "theme": deck.load_deck(path)["theme"]})


def run_editor(script, deck_path, on_saved):
    """Run an editor window (deckedit.py or siteedit.py) and wait until it closes. Each save
    calls on_saved. Its error messages go to our log. Returns False if it crashed."""
    p = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), script), deck_path],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    for line in p.stdout:
        if line.strip() == "saved":
            on_saved()
        else:
            print(line.rstrip(), flush=True)
    return p.wait() == 0


# ---------------------------------------------------------------- the window

class Editor:
    def __init__(self, path):
        import tkinter as tk
        from tkinter import filedialog, messagebox, simpledialog, ttk
        from browser import IconCache
        self.tk, self.ttk, self.ask, self.files, self.box = tk, ttk, simpledialog, filedialog, messagebox
        self.cfg = deck.load_deck(path)
        self.path, self.root = path, tk.Tk()
        self.root.title("Pocket Monitor - stream deck")
        self.root.resizable(False, False)
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96)  # text size chosen in Windows
        if not IS_WIN:
            ttk.Style().theme_use("clam")
        cells = int(self.cfg["cols"]) * int(self.cfg["rows"])
        for btns in self.cfg["pages"].values():
            btns += [None] * (cells - len(btns))
        self.disk = deck.load_deck(path)["pages"]  # to notice changes made elsewhere
        self.saved = copy.deepcopy(self.cfg)
        self.dirty = self.panel_busy = False
        self.at, self.drag, self.held, self.kind = 0, None, False, "empty"
        svc = deck.NullServices()
        self.icons = IconCache(os.path.join(os.path.dirname(path), "icons"), lambda *a: None, self.redraw_soon)
        svc.site_icon = self.icons.get
        self.deck = deck.Deck(self.cfg, svc)

        top = ttk.Frame(self.root)
        top.grid(row=0, column=0, sticky="we", padx=12, pady=(12, 6))
        ttk.Label(top, text="Page:").pack(side="left")
        self.page = ttk.Combobox(top, state="readonly", width=18)
        self.page.pack(side="left", padx=6)
        self.page.bind("<<ComboboxSelected>>", lambda e: self.show_page(self.page.get()))
        self.del_page = ttk.Button(top, text="Delete this page", command=self.delete_page)
        self.del_page.pack(side="left")
        ttk.Label(top, text="Click a button to change it. Drag it to move it.").pack(side="right")
        self.pw, self.ph = int(560 * self.scale), int(420 * self.scale)
        self.canvas = tk.Canvas(self.root, width=self.pw, height=self.ph, highlightthickness=0, cursor="hand2")
        self.canvas.grid(row=1, column=0, padx=12)
        self.canvas.bind("<Button-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.move)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.panel = ttk.Frame(self.root, width=int(330 * self.scale), height=int(450 * self.scale))
        self.panel.grid(row=0, column=1, rowspan=2, padx=(4, 12), pady=(12, 0), sticky="ns")
        self.panel.pack_propagate(False)
        bar = ttk.Frame(self.root)
        bar.grid(row=2, column=0, columnspan=2, sticky="we", padx=12, pady=12)
        self.note = ttk.Label(bar)
        self.note.pack(side="left")
        ttk.Button(bar, text="Close", command=self.close).pack(side="right", padx=(6, 0))
        ttk.Button(bar, text="Save", command=self.save).pack(side="right")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.show_page(self.deck.page)
        self.redraw = False
        self.tick()

    # --- the picture
    def redraw_soon(self):  # also called from the icon download thread, which must not touch the window
        self.redraw = True

    def tick(self):
        if self.redraw:
            self.redraw = False
            self.draw()
        self.root.after(60, self.tick)

    def draw(self):
        from PIL import Image, ImageTk
        img = self.deck._render_grid().convert("RGB").resize((self.pw, self.ph), Image.LANCZOS)
        self.photo = ImageTk.PhotoImage(img, master=self.root)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")
        k = self.pw / deck.W
        for i, b in enumerate(self.deck._buttons()):
            box = [v * k for v in self.deck._cell(i)]
            if not b:
                self.canvas.create_rectangle(*box, outline="white", dash=(3, 4))
                self.canvas.create_text((box[0] + box[2]) / 2, (box[1] + box[3]) / 2, text="+", fill="white",
                                        font=("", 16))
            if i == (self.at if self.drag is None else self.drag):
                self.canvas.create_rectangle(*box, outline="white", width=3 * self.scale)
                self.canvas.create_rectangle(*box, outline="black", width=self.scale)

    def tile_at(self, e):
        k = deck.W / self.pw
        for i in range(self.deck.cols * self.deck.rows):
            x0, y0, x1, y1 = self.deck._cell(i)
            if x0 <= e.x * k < x1 and y0 <= e.y * k < y1:
                return i
        return None

    def press(self, e):
        i = self.tile_at(e)
        self.drag = None
        self.held = i is not None and self.commit(leaving=True)
        if self.held and i != self.at:
            self.select(i)

    def move(self, e):
        i = self.tile_at(e)
        if self.held and i is not None and i != self.drag and (self.drag is not None or i != self.at):
            self.drag = i
            self.draw()

    def release(self, e):
        to, self.drag = self.drag, None
        if to is not None and to != self.at:
            btns = self.btns()
            btns[self.at], btns[to] = btns[to], btns[self.at]
            self.touched()
            self.select(to)
        elif to is not None:
            self.draw()

    # --- pages
    def btns(self):
        return self.cfg["pages"][self.deck.page]

    def show_page(self, name):
        if not self.commit(leaving=True):
            self.page.set(self.deck.page)
            return
        self.deck.page = name
        self.page.configure(values=list(self.cfg["pages"]))
        self.page.set(name)
        self.del_page.configure(state="disabled" if name == self.cfg["start_page"] else "normal")
        self.select(0)

    def delete_page(self):
        name = self.deck.page
        if self.box.askyesno("Pocket Monitor", f"Delete the page '{name}' and the buttons that lead to it?",
                             parent=self.root):
            self.kind = "empty"  # nothing half-typed matters on a page that goes away
            remove_page(self.cfg, name)
            self.touched()
            self.show_page(self.cfg["start_page"])

    # --- the right-hand side
    def select(self, i):
        self.at = i
        self.fill_panel(*describe(self.btns()[i]))
        self.draw()

    def fill_panel(self, kind, value):
        tk, ttk, b = self.tk, self.ttk, self.btns()[self.at] or {}
        self.kind, self.value, self.panel_busy = kind, tk.StringVar(self.root, value), True
        for w in self.panel.winfo_children():
            w.destroy()
        p = self.panel
        ttk.Label(p, text="What it does").pack(anchor="w")
        what = ttk.Combobox(p, state="readonly", values=list(KINDS.values()))
        what.set(KINDS[kind])
        what.pack(fill="x", pady=(2, 10))
        what.bind("<<ComboboxSelected>>", lambda e: self.pick_kind(list(KINDS)[what.current()]))
        getattr(self, "ui_" + kind, lambda p: None)(p)
        self.error = ttk.Label(p, foreground="#c00000", wraplength=int(320 * self.scale))
        self.error.pack(anchor="w")
        if kind not in ("empty", "live") and b.get("action"):
            ttk.Label(p, text="Name on the button").pack(anchor="w", pady=(6, 0))
            name = tk.StringVar(self.root, b.get("label") or "")
            ttk.Entry(p, textvariable=name).pack(fill="x", pady=(2, 10))
            name.trace_add("write", lambda *a: self.set_key("label", name.get()))
            self.name = name  # tkinter forgets variables nobody holds
            self.ui_icons(p)
            self.checks = []
            for key, text, on in (("accent", "Brighter button", bool(b.get("accent"))),
                                  ("repeat", "Repeat while held down", self.deck._repeatable(b))):
                v = tk.BooleanVar(self.root, on)
                self.checks.append(v)
                ttk.Checkbutton(p, text=text, variable=v,
                                command=lambda key=key, v=v: self.set_key(key, v.get())).pack(anchor="w")
        self.panel_busy = False

    def entry(self, p, text, **kw):
        self.ttk.Label(p, text=text).pack(anchor="w")
        e = self.ttk.Entry(p, textvariable=self.value, **kw)
        e.pack(fill="x", pady=(2, 4))
        e.bind("<Return>", lambda ev: self.commit())
        e.bind("<FocusOut>", lambda ev: self.commit(quiet=True))
        if not self.value.get():
            e.focus_set()
        return e

    def choice(self, p, text, options, picked):
        """options: {value: text shown}"""
        self.ttk.Label(p, text=text).pack(anchor="w")
        c = self.ttk.Combobox(p, state="readonly", values=list(options.values()))
        c.set(options.get(self.value.get(), ""))
        c.pack(fill="x", pady=(2, 4))
        c.bind("<<ComboboxSelected>>", lambda e: picked(list(options)[c.current()]))

    def ui_site(self, p):
        self.entry(p, "Address, like netflix.com (then press Enter)")

    def ui_custom(self, p):
        self.entry(p, "Action (then press Enter)")

    def ui_launch(self, p):
        self.entry(p, "File (then press Enter)")

        def browse(ask):
            f = ask(parent=self.root)
            if f:
                self.value.set(os.path.normpath(f))
                self.commit()
        row = self.ttk.Frame(p)
        row.pack(anchor="w", pady=(0, 6))
        self.ttk.Button(row, text="Choose a file...", command=lambda: browse(self.files.askopenfilename)).pack(side="left")
        self.ttk.Button(row, text="Choose a folder...", command=lambda: browse(self.files.askdirectory)).pack(
            side="left", padx=6)

    def ui_key(self, p):
        tk, ttk = self.tk, self.ttk
        mods, key = split_keys(self.value.get())
        ttk.Label(p, text="Tick what is held, then choose the key\n(or click the box and press it)").pack(anchor="w")
        row = ttk.Frame(p)
        row.pack(anchor="w", pady=(2, 4))
        self.mods = {m: tk.BooleanVar(self.root, m in mods) for m in MODS}

        def update(*a):
            held = [m for m in MODS if self.mods[m].get()]
            self.value.set("+".join(held + ([box.get()] if box.get() else [])))
            self.commit()
        for m in MODS:
            ttk.Checkbutton(row, text=m.capitalize(), variable=self.mods[m], command=update).pack(side="left", padx=(0, 6))
        box = ttk.Combobox(p, state="readonly", height=16, values=list(KEY_NAME.values()))
        box.set(key)
        box.pack(fill="x", pady=(0, 4))
        box.bind("<<ComboboxSelected>>", update)

        def pressed(e):
            vk = e.keycode
            if not IS_WIN:
                from linux_desktop import VK_TO_EV
                vk = {ev: v for v, ev in VK_TO_EV.items()}.get(e.keycode - 8)
            if vk in KEY_NAME:
                for m, bit in (("ctrl", 4), ("shift", 1), ("alt", 0x20000 if IS_WIN else 8)):
                    self.mods[m].set(bool(e.state & bit))
                box.set(KEY_NAME[vk])
                update()
            return "break"
        box.bind("<KeyPress>", pressed)

    def ui_video(self, p):
        self.choice(p, "Which control", VIDEO, lambda v: self.apply("video", v))

    def ui_live(self, p):
        self.choice(p, "What it shows", LIVE, lambda v: self.apply("live", v))

    def ui_page(self, p):
        pages = {n: n for n in self.cfg["pages"] if n != self.deck.page}

        def picked(v):
            if v:
                return self.apply("page", v)
            name = self.ask.askstring("Pocket Monitor", "Name of the new page:", parent=self.root)
            try:
                if name is None:
                    self.fill_panel(*describe(self.btns()[self.at]))
                else:
                    self.apply("page", add_page(self.cfg, name, self.deck.page))
                    self.page.configure(values=list(self.cfg["pages"]))
            except ValueError as e:
                self.error.configure(text=str(e))
        self.choice(p, "Which page", {**pages, "colors": "Colour picker", "": "New page..."}, picked)
        if self.value.get() in self.cfg["pages"]:
            self.ttk.Button(p, text="Open that page", command=lambda v=self.value.get(): self.show_page(v)).pack(
                anchor="w", pady=(0, 6))

    def ui_icons(self, p):
        from PIL import Image, ImageDraw, ImageTk
        ttk, k = self.ttk, self.scale
        ttk.Label(p, text="Icon").pack(anchor="w")
        grid = ttk.Frame(p)
        grid.pack(anchor="w", pady=2)
        self.pics = []
        n = int(30 * k)
        for i, name in enumerate(deck.ICONS):
            img = Image.new("RGBA", (4 * n, 4 * n), (70, 80, 110, 255))
            deck.ICONS[name](ImageDraw.Draw(img), 2 * n, 2 * n, 4 * n / 36)
            self.pics.append(ImageTk.PhotoImage(img.resize((n, n), Image.LANCZOS), master=self.root))
            self.tk.Button(grid, image=self.pics[-1], bd=0, cursor="hand2",
                           command=lambda name=name: self.set_key("icon", "@" + name)).grid(
                row=i // 8, column=i % 8, padx=1, pady=1)
        row = ttk.Frame(p)
        row.pack(anchor="w", pady=(2, 8))

        def picture():
            f = self.files.askopenfilename(parent=self.root, filetypes=[("Pictures", "*.png *.jpg *.jpeg *.bmp *.gif *.ico *.webp")])
            if not f:
                return
            try:
                Image.open(f).close()
            except OSError:
                self.error.configure(text="That file isn't a picture.")
                return
            self.set_key("icon", "img:" + os.path.normpath(f))
        ttk.Button(row, text="Picture file...", command=picture).pack(side="left")
        if self.kind == "site":
            ttk.Button(row, text="The website's icon", command=lambda: self.set_key(
                "icon", "site:" + normalize(self.btns()[self.at]["action"][5:])[1])).pack(side="left", padx=6)

    # --- changes
    def touched(self):
        self.dirty = self.cfg["pages"] != self.saved["pages"]
        self.note.configure(text="Not saved yet." if self.dirty else "")
        self.redraw_soon()

    def set_key(self, key, value):
        self.btns()[self.at][key] = value
        self.touched()

    def pick_kind(self, kind):
        first = {"video": "media:playpause", "live": "nowplaying", "page": next(
            (n for n in self.cfg["pages"] if n != self.deck.page), "colors")}
        if kind == describe(self.btns()[self.at])[0]:
            self.fill_panel(*describe(self.btns()[self.at]))
        elif kind in ("site", "key", "launch", "custom"):
            self.fill_panel(kind, "")  # the button changes once something is typed
        else:
            self.apply(kind, first.get(kind, ""))

    def apply(self, kind, value, quiet=False):
        """Raises ValueError and changes nothing if value is no good."""
        old = self.btns()[self.at]
        new = changed(old, kind, value)
        if new != old:
            self.btns()[self.at] = new
            self.touched()
        if quiet and describe(old)[0] == describe(new)[0]:
            # the user is clicking something else in the panel: don't rebuild it under the mouse
            self.value.set(describe(new)[1])
            self.name.set(new["label"])
            self.error.configure(text="")
        else:
            self.fill_panel(*describe(new))

    def commit(self, leaving=False, quiet=False):
        """Take over what was typed. False (with a message) if it's no good. leaving: an empty box is fine."""
        if self.panel_busy or self.kind not in ("site", "key", "launch", "custom"):
            return True
        value = self.value.get()
        if (self.kind, value) == describe(self.btns()[self.at]) or (not value.strip() and (leaving or quiet)):
            return True
        try:
            self.apply(self.kind, value, quiet)
            return True
        except ValueError as e:
            self.error.configure(text=str(e))
            return False

    def save(self):
        if not self.commit(leaving=True):
            return False
        try:
            if deck.load_deck(self.path)["pages"] != self.disk and not self.box.askyesno(
                    "Pocket Monitor", "The deck was also changed somewhere else since you opened this window.\n"
                    "Replace it with what you see here?", parent=self.root):
                return False
            save(self.path, self.cfg)
        except (OSError, ValueError) as e:
            self.box.showerror("Pocket Monitor", f"Couldn't save the deck:\n{e}", parent=self.root)
            return False
        self.disk = copy.deepcopy(self.cfg["pages"])
        self.saved = copy.deepcopy(self.cfg)
        self.touched()
        self.note.configure(text="Saved. The 3DS shows it right away.")
        try:
            print("saved", flush=True)
        except OSError:
            pass  # the tray app was closed meanwhile; it reads the deck when it starts
        return True

    def close(self):
        typed = self.commit(leaving=True)
        if self.dirty or not typed:
            yes = self.box.askyesnocancel("Pocket Monitor", "Save your changes?", parent=self.root)
            if yes is None or (yes and not self.save()):
                return
        self.root.destroy()


def main():
    if IS_WIN:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text and picture on scaled screens
    try:
        ed = Editor(sys.argv[1])
    except (OSError, ValueError) as e:
        from tkinter import messagebox
        messagebox.showerror("Pocket Monitor", f"The stream deck file can't be read:\n{e}")
        return
    ed.root.lift()
    ed.root.attributes("-topmost", True)  # we were started from a menu: come to the front, then behave normally
    ed.root.after(400, lambda: ed.root.attributes("-topmost", False))
    ed.root.mainloop()


if __name__ == "__main__":
    main()
