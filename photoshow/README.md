# photoshow — slideshow.exe / random.exe for Linux

One Python file that does both jobs. The Windows apps are two copies of the
same overlay code, and they did drift apart; here `--random` is the only
difference between them, so that cannot happen again.

```
photoshow.py            the viewer (SDL2 via ctypes, drawing via Pillow)
run_slideshow.sh        wrapper: sequential
run_random.sh           wrapper: shuffled
```

Nothing is pip-installed: SDL2 comes from the system `libSDL2` through
`ctypes`, so there is no build step and no pygame/tkinter dependency.

## Requirements

- Python 3.8+
- Pillow (any recent version; developed against 11.3)
- `libSDL2` — present already on most desktops (`libsdl2-2.0-0` on Debian/Ubuntu)
- optional `pillow-heif` if you want HEIC/HEIF playback

## Install on a machine

Copy `photoshow.py` (the two wrappers are only conveniences) and ask it what
the machine has before blaming it for a black screen:

```sh
python3 photoshow.py /path/to/photos --check
```

```
python      3.10.12  (/usr/bin/python3)
platform    Linux 5.10.160-rockchip aarch64
Pillow      11.3.0  (fine)
HEIC/HEIF   yes, pillow-heif 1.8.1
folder      /data/www/.../240710_Victoria  ->  30 images
session     DISPLAY=-  WAYLAND_DISPLAY=wayland-0  SDL_VIDEODRIVER=auto
E key       /usr/bin/xdg-open
font        /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf @24
SDL2        2.0.20   video driver in use: wayland
drivers     x11, wayland, KMSDRM, dummy
pixfmt      0x16762004 -> SDL_PIXELFORMAT_ABGR8888  (bytes R,G,B,A on little-endian)
display     eDP-1  2560x1440 at 0,0
```

Then run it:

```sh
./run_slideshow.sh /path/to/photos 8          # 8 seconds per photo
./run_random.sh    /path/to/photos 5
```

On macOS (Homebrew) the same file and wrappers run as-is:

```sh
brew install sdl2 python
python3 -m pip install --user pillow pillow-heif   # the Heif wheel bundles libheif
python3 photoshow.py /path/to/photos --check       # says what this Mac has
```

`E` opens Finder via `open`; `G` hands the web map to the default browser —
the reused `--app` window is a Chromium CLI behaviour that does not survive
macOS app activation, so each `G` opens in the browser's own window or tab.
The Wayland startup sequence below is Linux-only; on macOS the window takes
the plain path.

On Wayland the window opens **hidden** and the first frame is committed
**after** mapping (a surface committed while hidden can map into a window the
panel never shows). The sequence, probe-verified on a GNOME/mutter box where
fullscreen surfaces come back panel+24px at every launch: re-request
fullscreen while still hidden (off, pumped gap, on — back-to-back calls
coalesce into a no-op and are what made the old code loop forever), map,
commit the photo, then settle: if the compositor still switched the surface,
up to two gapped off/on re-asserts follow — one visible jump, but the frame
goes pixel-perfect and the log says so. Only a surface that survives both
re-asserts is adopted and drawn at, so even an immovable compositor shows the
photo without black strips. The window never *follows* a compositor resize;
the mid-run guard re-checks until confirmed clean.

## Keys and mouse

| key | what |
| --- | --- |
| Space / Enter | play or pause (resuming moves to the next photo) |
| Left / Right | previous / next, and pauses |
| S | next display |
| E | open the photo's folder — `xdg-open`, or copy the path if there is no desktop |
| F | switch between fit (the default: whole photo visible, black bars) and fill (cover, cropped centred) |
| G | **pauses the show**, then the photo's GPS fix on the map — `geo:lat,lon` for a GPXSee-style handler; otherwise an OpenStreetMap map which (with a Chrome-family browser) opens in ONE reused window that every later G re-navigates |
| P | screenshot of the screen — the frame recomposed and saved as PNG under `~/Pictures/photoshow-shots/` (timestamp + photo name); the log prints the full path |
| M | map tiles on/off — with them off the photo centres as if no map were loaded |
| T | overlay text on/off (path, counter, EXIF, paused lines); the help panel is unaffected |
| R | 4 s or 8 s per slide — toggles between the two; from any other interval the first press goes to 4 s |
| ? / H | the available keys and a line about the program, on screen |
| Esc | quit |
| mouse left / right | next / previous; the path also goes to the clipboard |

