# simpleGraphy

Python-based static HTML photo gallery generator, plus the viewers, converters
and toolbox that go around it.

## Features

- **Recursive directory browsing** - Navigate through nested photo folders
- **Thumbnail generation** - Automatic thumbnail creation from source images
- **Low-res lightbox copies** - Large images (h+w > 3000) and HEIF sources get a
  ≤2000px LR sibling for fast lightbox viewing, rebuilt when the source changes
- **Exif data display** - View camera settings in lightbox
- **Slideshow modes**:
  - Sequential: Full recursive traversal with directory navigation
  - Random: Random shuffle with configurable depth
- **Folder covers** - Control which image represents each folder
- **Responsive design** - Works on desktop and mobile
- **Browser caching** - Optimized with cache headers

## Usage

```bash
# Basic gallery generation
python generate_gallery.py galleries/

# With slideshow and random modes
python generate_gallery.py galleries/ --slideshow --random --random-depth 5

# Force regeneration (rebuild all thumbnails)
python generate_gallery.py galleries/ --force
```

## CLI Options

| Option | Description |
|--------|-------------|
| `root` | Gallery root directory (default: galleries) |
| `--slideshow` | Enable slideshow features |
| `--random` | Enable random slideshow mode |
| `--random-depth N`, `-d` | Max recursion depth for the slideshow pools (default: unlimited) |
| `--force`, `-f` | Force rebuild of all thumbnails |
| `--thumb-size N`, `-t` | Thumbnail max dimension in pixels (default: 400) |
| `--output-root DIR`, `-o` | Where to write index.html files (default: next to each source dir) |
| `--apply-covers FILE` | Apply folder covers from a text file |
| `--auto-faces` | Pick folder covers by face count (needs dlib) |
| `--maps` | Also generate OSM location snapshots for GPS photos |
| `--maps-only` | Generate only location snapshots (skip thumbs, LRs, HTML) |
| `--map-size N` | Snapshot edge length in pixels (default: 540) |
| `--map-width-near/mid/far M` | Ground width of each snapshot tier in metres (defaults: 300 ft / 6 mi / 300 mi); zoom is chosen per photo from its latitude |
| `--map-delay S` | Seconds between OSM tile fetches (default: 0.1; cache hits are free) |
| `--tile-cache DIR` | Cached tile directory (default: `%LOCALAPPDATA%\simpleGraphy\osm-tiles` / `~/.cache/simpleGraphy/osm-tiles`) |
| `--tile-dir DIR` | Read tiles from a local `<dir>/<z>/<x>/<y>.png` tree instead of OSM - never touches the network |

## Folder Covers

Each directory can have a `.folder_cover` file that specifies which image represents the folder in the gallery. The file contains a relative path to the cover image.

### Auto-generation

When running `generate_gallery.py`, `.folder_cover` files are automatically created for directories that don't have one. The default cover is the first image in the directory (or the first image found recursively).

### Changing a Cover (Browser)

1. Open the gallery page containing the image you want as a cover
2. Hold **Alt** and **click** the image
3. The relative path is logged to the F12 console (`Gallery path: ...`)
4. Copy the path from the console into a text file, one per line
5. Apply with: `python generate_gallery.py galleries/ --apply-covers mycovers.txt`

### `.folder_cover` Format

A plain text file containing a single relative path to an image:
```
vacation/beach_sunset.jpg
```

### `--apply-covers`

Apply multiple folder covers at once from a text file. Supports comments (`#`) and blank lines:

```
# My custom covers
2024/vacation/beach_sunset.jpg
2024/family/birthday_cake.jpg
```

## Cleanup

Preview which orphaned thumbnail and LR files would be removed:

```bash
python cleanup_gallery.py galleries/               # Preview (the default)
python cleanup_gallery.py galleries/ --apply       # Delete the orphans
python cleanup_gallery.py galleries/ --all         # Preview removing everything generated
python cleanup_gallery.py galleries/ --all --apply # Remove all generated files
```

Deletion always needs `--apply` - a bare run only previews.
`.folder_cover` files are user configuration and are **never** deleted by any
mode - a broken one is reported as a warning so it can be fixed by hand.
Legacy `.lr/` directories and retired `.caption` sidecars are moved into
`.thumbs/` by `migrate_layout.py` (preview by default, `--apply` to move);
cleanup never deletes them either.

## Structure

Each directory generates an `index.html` with:
- Inline slideshow data (no external JSON files)
- Preloaded image transitions (no flicker)
- Breadcrumb navigation with relative paths
- Thumbnail grid with lightbox preview
- `.folder_cover` for controlling folder preview images

## Supported Formats

Images: `.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`, `.heic`, `.heif`
(HEIF gets an automatic thumbnail; HEIC must be converted before serving -
browsers cannot display it. See `heic2jpeg.py` below.)

Videos: `.mp4`, `.webm`, `.m4v` (a `.mov` must be H.264-converted first)

## The rest of the toolbox

| Tool | What it is |
|---|---|
| `generate_all.py` / `cleanup_all.py` | Run the generator / cleanup over every `www_*` site dir (`--dry-run`, `--only/--exclude`, generator flags pass through) |
| `migrate_layout.py` | One-time layout sweep: moves legacy covers, `.lr/` files and retired `.caption` sidecars into each dir's `.thumbs/` (preview by default, `--apply` to move; collisions never overwrite) |
| `heic2jpeg.py` | HEIC→JPEG converter: dry-run by default, `.part` + read-back verify, `--delete-source`/`--archive-source`, `--fix-ext` for lying extensions |
| `photoshow/` | Linux fullscreen slideshow viewer (system libSDL2 + Pillow, no pip); `photoshow/README.md` |
| `sendto_install/` | Windows SendTo toolbox (photo renamers + the two viewers); only ever updated by running its `install.exe` |
| `slideshow/`, `random/` | The two .NET 10 WinForms Windows viewers (`photoshow` is the reference for features) |
| `updateDCIM.sh` / `restoreDCIM.sh` | Cygwin: RAW + movies out of a DCIM tree, generated JPGs back in (both `--DRY_RUN` capable) |
| `deploy_gallery.sh` | Generic nginx + certbot deployment template — the project's real gallery server runs Apache |
| ~~AI caption pipeline~~ (retired 2026-12) | `.caption` sidecar convention is dead: nothing reads or writes them anymore; `migrate_layout.py` sweeps existing files into `.thumbs/` |
| `test_quick.py`, `test_nav.py`, `test_all_buttons.py` | Navigation regression checks over generated HTML (need a real generated tree; they fail loudly when it is missing) |
