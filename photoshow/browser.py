#!/usr/bin/env python3
"""browser.py - Linux/Mac photo browser (tkinter grid + photoshow shows).

The Linux/Mac counterpart of the Windows browser app (browser/Program.cs):
windowed grid of subdirectory cards and photo thumbs, Up / Slideshow /
Random / Map in the toolbar, real-size thumbnails (prefer the generator's
.thumbs/*_thumb.jpg, on-the-fly Pillow fallback at 400 px).

Shows run in photoshow.py as a subprocess (it already supports --random
and --start SUBSTR); when it exits, the grid refreshes so a cover set
with photoshow's C key is picked up. Map shows .thumbs/_photo_map.jpg
(leaf, clickable dots -> photoshow --start) or .thumbs/_dir_map.jpg
(parent). No pip installs: tkinter + Pillow only.

Usage:  python3 browser.py [FOLDER]
        python3 browser.py --random   (open the picker, then Random)
"""

import json
import os
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog

try:
    from PIL import Image, ImageTk
except ImportError:  # pragma: no cover
    print("browser.py needs Pillow", file=sys.stderr)
    raise

HERE = os.path.dirname(os.path.abspath(__file__))
PHOTOSHOW = os.path.join(HERE, "photoshow.py")
EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tiff", ".tif")
THUMB_MAX = 400


def thumb_path_for(src):
    """Generator's pre-made thumb name: <stem>_<ext>_thumb.jpg in .thumbs/."""
    stem, ext = os.path.splitext(src)
    return os.path.join(os.path.dirname(src), ".thumbs",
                        "%s_%s_thumb.jpg" % (os.path.basename(stem),
                                             ext.lstrip(".")))


def load_thumb(src, max_dim=THUMB_MAX):
    """Return a PIL image at real thumb size: pre-made .thumbs file if
    present, else an on-the-fly fit (never a crop)."""
    pre = thumb_path_for(src)
    path = pre if os.path.isfile(pre) else src
    with Image.open(path) as im:
        im.load()
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        if max(im.size) > max_dim:
            im.thumbnail((max_dim, max_dim), Image.LANCZOS)
        return im.copy()


def first_photo(dirpath):
    for name in sorted(os.listdir(dirpath)):
        if name.lower().endswith(EXTS) and os.path.isfile(
                os.path.join(dirpath, name)):
            return os.path.join(dirpath, name)
    return None


def subdir_cover(dirpath):
    """User-set .folder_cover wins, then the generated dir thumb, then
    the first photo's thumb."""
    th = os.path.join(dirpath, ".thumbs")
    cover = os.path.join(th, ".folder_cover")
    if os.path.isfile(cover):
        try:
            rel = open(cover, encoding="utf-8").read().strip()
            full = os.path.normpath(os.path.join(dirpath, rel))
            if full.startswith(dirpath) and os.path.isfile(full):
                return load_thumb(full)
        except OSError:
            pass
    if os.path.isdir(th):
        covers = sorted(n for n in os.listdir(th) if n.endswith("_dir_thumb.jpg"))
        if covers:
            try:
                return load_thumb(os.path.join(th, covers[0]))
            except Exception:
                pass
    first = first_photo(dirpath)
    return load_thumb(first) if first else None


def count_photos(dirpath):
    n = 0
    for _root, dirs, files in os.walk(dirpath):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        n += sum(1 for f in files if f.lower().endswith(EXTS))
    return n


