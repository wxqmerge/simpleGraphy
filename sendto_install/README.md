# sendto_install

Portable Windows "Send to" toolbox for photo organisation and slideshows.

Copy **this whole folder** to any Windows machine (USB stick, share, etc.) and
run `install.exe`. Nothing else has to travel with it, and neither the .NET
runtime nor ExifTool has to be installed first.

## Install

Double-click `install.exe`, or run it with `--quiet` to skip the "press a key"
pause at the end.

* exit `0` — everything installed
* exit `2` — at least one `MISS` or `FAIL` line (a missing file, a failed
  copy/unpack/delete, or an exiftool zip whose hash did not verify)

Run it as your normal user, not as a different account's administrator:
everything lands in *that* account's `%USERPROFILE%`, and installing from an
elevated session of another user would silently target the wrong profile.

### Where things are put

| From here | To |
|---|---|
| the seven app `.bat` files | `%USERPROFILE%\bin` **and** `%APPDATA%\Microsoft\Windows\SendTo` |
| `rename_dates.ps1`, `make_date_folders.ps1`, `make_pan.ps1`, `name_albums.ps1` | `%USERPROFILE%\bin` |
| `uninstall.bat` | `%USERPROFILE%\bin` only — never SendTo |
| `slideshow.exe` | `%USERPROFILE%\bin\slideshow\` |
| `random.exe` | `%USERPROFILE%\bin\random\` |
| `browser.exe` | `%USERPROFILE%\bin\browser\` |
| `slideshow.bat` | **deleted** from both locations (superseded by `browser.exe`; `random.bat` now launches it with `--random`) |
| `exiftool.zip` (unpacked) | `%USERPROFILE%\bin\exiftool.exe` + `%USERPROFILE%\bin\exiftool_files\` |
| `organize_photos.bat` / `.ps1` | **deleted** from both locations (superseded by `rename_dates`) |

The SendTo copies are what appear in *right-click → Send to*. The `%USERPROFILE%\bin`
copies are what those menu entries resolve their scripts and binaries from, so
installing is what makes them work.

## The apps

| SendTo entry | What it does |
|---|---|
| `rename_dates` | Renames undated photos in place to `YYYY.MM.DDHH.MM.SS<oldname>.<ext>` from their EXIF capture date. Recurses into subfolders. Names that already carry a date are left alone. |
| `make_date_folders` | Moves top-level photos into per-date `YYMMDD` folders (subfolders are not scanned). |
| `make_pan` | Moves the selected shots into one `pan_xxxxx` folder beside the first file — `xxxxx` from `DSC####`, else a unique 5-digit number. Takes `.caption` / `.xmp` sidecars along. |
| `name_albums` | Renames album zips to `YYMMDD-Hike_Name.zip`, reading the date from the name or, failing that, from EXIF inside the zip. Reports likely duplicates; never merges or deletes. |
| `move_jpg` | Moves all `.jpg`/`.jpeg` in a folder into a subfolder named after that folder. Never overwrites. |
| `slideshow` | Sequential slideshow of a folder (native folder picker if no argument). |
| `random` | Random-ordered slideshow drawing from a recursive pool of images. |

Every `.bat` accepts `-h` / `-?` / `--help` for its own usage text, takes an
optional folder argument, and works by drag-and-drop onto the `.bat` as well.
The slideshow wrappers also take a slide interval in seconds.

Both slideshows print the file path (inside-out: filename first, then each
level up) plus the position counter and EXIF in the top-left corner — pixel
size, file size, camera, focal length, aperture, shutter speed, ISO and
exposure bias — as white text over a drop shadow, so it stays readable on
bright skies as well as dark foregrounds. Missing tags are simply left out; a
photo with a GPS fix ends the block with a bare `GPS` marker (the coordinates
themselves are never drawn). Width-limited photos (panoramas) move the text
to the bottom-left with the map-snapshot row across the bottom instead.
Keys: `Space` play/pause, `Left`/`Right` step, `S` next screen, `E` open the
current photo in Explorer with it selected, `G` pauses and shows the photo's
GPS fix (GPXSee via `geo:` when installed; otherwise OpenStreetMap, which
with a Chrome-family browser opens in one reused window that every later `G`
re-navigates), `P` screenshot (`Pictures\slideshow-shots` /
`Pictures\random-shots`), `M` map tiles on/off, `T` overlay text on/off, `R`
4 or 8 seconds per slide, `?` or `H` the help panel, `Esc` quit. Mouse:
left/right click steps and copies the path; clicking pauses.

