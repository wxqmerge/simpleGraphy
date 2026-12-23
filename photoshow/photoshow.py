#!/usr/bin/env python3
"""photoshow.py - fullscreen photo viewer for Linux, the port of slideshow.exe
and random.exe.

Same behaviour as the Windows apps, same overlay, the same keys (plus F
fit/fill, which the Windows pair does not have - they are fit-only), and the
same two modes in one file (--random is the difference between them) so the
overlay code cannot drift apart the way the two C# copies did.

  photoshow.py FOLDER [SECONDS]            sequential (slideshow.exe)
  photoshow.py FOLDER [SECONDS] --random   shuffled (random.exe)
  photoshow.py FOLDER --check              what this machine has (Pillow, SDL2, displays)
  photoshow.py FOLDER --verbose            log each photo as it is shown

Keys
  Space / Enter   play or pause
  Left / Right    previous / next
  S               next display
  E               open the photo's folder (xdg-open / open, else copy the path)
  F               fit (whole photo) / fill (cover the screen)
  G               pause, then GPS fix on the map (GPXSee via geo:, else web map)
  P               screenshot of the screen -> ~/Pictures/photoshow-shots
  ? / H           the available keys, on screen
  Esc             quit
  mouse           left next, right previous; clicking also copies the path

Every line is drawn as white text over a dark drop shadow, because a line that
crosses a bright sky is unreadable any other way.

No pip packages are needed: SDL2 comes from the system libSDL2 via ctypes, and
drawing uses Pillow. HEIC/HEIF also works when pillow-heif is importable, which
is the case with PYTHONPATH pointed at the isolated libs:

  PYTHONPATH=~/heic_tools/lib ./run_slideshow.sh /data/www/www_sothh/galleries 8

Without a display you can still see exactly what the overlay would look like:

  SDL_VIDEODRIVER=dummy photoshow.py FOLDER --shot /tmp/frame.png --geometry 1920x1080

Requires a display for real use: a monitor plus an X session, or
SDL_VIDEODRIVER=kmsdrm with the user in the video/render groups. On
macOS the same file runs as-is after `brew install sdl2 python` and
`python3 -m pip install --user pillow pillow-heif` (the Heif wheel
bundles libheif, so iPhone HEICs decode); E opens Finder, G hands
the web map to the default browser.
"""

import argparse
import ctypes
import ctypes.util
import os
import platform
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time

try:
    import PIL
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ImportError as exc:
    sys.exit(f"needs Pillow (PYTHONPATH=~/heic_tools/lib): {exc}")

# Pillow's decompression-bomb guard (default ~179 MP) rejects genuine
# panorama-scale photos - the owner's tree has real 185 MP files (the same
# limit export_fullhd.py had to raise). A slideshow shows the owner's own
# photos; refusing them because a thumbnail-sized default says "bomb" is
# the wrong trade (2026-12-19 audit).
Image.MAX_IMAGE_PIXELS = 400_000_000

try:                                     # optional: HEIC support
    import pillow_heif
    pillow_heif.register_heif_opener()
    HAVE_HEIF = True
except Exception:
    HAVE_HEIF = False

# ---------------------------------------------------------------- SDL2 binding

SDL_INIT_VIDEO = 0x00000020
SDL_WINDOW_SHOWN = 0x00000004
SDL_WINDOW_HIDDEN = 0x00000008
SDL_WINDOW_FULLSCREEN = 0x00000001
# SDL's own definition is (SDL_WINDOW_FULLSCREEN | 0x00001000): the LOW bit is
# what makes a window fullscreen at all, 0x1000 only says "use the desktop mode".
# Passing 0x1000 by itself is silently accepted and records no fullscreen bit -
# verified against libSDL2 2.0.20 with SDL_GetWindowFlags - so you get an
# ordinary 3840x2160 toplevel that the compositor tucks under its panel. That is
# what "the slideshow is stuck under the desktop" looks like.
SDL_WINDOW_FULLSCREEN_DESKTOP = SDL_WINDOW_FULLSCREEN | 0x00001000
SDL_WINDOW_ALLOW_HIGHDPI = 0x00002000
SDL_RENDERER_ACCELERATED = 0x00000002
SDL_RENDERER_PRESENTVSYNC = 0x00000004
SDL_RENDERER_SOFTWARE = 0x00000001
# 32-bit pixel formats. The values below are SDL's own (printed by --check and
# confirmed against SDL_GetRendererInfo().texture_formats on a real libSDL2),
# because hand-decoding SDL_DEFINE_PIXELFORMAT is easy to get wrong.
#
# These are PACKED formats: the name describes the 32-bit VALUE, so the byte
# order in memory depends on the CPU. Pillow hands us R,G,B,A in memory, which
# is ABGR8888 on a little-endian machine and RGBA8888 on a big-endian one.
SDL_PIXELFORMAT_ARGB8888 = 0x16362004    # value A,R,G,B
SDL_PIXELFORMAT_RGBA8888 = 0x16462004    # value R,G,B,A
SDL_PIXELFORMAT_ABGR8888 = 0x16762004    # value A,B,G,R
SDL_PIXELFORMAT_BGRA8888 = 0x16862004    # value B,G,R,A


def rgba_format():
    """The format whose BYTES IN MEMORY are R,G,B,A - what Pillow gives us."""
    return SDL_PIXELFORMAT_ABGR8888 if sys.byteorder == 'little' else SDL_PIXELFORMAT_RGBA8888


def pixel_bytes(img, fmt):
    """Raw bytes of an RGBA image, channels shuffled into the order that format
    means on this CPU. Pillow has no BGRA/ABGR modes, so re-merge instead."""
    r, g, b, a = img.split()
    if sys.byteorder == 'little':
        want = {SDL_PIXELFORMAT_ABGR8888: None,            # memory R,G,B,A
                SDL_PIXELFORMAT_BGRA8888: (a, r, g, b),    # memory A,R,G,B
                SDL_PIXELFORMAT_ARGB8888: (b, g, r, a),    # memory B,G,R,A
                SDL_PIXELFORMAT_RGBA8888: (a, b, g, r)}.get(fmt)
    else:
        want = {SDL_PIXELFORMAT_RGBA8888: None,            # memory R,G,B,A
                SDL_PIXELFORMAT_ARGB8888: (a, r, g, b),    # memory A,R,G,B
                SDL_PIXELFORMAT_ABGR8888: (a, b, g, r),    # memory A,B,G,R
                SDL_PIXELFORMAT_BGRA8888: (b, g, r, a)}.get(fmt)
    if want is None:
        return img.tobytes()
    return Image.merge('RGBA', want).tobytes()
SDL_QUIT = 0x100
SDL_WINDOWEVENT = 0x200
SDL_WINDOWEVENT_RESIZED = 5
SDL_WINDOWEVENT_SIZE_CHANGED = 16
SDL_KEYDOWN = 0x300
SDL_MOUSEBUTTONDOWN = 0x401
SDLK_ESCAPE, SDLK_RETURN, SDLK_SPACE = 27, 13, 32
SDLK_LEFT, SDLK_RIGHT = 0x40000000 | 80, 0x40000000 | 79