Middle and extra mouse buttons do nothing. While paused, `[PAUSED]` and
`? = help` end the top overlay block; `?` or `H` opens the full panel over the
photo. A bare `GPS` marker joins the EXIF block whenever the photo carries a
fix (0,0 counts as no fix) — the coordinates themselves are never drawn; `G`
is what carries them to the map. `--shot FILE --keys` renders the help panel
headlessly, like every other frame.

When the generator has made location snapshots for a photo (`--maps`), the
same trio the Windows viewers draw appears here: near / mid / far squares, a
quarter of the screen height each, hairline-bordered. The arrangement depends
on the photo (owner ruling 2026-12-19):

- **width-limited photo** (touches both sides, black bars top and bottom): a
  bottom BAND - overlay text bottom-left, the squares in ONE ROW across the
  bottom to the right of the text, and the photo lifted until its bottom
  clears the band (when the free vertical space allows).
- **every other photo**: the squares stack three-deep in the LOWER-LEFT
  corner (bottom-to-top: far, mid, near) and the photo shifts right so they
  clear it as far as the free space allows.

The files are read from `.thumbs/<stem>_<ext>_map_near.jpg` / `_mid` / `_far`
beside the photo; a missing tier simply draws no square (the ladder shrinks,
then drops far, then goes near-only). `--verbose` says which tiers were
found.

Each photo is shown letterboxed on black with these lines over it, white text
on a dark drop shadow, because a line that crosses a bright sky is unreadable
any other way. The path goes inside-out — the filename first, because that is
the part that distinguishes two photos, then each level up — then the counter,
then one line per EXIF item:

```
IMG_2642.jpg
261102-Foothills_Trails-2/
26_ramblers/
galleries/
www_sothh/
www/
data/
7/120
4032x3024
3.1 MB
iPhone 14 Pro
24mm (35mm equiv)
f/1.78
1/6623 s
ISO 80
-0.3 EV
```

(missing EXIF is simply left out; the Windows viewers draw this same ordering
in their own overlay)

## Options

| option | meaning |
| --- | --- |
| `--random` | shuffle instead of walking the tree in order |
| `--start SUBSTR` | begin at the first path containing SUBSTR |
| `--geometry WxH` | run in a window of that size instead of fullscreen |
| `--list` | print the playlist and exit |
| `--check` | report what the machine has and exit |
| `--verbose` | print each photo as it is shown (useful over ssh) |
| `--shot FILE` | render one frame to FILE and exit (see below) |
| `--keys` | with `--shot`: render the help panel instead of the normal frame |
| `--index N` | start at this 0-based photo (works for normal runs too, not just `--shot`) |
| `--fit`, `--no-fill` | keep the whole photo visible, black bars where it does not match the screen — this is the default (F toggles it live) |
| `--fill` | cover the screen, cropping the overflow centred, like `feh --bg-fill` |
| `--font FILE` | TrueType file; defaults to DejaVu, then Liberation |
| `--text-size PX` | overlay font size; default is screen height / 80 (27 px on 4K) |

The overlay prints the path **inside-out**: the filename, then its directory,
then each level above it, then the start directory from the command line.
What tells two photos apart is at the END of the path, so that is the line at
the top, and every level - including the start dir - gets its own line:

```
20241125_105419.jpg
241125_Fort_Flagler/
24_ramblers/
www_sothh/
www/
data/
```

The block sits top-left normally, and bottom-left for width-limited photos
(the bottom-band arrangement above, owner ruling 2026-12-19).

Started as `photoshow .` from inside the album, the `./` is dropped from the
levels and the last line shows the real directory you are standing in rather
than a bare `.`.

Below the path comes the position in the playlist, then one line per EXIF item. The camera
is named once: legal tails in the maker string (`Corporation`, `Co., Ltd.`, `AG`,
`GmbH`, `Kabushiki Kaisha`) are dropped, and if the maker's real word already
appears in the model, only the model prints — `NIKON CORPORATION` + `NIKON D850`
shows as `NIKON D850`, while `SONY` + `ILCE-7RM4` keeps both because the model
does not name its maker. Apple is the exception that never prints its brand:
`Apple` + `iPhone 14 Pro` shows as `iPhone 14 Pro` (the model already says the
maker). A photo with a GPS fix ends the block with a bare `GPS` marker — the
coordinates themselves are never drawn; `G` is what carries them to the map. The font
follows the screen height (default: height / 80) so the overlay stays a caption
rather than competing with the photo; `--text-size` overrides it if a particular
panel reads too small or too large.

### Fit (the default) vs fill

Fit keeps the whole photo visible and paints the leftover screen black: on a 16:9
panel a 4:3 landscape draws 2880x2160 with 480 px of black each side, a portrait
3:4 draws 1620x2160 with 1110 px each side. The screen is never fully used, but
nothing is cut off, which is why this is the default.

