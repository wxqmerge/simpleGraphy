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

## Keys and mouse

| key | what |
| --- | --- |
| Space / Enter | play or pause (resuming moves to the next photo) |
| Left / Right | previous / next, and pauses |
| S | next display |
| E | open the photo's folder — `xdg-open`, or copy the path if there is no desktop |
| F | switch between letterbox and fill (scaled to cover, overflow cropped) |
| Esc | quit |
| mouse left / right | next / previous; the path also goes to the clipboard |

Middle and extra mouse buttons do nothing.

Each photo is shown letterboxed on black with these lines over it, white text
on a dark drop shadow, because a line that crosses a bright sky is unreadable
any other way:

```
7/120
data/www/www_sothh/galleries/26_ramblers/261102-Foothills_Trails-2/IMG_2642.jpg
4032x3024   3.1 MB   Apple iPhone 14 Pro   24mm (35mm equiv)   f/1.78   1/6623 s   ISO 80   -0.3 EV
```

(missing EXIF is simply left out)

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
| `--index N` | which photo `--shot` should draw |
| `--fill` | cover the screen and crop the overflow, like `feh --bg-fill` (F toggles it live) |
| `--font FILE` | TrueType file; defaults to DejaVu, then Liberation |

### Letterbox vs fill

By default the whole photo is visible and the leftover screen is black, so on a
16:9 panel a landscape 20 MP photo draws at 3240x2160 and a portrait one only
1440x2160. `--fill` keeps the centred part of the photo that matches the screen
aspect and scales that to cover everything: the same portrait photo fills all
3840x2160, but only the middle 37% of it vertically survives. Which is right
depends on the photo — `--fill` suits wide scenes and photos with a centred
subject, and is a bad idea for group shots. `--verbose` prints which one ran and
what was cropped away:

```
1/357  decoded 3648x5472  drawn 3840x2160 from centre-crop 3648x2052 on 3840x2160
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