class SDL2:
    """Just enough SDL2 for a window, a texture and the event queue."""

    def __init__(self):
        name = ctypes.util.find_library('SDL2')
        if not name and platform.system() == 'Darwin':
            # Homebrew's lib dir is not on dyld's default search path, so
            # find_library comes back empty on an M-series Mac; look where
            # brew actually puts it (Apple Silicon and Intel prefixes).
            name = next((c for c in ('/opt/homebrew/lib/libSDL2.dylib',
                                     '/usr/local/lib/libSDL2.dylib')
                         if os.path.exists(c)), None)
        tried = name or 'libSDL2-2.0.so.0'
        try:
            self.lib = ctypes.CDLL(tried)
        except OSError as exc:
            hint = (' - on macOS: brew install sdl2'
                    if platform.system() == 'Darwin' else '')
            sys.exit(f"cannot load libSDL2 ({tried}){hint}: {exc}")
        lib = self.lib

        def decl(name, argtypes=None, restype=None, required=True):
            """Give a function its prototype. Distro SDL2 builds do not all
            export the same set (Ubuntu's omits SDL_GetRendererName), so only
            what the show cannot run without is required; the diagnostics that
            are missing simply report '?'. Returns the function or None."""
            try:
                fn = getattr(lib, name)
            except AttributeError:
                if required:
                    sys.exit(f'this libSDL2 does not export {name} - install the '
                             'standard libsdl2 package')
                return None
            if argtypes is not None:
                fn.argtypes = argtypes
            if restype is not None:
                fn.restype = restype
            return fn

        decl('SDL_Init', [ctypes.c_uint32], ctypes.c_int)
        decl('SDL_GetError', [], ctypes.c_char_p)
        decl('SDL_CreateWindow', [ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_uint32],
             ctypes.c_void_p)
        decl('SDL_CreateRenderer', [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32],
             ctypes.c_void_p)
        decl('SDL_CreateTexture', [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int], ctypes.c_void_p)
        decl('SDL_UpdateTexture', [ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_void_p, ctypes.c_int])
        decl('SDL_RenderCopy', [ctypes.c_void_p] * 4)
        decl('SDL_RenderPresent', [ctypes.c_void_p])
        decl('SDL_SetWindowTitle', [ctypes.c_void_p, ctypes.c_char_p])
        decl('SDL_SetClipboardText', [ctypes.c_char_p])
        decl('SDL_GetNumVideoDisplays', [], ctypes.c_int)
        decl('SDL_GetDisplayName', [ctypes.c_int], ctypes.c_char_p)
        decl('SDL_GetDisplayBounds', [ctypes.c_int, ctypes.c_void_p])
        decl('SDL_PollEvent', [ctypes.c_void_p], ctypes.c_int)
        decl('SDL_DestroyTexture', [ctypes.c_void_p])
        decl('SDL_DestroyRenderer', [ctypes.c_void_p])
        decl('SDL_DestroyWindow', [ctypes.c_void_p])
        decl('SDL_Quit', [])
        # optional, used only by --check and by the display-size fallback
        self._mode = decl('SDL_GetCurrentDisplayMode', [ctypes.c_int, ctypes.c_void_p],
                          ctypes.c_int, required=False)
        self._ver = decl('SDL_GetVersion', [ctypes.c_void_p], required=False)
        self._ndrivers = decl('SDL_GetNumVideoDrivers', [], ctypes.c_int, required=False)
        self._driver = decl('SDL_GetVideoDriver', [ctypes.c_int], ctypes.c_char_p,
                            required=False)
        self._curdriver = decl('SDL_GetCurrentVideoDriver', [], ctypes.c_char_p,
                               required=False)
        self._fmtname = decl('SDL_GetPixelFormatName', [ctypes.c_uint32],
                             ctypes.c_char_p, required=False)
        self._rinfo = decl('SDL_GetRendererInfo', [ctypes.c_void_p, ctypes.c_void_p],
                           required=False)
        self._outsz = decl('SDL_GetRendererOutputSize',
                           [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
                           ctypes.c_int, required=False)
        self._wflags = decl('SDL_GetWindowFlags', [ctypes.c_void_p],
                            ctypes.c_uint32, required=False)
        self._wsz = decl('SDL_GetWindowSize', [ctypes.c_void_p, ctypes.c_void_p,
                                               ctypes.c_void_p], required=False)
        self._setfs = decl('SDL_SetWindowFullscreen',
                           [ctypes.c_void_p, ctypes.c_uint32], ctypes.c_int,
                           required=False)
        # both are stable SDL2 API since 2.0.0; declared optional so an exotic
        # build lacking them degrades to "window behaves as before the
        # hidden-start fix" rather than refusing to start
        self._show = decl('SDL_ShowWindow', [ctypes.c_void_p], ctypes.c_int,
                          required=False)
        self._hide = decl('SDL_HideWindow', [ctypes.c_void_p], required=False)
        if lib.SDL_Init(SDL_INIT_VIDEO) != 0:
            sys.exit(f"SDL_Init failed: {self._err()}  (no display? try "
                     f"SDL_VIDEODRIVER=dummy --shot, or startx)")
        # SDL_Event is 56 bytes; fields are read by offset rather than by
        # declaring the whole union.
        self.event = ctypes.create_string_buffer(56)

    def _err(self):
        e = self.lib.SDL_GetError()
        return e.decode('utf-8', 'replace') if e else '?'

    def displays(self):
        """[(name, x, y, w, h)] for every connected display."""
        out = []
        rect = (ctypes.c_int * 4)()
        for i in range(max(0, self.lib.SDL_GetNumVideoDisplays())):
            if self.lib.SDL_GetDisplayBounds(i, rect) == 0:
                nm = self.lib.SDL_GetDisplayName(i) or b''
                out.append((nm.decode('utf-8', 'replace') or f'display {i}', *list(rect)))
        return out

    def display_mode(self, index):
        """(w, h) from the display mode. Some Wayland compositors report 0x0
        bounds until xdg-output tells them the geometry, so ask the mode too."""
        if not self._mode:
            return 0, 0
        mode = ctypes.create_string_buffer(32)     # format@0, w@4, h@8, refresh@12
        if self._mode(index, mode) != 0:
            return 0, 0
        return struct.unpack_from('<ii', mode.raw, 4)

    WINDOW_FLAG_NAMES = (
        (SDL_WINDOW_FULLSCREEN, 'fullscreen'),
        (0x00001000, 'fullscreen-desktop'),
        (SDL_WINDOW_SHOWN, 'shown'),
        (SDL_WINDOW_HIDDEN, 'hidden'),
        (0x00000010, 'borderless'),
        (0x00000020, 'resizable'),
        (0x00000040, 'minimized'),
        (0x00000080, 'maximized'),
        (0x00000100, 'mouse-grabbed'),
        (0x00000200, 'input-focus'),
        (0x00000400, 'mouse-focus'),
        (0x00100000, 'keyboard-grabbed'),
    )

    def window_state(self):
        """(w, h, [flag names]) as SDL records them, or (0, 0, None) if this
        libSDL2 lacks the call. What SDL records is what the compositor actually
        gave us, which is not necessarily what we asked for: a window can come
        back with no fullscreen bit and still be the size we wanted."""
        if not (self._wflags and getattr(self, 'win', None)):
            return 0, 0, None
        w, h = ctypes.c_int(0), ctypes.c_int(0)
        if self._wsz:
            self._wsz(self.win, ctypes.byref(w), ctypes.byref(h))
        f = self._wflags(self.win)
        return w.value, h.value, [n for bit, n in self.WINDOW_FLAG_NAMES if f & bit]

    def output_size(self):
        """Pixel size of the drawing surface. Under a scaled Wayland session (or
        HiDPI X11) this is NOT the window's logical size: SDL reports display
        bounds in logical pixels while the surface is logical x scale. Drawing
        at the logical size and letting the compositor stretch it is exactly
        what soft, low-resolution photos on a 4K panel look like."""
        if not (self._outsz and getattr(self, 'rnd', None)):
            return 0, 0
        w, h = ctypes.c_int(0), ctypes.c_int(0)
        if self._outsz(self.rnd, ctypes.byref(w), ctypes.byref(h)) != 0:
            return 0, 0
        return w.value, h.value

    def version(self):
        """SDL2 version as (major, minor, patch)."""
        if not self._ver:
            return (0, 0, 0)
        v = ctypes.create_string_buffer(16)        # 3 bytes + pad + build pointer
        self._ver(v)
        return tuple(v.raw[0:3])

    def video_drivers(self):
        if not (self._ndrivers and self._driver):
            return []
        out = []
        for i in range(self._ndrivers()):
            d = self._driver(i) or b''
            out.append(d.decode())
        return out

    def current_driver(self):
        if not self._curdriver:
            return 'unknown'
        d = self._curdriver() or b''
        return d.decode() or 'none'

    def format_name(self, fmt):
        """SDL's own name for a pixel-format constant: tells us at a glance
        whether the numbers in this file are right."""
        if not self._fmtname:
            return '?'
        n = self._fmtname(fmt) or b''
        return n.decode('utf-8', 'replace') or '?'

    def renderer_info(self):
        """(name, [texture formats]) of the current renderer. SDL_RendererInfo
        starts with a pointer-sized name, so the offsets shift on 32-bit."""
        if not (self._rinfo and getattr(self, 'rnd', None)):
            return '?', []
        info = ctypes.create_string_buffer(128)
        if self._rinfo(self.rnd, info) != 0:
            return '?', []
        raw = info.raw
        p = ctypes.sizeof(ctypes.c_void_p)
        name = '?'
        ptr = struct.unpack_from('<Q' if p == 8 else '<I', raw, 0)[0]
        if ptr:
            got = ctypes.cast(ptr, ctypes.c_char_p).value
            if got:
                name = got.decode('utf-8', 'replace')
        n = min(struct.unpack_from('<I', raw, p + 4)[0], 16)
        fmts = list(struct.unpack_from('<%dI' % n, raw, p + 8)) if n else []
        return name, fmts

    def open(self, title, w, h, x=0, y=0, desktop=False, shown=True):
        """Fullscreen-desktop window, or a plain window of that size when
        --geometry asked for one. SDL_WINDOW_FULLSCREEN on its own would ask the
        server to switch the display mode, which a Wayland compositor cannot be
        told to do, so nothing here ever requests mode-setting fullscreen.
        shown=False opens hidden: the compositor's birth reconfiguration and
        any re-assert happen with nothing on screen to blink (2026-12-15)."""
        flags = SDL_WINDOW_ALLOW_HIGHDPI | (SDL_WINDOW_SHOWN if shown
                                            else SDL_WINDOW_HIDDEN)
        if desktop:
            flags |= SDL_WINDOW_FULLSCREEN_DESKTOP
        self.win = self.lib.SDL_CreateWindow(title.encode(), x, y, w, h, flags)
        if not self.win:
            sys.exit(f"SDL_CreateWindow failed: {self._err()}")
        if not shown and self._hide:
            self._hide(self.win)      # belt and braces: SDL starts it hidden
        if desktop and self._setfs:
            # Send the protocol fullscreen request explicitly: SDL2's
            # wayland backend is not guaranteed to apply a creation-time
            # flag, and if the compositor never receives the request the
            # window stays protocol-wise windowed (observed on the U50:
            # a 3840x2184 surface on a 3840x2160 panel, and coverage
            # lost after the first present - the border era). One call
            # here, before anything is mapped, is invisible if it works
            # and harmless if it does not.
            self._setfs(self.win, SDL_WINDOW_FULLSCREEN_DESKTOP)
        for flags in (SDL_RENDERER_ACCELERATED | SDL_RENDERER_PRESENTVSYNC,
                      SDL_RENDERER_ACCELERATED, SDL_RENDERER_SOFTWARE):
            self.rnd = self.lib.SDL_CreateRenderer(self.win, -1, flags)
            if self.rnd:
                break
        if not self.rnd:
            sys.exit(f"SDL_CreateRenderer failed: {self._err()}")
        self.tex = None
        self.tex_size = None
        self.tex_fmt = None

    def show(self, img):
        """Blit a Pillow RGBA image sized to the window."""
        if getattr(self, 'win', None) is None or getattr(self, 'rnd', None) is None:
            return                                   # window torn down already
        w, h = img.size
        if self.tex is None or self.tex_size != (w, h):
            if self.tex:
                self.lib.SDL_DestroyTexture(self.tex)
                self.tex, self.tex_size, self.tex_fmt = None, None, None
            cands = [rgba_format()]
            for f in (SDL_PIXELFORMAT_ABGR8888, SDL_PIXELFORMAT_RGBA8888,
                      SDL_PIXELFORMAT_ARGB8888, SDL_PIXELFORMAT_BGRA8888):
                if f not in cands:
                    cands.append(f)
            for fmt in cands:
                self.tex = self.lib.SDL_CreateTexture(self.rnd, fmt, 0, w, h)  # STATIC
                if self.tex:
                    self.tex_fmt = fmt
                    break
            if not self.tex:
                sys.exit(f"SDL_CreateTexture failed: {self._err()}")
            self.tex_size = (w, h)
        if img.mode != 'RGBA':
            img = img.convert('RGBA')
        data = pixel_bytes(img, self.tex_fmt)
        buf = (ctypes.c_char * len(data)).from_buffer_copy(data)
        if self.lib.SDL_UpdateTexture(self.tex, None, buf, w * 4) != 0:
            print(f"  UpdateTexture failed: {self._err()}", file=sys.stderr)
            return
        self.lib.SDL_RenderCopy(self.rnd, self.tex, None, None)
        self.lib.SDL_RenderPresent(self.rnd)

    def title(self, text):
        if getattr(self, 'win', None):
            self.lib.SDL_SetWindowTitle(self.win, text.encode('utf-8', 'replace'))

    def clipboard(self, text):
        self.lib.SDL_SetClipboardText(text.encode('utf-8', 'replace'))

    def pump(self):
        """Yield ('quit',) / ('key', sym, repeat) / ('mouse', button) /
        ('window', ev, w, h) for pending events. SDL_Event is 56 bytes; fields
        come out at the offsets from SDL_events.h, unpacked explicitly with
        '<' - i.e. LITTLE-ENDIAN ONLY (the old docstring claimed native order
        worked both ways; every unpack is forced LE, 2026-12-19 audit). Fine
        for every platform SDL actually ships on; a big-endian box would need
        the format char switched to '>'."""
        while True:
            n = self.lib.SDL_PollEvent(ctypes.byref(self.event))
            if not n:
                return
            raw = self.event.raw
            etype = struct.unpack_from('<I', raw, 0)[0]
            if etype == SDL_QUIT:
                yield ('quit',)
            elif etype == SDL_KEYDOWN:
                # SDL_KeyboardEvent: state@12, repeat@13, keysym.scancode@16,
                # keysym.sym@20
                yield ('key', struct.unpack_from('<i', raw, 20)[0],
                       struct.unpack_from('<B', raw, 13)[0])
            elif etype == SDL_MOUSEBUTTONDOWN:
                # SDL_MouseButtonEvent: which@12, button@16, state@17,
                # clicks@18, x@20, y@24. (2026-12-15 audit: the button used to
                # be read at 20 - the low byte of x - so clicks were mostly
                # dropped and mouse navigation never actually worked.)
                yield ('mouse', struct.unpack_from('<B', raw, 16)[0])
            elif etype == SDL_WINDOWEVENT:
                # SDL_WindowEvent: event@12, padding, data1@16, data2@20
                ev = struct.unpack_from('<B', raw, 12)[0]
                d1, d2 = struct.unpack_from('<ii', raw, 16)
                yield ('window', ev, d1, d2)

    def close_window(self):
        """Tear down the window so it can be reopened on another display."""
        if getattr(self, 'tex', None):
            self.lib.SDL_DestroyTexture(self.tex)
            self.tex, self.tex_size, self.tex_fmt = None, None, None
        if getattr(self, 'rnd', None):
            self.lib.SDL_DestroyRenderer(self.rnd)
            self.rnd = None
        if getattr(self, 'win', None):
            self.lib.SDL_DestroyWindow(self.win)
            self.win = None

    def close(self):
        self.close_window()
        self.lib.SDL_Quit()


# ------------------------------------------------------------------- scanning

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.tif', '.tiff',
              '.webp', '.jfif'}