Fill (`--fill`, or F while running) scales until the photo covers everything and
throws away what hangs over, dead centre, the way `feh --bg-fill` does. That
suits wide scenery and is wrong for anything 4:3, because the crop is
proportional to how badly the shapes differ:

| photo | fit draws | what fill discards |
| --- | --- | --- |
| 16:9 | already fills the screen | nothing |
| 3:2 landscape | 3240x2160, thin bars | 7.8% off the top and the bottom |
| 4:3 landscape | 2880x2160, side bars | 25% off the top and the bottom |
| 3:4 portrait | 1620x2160, side bars | 58% of the height |

`--verbose` says which one ran, and under fill what was cropped away:

```
1/368  decoded 3000x4000  drawn 1620x2160 on 3840x2160
1/368  decoded 3000x4000  drawn 3840x2160 from centre-crop 3000x1687 on 3840x2160
```

## Wayland

Fullscreen here means `SDL_WINDOW_FULLSCREEN_DESKTOP`, which is what Wayland
supports; SDL's exclusive fullscreen does not exist there. If something looks
wrong through XWayland (scaling, pointer capture), say so explicitly:

```sh
SDL_VIDEODRIVER=wayland ./run_slideshow.sh /path/to/photos 8
```

`--check` prints which video driver is in use, and warns when a Wayland session
is running through `x11`.

## Checking it without a screen

Over ssh there is no display, so draw one frame to a PNG instead:

```sh
SDL_VIDEODRIVER=dummy python3 photoshow.py /path/to/photos \
    --shot /tmp/frame.png --geometry 1920x1080 --index 3
```

That exercises decoding, EXIF, orientation, letterboxing and the overlay text —
everything except what the compositor does to the window.

## Troubleshooting

- **`SDL_Init failed: No available video device`** — no display attached, or
  you are in an ssh session with no `WAYLAND_DISPLAY`. Use `--shot` as above.
- **`SDL2 is missing SDL_...`** — a stripped libSDL2 build. Only the window and
  drawing calls are required; diagnostics report `?` when absent.
- **colours look wrong (red/blue swapped)** — the pixel-format constants and
  their byte order disagree. `--check` prints what SDL calls
  `0x16762004`; it should read `SDL_PIXELFORMAT_ABGR8888` on a little-endian
  machine.
- **`Palettized textures are not supported`** — same cause, wrong constant.
- **the show sits under the desktop panel, or does not cover the screen** — the
  fullscreen request was not honoured. `--verbose` prints a `window:` line with
  SDL's own flag names; it should read `fullscreen, fullscreen-desktop, shown`,
  and a run that did not get those says so on stderr. Before `e8d6c53` we passed
  `0x1000` where SDL wants `0x1001`, so the show was really an ordinary window.
  If a current build still does it, try the X11 path —
  `SDL_VIDEODRIVER=x11 bash ./run_slideshow.sh …` — which is how `feh` reaches
  the screen on a Wayland desktop.
- **display reports no usable size** — the compositor is not telling SDL the
  monitor geometry; pass `--geometry 1920x1080`.
- **HEIC files are skipped** — `pip install pillow-heif`, or point
  `PYTHONPATH` at a directory that has it. `--check` says whether it is found.
- **kiosk with no desktop session** — `SDL_VIDEODRIVER=kmsdrm` works on the
  Linux console, but the user must be in the `video` and `render` groups.

## What was verified where

Built and tested on an Orange Pi 5 Plus (Ubuntu 22.04.5, aarch64, SDL 2.0.20,
Pillow 11.3 + pillow-heif 1.8.1) with no monitor attached, which means the
decoding, EXIF, overlay, playlist, timer and pixel-format paths are all
confirmed headlessly — including a byte-exact check that colours survive
`SDL_UpdateTexture` — while keyboard, mouse and compositor behaviour can only
be confirmed on the Wayland desktop it is meant for.

The window flags were checked the same headless way, by asking libSDL2 2.0.20
what it recorded for a window created with each value (`SDL_GetWindowFlags`):
`0x1000` records neither fullscreen bit and leaves the window at the size
requested, `0x1001` records `fullscreen` plus `fullscreen-desktop` and takes the
display's size. That is how the "under the desktop" look got traced to a wrong
constant rather than to the compositor.

The macOS branches (Homebrew SDL2 paths, `open` for E/G, system fonts) are
guarded so Linux behaviour is untouched, and everything shared with Linux was
re-verified headlessly here — but the Cocoa driver itself (fullscreen, HiDPI
scaling, keycodes) is unverified until run on a real Mac.