class Browser(tk.Tk):
    def __init__(self, start_dir):
        super().__init__()
        self.title("Browser")
        self.minsize(800, 500)
        self.current = start_dir
        self._photos = []  # keep PhotoImage refs alive

        bar = tk.Frame(self, bg="#232323", height=56)
        bar.pack(fill="x")
        tk.Button(bar, text="Up", width=8, command=self.go_up).pack(
            side="left", padx=8, pady=8)
        self.path_label = tk.Label(bar, text=self.current, fg="white",
                                   bg="#232323", anchor="w")
        self.path_label.pack(side="left", fill="x", expand=True, padx=8)
        tk.Button(bar, text="Slideshow", width=12,
                  command=lambda: self.show(random=False)).pack(
            side="right", padx=4, pady=8)
        tk.Button(bar, text="Random", width=12,
                  command=lambda: self.show(random=True)).pack(
            side="right", padx=4, pady=8)
        tk.Button(bar, text="Map", width=10, command=self.show_map).pack(
            side="right", padx=4, pady=8)

        self.canvas = tk.Canvas(self, bg="#181818")
        self.vbar = tk.Scrollbar(self, orient="vertical",
                                 command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vbar.pack(side="right", fill="y")
        self.inner = tk.Frame(self.canvas, bg="#181818")
        self.window = self.canvas.create_window((0, 0), window=self.inner,
                                                anchor="nw")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.navigate(self.current)

    def _on_inner(self, _event):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event):
        self.canvas.itemconfigure(self.window, width=event.width)

    def navigate(self, dirpath):
        if not os.path.isdir(dirpath):
            return
        self.current = dirpath
        self.path_label.config(text=dirpath)
        self._photos.clear()
        for child in self.inner.winfo_children():
            child.destroy()
        try:
            subs = sorted((d for d in os.listdir(dirpath)
                           if os.path.isdir(os.path.join(dirpath, d))
                           and not d.startswith(".")),
                          key=str.lower)
        except OSError:
            subs = []
        for name in subs:
            path = os.path.join(dirpath, name)
            try:
                img = subdir_cover(path)
            except Exception:
                img = None
            self._card(img, "%s  -  %d photos" % (name, count_photos(path)),
                       lambda p=path: self.navigate(p))
        try:
            files = sorted((f for f in os.listdir(dirpath)
                            if f.lower().endswith(EXTS)
                            and os.path.isfile(os.path.join(dirpath, f))),
                           key=str.lower)
        except OSError:
            files = []
        for name in files:
            path = os.path.join(dirpath, name)
            try:
                img = load_thumb(path)
            except Exception:
                img = None
            self._card(img, name,
                       lambda p=path: self.show(random=False, start=p))

    def _card(self, img, caption, on_click):
        w = (img.width if img else 400) + 8
        h = (img.height if img else 300) + 48
        card = tk.Frame(self.inner, width=w, height=h, bg="#2d2d2d",
                        highlightthickness=1, highlightbackground="#444444")
        card.pack(side="left", padx=4, pady=4, anchor="n")
        card.pack_propagate(False)
        if img is not None:
            photo = ImageTk.PhotoImage(img)
            self._photos.append(photo)
            lbl = tk.Label(card, image=photo, bg="black")
            lbl.pack(fill="x")
        else:
            tk.Label(card, text="(no image)", fg="white", bg="#2d2d2d",
                     width=20, height=10).pack(fill="x")
        cap = tk.Label(card, text=caption, fg="white", bg="#2d2d2d",
                       anchor="w", justify="left")
        cap.pack(fill="x", padx=4, pady=4)
        for widget in (card, cap, *card.winfo_children()):
            widget.bind("<Button-1>", lambda _e, cb=on_click: cb())

    def go_up(self):
        parent = os.path.dirname(self.current)
        if parent and parent != self.current:
            self.navigate(parent)

    def show(self, random, start=None):
        cmd = [sys.executable, PHOTOSHOW, self.current]
        if random:
            cmd.append("--random")
        if start:
            cmd += ["--start", os.path.basename(start)]
        self._show_proc = subprocess.Popen(cmd)
        self.after(500, self._poll_show)

    def _poll_show(self):
        # Refresh the grid once the show exits, so a cover set with the
        # C key (or any new .thumbs) shows up without a manual navigate.
        if self._show_proc is not None and self._show_proc.poll() is None:
            self.after(500, self._poll_show)
        else:
            self.navigate(self.current)

    def show_map(self):
        th = os.path.join(self.current, ".thumbs")
        photo_map = os.path.join(th, "_photo_map.jpg")
        dir_map = os.path.join(th, "_dir_map.jpg")
        path = photo_map if os.path.isfile(photo_map) else dir_map
        if not os.path.isfile(path):
            self.bell()
            return
        win = tk.Toplevel(self)
        win.title("Map - " + self.current)
        try:
            with Image.open(path) as im:
                im.load()
                photo = ImageTk.PhotoImage(im.copy())
        except Exception:
            return
        canvas = tk.Canvas(win, width=photo.width(), height=photo.height(),
                           bg="black")
        canvas.pack()
        canvas.create_image(0, 0, anchor="nw", image=photo)
        win._photo = photo  # keep alive
        markers = os.path.join(th, "_photo_map.json")
        if os.path.isfile(markers):
            try:
                data = json.load(open(markers, encoding="utf-8"))
            except Exception:
                data = []
            for entry in data:
                x, y = entry.get("x", 0), entry.get("y", 0)
                dot = canvas.create_oval(x - 5, y - 5, x + 5, y + 5,
                                         fill="red", outline="white")
                canvas.tag_bind(dot, "<Button-1>",
                                lambda _e, f=entry["file"]:
                                self.show(random=False,
                                          start=os.path.join(self.current, f)))
        win.bind("<Escape>", lambda _e: win.destroy())


def main(argv):
    start = None
    for arg in argv[1:]:
        if not arg.startswith("-"):
            start = arg
    if not start or not os.path.isdir(start):
        start = filedialog.askdirectory() if start is None else start
    if not start:
        return 1
    Browser(os.path.abspath(start)).mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