if HAVE_HEIF:
    IMAGE_EXTS |= {'.heic', '.heif'}


def collect(root):
    """Recursive image list, skipping hidden/unreadable directories, like the apps."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in sorted(dirnames)
                       if not d.startswith('.') and d.lower() not in ('thumbs',)]
        for name in sorted(filenames):
            if os.path.splitext(name)[1].lower() in IMAGE_EXTS:
                out.append(os.path.join(dirpath, name))
    return out


def asset_key(filename):
    """Mirror of generate_gallery.asset_key: 'IMG_1.heic' -> 'IMG_1_heic'
    (stem, underscore, lower-cased extension without the dot). The viewer
    must derive map names exactly the way the generator writes them."""
    stem, ext = os.path.splitext(filename)
    return os.path.basename(stem) + '_' + ext[1:].lower()


def load_maps(photo_path):
    """The location-snapshot trio beside the photo (generator --maps, owner
    ruling 2026-12-17, 3-box spec): .thumbs/<key>_map_near.jpg,
    <key>_map_mid.jpg + <key>_map_far.jpg. A missing file is normal - no GPS
    fix, a tier the generator refused, or maps not generated yet - and simply
    means no square for that tier. Windows parity: LoadMaps."""
    folder = os.path.dirname(photo_path)
    key = asset_key(os.path.basename(photo_path))
    trio = []
    for tier in ('near', 'mid', 'far'):
        p = os.path.join(folder, '.thumbs', f'{key}_map_{tier}.jpg')
        try:
            # Context manager: the opened file was only released by GC before
            # (transient fd leak per tier, 2026-12-19 audit)
            with Image.open(p) as img:
                img.load()
                trio.append(img.convert('RGB'))
        except Exception:
            trio.append(None)
    return tuple(trio)


# ---------------------------------------------------------------------- EXIF

def human_size(n):
    if n >= 1073741824:
        return f'{n / 1073741824:.1f} GB'
    if n >= 1048576:
        return f'{n / 1048576:.1f} MB'
    if n >= 1024:
        return f'{n / 1024:.0f} KB'
    return f'{n} B'


def num(v):
    """EXIF rationals arrive as Fraction/int/str; give back a float or None."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None           # drop NaN


# The legal tail of a maker string carries nothing, and the brand is usually
# repeated in the model anyway: 'NIKON CORPORATION' + 'NIKON D850'. These words
# are dropped before the make is compared with the model.
MAKE_NOISE = {'corporation', 'corp', 'company', 'co', 'inc', 'limited', 'ltd',
              'ag', 'gmbh', 'kg', 'kabushiki', 'gaisha', 'kisha', 'group',
              'kk', 'sa', 'srl', 'spa', 'pty', 'ab', 'as', 'oy', 'nv', 'bv',
              'technologies', 'technology', 'optical', 'imaging', 'systems',
              'electronics', 'industries', 'camera'}

# Brands the overlay never prints: the model name already says the maker.
# Owner's decision 2026-12-15: 'Apple' + 'iPhone 14 Pro' prints 'iPhone 14
# Pro'. A brand NOT here keeps its name unless the model repeats it ('SONY'
# + 'ILCE-7RM4' stays 'SONY ILCE-7RM4').
REDUNDANT_BRANDS = {'apple'}


def words(s):
    """Lower-case alphanumeric words of a string, punctuation as separators."""
    out, cur = [], ''
    for ch in s.lower():
        if ch.isalnum():
            cur += ch
        elif cur:
            out.append(cur)
            cur = ''
    if cur:
        out.append(cur)
    return out


def clean_make(make):
    """The maker string without its legal tail: 'OLYMPUS CORPORATION' becomes
    'OLYMPUS', 'Leica Camera AG' becomes 'Leica'."""
    keep = [tok for tok in make.split()
            if tok.strip('.,;()').lower() not in MAKE_NOISE]
    return ' '.join(keep).strip() or make.strip()


def camera_name(make, model):
    """Say the brand once, without its legal tail. Print the model alone when
    every real word of the maker is either already in the model ('NIKON
    CORPORATION' + 'NIKON D850' -> 'NIKON D850') or a brand that never needs
    printing ('Apple' + 'iPhone 14 Pro' -> 'iPhone 14 Pro'). Otherwise both
    stay, because 'SONY' + 'ILCE-7RM4' is not a repeat."""
    make, model = (make or '').strip(), (model or '').strip()
    if not make:
        return model or None
    if not model:
        return clean_make(make)
    real = [w for w in words(make) if w not in MAKE_NOISE]
    model_words = set(words(model))
    if real and all(w in REDUNDANT_BRANDS or w in model_words for w in real):
        return model
    return f'{clean_make(make)} {model}'


def gps_decimal(ifd):
    """(lat, lon) in decimal degrees from a GPS IFD, or None. Values are
    (deg, min, sec) rationals, refs N/S and E/W; a 0,0 pair is a fix the
    camera never got, so it counts as no data."""
    try:
        lat, lon = _dms(ifd.get(2)), _dms(ifd.get(4))
        if lat is None or lon is None:
            return None
        if _ref(ifd, 1, 'N') == 'S':
            lat = -lat
        if _ref(ifd, 3, 'E') == 'W':
            lon = -lon
        if abs(lat) < 1e-7 and abs(lon) < 1e-7:
            return None
        return lat, lon
    except Exception:
        return None


def _ref(ifd, tag, default):
    """A GPS hemisphere letter as a clean 'N'/'S'/'E'/'W'. Some decode paths
    hand the value over as bytes, and str(b'S') is "b'S'", which would never
    match - flipping the sign of the wrong hemisphere."""
    v = ifd.get(tag, default)
    if isinstance(v, bytes):
        v = v.decode('ascii', 'replace')
    return str(v).strip().upper()


def _dms(v):
    """(deg, min, sec) -> decimal degrees, or None."""
    try:
        d, m, s = (float(x) for x in v)
    except (TypeError, ValueError):
        return None
    return d + m / 60.0 + s / 3600.0


def _gps_ifd(im):
    """The GPS sub-IFD, or the legacy flat-dict equivalent on Pillow versions
    without Exif.get_ifd (that arrived in 8.3.0). Tag 34853 in _getexif()'s
    flat dict is the GPS IFD, with the same inner tag numbers."""
    try:
        return im.getexif().get_ifd(0x8825)
    except Exception:
        try:
            return (im._getexif() or {}).get(34853) or {}
        except Exception:
            return {}


def gps_coords(path):
    """The G key's source: reopen the photo and parse its GPS IFD, or None.
    Kept separate from build_info so the overlay costs nothing extra and the
    key can re-read on demand."""
    try:
        with Image.open(path) as im:
            return gps_decimal(_gps_ifd(im))
    except Exception:
        return None


def build_info(path, size):
    """Overlay lines after the path: dimensions, size, camera, lens, f-stop,
    shutter, ISO, exposure bias, GPS. Anything missing is simply left out."""
    parts = [f'{size[0]}x{size[1]}']
    try:
        parts.append(human_size(os.path.getsize(path)))
    except OSError:
        pass
    camera = focal = aperture = shutter = iso = bias = gps = None
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            try:                            # the Exif sub-IFD holds the shooting data
                ifd = exif.get_ifd(0x8769)
            except Exception:
                ifd = {}
            if not ifd:
                # Pillow < 8.3 lacks Exif.get_ifd. _getexif() returns a flat
                # dict that already merges the sub-IFDs, and has worked on
                # every Pillow version. (Ubuntu 22.04's 9.0.1 takes the fast
                # path above.)
                try:
                    ifd = im._getexif() or {}
                except Exception:
                    ifd = {}
            make = (exif.get(271) or '').strip()
            model = (exif.get(272) or '').strip()
            camera = camera_name(make, model)
            eq = ifd.get(41989) or exif.get(41989)
            if eq and num(eq):
                focal = f'{int(num(eq))}mm (35mm equiv)'
            else:
                fl = ifd.get(37386) or exif.get(37386)
                if num(fl):
                    focal = f'{num(fl):g}mm'
            et = ifd.get(33434) or exif.get(33434)
            sec = num(et)
            if sec and sec > 0:
                shutter = (f'{sec:g} s' if sec >= 1
                           else f'1/{round(1 / sec):g} s')
            fn = num(ifd.get(33437) or exif.get(33437))
            if fn and fn > 0:
                aperture = f'f/{fn:g}'
            raw_iso = ifd.get(34855) or exif.get(34855)
            if isinstance(raw_iso, (list, tuple)) and raw_iso:
                raw_iso = raw_iso[0]
            try:
                if raw_iso is not None and int(raw_iso) > 0:
                    iso = f'ISO {int(raw_iso)}'
            except (TypeError, ValueError):
                pass
            ev = num(ifd.get(37380) or exif.get(37380))
            if ev is not None and abs(ev) > 0.01:
                bias = f'{ev:+g} EV'
            # The GPS IFD holds the fix - via get_ifd, or the legacy flat dict
            # on Pillow < 8.3, the same fallback every other field gets.
            gps = gps_decimal(_gps_ifd(im))
    except Exception as exc:
        print(f'  exif read failed for {path}: {type(exc).__name__}: {exc}',
              file=sys.stderr)
    for v in (camera, focal, aperture, shutter, iso, bias):
        if v:
            parts.append(v)
    # A bare marker, not the numbers: the overlay says a fix EXISTS, and the
    # G key is what carries the coordinates anywhere.
    if gps:
        parts.append('GPS')
    return parts