## Binaries

**`slideshow.exe`, `random.exe`, `browser.exe`** — .NET 10 WinForms apps from
`../slideshow`, `../random` and `../browser`, published **self-contained
single-file**, so they run on a machine with no .NET installed. `browser.exe`
is the grid navigator (subdir cards + photo grid, Slideshow/Random/Map
buttons; Esc from a show returns to the grid) and the one the wrappers
point at now: `browser.bat` opens it plain, `random.bat` launches it with
`--random`, and `slideshow.bat` was removed (the sequential show lives in
the browser). Each wrapper looks for its exe in this order:

1. `%USERPROFILE%\bin\<app>\<app>.exe` — normal case, after `install.exe`
2. beside the `.bat` itself, i.e. this folder when run straight from a USB stick
3. `<app>\dist\` beside the `.bat`
4. `..\<app>\dist\` — a repo checkout, where `sendto_install` sits next to
   `slideshow\`, `random\` and `browser\`

**`exiftool.zip`** — [ExifTool](https://exiftool.org) 13.64, Windows 64-bit build
by Oliver Betz (ships Perl, so it needs no installer). `install.exe` unpacks it
into `%USERPROFILE%\bin`, **replacing** whatever is there: an existing
`exiftool.exe` and its `exiftool_files\` are deleted first, because the launcher
only works with the matching `exiftool_files` and two versions' dlls must not end
up mixed. So upgrading is just re-running `install.exe` with a newer zip. The
scripts look for `exiftool.exe` next to themselves first, then
`%USERPROFILE%\bin`, then `PATH`. Without ExifTool the renamers still run, but
**files with no date in their name are skipped**.

## Rebuilding anything here

```powershell
# install.exe, from install.cs (uses the .NET Framework compiler built into
# Windows PowerShell 5.1, so the result runs anywhere without the SDK)
powershell -ExecutionPolicy Bypass -File make_installer.ps1
```

```powershell
# the three apps (needs the .NET 10 SDK); writes exactly one exe per app
dotnet publish slideshow -c Release -r win-x64 --self-contained true `
  -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true `
  -p:EnableCompressionInSingleFile=true -p:DebugType=none -o sendto_install
dotnet publish random -c Release -r win-x64 --self-contained true `
  -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true `
  -p:EnableCompressionInSingleFile=true -p:DebugType=none -o sendto_install
dotnet publish browser -c Release -r win-x64 --self-contained true `
  -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true `
  -p:EnableCompressionInSingleFile=true -p:DebugType=none -o sendto_install
```

`exiftool.zip` is
`https://sourceforge.net/projects/exiftool/files/exiftool-13.64_64.zip/download`
— 11,217,963 bytes, sha256
`72c29c44d1e860eebcaefa71692d979af9858fe9a6d7d791a5e7f1dac77804af`. Keep
**exactly one** `exiftool*.zip` beside `install.exe` — with several, the
alphabetically last one wins.

The tracked `exiftool.zip.sha256` sidecar carries that hash: when it sits next
to the zip, `install.exe` verifies the zip against it before unpacking and
refuses a mismatch (a tampered zip travelling by USB is the threat model);
without the sidecar it prints a note and continues. If you upgrade ExifTool,
regenerate the sidecar: `Get-FileHash exiftool.zip -Algorithm SHA256`.

Those `.exe` and `.zip` files are gitignored; only `install.exe`, the scripts,
the sidecar and this README are tracked. Keep the `.bat` files **CRLF** —
`goto` labels stop firing reliably otherwise.

## Uninstall

`install.exe` puts `uninstall.bat` in `%USERPROFILE%\bin`:

```
%USERPROFILE%\bin\uninstall.bat             asks, then removes
%USERPROFILE%\bin\uninstall.bat -y          removes without asking
%USERPROFILE%\bin\uninstall.bat -exiftool   ... and removes ExifTool too
%USERPROFILE%\bin\uninstall.bat -h          usage
```

It removes the seven app `.bat` files from `%USERPROFILE%\bin` and from the SendTo
folder, the four `.ps1` helpers, and the `bin\slideshow` and `bin\random`
folders, printing a `DEL` / `RMDIR` line for each. Re-running it is harmless —
already-absent files are just counted. ExifTool is kept unless you ask for it,
since other tools may use it, and the uninstaller deliberately leaves itself
behind; delete `uninstall.bat` afterwards if you want `bin` empty. Nothing else
is touched — no photos, no galleries.