def load_oriented(path, want):
    """Decode with Pillow and apply EXIF orientation.

    Image.draft lets a JPEG decode at a reduced DCT scale, which is a genuine
    saving - but only while that scale still covers the screen. Ask for twice
    what we need, and if the decoder still came back smaller than the surface,
    re-decode without draft: upscaling a half-size decode is exactly the soft
    picture people notice on a 4K panel.
    """
    for attempt in (0, 1):
        with Image.open(path) as im:
            if attempt == 0:
                try:
                    im.draft(None, (want * 2, want * 2))
                except Exception:
                    pass
            im.load()
            im = ImageOps.exif_transpose(im)
            if attempt == 0 and max(im.size) < want:
                continue
            if im.mode in ('RGBA', 'LA', 'P', 'PA'):
                base = Image.new('RGBA', im.size, (0, 0, 0, 255))
                base.paste(im.convert('RGBA'), (0, 0))
                im = base
            elif im.mode != 'RGB':
                im = im.convert('RGB')
            return im.convert('RGBA')
    # Unreachable in practice: attempt 1 always returns (the `continue`
    # above is gated on attempt == 0). Kept as a tripwire only if the loop
    # shape ever changes.
    raise ValueError(f'could not decode {path}')


def path_lines(path, root=None):
    """The path from the inside out: the file, then its directory, then each
    level above it - the start directory the user passed on the command line
    included, split the same way. Owner ruling 2026-12-19: a deep start dir
    (e.g. /Volumes/<drive>/www/.../260404_Avignon) must not collapse into one
    long unsplit line; every level gets its own line, outermost last. The
    distinguishing part of a photo's name is at the END of the path, so that
    is the line worth having at the top. Block height grows with tree depth -
    accepted trade-off.

    Slideshow runs are usually started from inside the album as `photoshow .`,
    so '.' is resolved to the real directory it stands for: '.' on its own
    tells you nothing."""
    # Platform separators only (2026-12-19 audit): a backslash is a legal
    # filename character on POSIX, so it must not be treated as a separator
    # or stripped there - the old code did both unconditionally.
    seps = [os.sep] + ([os.altsep] if os.altsep else [])

    def _norm(p):
        for s in seps:
            p = p.replace(s, '/')
        return p

    disp = path
    if root:
        r = root
        for s in seps:
            r = r.rstrip(s)
        r = _norm(r)
        if r == '.':
            disp = os.path.abspath(path)
        # else: disp stays as given - the start dir is part of the display
        # path now, so its prefix must not be stripped.
    parts = [p for p in _norm(disp).split('/') if p and p != '.']
    if not parts:
        return [path]
    # A drive letter ('D:') is a line of its own without a trailing slash;
    # every other level above the file keeps one, so the tree reads top-down.
    lines = [parts[-1]] + [p + ('/' if not p.endswith(':') else '')
                           for p in reversed(parts[:-1])]
    return lines


# -------------------------------------------------------------------- drawing

FONT_CANDIDATES = ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
                   '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
                   '/usr/share/fonts/liberation/LiberationSans-Regular.ttf',
                   '/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf',
                   # macOS system fonts: pick_font skips what is not there, so
                   # one list serves every box.
                   '/System/Library/Fonts/Helvetica.ttc',
                   '/System/Library/Fonts/SFNS.ttf')


def pick_font(path, size):
    for p in ((path,) if path else ()) + FONT_CANDIDATES:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    # Pillow's default bitmap font. On Pillow < 10.1 it has NEITHER .size NOR
    # getlength, so callers must go through _font_px/_text_w instead of those
    # attributes (2026-12-19 audit: on the gallery box's 9.0.1 the advertised
    # no-TTF fallback raised AttributeError on the first frame - the HELP_LINES
    # comment below reasons about a fallback that could never execute).
    return ImageFont.load_default()


_DEFAULT_FONT_PX = 11  # Pillow's load_default() bitmap font is 11 px tall (<10.1)


def _font_px(font):
    """Font pixel height, falling back to the bitmap font's real height when
    the font object does not report .size (Pillow <10.1)."""
    return getattr(font, 'size', None) or _DEFAULT_FONT_PX


def _text_w(font, line):
    """Rendered width of one line; ~0.6 em/char estimate when the font has no
    getlength (bitmap fallback, Pillow <10.1)."""
    getlength = getattr(font, 'getlength', None)
    if getlength is None:
        return int(0.6 * _font_px(font) * len(line))
    return getlength(line)


def parse_geometry(s):
    """'WxH' -> (W, H), or None when it is not that shape (absent, or not two
    positive integers). One parser for --shot and the windowed run, so a
    malformed value is a clean error instead of a traceback."""
    if not s or 'x' not in s.lower():
        return None
    ww, hh = s.lower().split('x', 1)
    try:
        w, h = int(ww), int(hh)
    except ValueError:
        return None
    return (w, h) if w > 0 and h > 0 else None


def overlay_font_size(px, screen_h):
    """Overlay font size in pixels: --text-size if given, else height/80. The
    1/80 came down from 1/40 on the 4K desktop, where 54 px of path and EXIF
    competed with the photo for the frame."""
    return px if px else max(12, screen_h // 80)


def compose(canvas, lines, font, pad, offsets, shadow_rgb, y0=None):
    """Draw every line several times in dark, then once in white: a drop shadow
    that survives bright skies as well as dark foregrounds. y0 anchors the
    first line (default: the top pad; the help panel passes its vertically
    centred start)."""
    layer = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    y = pad if y0 is None else y0
    step = _font_px(font) + 4
    for line in lines:
        for ox, oy in offsets:
            d.text((pad + ox, y + oy), line, font=font, fill=shadow_rgb)
        d.text((pad, y), line, font=font, fill=(255, 255, 255, 255))
        y += step
    return Image.alpha_composite(canvas, layer)


# The panel ? / H opens. The keys are the whole interface, so the screen says
# so instead of pointing at a manual.
# ASCII only: on a box with no TTF the fallback bitmap font (load_default)
# cannot draw em-dashes, and the help panel is the one place non-ASCII text
# enters the overlay.
HELP_LINES = (
    'Photo Slideshow - the available keys',
    '',
    'Space / Enter    play or pause',
    'Left / Right     previous / next photo',
    'S                next display',
    "E                open the photo's folder (or copy the path)",
    'F                fit (whole photo) / fill (cover the screen)',
    "G                pauses, then the photo's GPS fix on the map (if it has one)",
    'P                screenshot of the screen -> ~/Pictures/photoshow-shots',
    'M                hide / show the map tiles',
    'T                hide / show the overlay text',
    'X                hide / show the EXIF info',
    'C                set this photo as the folder cover (.folder_cover)',
    'R                4 or 8 seconds per slide',
    'mouse            left next, right previous; clicking pauses and copies',
    '? or H           this panel',
    'Esc              quit',
    '',
    'photoshow: one file, system SDL2 + Pillow, no pip packages -',
    'the Linux port of slideshow.exe / random.exe.',
)


def compose_help(canvas, lines, font, pad, offsets, target):
    """The help panel: a dark band across the middle of the screen with the
    key list on it, readable over any photo."""
    step = _font_px(font) + 4
    block = step * len(lines)
    y0 = max(pad, (target[1] - block) // 2)
    band = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(band)
    d.rectangle([0, y0 - pad, target[0], y0 + block + pad], fill=(0, 0, 0, 205))
    canvas = Image.alpha_composite(canvas, band)
    return compose(canvas, lines, font, pad, offsets, (0, 0, 0, 215), y0=y0)


def fit_size(photo_size, target):
    """What size the photo is actually drawn at, letterboxed inside target. A
    portrait photo on a 16:9 screen is limited by height: on 3840x2160 it is
    only 1440 wide, which is correct but easy to mistake for low resolution."""
    tw, th = target
    sc = min(tw / photo_size[0], th / photo_size[1])
    return max(1, int(photo_size[0] * sc)), max(1, int(photo_size[1] * sc))


def cover_crop_size(photo_size, target):
    """The centred region of the photo that --fill keeps: the photo cropped to the
    aspect of target, so everything outside it is discarded rather than shown."""
    pw, ph = photo_size
    if pw * target[1] > ph * target[0]:              # too wide: trim the sides
        return max(1, ph * target[0] // target[1]), ph
    if pw * target[1] < ph * target[0]:              # too tall: trim, top and bottom
        return pw, max(1, pw * target[1] // target[0])
    return pw, ph


def resample_for(src, dst):
    """Lanczos when shrinking (keeps detail, no shimmer); bilinear is plenty when
    we are only enlarging."""
    return Image.LANCZOS if dst[0] < src[0] and dst[1] < src[1] else Image.BILINEAR


# Geometry for the snapshot squares (owner ruling 2026-12-19, superseding the
# 2026-12-17 lower-left stack + right-shift): the overlay text sits bottom-left,
# the squares form ONE ROW across the bottom to the right of the text block,
# and the photo lifts until its bottom clears the band - but only when the free
# vertical space allows; a photo taller than the band stays centred and the
# band rides over it (ruling A). Ladder within the row: base ch/4, width-limited
# to the space right of the text; shrink-to-fit all three with floor ch/16, then
# drop far (mid+near), then near-only, then skip. Returns None when there is no
# room at all, else (size, x0, y, count, gap); count: 1 = near only,
# 2 = mid+near, 3 = all three.
def _fit_ladder(s, avail, gap, floor):
    """The shrink-to-fit ladder both arrangements share (2026-12-19 audit:
    the four steps were duplicated near-verbatim between row and stack - and
    the C# pair carries the same two copies). Base size fits all three, or
    shrink to fit, or drop far (mid+near), or near-only, or nothing."""
    if 3 * s + 2 * gap <= avail:
        return s, 3
    s2 = (avail - 2 * gap) // 3                    # shrink to fit all three
    if s2 >= floor:
        return s2, 3
    s3 = min(s, (avail - gap) // 2)                # drop far: mid+near
    if s3 >= floor:
        return s3, 2
    s4 = min(s, avail)                             # near only
    if s4 >= floor:
        return s4, 1
    return 0, 0


def map_layout_row(cw, ch, text_w, text_h, pad):
    gap = pad
    floor = ch // 16                               # shrink-to-fit floor
    avail = cw - text_w - 3 * pad                  # row width right of text
    s = min(ch // 4, avail)                        # quarter height per box
    size, count = _fit_ladder(s, avail, gap, floor) if s >= floor else (0, 0)
    if count == 0:
        return None
    return size, pad + text_w + gap, ch - pad - size, count, gap


# The 2026-12-17 arrangement, kept verbatim for every photo that is NOT
# width-limited (owner ruling 2026-12-19, refined): text top-left, squares
# stacked three-deep in the LOWER-LEFT corner, photo shifted right where the
# free right space allows (ruling B), riding the image where it doesn't
# (ruling A). Ladder: base ch/4; the zone between the text block and the
# screen bottom decides FIT only - shrink-to-fit all three with floor ch/16,
# then drop far (mid+near), then near-only, then skip. Returns None when
# there is no room at all, else
# (size, x, near_y, mid_y, far_y, count, photo_x).
def map_layout_stack(cw, ch, iw, ih, text_bottom, pad):
    gap = pad
    floor = ch // 16                               # shrink-to-fit floor
    centered = (cw - iw) // 2                      # photo x, unshifted
    s = min(ch // 4, cw - 2 * pad)                 # quarter height per box
    if s >= floor:
        top = text_bottom + gap
        avail = ch - top - pad
        size, count = _fit_ladder(s, avail, gap, floor)
    else:
        size = count = 0
    if count == 0:
        return None
    if count == 3:
        far_y = ch - pad - size                    # far's bottom at ch - pad
        mid_y = far_y - gap - size
        near_y = mid_y - gap - size
    elif count == 2:
        mid_y = ch - pad - size
        near_y = mid_y - gap - size
        far_y = 0
    else:
        near_y = mid_y = far_y = ch - pad - size   # near only, same anchor
    # Ruling B: shift right until the squares' right edge + a pad gap clear
    # the photo; capped at the free right space (= bar width).
    want = pad + size + pad - centered
    room = cw - iw - centered
    return size, pad, near_y, mid_y, far_y, count, \
        centered + min(max(0, want), room)


def _paint_map_squares(canvas, maps, size, spots):
    """One painter for both arrangements: each (tier, x, y) spot stretched
    into its box with a hairline border, so a bright map edge still reads
    against a bright photo (Windows parity: DrawMapSquare). Maps are
    generated square, so the stretch carries no aspect distortion. A tier
    that is None draws nothing (2026-12-19 audit: row and stack carried the
    identical paste+border body)."""
    d = ImageDraw.Draw(canvas)
    for i, x, y in spots:
        img = maps[i]
        if img is None:
            continue
        canvas.paste(img.resize((size, size), resample_for(img.size, (size, size))),
                     (x, y))
        d.rectangle([x, y, x + size - 1, y + size - 1],
                    outline=(255, 255, 255, 200), width=1)


def compose_maps_row(canvas, maps, box):
    """The squares themselves: the row laid left to right after the text block."""
    size, x0, y, count, gap = box
    _paint_map_squares(canvas, maps, size,
                       [(i, x0 + i * (size + gap), y) for i in range(count)])


def compose_maps_stack(canvas, maps, box):
    """The 2026-12-17 stack: bottom-to-top far/mid/near in the lower-left
    corner."""
    size, x, near_y, mid_y, far_y, count, _ = box
    ys = (near_y, mid_y, far_y)
    _paint_map_squares(canvas, maps, size,
                       [(i, x, ys[i]) for i in range(min(count, len(ys)))])


def render_frame(photo, path, index, total, info, paused, font, target, fill=False,
                 root=None, help_on=False, maps=None, hide_text=False,
                 hide_exif=False):
    """Place the photo inside `target` - letterboxed, or with `fill` cropped
    centred to the screen aspect - on black, then overlay text and the
    location snapshots, then the help panel last. Owner ruling 2026-12-19,
    refined the same day: the bottom band (text bottom-left + snapshot row
    across the bottom + photo lifted clear of it) is used ONLY when the photo
    is width-limited - it touches both sides and leaves black bars top and
    bottom, so the band covers nothing; the photo lifts until its bottom
    clears the band, but only when the free vertical space allows. Every other
    photo (portrait with side bars, exact aspect, fill) keeps the 2026-12-17
    arrangement: text top-left, snapshot stack bottom-left, photo shifted
    right where the free space allows (rulings A+B). Paused adds its two lines
    to the text block."""
    tw, th = target
    # T hides the whole overlay block - path, counter, EXIF and the paused
    # lines alike (owner 2026-12-19); the help panel is separate and stays.
    # X hides only the EXIF block (the `info` lines), keeping path,
    # counter and the paused lines - changeable mid-show like M/T.
    exif_lines = [] if hide_exif else info
    lines = [] if hide_text else (
        path_lines(path, root) + [f'{index + 1}/{total}'] + exif_lines)
    if paused and not hide_text:
        lines.append('[PAUSED]')
        lines.append('? = help')
    pad = max(8, _font_px(font) // 3)
    step = _font_px(font) + 4
    text_h = len(lines) * step
    text_w = int(max(_text_w(font, l) for l in lines)) if lines else 0

    # The drawn photo's size decides which arrangement runs: width-limited
    # (touches both sides, black bars top and bottom) gets the bottom band;
    # anything else keeps the 2026-12-17 stack + shift.
    if photo is not None:
        iw, ih = target if fill else fit_size(photo.size, target)
    else:
        iw, ih = 0, 0
    # `iw >= tw - 1`, not `iw == tw`: fit_size truncates, and for width-
    # limited photos int(pw * (tw/pw)) lands on tw-1 for ~7% of realistic
    # size combos (measured 2026-12-19 audit, e.g. 1205x542 on 3840x2160),
    # which used to send genuinely width-limited photos to the stack.
    wide = photo is not None and not fill and iw >= tw - 1 and ih < th
    row_box = stack_box = None
    if maps and any(maps) and photo is not None:
        if wide:
            row_box = map_layout_row(tw, th, text_w, text_h, pad)
        else:
            stack_box = map_layout_stack(tw, th, iw, ih, pad + text_h, pad)
    size = row_box[0] if row_box else 0
    photo_x = (tw - iw) // 2
    photo_y = (th - ih) // 2
    if wide:
        band_top = th - pad - max(text_h, size)
        if band_top - ih >= 0:
            photo_y = min(photo_y, band_top - ih)
    elif stack_box:
        photo_x = stack_box[6]                      # ruling B right-shift

    canvas = Image.new('RGBA', target, (0, 0, 0, 255))
    if photo is not None:
        if fill:
            # Crop first, then scale once. Scaling the whole photo and cropping
            # the result looks identical but resizes a 22 MP frame for a portrait
            # photo on a 4K panel, which on a Pi is a second of the interval.
            pw, ph = photo.size
            cw, ch = cover_crop_size(photo.size, target)
            x0, y0 = (pw - cw) // 2, (ph - ch) // 2
            src = photo.crop((x0, y0, x0 + cw, y0 + ch))
            canvas.paste(src.resize(target, resample_for(src.size, target)), (0, 0))
        else:
            nw, nh = iw, ih
            canvas.paste(photo.resize((nw, nh), resample_for(photo.size, (nw, nh))),
                         (photo_x, photo_y))
    # The shadow is drawn by stamping the text a few pixels off-centre, so the
    # offsets have to follow the font size or small text looks smudged.
    k = max(1, _font_px(font) // 20)
    offsets = ((k, k), (-k, k), (k, -k), (-k, -k), (0, k + 1))
    # Bottom-left anchor on the wide branch: the last line's bottom sits at
    # th - pad; the 2026-12-17 arrangement keeps the block top-left.
    canvas = compose(canvas, lines, font, pad, offsets, (0, 0, 0, 215),
                     y0=th - pad - text_h + 4 if wide else None)
    if row_box:
        compose_maps_row(canvas, maps, row_box)
    elif stack_box:
        compose_maps_stack(canvas, maps, stack_box)
    if help_on:
        canvas = compose_help(canvas, HELP_LINES, font, pad, offsets, target)
    return canvas


# ----------------------------------------------------------------------- main

def desktop_session():
    """True when a desktop session exists to open things in: macOS always
    does when a window is up; Linux needs a display environment."""
    if platform.system() == 'Darwin':
        return True
    return bool(os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'))


def open_folder(path, use_clipboard):
    """The E key: show the photo's folder. The desktop's opener (xdg-open on
    Linux, open on macOS) when a desktop actually exists, otherwise put the
    path on the clipboard so it can be pasted."""
    folder = os.path.dirname(path) or '.'
    if not desktop_session():
        use_clipboard(os.path.abspath(path))
        print('  no display session: path copied to clipboard instead of opened')
        return 'copied path (no desktop session)'
    opener = 'open' if platform.system() == 'Darwin' else 'xdg-open'
    if platform.system() != 'Darwin' and not shutil.which(opener):
        use_clipboard(os.path.abspath(path))
        print(f'  no {opener}; path copied to clipboard: '
              f'{os.path.abspath(path)}')
        return 'copied path (no file manager)'
    try:
        subprocess.Popen([opener, folder], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return f'opened {folder}'
    except OSError as exc:
        print(f'  {opener} failed: {exc}', file=sys.stderr)
    use_clipboard(os.path.abspath(path))
    print(f"  no file manager; path copied to clipboard: {os.path.abspath(path)}")
    return 'copied path (no file manager)'


# Chrome-family browsers give each --app URL ONE window and, on relaunch,
# reuse AND re-navigate it (verified on Edge/Chromium family 2026-12-15,
# including from a site the window had navigated away to). So the map page
# lives at a fixed path that bakes the current permalink and refreshes to
# it: repeated G presses move the pin in the same window instead of
# stacking tabs. Any browser can still claim geo: (GPXSee) or take a
# plain xdg-open tab as before.
#
# The path is fixed PER PROCESS (2026-12-19 audit): one name for every run
# meant concurrent viewers - and the Windows pair, which uses the same
# historical name - clobbered each other's page, and the reused window then
# followed whichever viewer pressed G last. Per-pid keeps the within-run
# window reuse and gives each process its own page. The write also uses
# O_NOFOLLOW where the platform has it, so a pre-planted symlink in the
# world-writable temp dir cannot turn the write into a clobber.
def app_map_path():
    return os.path.join(tempfile.gettempdir(), f'photoshow_map_{os.getpid()}.html')


APP_BROWSERS = ('brave-browser', 'brave', 'google-chrome',
                'google-chrome-stable', 'chromium-browser', 'chromium',
                'microsoft-edge', 'msedge')


def app_map_uri(target, lat, lon):
    """Bake the permalink into the fixed-path redirect page and return
    its file:// URI, or None if the page cannot be written."""
    html = ('<!DOCTYPE html><html><head><title>photoshow GPS fix</title>'
            f'<meta http-equiv="refresh" content="0; url={target}">'
            f'</head><body>GPS fix {lat:.8g}, {lon:.8g}: '
            f'<a href="{target}">OpenStreetMap</a></body></html>')
    page = app_map_path()
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        flags |= getattr(os, 'O_NOFOLLOW', 0)   # no-op where absent (Windows)
        fd = os.open(page, flags, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(html)
    except OSError:
        return None
    path = os.path.abspath(page).replace('\\', '/')
    return ('file:///' + path) if path[1:2] == ':' else ('file://' + path)


def open_map(latlon, use_clipboard):
    """The G key (which pauses the show first): show the photo's GPS fix.
    GPXSee is the map, and it understands geo: URIs (RFC 5870) -
    'geo:lat,lon' - which is what the desktop is asked to open; GPXSee
    claims that scheme when installed. When nothing claims the scheme an
    OpenStreetMap permalink of the exact fix opens (GPXSee publishes no
    arm64-Linux binary, so the web map - not a download page - is the
    useful fallback everywhere; same in the Windows viewers) - as a
    REUSED app window when a Chrome-family browser is available, a plain
    tab otherwise. Without a desktop session the URI goes to the
    clipboard, like E's."""
    lat, lon = latlon
    # Owner rule 2026-12-17: GPS prints at 8 significant digits (~metre
    # precision, past GPS truth). .8g counts significant digits, not
    # decimals - the old .6f was too coarse for 3-digit longitudes.
    uri = f'geo:{lat:.8g},{lon:.8g}'
    web = (f'https://www.openstreetmap.org/?mlat={lat:.8g}'
           f'&mlon={lon:.8g}#map=16/{lat:.8g}/{lon:.8g}')
    if platform.system() == 'Darwin':
        # No xdg-mime to ask who claims geo:, and the Chromium --app window
        # reuse is a CLI behaviour that does not survive macOS app
        # activation: G hands the permalink to the default browser, which
        # opens it in its own window or tab. The URL is said out loud.
        try:
            subprocess.Popen(['open', web], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            print(f'  opening map in the default browser: {web}', flush=True)
        except OSError as exc:
            print(f'  open failed: {exc}', file=sys.stderr)
            use_clipboard(uri)
        return
    # Same gate as open_folder: a display session AND xdg-open, or the URI
    # goes to the clipboard. (2026-12-15 audit: this used to check only
    # xdg-open, so a console/ssh box got a silent no-op with a wrong message.)
    has_display = os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')
    opener = shutil.which('xdg-open') if has_display else None
    if not has_display:
        use_clipboard(uri)
        print(f'  no display session: {uri} copied to clipboard')
        return
    if not opener:
        use_clipboard(uri)
        print(f'  no xdg-open: {uri} copied to clipboard')
        return
    # Does anything actually claim geo:? Ask the desktop's mime database.
    target = uri
    try:
        handler = subprocess.run(['xdg-mime', 'query', 'default',
                                  'x-scheme-handler/geo'],
                                 capture_output=True, text=True,
                                 timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        handler = ''
    if not handler:
        # OpenStreetMap permalink: mlat/mlon centers AND drops a pin, the
        # #map= fragment sets the zoom. A future GPXSee install is still
        # auto-preferred, because the geo: probe above comes first.
        target = web
        browser = next((shutil.which(b) for b in APP_BROWSERS
                        if shutil.which(b)), None)
        file_uri = app_map_uri(target, lat, lon) if browser else None
        if browser and file_uri:
            try:
                subprocess.Popen([browser, '--app=' + file_uri],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                print(f'  opening map in the G window (reused on every G): '
                      f'{target}')
                return
            except OSError:
                pass                      # fall through to the tab route
    try:
        subprocess.Popen([opener, target], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        print(f'  opening {target}'
              + ('' if handler else '  (nothing claims geo: - web map)'))
    except OSError as exc:
        print(f'  xdg-open failed: {exc}', file=sys.stderr)
        use_clipboard(uri)


def check_report(a, images, root):
    """--check: what this machine has, and what to fix. Run it on a new box
    before blaming the viewer for a black screen."""
    print(f'python      {platform.python_version()}  ({sys.executable})')
    print(f'platform    {platform.system()} {platform.release()} {platform.machine()}')
    pv = tuple(int(x) for x in PIL.__version__.split('.')[:2] if x.isdigit())
    print(f'Pillow      {PIL.__version__}'
          + ('' if pv >= (8, 3) else
             '  (pre-8.3: no Exif.get_ifd - EXIF read through _getexif, which is '
             + ('present' if hasattr(Image.Exif, 'get_ifd') else 'absent') + ')'))
    print(f'HEIC/HEIF   ' + (f'yes, pillow-heif {getattr(pillow_heif, "__version__", "?")}'
                             if HAVE_HEIF else
                             'NO - pip install pillow-heif (or PYTHONPATH to a lib dir)'))
    print(f'folder      {root}  ->  {len(images)} images')
    print(f'session     DISPLAY={os.environ.get("DISPLAY") or "-"}'
          f'  WAYLAND_DISPLAY={os.environ.get("WAYLAND_DISPLAY") or "-"}'
          f'  SDL_VIDEODRIVER={os.environ.get("SDL_VIDEODRIVER") or "auto"}')
    if platform.system() == 'Darwin':
        print('E key       open (macOS Finder)')
        print('G key       the web map in the default browser (geo: probe is Linux-only)')
    else:
        print(f'E key       {shutil.which("xdg-open") or "no xdg-open: the path is copied instead"}')
    f = pick_font(a.font, 24)
    print(f'font        {getattr(f, "path", "builtin bitmap (poor: install ttf-dejavu/liberation)")} @24')
    try:
        sdl = SDL2()
    except (SystemExit, Exception) as exc:      # SystemExit is not an Exception
        print(f'SDL2        cannot start: {exc}')
        print('            on a Wayland/X desktop this should not happen; over ssh use')
        print('            SDL_VIDEODRIVER=dummy photoshow.py FOLDER --shot out.png')
        return 1
    print(f'SDL2        {".".join(str(x) for x in sdl.version())}   '
          f'video driver in use: {sdl.current_driver()}')
    print(f'drivers     {", ".join(sdl.video_drivers())}')
    want = rgba_format()
    expect = 'ABGR8888' if sys.byteorder == 'little' else 'RGBA8888'
    fmtname = sdl.format_name(want)
    print(f'pixfmt      0x{want:08X} -> {fmtname}  (bytes R,G,B,A on {sys.byteorder}-endian)'
          + ('' if fmtname == f'SDL_PIXELFORMAT_{expect}'
             else f'   <-- want SDL_PIXELFORMAT_{expect} here'))
    if sdl.current_driver() == 'x11' and os.environ.get('XDG_SESSION_TYPE') == 'wayland':
        print('            note: running through XWayland; try SDL_VIDEODRIVER=wayland')
    shown = 0
    for nm, x, y, w, h in sdl.displays():
        shown += 1
        print(f'display     {nm}  {w}x{h} at {x},{y}'
              + ('   <- no geometry reported; use --geometry' if w <= 0 or h <= 0 else ''))
    if not shown:
        print('display     none - nothing is connected, or the session has no output')
    sdl.close()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description='Fullscreen photo viewer (port of slideshow.exe / random.exe).')
    ap.add_argument('folder', help='photo directory (recursive)')
    ap.add_argument('seconds', nargs='?', default='5', help='interval in seconds (default 5)')
    ap.add_argument('--random', action='store_true', help='shuffle instead of walking in order')
    ap.add_argument('--geometry', help='WxH for --shot or for a windowed run (default: display)')
    ap.add_argument('--shot', metavar='FILE', help='render one frame to FILE and exit')
    ap.add_argument('--index', type=int, default=None,
                    help='start at this 0-based position (also works for a normal run, '
                         'not just --shot)')
    ap.add_argument('--fill', dest='fill', action='store_true', default=False,
                    help='cover the whole screen, cropping the overflow centred, '
                         'like feh --bg-fill; costs 25%% of the height on a 4:3 '
                         'photo and 58%% on a portrait one')
    ap.add_argument('--fit', '--no-fill', dest='fill', action='store_false',
                    help='keep the whole photo visible with black bars where it '
                         'does not match the screen aspect (the default)')
    ap.add_argument('--font', help='TrueType font file')
    ap.add_argument('--text-size', type=int, metavar='PX',
                    help='overlay font size in pixels (default: screen height / 80, '
                         'so 27 on a 4K panel)')
    ap.add_argument('--keys', action='store_true',
                    help='with --shot: render the help panel (? / H on screen) '
                         'instead of the normal frame')
    ap.add_argument('--list', action='store_true', help='print what would be shown, then exit')
    ap.add_argument('--verbose', action='store_true',
                    help='print each photo as it is shown (handy over ssh, no screen needed)')
    ap.add_argument('--check', action='store_true',
                    help='report what this machine has (Pillow, HEIC, SDL2, displays), then exit')
    ap.add_argument('--start', metavar='SUBSTR', help='start at the first path containing SUBSTR')
    a = ap.parse_args(argv)
    if a.keys and not a.shot:
        ap.error('--keys only makes sense together with --shot')
    if a.geometry and parse_geometry(a.geometry) is None:
        ap.error(f'--geometry wants WIDTHxHEIGHT, got {a.geometry!r}')

    root = a.folder.rstrip('/\\')
    if not root:
        # rstrip ate the whole path: '/' or '\' alone is a real directory.
        root = os.path.sep if os.path.isabs(a.folder) else '.'
    if not os.path.isdir(root):
        print(f'Directory not found: {root}', file=sys.stderr)
        return 1
    images = collect(root)
    if not images:
        print(f'No images found in: {root}'
              + ('' if HAVE_HEIF else '  (HEIC not readable: install pillow-heif)'),
              file=sys.stderr)
        return 1
    images.sort(key=str.lower)
    if a.random:
        random.shuffle(images)
    try:
        interval = max(0.2, float(a.seconds))
    except ValueError:
        interval = 5.0

    if a.list:
        for i, p in enumerate(images):
            print(f'{i + 1:>4}/{len(images)}  {p}')
        print(f'{len(images)} images, interval {interval:g}s, '
              f"{'shuffled' if a.random else 'in order'}")
        return 0

    if a.check:
        return check_report(a, images, root)

    start = 0
    if a.start:
        for i, p in enumerate(images):
            if a.start.lower() in p.lower():
                start = i
                break
    pos = (a.index if a.index is not None else start) % len(images)

    if a.shot:
        w, h = parse_geometry(a.geometry) or (1280, 720)
        target = (w, h)
        # Guarded like every other image path: a corrupt/oversized photo or
        # an unwritable --shot target is a clean error, not a traceback
        # (2026-12-19 audit - this was the one unguarded load/save).
        try:
            photo = load_oriented(images[pos], max(w, h))
            info = build_info(images[pos], photo.size)
            maps = load_maps(images[pos])
            font = pick_font(a.font, overlay_font_size(a.text_size, h))
            frame = render_frame(photo, images[pos], pos, len(images), info, True,
                                 font, target, a.fill, root, a.keys, maps)
            frame.convert('RGB').save(a.shot)
        except Exception as exc:
            print(f'--shot failed: {type(exc).__name__}: {exc}', file=sys.stderr)
            return 1
        print(f'wrote {a.shot} ({w}x{h}) showing {images[pos]}')
        return 0

    sdl = SDL2()
    screens = sdl.displays()
    if not screens:
        print('SDL reports no displays', file=sys.stderr)
        return 1
    geom = parse_geometry(a.geometry)       # validated above; None = fullscreen
    windowed = geom is not None
    win_w, win_h = geom if windowed else (0, 0)
    title = 'Photo Slideshow (random)' if a.random else 'Photo Slideshow'
    screen_idx = 0
    name, sx, sy, sw, sh, font = '', 0, 0, 0, 0, None

    def open_on(idx, shown=True):
        """(Re)open the window on display `idx`; fullscreen unless --geometry.
        shown=False opens hidden, for the startup settling below."""
        nonlocal screen_idx, name, sx, sy, sw, sh, font, stubborn
        sdl.close_window()
        stubborn = None                     # new window, new negotiation
        screen_idx = idx % len(screens)
        name, sx, sy, sw, sh = screens[screen_idx]
        if not windowed and (sw <= 0 or sh <= 0):
            # Wayland only tells us a monitor's geometry if the compositor
            # speaks xdg-output; fall back to the mode, then insist.
            sw, sh = sdl.display_mode(screen_idx)
            if sw <= 0 or sh <= 0:
                sys.exit(f'display "{name}" reports no usable size '
                         f'- run with --geometry WIDTHxHEIGHT')
            print(f'  display bounds were empty, using mode {sw}x{sh}')
        if windowed:
            sw, sh = win_w, win_h
        requested = (sw, sh)
        font = pick_font(a.font, overlay_font_size(a.text_size, sh))
        sdl.open(title, sw, sh, sx, sy, desktop=not windowed, shown=shown)
        ow, oh = sdl.output_size()
        if ow and oh and (ow, oh) != requested and (
                not windowed or (ow >= sw and oh >= sh)):
            # The surface, not the mode, is what gets shown. On a scaled session
            # (Wayland output scale, HiDPI) drawing at the smaller logical size
            # lets the compositor resample us: that is soft text and soft photos
            # on a 4K panel. So draw at the surface size, and say plainly when
            # the session is the one shrinking it.
            scale = ow / requested[0]
            note = '' if scale >= 1 else (
                f' - the session is scaling by {1 / scale:.2f}, so set the '
                f'desktop scale to 100% for pixel-exact output')
            print(f'  display: {name} window {requested[0]}x{requested[1]}, '
                  f'drawing surface {ow}x{oh}: drawing at surface size{note}')
            sw, sh = ow, oh
            font = pick_font(a.font, overlay_font_size(a.text_size, sh))
        else:
            got = (f', surface {ow}x{oh}' if ow and oh else ', surface unknown')
            print(f'  display: {name} {sw}x{sh} at {sx},{sy}{got}'
                  + ('  (windowed)' if windowed else ''))

    # Wayland fullscreen opens hidden so the panel never sees a black
    # window: it goes desktop -> photo at the first (post-map) present.
    # mutter's birth quirk is corrected right after that by the settling
    # below - one visible jump, and unlike the old code the fix is
    # guaranteed and confirmed in the log (probes 2026-12-15).
    settle_hidden = (not windowed and sdl.current_driver() == 'wayland')
    open_on(0, shown=not settle_hidden)
    lw, lh, wflags = sdl.window_state()
    if wflags is not None and not windowed and \
            not any('fullscreen' in f for f in wflags):
        print('note: not fullscreen - the compositor made this an ordinary window '
              f'({", ".join(wflags) or "no flags"}), so its panel may sit on top '
              f'of the photo', file=sys.stderr)
    if a.verbose:
        if wflags is not None:
            print(f'  window:   {lw}x{lh} ' + (', '.join(wflags) or 'no flags'),
                  flush=True)
        rname, rfmts = sdl.renderer_info()
        print('  renderer: %s   formats it accepts: %s'
              % (rname, ', '.join(sdl.format_name(f) for f in rfmts) or 'unknown'),
              flush=True)

    is_playing = True
    fill_mode = a.fill
    help_on = False
    hide_maps = False
    hide_text = False
    hide_exif = False
    last = time.monotonic()
    last_poke = 0.0
    poke_at = 0.0
    stubborn = None      # surface size that already survived one re-assert

    def fs_anomaly():
        """(odd, ow, oh, lost): the surface is not the held display geometry,
        or the fullscreen flags are gone. Read-only; the caller decides."""
        ow, oh = sdl.output_size()
        _, _, wf2 = sdl.window_state()
        lost = wf2 is not None and not any('fullscreen' in f for f in wf2)
        return (lost or (ow, oh) not in ((0, 0), (sw, sh))), ow, oh, lost

    def sdl_roundtrip(seconds):
        """Pump the event queue for a moment so the two halves of an
        off/on fullscreen re-request reach the compositor as two distinct
        states. Back-to-back SDL_SetWindowFullscreen calls coalesce and the
        compositor never reconfigures - that is why the viewer's old toggle
        looped forever on the GNOME box while the probe's gapped one fixed
        the surface in a single pass (2026-12-15). False = quit event."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            for kind, *rest in sdl.pump():
                if kind == 'quit':
                    return False
            time.sleep(0.05)
        return True

    def fullscreen_fix_round():
        """Fullscreen off/on with a real event round-trip between the
        halves - the only re-request this mutter listens to (probe
        2026-12-15, eye-verified: the frame goes pixel-perfect after
        exactly this). False = quit event."""
        if not (sdl._setfs and sdl.win):
            return True
        if fs_anomaly()[3]:                 # lost the fullscreen bit: just
            sdl._setfs(sdl.win, SDL_WINDOW_FULLSCREEN_DESKTOP)  # re-assert
            return sdl_roundtrip(0.5)
        sdl._setfs(sdl.win, 0)
        if not sdl_roundtrip(0.7):
            return False
        sdl._setfs(sdl.win, SDL_WINDOW_FULLSCREEN_DESKTOP)
        return sdl_roundtrip(1.2)

    # Mutter reconfigures a freshly mapped fullscreen window to
    # panel+24px on every launch (a 10 s sleep never prevented it: this
    # is the window's birth, not session settling). The probes
    # (2026-12-15) pinned what this compositor listens to: a fullscreen
    # off/on with a REAL EVENT ROUND-TRIP between the halves always
    # restores the exact panel surface (back-to-back calls coalesce into
    # a no-op - why the old guard looped forever), and a wayland surface
    # that commits while still hidden can map into a window that is
    # never seen at all (probe C). So: re-request fullscreen now, while
    # still hidden and free, and never commit the first frame before the
    # map. Anything the quirk still does after mapping is corrected by
    # the settling block right after the first present.
    if settle_hidden and sdl._setfs and sdl.win:
        sdl._setfs(sdl.win, 0)
        if not sdl_roundtrip(0.5):
            sdl.close()
            return 0
        sdl._setfs(sdl.win, SDL_WINDOW_FULLSCREEN_DESKTOP)
        if not sdl_roundtrip(0.5):
            sdl.close()
            return 0
        if a.verbose:
            print('  note: pre-map fullscreen re-request done', flush=True)

    photo = None
    info = []
    maps = (None, None, None)
    running = True

    def load_at(i):
        nonlocal photo, info, maps
        try:
            photo = load_oriented(images[i], max(sw, sh))
            info = build_info(images[i], photo.size)
            maps = load_maps(images[i])
            if a.verbose and any(maps):
                tiers = ','.join(t for t, m in zip(('near', 'mid', 'far'), maps) if m)
                print(f'  note: snapshot squares for this photo: {tiers}',
                      flush=True)
            if a.verbose and max(photo.size) < max(sw, sh):
                print(f'  note: {os.path.basename(images[i])} decodes to '
                      f'{photo.size[0]}x{photo.size[1]} which is smaller than the '
                      f'{sw}x{sh} surface, so it is enlarged', flush=True)
        except Exception as exc:
            print(f'  cannot load {images[i]}: {type(exc).__name__}: {exc}',
                  file=sys.stderr)
            photo, info = None, [f'Cannot load: {os.path.basename(images[i])}']
            maps = (None, None, None)

    def current_frame():
        """The single render_frame call site for the LIVE show: the P
        screenshot must reproduce what is on screen, so draw and
        take_screenshot both go through here (2026-12-19 audit: the
        12-argument call was duplicated between them, and a new kwarg
        added to one site and forgotten in the other drifts silently).
        The headless --shot mode calls render_frame directly with its own
        fixed arguments - it is not part of the live loop."""
        return render_frame(photo, images[pos], pos, len(images), info,
                            not is_playing, font, (sw, sh), fill_mode, root,
                            help_on, None if hide_maps else maps,
                            hide_text=hide_text, hide_exif=hide_exif)

    def draw():
        frame = current_frame()
        sdl.show(frame)
        sdl.title(f'{title} - {name} - {os.path.basename(images[pos])} '
                  f'({pos + 1}/{len(images)})')
        if a.verbose:
            if photo:
                src = f'{photo.size[0]}x{photo.size[1]}'
                if fill_mode:
                    cw, ch = cover_crop_size(photo.size, (sw, sh))
                    drawn = f'{sw}x{sh} from centre-crop {cw}x{ch}'
                else:
                    drawn = '%dx%d' % fit_size(photo.size, (sw, sh))
            else:
                src, drawn = 'no image', '-'
            print(f'{pos + 1}/{len(images)}  decoded {src}  drawn {drawn} '
                  f'on {sw}x{sh}  {images[pos]}', flush=True)

    def take_screenshot():
        # P: what is on screen, saved. photoshow draws every pixel itself, so
        # render_frame IS the window - recomposing the frame is the screenshot,
        # with no compositor screen-grab (wayland hands those out only through
        # the desktop portal, which cannot run unattended). The full path is
        # said out loud: the file is the proof, the log says where.
        try:
            out_dir = os.path.join(os.path.expanduser('~'), 'Pictures',
                                   'photoshow-shots')
            os.makedirs(out_dir, exist_ok=True)
            stem = os.path.splitext(os.path.basename(images[pos]))[0]
            out = os.path.join(out_dir, time.strftime('%Y%m%d-%H%M%S')
                               + '_' + stem + '.png')
            frame = current_frame()
            frame.convert('RGB').save(out)
            print(f'  screenshot saved: {out} ({sw}x{sh}) showing '
                  f'{os.path.basename(images[pos])}', flush=True)
        except Exception as exc:
            print(f'  screenshot failed: {type(exc).__name__}: {exc}',
                  file=sys.stderr, flush=True)

    load_at(pos)
    if settle_hidden:
        # The first present MUST come after the map: a wayland surface
        # committed while still hidden can be dropped entirely, leaving a
        # mapped window the panel never shows (probe C, 2026-12-15).
        # So show first, then commit - desktop straight to photo.
        if sdl._show:
            sdl._show(sdl.win)
        else:                       # no SDL_ShowWindow: don't stay hidden
            open_on(0, shown=True)
            load_at(pos)
    draw()

    if not windowed and sdl.current_driver() == 'wayland':
        # mutter's panel+24px switch lands post-map. It listens to the
        # gapped re-request (probe B: the frame goes pixel-perfect), so
        # settle now: wait for the birth reconfigure to arrive and be
        # stable, correct with up to two gapped re-asserts (one visible
        # jump - accepted behaviour since 2026-12-12, now with a fix
        # that actually sticks and a log line that confirms it), and
        # only then fall back to adopting the surface.
        settle_end = time.monotonic() + 2.0
        clean_since = None
        while time.monotonic() < settle_end:
            for kind, *rest in sdl.pump():
                if kind == 'quit':
                    sdl.close()
                    return 0
            if fs_anomaly()[0]:
                clean_since = None
            else:
                if clean_since is None:
                    clean_since = time.monotonic()
                elif time.monotonic() - clean_since >= 0.7:
                    break                     # exact and stable: nothing due
            time.sleep(0.05)
        for attempt in (1, 2):
            odd, ow, oh, lost = fs_anomaly()
            if not odd:
                if attempt > 1 and a.verbose:
                    print('  note: surface exact after the re-assert',
                          flush=True)
                break
            if a.verbose:
                print(f'  note: surface {ow}x{oh} after mapping; gapped '
                      f're-assert {attempt}/2 (the jump)', flush=True)
            if not fullscreen_fix_round():
                sdl.close()
                return 0
            last_poke = time.monotonic()      # guard cooldown starts here
            draw()                            # resync the held frame
        odd, ow, oh, lost = fs_anomaly()
        if odd and ow and oh and not lost:
            print(f'  note: surface {ow}x{oh} survived both gapped '
                  f're-asserts; drawing at surface size instead of '
                  f'fighting it', flush=True)
            sw, sh = ow, oh
            font = pick_font(a.font, overlay_font_size(a.text_size, sh))
            load_at(pos)                      # decoded for the real size
            draw()
        if a.verbose:
            ow, oh = sdl.output_size()
            print(f'  note: settled - surface {ow}x{oh}, held {sw}x{sh}'
                  + ('' if not fs_anomaly()[0] else ' (odd; guard armed)'),
                  flush=True)

    while running:
        for kind, *rest in sdl.pump():
            if kind == 'quit':
                running = False
            elif kind == 'key':
                key, repeat = rest
                # What the driver's keymap says the key IS, not what it looks
                # like: wayland SDL has been seen delivering the base keysym
                # for shifted punctuation ('?' as '/'), and shift+letter can
                # arrive either case depending on driver. Characters are
                # therefore matched case-insensitively, and help accepts the
                # plain '/' keycode next to '?' (2026-12-15, owner: '?' did
                # nothing on a wayland panel box).
                if 65 <= key <= 90:
                    key += 32
                if key == 47:                        # '/' - the shifted '?'
                    key = 63
                # OS key-repeat: fine for stepping through photos, nonsense for
                # toggles - holding ? or G would flicker the panel or fire the
                # map handler a dozen times a second, and holding P would spam
                # screenshot files.
                toggling = key in (115, 101, 102, 63, 104, 103, 112,
                                   109, 116, 114)
                if toggling and repeat:
                    continue
                if key == SDLK_ESCAPE:
                    running = False
                elif key in (SDLK_SPACE, SDLK_RETURN):
                    is_playing = not is_playing
                    if is_playing:
                        pos = (pos + 1) % len(images)
                        load_at(pos)
                        draw()
                    else:
                        draw()
                    last = time.monotonic()
                elif key == SDLK_RIGHT:
                    is_playing = False
                    pos = (pos + 1) % len(images)
                    load_at(pos)
                    draw()
                    last = time.monotonic()
                elif key == SDLK_LEFT:
                    is_playing = False
                    pos = (pos - 1) % len(images)
                    load_at(pos)
                    draw()
                    last = time.monotonic()
                elif key in (115,):                     # 's' - next display
                    if len(screens) > 1:
                        open_on(screen_idx + 1)
                        load_at(pos)                    # decoded for the new size
                    else:
                        print(f'  one display only: {name}')
                    draw()
                    # open_on + load_at + draw can outlast the interval; without
                    # the reset the first tick after a slow switch would advance
                    # a slide immediately (2026-12-19 audit)
                    last = time.monotonic()
                elif key in (101,):                     # 'e' - open the folder
                    is_playing = False
                    open_folder(images[pos], sdl.clipboard)
                    draw()
                elif key in (102,):                     # 'f' - fill vs letterbox
                    fill_mode = not fill_mode
                    print('  fill %s' % ('on - centre-cropped to cover the screen'
                                         if fill_mode else
                                         'off - whole photo visible, letterboxed'),
                          flush=True)
                    draw()
                elif key in (109,):                     # 'm' - map tiles on/off
                    hide_maps = not hide_maps
                    print('  map tiles %s' % ('hidden' if hide_maps else 'shown'),
                          flush=True)
                    draw()
                elif key in (116,):                     # 't' - overlay text on/off
                    hide_text = not hide_text
                    print('  overlay text %s' % ('hidden' if hide_text else 'shown'),
                          flush=True)
                    draw()
                elif key in (120,):                     # 'x' - EXIF block on/off
                    hide_exif = not hide_exif
                    print('  EXIF info %s' % ('hidden' if hide_exif else 'shown'),
                          flush=True)
                    draw()
                elif key in (99,):                      # 'c' - set folder cover
                    try:
                        d = os.path.dirname(images[pos])
                        rel = os.path.relpath(images[pos], d).replace(os.sep, '/')
                        th = os.path.join(d, '.thumbs')
                        os.makedirs(th, exist_ok=True)
                        with open(os.path.join(th, '.folder_cover'),
                                  'w', encoding='utf-8') as fh:
                            fh.write(rel)
                        print('  cover set: %s' % os.path.basename(images[pos]),
                              flush=True)
                    except OSError as exc:
                        print('  cover set failed: %s' % exc, flush=True)
                    draw()
                elif key in (114,):                     # 'r' - 4 s or 8 s per slide
                    interval = 8.0 if interval == 4 else 4.0
                    print('  %g s per slide' % interval, flush=True)
                    draw()
                elif key in (63, 104):                  # '?' or 'h' - help panel
                    help_on = not help_on
                    draw()
                elif key in (103,):                     # 'g' - the photo's GPS fix
                    latlon = gps_coords(images[pos])
                    if latlon:
                        # Stop on the photo whose fix was asked for - the
                        # Windows viewers pause on G; match them. Space
                        # resumes (and advances, like everywhere else).
                        is_playing = False
                        last = time.monotonic()
                        draw()
                        open_map(latlon, sdl.clipboard)
                    else:
                        print('  no GPS data in %s'
                              % os.path.basename(images[pos]), flush=True)
                elif key in (112,):                     # 'p' - screenshot
                    take_screenshot()
                else:
                    if a.verbose:
                        # Not bound to anything - said out loud so a driver
                        # that mangles a keycode is visible in the log instead
                        # of looking like a dead key (2026-12-15).
                        print(f'  note: key {key} (repeat {repeat}) is not '
                              f'bound - ignored', flush=True)
            elif kind == 'mouse':
                btn = rest[0]
                if btn not in (1, 3):                   # middle / extra buttons: ignore
                    continue
                is_playing = False
                sdl.clipboard(os.path.abspath(images[pos]))
                pos = (pos + (1 if btn == 1 else -1)) % len(images)
                load_at(pos)
                draw()
                last = time.monotonic()
            elif kind == 'window':
                ev, d1, d2 = rest
                if ev in (SDL_WINDOWEVENT_RESIZED, SDL_WINDOWEVENT_SIZE_CHANGED):
                    if not windowed:
                        # Fullscreen-desktop: the surface must equal the
                        # output, so the display geometry is held - but
                        # never *follow* the compositor's resize straight
                        # away. Mutter reconfigures a freshly mapped window
                        # to panel+24px, and following that immediately
                        # redrew past the panel. The explicit fullscreen
                        # request at window creation is the root fix; the
                        # re-check below re-asserts first, and only ADOPTS
                        # a surface that survived a re-assert (a compositor
                        # that will not be argued with, seen on a GNOME
                        # panel box 2026-12-15). The mid-run toggle stays
                        # load-bearing - the log-only experiment brought the
                        # border back.
                        if fs_anomaly()[0]:
                            poke_at = time.monotonic() + 1.0
                        continue
                    # Windowed: a compositor resize or mode change is real -
                    # follow it, and trust the surface size over the logical
                    # window size.
                    ow, oh = sdl.output_size()
                    nw, nh = (ow, oh) if (ow > 64 and oh > 64) else (d1, d2)
                    if nw > 64 and nh > 64 and (nw, nh) != (sw, sh):
                        sw, sh = nw, nh
                        font = pick_font(a.font, overlay_font_size(a.text_size, sh))
                        load_at(pos)          # decoded for the new surface
                        draw()

        if poke_at and time.monotonic() >= poke_at:
            odd, ow, oh, lost = fs_anomaly()
            now = time.monotonic()
            if not odd:
                if stubborn and a.verbose:
                    print(f'  note: surface back at {sw}x{sh} - re-assert '
                          f'confirmed', flush=True)
                poke_at = 0.0
                stubborn = None
            elif sdl._setfs and sdl.win and now - last_poke >= 2.0:
                last_poke = now
                # stay armed after acting: the guard must CONFIRM the fix
                # (or adopt), never rely on another window event arriving.
                poke_at = now + 1.5
                if ow and oh and not lost and (ow, oh) == stubborn:
                    # The same wrong surface survived a (gapped) fullscreen
                    # re-assert: this compositor is committed to it. The
                    # 2026-12-15 probe showed mutter DOES honour a toggle
                    # when the halves have an event round-trip between
                    # them, so reaching here means a compositor that even
                    # that cannot move. Stop fighting: draw at the size
                    # that is actually composited. The photo goes
                    # pixel-for-pixel; the overflow hides itself off-panel
                    # instead of showing as a black strip.
                    print(f'  note: surface {ow}x{oh} survived the re-assert; '
                          f'drawing at surface size instead of fighting it',
                          flush=True)
                    stubborn = None
                    sw, sh = ow, oh
                    font = pick_font(a.font, overlay_font_size(a.text_size, sh))
                    load_at(pos)                # decoded for the new height
                    draw()
                else:
                    stubborn = (ow, oh) if ow and oh else None
                    if lost:
                        sdl._setfs(sdl.win, SDL_WINDOW_FULLSCREEN_DESKTOP)
                    else:
                        # off, ROUND-TRIP, on - the gapped toggle is the
                        # only re-request this mutter listens to (probe
                        # B, 2026-12-15, eye-verified). The visible cost
                        # is the known jump.
                        if not fullscreen_fix_round():
                            running = False
                    if a.verbose:
                        print(f'  note: surface still {ow}x{oh} a second after '
                              f'the resize; re-asserted fullscreen {sw}x{sh}',
                              flush=True)
                    draw()            # resync the held frame
            elif not sdl._setfs or not sdl.win:
                # No way to re-assert (the SDL_SetWindowFullscreen declaration
                # is missing, or the window is gone): probing every second for
                # the whole session could never resolve anything (2026-12-19
                # audit). Say so once and stand down.
                if a.verbose:
                    print('  note: surface anomaly cannot be re-asserted '
                          '(no SDL_SetWindowFullscreen / no window); standing '
                          'down', flush=True)
                poke_at = 0.0
                stubborn = None
            else:
                poke_at = now + 1.0               # cooling down; retry later

        if is_playing and time.monotonic() - last >= interval:
            last = time.monotonic()
            pos = (pos + 1) % len(images)
            load_at(pos)
            draw()
        time.sleep(0.01)                                 # like the WinForms timer tick

    sdl.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
