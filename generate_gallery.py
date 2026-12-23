#!/usr/bin/env python3
"""
Gallery Generator - Creates responsive photo galleries with thumbnails and lightbox viewer.

Usage:
    python generate_gallery.py galleries/
    python generate_gallery.py galleries/ --thumb-size 400 --force
    python generate_gallery.py galleries/ --slideshow
    python generate_gallery.py galleries/ --random --random-depth 2
    python generate_gallery.py galleries/ --maps

Arguments:
    root                Directory to scan (default: galleries)
    --output-root, -o   Where to write index.html files (default: same as root)
    --thumb-size, -t    Max thumbnail dimension in pixels (default: 400)
    --force, -f         Force rebuild all thumbnails even if they exist
    --slideshow         Enable sequential slideshow (embeds current-dir images)
    --random            Enable random slideshow (embeds recursive image pool)
    --random-depth, -d  Max recursion depth for the pools (default: unlimited)
    --apply-covers FILE Apply .folder_cover choices from FILE (one relative
                        path per line, # comments allowed)
    --auto-faces        Pick folder covers by face count (needs dlib)
    --maps              Also generate OSM location snapshots for GPS photos
    --maps-only         Only the location snapshots (skip thumbs/LRs/HTML)
    --tile-dir          Local tile dir <dir>/<z>/<x>/<y>.png - no OSM network
    --map-size N        Snapshot edge length in pixels (default: 540)
    --map-width-near M  Near box ground width in metres (default: 91.44 = 300 ft)
    --map-width-mid M   Mid box ground width in metres (default: 9656 = 6 mi)
    --map-width-far M   Far box ground width in metres (default: 482803 = 300 mi)
    --map-delay S       Pause between OSM tile fetches (default: 0.1)
    --tile-cache DIR    OSM tile cache directory (default: per-user cache)
"""

import argparse
import io
import math
import os
import html
import json
import time
import urllib.request
import warnings
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageStat

# Increase max image pixels to handle panoramas
Image.MAX_IMAGE_PIXELS = 500_000_000

# Pillow >= 9.1 moved the resampling filters into Image.Resampling; the
# gallery box still ships Pillow 9.0.1, where they exist only under the
# top-level names. Resolve once so one codebase runs on both boxes (same
# defensive spirit as the HEIF/exif guards below).
_LANCZOS = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS')

# Same story for the transpose constants (Image.Transpose enum landed in
# Pillow 9.1.0; 9.0.1 only has the top-level names). Without this shim every
# EXIF orientation 2-8 photo - i.e. every ROTATED or MIRRORED iPhone shot
# (orientation 1 returns before any transpose) - fails thumbnail and LR
# generation on the gallery box with AttributeError.
_TRANSPOSE = getattr(Image, 'Transpose', Image)


# Register HEIF support if available
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIF_SUPPORT = True
except ImportError:
    try:
        import piheif
        piheif.register()
        HEIF_SUPPORT = True
    except ImportError:
        HEIF_SUPPORT = False

# Register dlib face detection if available (numpy needed only for this)
try:
    import numpy as np
    import dlib
    _mp_fd = dlib.get_frontal_face_detector()
    FACE_DETECTION = True
except ImportError:
    FACE_DETECTION = False


# Supported image extensions
IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.heic', '.heif'}

# Browser-playable video extensions (shown as clickable posters that play in a lightbox).
# .mov is excluded: iPhone .mov files are usually HEVC, which Chrome/Firefox can't play.
# Convert .mov -> .mp4 (H.264) first, then it appears here.
VIDEO_EXTENSIONS = {'.mp4', '.webm', '.m4v'}

# Excluded directories (not included in galleries)
EXCLUDED_DIRS = {'.thumbs', '.lr', '.git', '__pycache__', 'node_modules'}


def format_size(size_bytes):
    """Format bytes into human-readable size."""
    for unit in ['B', 'KB', 'MB', 'GB']:
        if abs(size_bytes) < 1024.0:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.1f} TB"


def mark_hidden(path):
    """Mark a directory Hidden on Windows so Explorer skips it.

    All generated content lives in .thumbs/ (owner ruling 2026-12-17). Dot
    prefixes already hide it on Linux/macOS; Windows ignores dot prefixes and
    needs the attribute instead. Best-effort and cosmetic: any failure is
    ignored and the directory stays fully functional either way.
    """
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        attrs = kernel32.GetFileAttributesW(str(path))
        if attrs == 0xFFFFFFFF:  # INVALID_FILE_ATTRIBUTES
            return
        kernel32.SetFileAttributesW(str(path), attrs | 0x00000002)  # FILE_ATTRIBUTE_HIDDEN
    except (OSError, AttributeError):
        pass


def write_folder_cover(dirpath, rel):
    """Write <dirpath>/.thumbs/.folder_cover holding the image path rel
    (relative to dirpath, '/'-separated). Single write site for all three
    cover writers (ensure_folder_cover / auto_select_covers / apply_covers -
    2026-12-19 audit: the makedirs+mark_hidden+write block was triplicated).
    Raises OSError on failure; callers own the messaging."""
    thumbs_dir = os.path.join(dirpath, '.thumbs')
    os.makedirs(thumbs_dir, exist_ok=True)
    mark_hidden(thumbs_dir)
    with open(os.path.join(thumbs_dir, '.folder_cover'), 'w', encoding='utf-8') as f:
        f.write(rel)


def parse_args():
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description='Generate responsive photo galleries with thumbnails and lightbox viewer.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python generate_gallery.py galleries/
  python generate_gallery.py galleries/ --thumb-size 250
  python generate_gallery.py galleries/ --output-root public/galleries/ --force
  python generate_gallery.py galleries/ --slideshow
  python generate_gallery.py galleries/ --random --random-depth 2
  python generate_gallery.py galleries/ --maps
  python generate_gallery.py galleries/ --maps-only --map-delay 0.2

Output Structure:
   Each directory with images gets an index.html. All generated content -
   thumbnails, LR images, location snapshots (--maps) and the .folder_cover
   choice - lives in that directory's .thumbs/ (Hidden on Windows,
   dot-hidden elsewhere).
   Thumbnails are 400px max dimension JPG files (HEIF converted automatically).
         """
    )
    
    parser.add_argument(
        'root',
        nargs='?',
        default='galleries',
        help='Root directory to scan for images (default: galleries)'
    )
    
    parser.add_argument(
        '--output-root', '-o',
        default=None,
        help='Where to write index.html files (default: same as --root)'
    )
    
    parser.add_argument(
        '--thumb-size', '-t',
        type=int,
        default=400,
        help='Maximum thumbnail dimension in pixels (default: 400)'
    )
    
    parser.add_argument(
        '--force', '-f',
        action='store_true',
        help='Force rebuild all thumbnails even if they exist'
    )
    
    parser.add_argument(
        '--slideshow',
        action='store_true',
        help='Enable sequential slideshow (embeds current directory images)'
    )
    
    parser.add_argument(
        '--random',
        action='store_true',
        help='Enable random slideshow (embeds recursive image pool)'
    )
    
    parser.add_argument(
        '--random-depth', '-d',
        type=int,
        default=None,
        help='Max recursion depth for random pool (default: unlimited)'
    )
    
    parser.add_argument(
        '--apply-covers',
        metavar='FILE',
        help='Apply folder covers from a text file (one relative path per line)'
    )

    parser.add_argument(
        '--auto-faces',
        action='store_true',
        help='Auto-select folder covers using face detection (requires dlib; '
             'overwrites existing .folder_cover files)'
    )

    parser.add_argument(
        '--maps',
        action='store_true',
        help='Also generate OSM location snapshots (<key>_map_near/mid/far.jpg '
             'in each .thumbs/) for GPS photos'
    )

    parser.add_argument(
        '--maps-only',
        action='store_true',
        help='Generate only location snapshots - skip thumbnails, LRs and HTML'
    )

    parser.add_argument(
        '--map-size',
        type=int,
        default=540,
        help='Location snapshot edge length in pixels (default: 540)'
    )

    # Owner ruling 2026-12-17 (3-box spec): boxes are calibrated by ground
    # width - near 300 ft, mid 6 mi, far 300 mi - and each photo's zoom for
    # a tier is computed from ITS latitude (Web Mercator metres-per-pixel
    # scale with cos(lat)), rounded to the nearest integer and clamped to
    # OSM's 0-19. Fixed zoom levels were rejected: z16/z13 rendered "zoomed
    # in far too much" at viewing distance, and one zoom cannot serve every
    # latitude.
    parser.add_argument(
        '--map-width-near',
        type=float,
        default=91.44,
        help='Near box ground width in metres (default: 91.44 = 300 ft)'
    )

    parser.add_argument(
        '--map-width-mid',
        type=float,
        default=9656.064,
        help='Mid box ground width in metres (default: 9656 = 6 miles)'
    )

    parser.add_argument(
        '--map-width-far',
        type=float,
        default=482803.2,
        help='Far box ground width in metres (default: 482803 = 300 miles)'
    )

    parser.add_argument(
        '--map-delay',
        type=float,
        default=0.1,
        help='Seconds between OSM tile fetches, 0 = none (default: 0.1 - '
             'politeness for bulk runs; cache hits are free)'
    )

    parser.add_argument(
        '--tile-cache',
        default=None,
        help='Directory for cached OSM tiles (default: '
             '%%LOCALAPPDATA%%/simpleGraphy/osm-tiles on Windows, '
             '~/.cache/simpleGraphy/osm-tiles elsewhere)'
    )

    parser.add_argument(
        '--tile-dir',
        default=None,
        help='Read map tiles from a local tile directory (<dir>/<z>/<x>/'
             '<y>.png) instead of OSM. Never touches the network - a '
             'missing tile counts as unavailable. For a self-hosted tile '
             'stack.'
    )

    return parser.parse_args()


def _scan_dir(directory, want_file=None, want_dir=None):
    """One scandir pass for every directory-listing helper (2026-12-19 audit:
    the copies had drifted - some warned on errors, some swallowed them, one
    caught only PermissionError). Returns (paths, error) where error is None
    on success or the OSError that stopped the scan; callers decide whether
    an error is worth a message. want_file/want_dir take an entry and return
    bool; at least one must be given."""
    try:
        result = []
        for entry in os.scandir(directory):
            if entry.is_file() and want_file is not None and want_file(entry):
                result.append(entry.path)
            elif entry.is_dir() and want_dir is not None and want_dir(entry):
                result.append(entry.path)
        return result, None
    except OSError as e:
        return [], e


_MAP_SUFFIXES = ('_map_near.jpg', '_map_mid.jpg', '_map_far.jpg')


def _album_has_map_files(directory, recursive):
    """True if any location-snapshot map files exist for this album. The
    result gates the pools' 'thumb' keys: pages for map-less albums omit
    them, so the lightbox overlay stays quiet instead of firing three
    guaranteed-404 requests per photo and paying the JSON bloat.
    recursive=True walks the subtree (what the slideshow/random pools
    span); False checks this directory's .thumbs only."""
    def _has_in(dirpath):
        # .thumbs is in EXCLUDED_DIRS, so os.walk never visits it - list it
        # explicitly at every level (the maps live there by design)
        try:
            return any(f.endswith(_MAP_SUFFIXES)
                       for f in os.listdir(os.path.join(dirpath, '.thumbs')))
        except OSError:
            return False

    if recursive:
        for dirpath, dirnames, _ in os.walk(directory):
            dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIRS]
            if _has_in(dirpath):
                return True
        return False
    return _has_in(directory)


def get_image_files(directory):
    """Get list of image files in directory (not subdirectories)."""
    images, err = _scan_dir(
        directory, want_file=lambda e: Path(e.path).suffix.lower() in IMAGE_EXTENSIONS)
    if err is not None:
        print(f"  [WARN] Error scanning {directory}: {err}")
    return sorted(images, key=lambda x: os.path.basename(x).lower())


def get_video_files(directory):
    """Get list of video files in directory (not subdirectories)."""
    videos, _err = _scan_dir(
        directory, want_file=lambda e: Path(e.path).suffix.lower() in VIDEO_EXTENSIONS)
    return sorted(videos, key=lambda x: os.path.basename(x).lower())


def get_video_dimensions(video_path):
    """Get video dimensions (width, height) via ffprobe. Returns (0, 0) on failure."""
    import subprocess
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-select_streams', 'v:0',
             '-show_entries', 'stream=width,height', '-of', 'csv=p=0', str(video_path)],
            capture_output=True, text=True, timeout=30
        )
        parts = result.stdout.strip().split(',')
        if len(parts) >= 2:
            return int(parts[0]), int(parts[1])
    except Exception:
        pass
    return 0, 0


def generate_video_poster(video_path, thumb_path, thumb_size):
    """Extract a representative frame (midpoint) from a video and save as a JPEG thumbnail."""
    import subprocess
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', str(video_path)],
            capture_output=True, text=True, timeout=30
        )
        duration = float(result.stdout.strip())
        mid = duration * 0.5
        thumb_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = ['ffmpeg', '-y', '-ss', f'{mid:.3f}', '-i', str(video_path),
               '-frames:v', '1', '-vf', f'scale={thumb_size}:-2', '-q:v', '2', str(thumb_path)]
        subprocess.run(cmd, capture_output=True, timeout=180)
        return thumb_path.exists()
    except Exception as e:
        print(f"  [ERROR] Failed to create video poster for {Path(video_path).name}: {e}")
        return False


def get_subdirectories(directory):
    """Get list of subdirectories (excluding excluded dirs)."""
    dirs, err = _scan_dir(
        directory,
        want_dir=lambda e: e.name not in EXCLUDED_DIRS)
    if err is not None:
        print(f"  [WARN] Error scanning {directory}: {err}")
    return sorted(dirs, key=lambda x: os.path.basename(x).lower())


def has_gallery_content(directory, _cache={}, _stack=frozenset()):
    """True if directory (or any descendant) contains images/videos.

    Mirrors the "gets an index.html" rule so folder cards and nav never link
    to pages that were never generated. Memoized; a run sees one filesystem
    state. _stack guards symlink cycles (a loop would otherwise recurse until
    RecursionError); cycle hits are never cached.
    """
    directory = os.path.abspath(directory)
    if directory in _cache:
        return _cache[directory]
    if directory in _stack:
        return False
    result = False
    try:
        for entry in os.scandir(directory):
            if entry.is_file():
                if Path(entry.name).suffix.lower() in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
                    result = True
                    break
            elif entry.is_dir() and entry.name not in EXCLUDED_DIRS:
                if has_gallery_content(entry.path, _cache, _stack | {directory}):
                    result = True
                    break
    except (PermissionError, OSError):
        result = False
    _cache[directory] = result
    return result


def get_folder_cover(dirpath):
    """Read and validate the .folder_cover choice.
    
    Returns the resolved absolute path to the cover image, or None on any failure.
    Only accepts relative paths that stay inside dirpath. Validates the file exists
    and has a valid image extension.
    
    Covers live in .thumbs/ now (all generated content in one hidden dir); a
    legacy <dir>/.folder_cover is still honoured - old trees keep working.
    """
    cover_file = os.path.join(dirpath, '.thumbs', '.folder_cover')
    if not os.path.isfile(cover_file):
        cover_file = os.path.join(dirpath, '.folder_cover')
    try:
        with open(cover_file, 'r', encoding='utf-8', errors='replace') as f:
            rel_path = f.read().strip()
    except (IOError, OSError):
        return None
    
    if not rel_path:
        return None
    
    # Reject absolute paths
    if os.path.isabs(rel_path):
        return None
    
    # Normalize separators (covers may have been written on Windows and synced to Linux)
    rel_path = rel_path.replace('\\', '/')
    
    # Resolve against dirpath
    resolved = os.path.normpath(os.path.join(dirpath, rel_path))
    
    # Containment: a '..' escape must never turn a cover into a pointer at
    # something outside this directory's own tree.
    base = os.path.normcase(os.path.abspath(dirpath))
    full = os.path.normcase(os.path.abspath(resolved))
    if not full.startswith(base + os.sep):
        return None
    
    # Validate file exists
    if not os.path.isfile(resolved):
        return None
    
    # Validate image extension
    ext = Path(resolved).suffix.lower()
    if ext not in IMAGE_EXTENSIONS:
        return None
    
    return resolved


def ensure_folder_cover(dirpath, root_path):
    """Ensure a directory has a valid .folder_cover choice.
    
    If a cover exists (in .thumbs/ or, legacy, beside the photos) and points
    to a valid image, returns that path. Otherwise finds a default image
    (direct first, then recursive) and writes it to .thumbs/.folder_cover.
    Returns the resolved cover path, or None if no images exist.
    """
    existing = get_folder_cover(dirpath)
    if existing:
        return existing
    
    # Find default cover image
    default_image = None
    
    # First try images directly in dirpath
    direct_images = get_image_files(dirpath)
    if direct_images:
        default_image = direct_images[0]
    
    # Fall back to recursive search
    if not default_image:
        def find_first_image(path, depth=0):
            if depth > 3:
                return None
            try:
                for entry in os.scandir(path):
                    if entry.is_file():
                        ext = Path(entry.path).suffix.lower()
                        if ext in IMAGE_EXTENSIONS:
                            return entry.path
                    elif entry.is_dir() and entry.name not in EXCLUDED_DIRS:
                        result = find_first_image(entry.path, depth + 1)
                        if result:
                            return result
            except (PermissionError, OSError):
                pass
            return None
        
        default_image = find_first_image(dirpath)
    
    if default_image:
        # Compute relative path from dirpath to the image
        rel = os.path.relpath(default_image, dirpath).replace(os.sep, '/')
        try:
            write_folder_cover(dirpath, rel)
        except (IOError, OSError) as e:
            print(f"  [WARN] Failed to write .folder_cover for {dirpath}: {e}")
        return default_image
    
    return None


def get_slideshow_images(directory, output_dir, include_thumb=False):
    """Collect images from current directory only (non-recursive).
    Returns list of dicts with image paths and metadata.
    Paths are relative to output_dir so they resolve from any page.
    include_thumb adds the 'thumb' key the lightbox map overlay needs.
    Parity rule: every pool builder (this one, get_random_pool,
    build_dir_tree) must emit the key under the same gate, or the overlay
    loses its maps after a sequential dir-nav jump."""
    images = []
    
    try:
        for entry in os.scandir(directory):
            if entry.is_file():
                ext = Path(entry.path).suffix.lower()
                if ext in IMAGE_EXTENSIONS:
                    # Determine lightbox source (LR if available; LRs live in
                    # output_dir's .thumbs/, like every other generated asset)
                    lr_file = Path(output_dir) / '.thumbs' / lr_name_for(entry.name)

                    # Store paths relative to output_dir (galleries root)
                    rel_full = rel_url(os.path.relpath(entry.path, output_dir).replace(os.sep, '/'))
                    if lr_file.exists():
                        lightbox_src = rel_url(os.path.relpath(lr_file, output_dir).replace(os.sep, '/'))
                    else:
                        lightbox_src = rel_full
                    
                    item = {
                        'full': lightbox_src,
                        'fullRes': rel_full,
                        'filename': entry.name,
                        # exif rides in every pool builder, not just the DOM
                        # attributes: slideshow paths (sequential and random)
                        # read pool entries, and without this the corner info
                        # text is filename+counter only in those modes
                        # (owner report 2026-12-19, random mode).
                        'exif': exif_json_for(entry.path)
                    }
                    if include_thumb:
                        item['thumb'] = rel_url('.thumbs/'
                                                + asset_key(entry.name) + '_thumb.jpg')
                    images.append(item)
    except (PermissionError, OSError):
        pass
    
    return sorted(images, key=lambda x: x['filename'].lower())


def get_subdirectory_list(directory):
    """Get list of subdirectory NAMES for slideshow traversal."""
    dirs, _err = _scan_dir(directory, want_dir=lambda e: e.name not in EXCLUDED_DIRS)
    return sorted(os.path.basename(p) for p in dirs)


def collect_dirs_with_images(root_path):
    """Collect all subdirectories that get a generated page, in DFS order (excludes root)."""
    result = []
    
    def scan(path):
        # Don't add the root directory itself; membership mirrors page generation
        if path != root_path and has_gallery_content(path):
            result.append(path)
        try:
            dirs = sorted(os.listdir(path))
            for d in dirs:
                if d not in EXCLUDED_DIRS:
                    full_path = os.path.join(path, d)
                    if os.path.isdir(full_path):
                        scan(full_path)
        except (PermissionError, OSError):
            pass
    
    scan(root_path)
    return result


def get_sibling_nav(current_dir, all_dirs_with_images, root_path):
    """Get prev/next paths - sibling only navigation at all levels.
    
    Navigation rules:
      prev = previous sibling directory, or parent if no previous sibling
      next = next sibling directory, or parent if no next sibling
    """
    current_abs = os.path.abspath(current_dir)
    root_abs = os.path.abspath(root_path)
    # Only link to directories that actually get an index.html
    valid = {os.path.normcase(os.path.abspath(d)) for d in all_dirs_with_images}
    
    def get_siblings(dir_abs):
        """Get all sibling directories that have generated galleries (sorted by name)."""
        parent = os.path.dirname(dir_abs)
        try:
            entries = sorted(os.listdir(parent), key=lambda x: x.lower())
        except (PermissionError, OSError):
            return []
        result = []
        for e in entries:
            if e in EXCLUDED_DIRS:
                continue
            full = os.path.join(parent, e)
            if os.path.isdir(full) and os.path.normcase(os.path.abspath(full)) in valid:
                result.append(full)
        return result
    
    siblings = get_siblings(current_abs)
    
    # Find current index in siblings
    try:
        idx = [os.path.normcase(os.path.abspath(s)) for s in siblings].index(os.path.normcase(current_abs))
    except ValueError:
        return '', ''
    
    # Next sibling
    next_path = ''
    if idx + 1 < len(siblings):
        next_path = os.path.relpath(siblings[idx + 1], current_dir).replace(os.sep, '/') + '/index.html'
    
    # Prev sibling - find previous sibling, or go to parent if none
    prev_path = ''
    if idx > 0:
        prev_path = os.path.relpath(siblings[idx - 1], current_dir).replace(os.sep, '/') + '/index.html'
    else:
        # No previous sibling at this level - parent is the prev
        parent = os.path.dirname(current_abs)
        if parent and parent != root_abs and os.path.normcase(parent) in valid:
            prev_path = os.path.relpath(parent, current_dir).replace(os.sep, '/') + '/index.html'
    
    return prev_path, next_path


_EXIF_CACHE = {}


def exif_json_for(image_path):
    """EXIF JSON string for one file, cached per process.

    The pool builders revisit the same photo from many pages' pools; without
    the cache every page re-read EXIF for the whole tree and generate time
    balloons. Same string the data-exif attribute carries (raw JSON, before
    HTML-attribute escaping), so updateInfoText parses it identically.
    """
    key = os.path.abspath(str(image_path))
    hit = _EXIF_CACHE.get(key)
    if hit is None:
        hit = json.dumps(get_exif_data(image_path))
        _EXIF_CACHE[key] = hit
    return hit


def get_random_pool(root_dir, page_dir, max_depth=None, include_thumb=False):
    """Collect all images recursively for random slideshow.
    
    Args:
        root_dir: Root directory to start from
        page_dir: Directory of the page embedding this data (for path calculation)
        max_depth: Maximum recursion depth (None = unlimited)
        include_thumb: add the 'thumb' key (lightbox map overlay input)
    
    Returns:
        List of dicts with 'full', 'fullRes', 'filename', 'exif' (+ 'thumb'/
        'maps' when include_thumb)
    """
    pool = []
    
    def collect_recursive(dir_path, rel_prefix='', depth=0, _stack=frozenset()):
        if max_depth is not None and depth > max_depth:
            return
        # Symlink-cycle guard: a loop would otherwise recurse unbounded
        abs_path = os.path.abspath(dir_path)
        if abs_path in _stack:
            return
        _stack = _stack | {abs_path}
            
        for entry in os.scandir(dir_path):
            if entry.is_file():
                ext = Path(entry.path).suffix.lower()
                if ext in IMAGE_EXTENSIONS:
                    # Determine lightbox source (LR if available; LRs live in
                    # each directory's .thumbs/, like every other generated asset)
                    lr_file = Path(page_dir) / rel_prefix.strip('/') / '.thumbs' / lr_name_for(entry.name)

                    # Store paths relative to page_dir so they resolve correctly from any page
                    rel_full = rel_url(os.path.relpath(entry.path, page_dir).replace(os.sep, '/'))
                    if lr_file.exists():
                        lightbox_src = rel_url(os.path.relpath(lr_file, page_dir).replace(os.sep, '/'))
                    else:
                        lightbox_src = rel_full
                    
                    item = {
                        'full': lightbox_src,
                        'fullRes': rel_full,
                        'filename': entry.name,
                        # exif rides in every pool builder, not just the DOM
                        # attributes: slideshow paths (sequential and random)
                        # read pool entries, and without this the corner info
                        # text is filename+counter only in those modes
                        # (owner report 2026-12-19, random mode).
                        'exif': exif_json_for(entry.path)
                    }
                    if include_thumb:
                        item['thumb'] = rel_url(rel_prefix + '.thumbs/'
                                                + asset_key(entry.name) + '_thumb.jpg')
                        item['maps'] = map_tier_manifest(
                            Path(page_dir) / rel_prefix.strip('/') / '.thumbs',
                            entry.name)
                    pool.append(item)
            elif entry.is_dir() and entry.name not in EXCLUDED_DIRS:
                new_prefix = rel_prefix + entry.name + '/'
                collect_recursive(entry.path, new_prefix, depth + 1, _stack)
    
    try:
        collect_recursive(root_dir)
    except (PermissionError, OSError):
        pass
    
    return pool


def build_dir_tree(root_dir, page_dir, max_depth=None, include_thumb=False):
    """Build a full directory tree with images for embedding in HTML.
    
    Structure:
    {
        'images': [...],
        'subdirs': [
            {'name': 'dir1', 'images': [...], 'subdirs': [...]},
            ...
        ]
    }

    include_thumb: add the 'thumb' key to image dicts (lightbox map overlay
    input) - parity with get_random_pool (2026-12-19 audit).
    """
    def scan(dir_path, rel_prefix='', depth=0, _stack=frozenset()):
        if max_depth is not None and depth > max_depth:
            return {'images': [], 'subdirs': []}
        
        images = []
        subdirs = []
        
        # Symlink-cycle guard: a loop would otherwise recurse unbounded
        abs_path = os.path.abspath(dir_path)
        if abs_path in _stack:
            return {'images': [], 'subdirs': []}
        _stack = _stack | {abs_path}
        
        try:
            entries = sorted(os.scandir(dir_path), key=lambda e: e.name.lower())
        except (PermissionError, OSError):
            return {'images': [], 'subdirs': []}
        
        for entry in entries:
            if entry.is_file():
                ext = Path(entry.path).suffix.lower()
                if ext in IMAGE_EXTENSIONS:
                    # LR images are generated under each directory's .thumbs/
                    lr_file = Path(page_dir) / rel_prefix.strip('/') / '.thumbs' / lr_name_for(entry.name)

                    rel_full = rel_url(os.path.relpath(entry.path, page_dir).replace(os.sep, '/'))
                    if lr_file.exists():
                        lightbox_src = rel_url(os.path.relpath(lr_file, page_dir).replace(os.sep, '/'))
                    else:
                        lightbox_src = rel_full
                    
                    item = {
                        'full': lightbox_src,
                        'fullRes': rel_full,
                        'filename': entry.name,
                        # exif rides in every pool builder, not just the DOM
                        # attributes: slideshow paths (sequential and random)
                        # read pool entries, and without this the corner info
                        # text is filename+counter only in those modes
                        # (owner report 2026-12-19, random mode).
                        'exif': exif_json_for(entry.path)
                    }
                    if include_thumb:
                        item['thumb'] = rel_url(rel_prefix + '.thumbs/'
                                                + asset_key(entry.name) + '_thumb.jpg')
                        item['maps'] = map_tier_manifest(
                            Path(page_dir) / rel_prefix.strip('/') / '.thumbs',
                            entry.name)
                    images.append(item)
            elif entry.is_dir() and entry.name not in EXCLUDED_DIRS:
                subdir_path = os.path.join(dir_path, entry.name)
                # 'name' is required by the embedded JS tree lookup (findSubdirInTree)
                node = scan(subdir_path, rel_prefix + entry.name + '/', depth + 1, _stack)
                node['name'] = entry.name
                subdirs.append(node)
        
        return {'images': images, 'subdirs': subdirs}
    
    try:
        return scan(root_dir)
    except (PermissionError, OSError):
        return {'images': [], 'subdirs': []}


# Camera-name simplification, owner's decision 2026-12-15, mirrored verbatim
# from photoshow.py (the parity source the C# viewers follow too): print the
# brand once, and never print a brand the model name already repeats.
# 'Apple' + 'iPhone 14 Pro' prints 'iPhone 14 Pro'; 'NIKON CORPORATION' +
# 'NIKON D850' prints 'NIKON D850'; 'SONY' + 'ILCE-7RM4' keeps both.
MAKE_NOISE = {'corporation', 'corp', 'company', 'co', 'inc', 'limited', 'ltd',
              'ag', 'gmbh', 'kg', 'kabushiki', 'gaisha', 'kisha', 'group',
              'kk', 'sa', 'srl', 'spa', 'pty', 'ab', 'as', 'oy', 'nv', 'bv',
              'technologies', 'technology', 'optical', 'imaging', 'systems',
              'electronics', 'industries', 'camera'}

REDUNDANT_BRANDS = {'apple'}


def _words(s):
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


def _clean_make(make):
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
        return _clean_make(make)
    real = [w for w in _words(make) if w not in MAKE_NOISE]
    model_words = set(_words(model))
    if real and all(w in REDUNDANT_BRANDS or w in model_words for w in real):
        return model
    return f'{_clean_make(make)} {model}'


def get_exif_data(image_path):
    """Extract EXIF data from image file."""
    exif_data = {
        'width': 0,
        'height': 0,
        'filesize': '',
        'copyright': '',
        'camera': '',
        'focal_length': '',
        'aperture': '',
        'shutter': '',
        'iso': '',
        'exposure_bias': '',
        'lat': None,
        'lon': None,
        'orientation': 1  # Default: no rotation needed
    }
    
    try:
        # Get file size
        file_size = Path(image_path).stat().st_size
        if file_size >= 1_000_000:
            exif_data['filesize'] = f'{file_size / 1_000_000:.1f} MB'
        elif file_size >= 1_000:
            exif_data['filesize'] = f'{file_size / 1_000:.0f} KB'
        else:
            exif_data['filesize'] = f'{file_size} B'
        
        with Image.open(image_path) as img:
            exif_data['width'] = img.width
            exif_data['height'] = img.height
            
            # Load EXIF data fully (required for some images)
            if hasattr(img, 'load_end'):
                try:
                    img.load_end()
                except Exception:
                    pass

            # Get EXIF tags
            exif_dict = None
            if hasattr(img, 'getexif'):
                try:
                    exif_dict = img.getexif()
                except Exception:
                    pass
            
            if exif_dict:
                try:
                    if len(exif_dict) == 0:
                        exif_dict = None
                except TypeError:
                    # If getexif() returns something without __len__, skip it
                    exif_dict = None
            
            # Capture tags (shutter, aperture, ISO, focal length) live in the
            # EXIF sub-IFD (34665 -> 0x8769), NOT the main IFD: reading them
            # from the main IFD returns None on every iPhone/camera file, so
            # the corner text showed empty fields (proven on the box
            # 2026-12-19 against a real HEIC-converted JPEG). photoshow.py
            # reads the sub-IFD with a flat fallback - mirror that here so all
            # three readers agree.
            sub_ifd = _exif_sub_ifd(img) if exif_dict else {}

            def tag(t):
                v = sub_ifd.get(t)
                if v is None and exif_dict:
                    v = exif_dict.get(t)
                return v

            if exif_dict:
                # Copyright (tag 33432)
                copyright_tag = exif_dict.get(33432)
                if copyright_tag:
                    exif_data['copyright'] = str(copyright_tag)
                
                # Camera info (Make = tag 271, Model = tag 272), simplified
                # by owner's 2026-12-15 ruling (same rule as the viewers).
                make = exif_dict.get(271)
                model = exif_dict.get(272)
                exif_data['camera'] = camera_name(make, model) or ''
                
                # Focal length (tag 37386) and 35mm equiv (tag 42035)
                focal_35 = tag(42035)
                focal = tag(37386)
                
                # Helper to convert EXIF fraction to float (IFDRational, tuple or number)
                def parse_focal(val):
                    if val is None:
                        return None
                    try:
                        if isinstance(val, (tuple, list)) and len(val) >= 2:
                            return val[0] / val[1]
                        if hasattr(val, 'numerator') and hasattr(val, 'denominator'):
                            return val.numerator / val.denominator
                        return float(val)
                    except Exception:
                        return None
                
                fl_35 = parse_focal(focal_35)
                fl = parse_focal(focal)
                
                if fl_35 is not None:
                    exif_data['focal_length'] = f'{fl_35:.0f}mm (35mm equiv)'
                elif fl is not None:
                    exif_data['focal_length'] = f'{fl:.0f}mm'

                # Shutter / aperture / ISO / exposure bias - the SAME tags and
                # output shapes as the Windows viewer's reader (parity
                # 2026-12-19): 0x829A / 0x829D / 0x8827 / 0x9204. The page
                # only carries what is embedded here, so the lightbox corner
                # text mirrors the viewer's EXIF block line for line.
                shutter_s = parse_focal(tag(33434))
                if shutter_s and shutter_s > 0:
                    exif_data['shutter'] = (
                        '%g s' % shutter_s if shutter_s >= 1
                        else '1/%g s' % round(1 / shutter_s))
                fn = parse_focal(tag(33437))
                if fn and fn > 0:
                    exif_data['aperture'] = (
                        ('f/%.1f' % fn).rstrip('0').rstrip('.'))
                iso_v = tag(34855)
                if isinstance(iso_v, (tuple, list)) and iso_v:
                    iso_v = iso_v[0]
                try:
                    iso_v = int(iso_v)
                except (TypeError, ValueError):
                    iso_v = 0
                if iso_v > 0:
                    exif_data['iso'] = 'ISO %d' % iso_v
                ev = parse_focal(tag(37380))
                if ev is not None and abs(ev) > 0.01:
                    exif_data['exposure_bias'] = '%+.1f EV' % ev

                # GPS fix (decimal degrees) for the G key - shared helpers
                # with the --maps snapshot path.
                try:
                    coords = gps_decimal(_gps_ifd(img))
                except Exception:
                    coords = None
                if coords:
                    exif_data['lat'] = round(coords[0], 6)
                    exif_data['lon'] = round(coords[1], 6)
                
                # Orientation tag (tag 274) - critical for proper display
                orientation = exif_dict.get(274, 1)
                exif_data['orientation'] = orientation if orientation else 1
                        
    except Exception as e:
        pass
    
    return exif_data


def asset_key(basename):
    """Collision-safe key for derived assets (thumbs/LRs): 'IMG_1.heic' -> 'IMG_1_heic'.

    Stem-only keys collided when IMG_1.jpg and IMG_1.heic shared a directory.
    cleanup_gallery.py mirrors these exact names, so keep them in sync.
    """
    p = Path(basename)
    return p.stem + '_' + p.suffix.lower().lstrip('.')


def lr_name_for(source_basename):
    """LR output filename for a source image basename."""
    return asset_key(source_basename) + '_LR.jpg'


def map_tier_manifest(thumbs_dir, source_basename):
    """The map-square tiers that exist on disk for one photo.

    Embedded in the page (pool JSON + data-maps attribute) so the lightbox
    never probes HTTP for a tier that is not there - each missing probe is a
    console 404 the owner sees in F12 (2026-12-19)."""
    key = asset_key(source_basename)
    return [t for t in ('near', 'mid', 'far')
            if (Path(thumbs_dir) / f'{key}_map_{t}.jpg').exists()]


def embed_json(obj):
    """Serialize JSON for embedding inside <script> tags.

    Escapes '</' as '<\\/' (valid JSON string escape) so a filename containing
    '</script>' cannot terminate the script block.
    """
    return json.dumps(obj, separators=(',', ':')).replace('</', '<\\/')


def rel_url(p):
    """Neutralise URL schemes in generated relative paths.

    A photo or folder literally named 'javascript:alert(1)' would otherwise
    land in an href (folder-card onclick, lightbox download link) and the
    browser would EXECUTE the name instead of navigating to the file. The
    './' prefix keeps the relative target byte-identical from the filesystem's
    point of view while making scheme parsing impossible. Paths that already
    start with './', '../' or '/' are left alone."""
    p = p.replace('\\', '/')
    if not p or p.startswith(('./', '../', '/')):
        return p
    if ':' in p.split('/', 1)[0]:
        return './' + p
    return p


def count_faces(image_path):
    """Count faces in an image using dlib.
    
    Returns the number of faces detected, or 0 on any failure.
    """
    if not FACE_DETECTION:
        return 0
    try:
        # Context manager: the bare open() leaked one fd per scanned image
        # under --auto-faces (2026-12-19 audit)
        with Image.open(image_path) as img:
            img_rgb = img.convert('RGB')
        # Downsample for speed — HOG detector works fine at smaller sizes
        if max(img_rgb.size) > 400:
            img_rgb.thumbnail((400, 400))
        img_array = np.asarray(img_rgb)
        faces = _mp_fd(img_array, 1)
        return len(faces)
    except Exception:
        pass
    return 0


def auto_select_covers(root_path):
    """Scan directories and auto-select covers based on face detection.
    
    For each directory, scans all images, picks the one with the most
    faces, and writes .thumbs/.folder_cover (overwrites existing covers).
    """
    if not FACE_DETECTION:
        print("[ERROR] Face detection not available.")
        print("        Install dlib: pip install dlib")
        return 1
    
    updated = 0
    unchanged = 0
    no_faces = 0
    
    for dirpath, dirnames, filenames in os.walk(root_path):
        # Skip excluded dirs
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIRS]
        
        images = get_image_files(dirpath)
        if not images:
            continue
        
        # Find image with most faces
        best_image = None
        best_count = 0
        for img_path in images:
            fc = count_faces(img_path)
            if fc > best_count:
                best_count = fc
                best_image = img_path
        
        if best_image and best_count > 0:
            rel = os.path.relpath(best_image, dirpath).replace(os.sep, '/')
            existing = get_folder_cover(dirpath)
            if existing and os.path.normpath(existing) == os.path.normpath(os.path.join(dirpath, rel)):
                unchanged += 1
            else:
                try:
                    write_folder_cover(dirpath, rel)
                    updated += 1
                    print(f"  [FACES {best_count}] {os.path.relpath(dirpath, root_path) or '.'}: {os.path.basename(best_image)}")
                except (IOError, OSError) as e:
                    print(f"  [WARN] Failed to write .folder_cover for {dirpath}: {e}")
        else:
            no_faces += 1
    
    print(f"\nFace detection complete:")
    print(f"  Updated: {updated} folder(s)")
    print(f"  Unchanged: {unchanged} folder(s)")
    print(f"  No faces: {no_faces} folder(s)")
    return 0


def should_rebuild(source_path, asset_path, force):
    """Check if a derived asset needs to be rebuilt: missing, older than its
    source, or forced."""
    if force:
        return True

    if not asset_path.exists():
        return True

    try:
        source_mtime = Path(source_path).stat().st_mtime
        asset_mtime = asset_path.stat().st_mtime
    except OSError:
        # The source vanished between the directory scan and here (or the
        # asset is unreadable): rebuilding is the safe answer - a failed
        # rebuild is logged by the caller, an aborted run helps nobody.
        return True

    return source_mtime > asset_mtime


def apply_orientation(img, orientation):
    """Apply EXIF orientation transformation to image."""
    if orientation == 1:
        return img  # Normal, no transform needed
    elif orientation == 2:
        return img.transpose(_TRANSPOSE.FLIP_LEFT_RIGHT)
    elif orientation == 3:
        return img.rotate(180, expand=False)
    elif orientation == 4:
        return img.transpose(_TRANSPOSE.FLIP_TOP_BOTTOM)
    elif orientation == 5:
        return img.transpose(_TRANSPOSE.ROTATE_270).transpose(_TRANSPOSE.FLIP_LEFT_RIGHT)
    elif orientation == 6:
        return img.transpose(_TRANSPOSE.ROTATE_270)
    elif orientation == 7:
        return img.transpose(_TRANSPOSE.ROTATE_90).transpose(_TRANSPOSE.FLIP_LEFT_RIGHT)
    elif orientation == 8:
        return img.transpose(_TRANSPOSE.ROTATE_90)
    return img


def exif_orientation_of(img):
    """EXIF orientation tag (274) of an open image, defaulting to 1 (normal).
    Single reader for both the LR and thumbnail paths (2026-12-19 audit: the
    load_end+getexif+zero-guard dance was duplicated verbatim)."""
    orientation = 1
    try:
        if hasattr(img, 'load_end'):
            img.load_end()
        if hasattr(img, 'getexif'):
            exif_dict = img.getexif()
            if exif_dict:
                orientation = exif_dict.get(274, 1)
                if orientation == 0:
                    orientation = 1
    except Exception:
        pass
    return orientation


def flatten_to_rgb(img):
    """Flatten transparency onto white and convert to RGB for JPEG output.
    Single copy for the LR and thumbnail paths (2026-12-19 audit: the block
    was duplicated verbatim)."""
    if img.mode in ('RGBA', 'P', 'LA'):
        background = Image.new('RGB', img.size, (255, 255, 255))
        if img.mode == 'P':
            img = img.convert('RGBA')
        background.paste(img, mask=img.split()[-1] if img.mode == 'RGBA' else None)
        return background
    if img.mode != 'RGB':
        return img.convert('RGB')
    return img


def needs_lr_version(source_path, width, height):
    """Check if image needs a low-res version."""
    is_heif = Path(source_path).suffix.lower() in {'.heic', '.heif'}
    dimension_sum = width + height
    
    # Need LR if h+w > 3000 or if it's a HEIF file
    return dimension_sum > 3000 or is_heif


def generate_lr_image(source_path, lr_dir, lr_size_max=2000, force=False):
    """Generate low-res version of image."""
    try:
        source_path = Path(source_path)
        
        # Create LR filename with collision-safe key + _LR suffix
        lr_path = lr_dir / lr_name_for(source_path.name)

        # Same rebuild rule as thumbnails (2026-12-15 audit: this used to be
        # existence-only, so replacing a photo left a stale LR served forever
        # unless --force was passed).
        if should_rebuild(source_path, lr_path, force):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", category=Image.DecompressionBombWarning)
                with Image.open(source_path) as img:
                    # Load and apply orientation
                    img = apply_orientation(img, exif_orientation_of(img))
                    
                    # Convert to RGB
                    img = flatten_to_rgb(img)
                    
                    # Scale down to max h+w = 3000
                    width, height = img.size
                    dimension_sum = width + height
                    
                    if dimension_sum > lr_size_max:
                        scale = lr_size_max / dimension_sum
                        new_width = int(width * scale)
                        new_height = int(height * scale)
                        img = img.resize((new_width, new_height), _LANCZOS)
                    
                    # Ensure LR directory exists (that is .thumbs/ since the layout move)
                    lr_dir.mkdir(parents=True, exist_ok=True)
                    mark_hidden(lr_dir)
                    
                    # Save as JPEG
                    img.save(lr_path, 'JPEG', quality=85, optimize=True)
            
            return True
        
        return True
        
    except Exception as e:
        print(f"  [ERROR] Failed to create LR for {source_path.name}: {e}")
        return False


def generate_thumbnail(source_path, thumb_path, thumb_size):
    """Generate thumbnail from source image."""
    try:
        # Convert to Path objects if strings
        if isinstance(thumb_path, str):
            thumb_path = Path(thumb_path)
        if isinstance(source_path, str):
            source_path = Path(source_path)
        
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=Image.DecompressionBombWarning)
            with Image.open(source_path) as img:
                # Load EXIF and get orientation
                # If EXIF parsing fails, exif_orientation_of defaults to 1
                img = apply_orientation(img, exif_orientation_of(img))
                
                # Panoramas > 100MP are not skipped - the thumbnail is made
                # from a downscaled copy so the page still renders (the old
                # comment claimed a skip that never happened).
                if img.width * img.height > 1000_000_000:
                    print(f"    [DOWNSCALE] Very large image: {os.path.basename(source_path)} ({img.width}x{img.height})")
                    img = img.resize((thumb_size, int(thumb_size * img.height / img.width)), _LANCZOS)
                
                # Convert to RGB if necessary (for JPEG output)
                img = flatten_to_rgb(img)
                
                # Clamp aspect ratio to 2:1 (landscape) or 1:2 (portrait)
                width, height = img.size
                aspect_ratio = width / height
                
                if aspect_ratio > 2.0:
                    # Too wide - crop to 2:1
                    new_width = int(height * 2)
                    left = (width - new_width) // 2
                    img = img.crop((left, 0, left + new_width, height))
                elif aspect_ratio < 0.5:
                    # Too tall - crop to 1:2
                    new_height = int(width * 2)
                    top = (height - new_height) // 2
                    img = img.crop((0, top, width, top + new_height))
                
                # Calculate new size maintaining aspect ratio
                img.thumbnail((thumb_size, thumb_size), _LANCZOS)
                
                # Ensure thumbnail directory exists
                thumb_path.parent.mkdir(parents=True, exist_ok=True)
                
                # Save as JPEG with good quality (EXIF stripped automatically by not including it)
                img.save(thumb_path, 'JPEG', quality=85, optimize=True)
                
                return True
                
    except Exception as e:
        import traceback
        print(f"  [ERROR] Failed to create thumbnail for {os.path.basename(source_path)}: {e}")
        traceback.print_exc()
        return False


def build_breadcrumbs(directory, root_path):
    """Breadcrumb chain for a gallery page (single source of truth, also used by test_nav)."""
    rel_path = os.path.relpath(directory, root_path).replace('\\', '/')
    if rel_path == '.':
        return [{'name': 'Root', 'link': './index.html'}]
    parts = [p for p in rel_path.split('/') if p]
    current_depth = len(parts)
    # Root goes to parent of root_path
    breadcrumbs = [{'name': 'Root', 'link': '../' * current_depth + 'index.html'}]
    for i, part in enumerate(parts):
        # Each intermediate link: go up to ancestor depth, landing exactly at it
        breadcrumbs.append({
            'name': html.escape(part),
            'link': '../' * (current_depth - i - 1) + 'index.html'
        })
    return breadcrumbs


def generate_html(directory, output_dir, root_path, thumb_size, force=False, random_depth=None, enable_slideshow=False, enable_random=False, browse_prev='', browse_next=''):
    """Generate index.html for a directory."""
    images = get_image_files(directory)
    subdirs = get_subdirectories(directory)
    
    # Ensure current directory has a .folder_cover
    ensure_folder_cover(directory, root_path)
    
    # Skip if nothing (here or below) would be shown
    if not has_gallery_content(directory):
        return False
    
    # Guardrail: HEIC/HEIF is Apple's container of a public standard, but most
    # browsers cannot decode it - warn loudly when raw HEIC leaks into a gallery.
    heics = [p for p in images if Path(p).suffix.lower() in ('.heic', '.heif')]
    if heics:
        print(f"  [WARN] {os.path.relpath(directory, root_path) or 'root'}: "
              f"{len(heics)} HEIC/HEIF file(s) - browsers cannot display these; "
              f"convert with heic2jpeg.py --apply and delete the source")
        for p in heics[:5]:
            stem = str(Path(p).with_suffix(''))
            dup = ' (duplicate of same-named .jpg)' if any(os.path.isfile(stem + e) for e in ('.jpg', '.jpeg')) else ''
            print(f"         {os.path.basename(p)}{dup}")
        if len(heics) > 5:
            print(f"         ... and {len(heics) - 5} more")
    
    rel_path = os.path.relpath(directory, root_path).replace('\\', '/')
    gallery_root = html.escape(os.path.basename(os.path.dirname(root_path.rstrip('/'))) or 'Root')
    if rel_path == '.':
        dir_name_safe = gallery_root
    else:
        path_parts = [html.escape(p) for p in rel_path.split('/') if p]
        dir_name_safe = gallery_root + ' ' + ' '.join(path_parts)
    # Breadcrumbs (shared with test_nav via build_breadcrumbs)
    breadcrumbs = build_breadcrumbs(directory, root_path)
    
    breadcrumb_html = ''
    for i, item in enumerate(breadcrumbs):
        if i < len(breadcrumbs) - 1:
            # Add link with separator after (except for last item)
            breadcrumb_html += f'<a href="{item["link"]}">{item["name"]}</a>/'
        else:
            # Last item is current, no link, no separator after
            breadcrumb_html += f'<span class="current">{item["name"]}</span>'
    
    # Generate image grid items
    image_items = []
    thumbs_dir = os.path.join(output_dir, '.thumbs')
    os.makedirs(thumbs_dir, exist_ok=True)
    mark_hidden(thumbs_dir)
    
    for img_path in images:
        basename = os.path.basename(img_path)
        thumb_name = asset_key(basename) + '_thumb.jpg'
        thumb_path = Path(thumbs_dir) / thumb_name
        
        if should_rebuild(img_path, thumb_path, force):
            generate_thumbnail(img_path, thumb_path, thumb_size)
        
        rel_thumb = html.escape(f'.thumbs/{thumb_name}')
        rel_full = html.escape(rel_url(os.path.relpath(img_path, output_dir).replace(os.sep, '/')))
        gallery_path = html.escape(os.path.relpath(img_path, root_path).replace(os.sep, '/'))
        safe_basename = html.escape(basename)
        
        # Get EXIF data
        exif = get_exif_data(img_path)
        exif_json = json.dumps(exif)
        # Escape HTML special characters for safe embedding in HTML attributes
        exif_json = (exif_json
            .replace('&', '&amp;')
            .replace('<', '&lt;')
            .replace('>', '&gt;')
            .replace('"', '&quot;')
            .replace("'", '&#39;'))
        
        # Determine if landscape (width > height after orientation is applied)
        width = exif.get('width', 0)
        height = exif.get('height', 0)
        orientation = exif.get('orientation', 1)
        
        # Account for EXIF orientation in aspect ratio calculation
        display_width = width
        display_height = height
        if orientation in [5, 6, 7, 8]:
            display_width, display_height = height, width
        
        is_landscape = display_width > display_height if (display_width and display_height) else False
        item_class = 'gallery-item landscape' if is_landscape else 'gallery-item portrait'
        
        # Check if LR version is needed and generate it
        lr_dir = Path(output_dir) / '.thumbs'
        rel_lr = None

        if needs_lr_version(img_path, width, height):
            generate_lr_image(img_path, lr_dir, force=force)
            lr_name = lr_name_for(basename)
            if (lr_dir / lr_name).exists():
                rel_lr = html.escape(f'.thumbs/{lr_name}')

        # Use LR for lightbox if available, otherwise use full
        lightbox_src = rel_lr if rel_lr else rel_full

        maps_attr = ','.join(map_tier_manifest(lr_dir, basename))
        image_items.append(f'''
            <div class="{item_class}">
                <img src="{rel_thumb}" alt="{safe_basename}" data-full="{lightbox_src}" data-full-res="{rel_full}" data-exif="{exif_json}" data-gallery-path="{gallery_path}" data-maps="{maps_attr}">
                <div class="overlay">
                    <span class="filename">{safe_basename}</span>
                </div>
            </div>''')

    # Generate video items (clickable posters that play in a video lightbox)
    video_items = []
    for vid_path in get_video_files(directory):
        basename = os.path.basename(vid_path)
        thumb_name = asset_key(basename) + '_video_thumb.jpg'
        thumb_path = Path(thumbs_dir) / thumb_name

        if should_rebuild(vid_path, thumb_path, force):
            if not generate_video_poster(vid_path, thumb_path, thumb_size):
                continue
        if not thumb_path.exists():
            continue

        rel_thumb = html.escape(f'.thumbs/{thumb_name}')
        rel_video = html.escape(os.path.relpath(vid_path, output_dir).replace(os.sep, '/'))
        w, h = get_video_dimensions(vid_path)
        is_landscape = w > h if (w and h) else False
        item_class = 'gallery-item video landscape' if is_landscape else 'gallery-item video portrait'

        video_items.append(f'''
            <div class="{item_class}">
                <img src="{rel_thumb}" alt="{html.escape(basename)}" data-video="{rel_video}">
                <span class="video-badge">&#9654;</span>
                <div class="overlay">
                    <span class="filename">{html.escape(basename)}</span>
                </div>
            </div>''')

    # Generate subdirectory items (only dirs that will actually have a page)
    subdir_items = []
    for subdir in subdirs:
        if not has_gallery_content(subdir):
            continue
        subdir_name = os.path.basename(subdir)
        subdir_path = rel_url(os.path.relpath(subdir, output_dir).replace(os.sep, '/') + '/index.html')
        safe_subdir_name = html.escape(subdir_name)
        
        # Count photos and sub-albums recursively
        photo_count = 0
        album_count = 0
        
        def count_recursive(path, _stack=frozenset()):
            nonlocal photo_count, album_count
            # Symlink-cycle guard (2026-12-19 audit)
            abs_path = os.path.abspath(path)
            if abs_path in _stack:
                return
            _stack = _stack | {abs_path}
            for entry in os.scandir(path):
                if entry.is_file():
                    ext = Path(entry.path).suffix.lower()
                    if ext in IMAGE_EXTENSIONS:
                        photo_count += 1
                elif entry.is_dir() and entry.name not in EXCLUDED_DIRS:
                    album_count += 1
                    count_recursive(entry.path, _stack)
        
        try:
            count_recursive(subdir)
        except (PermissionError, OSError):
            pass
        
        # Generate a preview thumbnail for the directory using folder cover
        source_image = ensure_folder_cover(subdir, root_path)
        
        rel_thumb = None
        if source_image:
            thumb_name = asset_key(os.path.basename(source_image)) + '_dir_thumb.jpg'
            thumb_path = Path(thumbs_dir) / thumb_name
            
            if should_rebuild(source_image, thumb_path, force):
                generate_thumbnail(source_image, thumb_path, thumb_size)
            
            rel_thumb = f'.thumbs/{thumb_name}'
        
        preview_html = ''
        if rel_thumb:
            preview_html = f'<img src="{html.escape(rel_thumb)}" alt="Preview">'
        
        stats_text = f'{photo_count} photo{"s" if photo_count != 1 else ""}, {album_count} album{"s" if album_count != 1 else ""}'
        # JSON-encode then HTML-escape so quotes/apostrophes in dir names can't break the JS string
        subdir_js = html.escape(json.dumps(subdir_path))
        
        subdir_items.append(f'''
            <div class="gallery-item folder" onclick="window.location.href={subdir_js}">
                {preview_html}
                <div class="folder-overlay">
                    <span class="folder-name">{safe_subdir_name}</span>
                    <span class="folder-stats">{stats_text}</span>
                </div>
            </div>''')
    
    # Count items for display
    total_images = len(images)
    total_folders = len(subdir_items)
    
    # ONE recursive pool, built once. --slideshow --random used to call
    # get_random_pool twice for the identical list and embed it twice per
    # page (real cost on a 273k-image tree), and --random-depth was applied
    # to the sequential pool only when --random happened to be passed too.
    # Only plumb the lightbox map overlay ('thumb' keys) where map files
    # actually exist - see _album_has_map_files.
    maps_embed = _album_has_map_files(
        directory, recursive=bool(enable_slideshow or enable_random))

    recursive_pool = []
    if enable_slideshow or enable_random:
        recursive_pool = get_random_pool(directory, output_dir, max_depth=random_depth,
                                         include_thumb=maps_embed)

    # Sequential slideshow: recursive pool (all images in order)
    if enable_slideshow:
        sequential_images = get_slideshow_images(directory, output_dir,
                                                 include_thumb=maps_embed)
        subdirs_list = get_subdirectory_list(directory)
        # Use recursive pool for full traversal (same as random but sequential)
        sequential_recursive_pool = recursive_pool
        sequential_recursive_json = embed_json(sequential_recursive_pool)
        # Embed directory tree for navigation (no AJAX needed)
        dir_tree = build_dir_tree(directory, output_dir, max_depth=random_depth,
                                  include_thumb=maps_embed)
        dir_tree_json = embed_json(dir_tree)
    else:
        sequential_images = []
        subdirs_list = []
        sequential_recursive_pool = []
        sequential_recursive_json = '[]'
        dir_tree = {'images': [], 'subdirs': []}
        dir_tree_json = '{"images":[],"subdirs":[]}'

    # Random slideshow pool: the same recursive pool, second consumer
    if enable_random:
        random_pool = recursive_pool
        random_json = embed_json(random_pool)
    else:
        random_pool = []
        random_json = '[]'
    
    # Build gallery grid HTML
    grid_html = ''.join(subdir_items + image_items + video_items)
    
   # Pre-compute slideshow elements to avoid nested f-string issues (Python 3.10)
    slideshow_header_html = ''
    slideshow_header_block = ''
    if enable_slideshow and (sequential_images or sequential_recursive_pool):
        seq_count = len(sequential_recursive_pool) if sequential_recursive_pool else len(sequential_images)
        slideshow_header_html += '<button class="slideshow-btn" onclick="startSlideshow(\'sequential\')">▶ Slideshow (' + str(seq_count) + ')</button>'
    if random_pool:
        slideshow_header_html += '<button class="slideshow-btn random-btn" onclick="startSlideshow(\'random\')">🎲 Random (' + str(len(random_pool)) + ')</button>'
    if slideshow_header_html:
        slideshow_header_block = '''        <div class="slideshow-header">
                ''' + slideshow_header_html + '''
            </div>'''
    # Directory overview map (.thumbs/_dir_map.jpg, written by the maps
    # pass from the immediate subdirs' GPS fixes). Probed at page-build
    # time, so run the maps pass before the HTML pass to surface it.
    dir_map_path = os.path.join(thumbs_dir, '_dir_map.jpg')
    dir_map_block = ''
    if os.path.isfile(dir_map_path) and len(subdirs) >= 2:
        # Legend from the maps pass's sidecar (dotted subdirs only, dot
        # order); without it, fall back to every subdir in card order.
        try:
            dotted = json.loads(Path(thumbs_dir, '_dir_map.json').read_text(encoding='utf-8'))
            names = [n for n in dotted if any(
                os.path.basename(s.rstrip(os.sep)) == n for s in subdirs)]
        except Exception:
            names = [os.path.basename(s.rstrip(os.sep)) for s in subdirs
                     if has_gallery_content(s)]
        legend = ''.join(
            f'<li><a href="{html.escape(sub_name + "/index.html")}">{i}. {html.escape(sub_name)}</a></li>'
            for i, sub_name in enumerate(names, 1))
        dir_map_block = ('        <div class="slideshow-header">'
                         '<button class="slideshow-btn" onclick="togglePanel(\'dir-map-panel\')">Subdir map</button></div>'
                         '        <div id="dir-map-panel" style="display:none;max-width:720px;margin:0 auto 1em">'
                         f'<img src=".thumbs/_dir_map.jpg" alt="Map of subdirectories" style="width:100%">'
                         f'<ol style="text-align:left">{legend}</ol></div>'
                         '        <script>function togglePanel(id){'
                         "var p=document.getElementById(id);"
                         "p.style.display = p.style.display === 'block' ? 'none' : 'block';"
                         '}</script>')
    # Photo overview map (.thumbs/_photo_map.jpg + _photo_map.json, maps
    # pass). Dots are clickable markers over the image; the JSON is
    # embedded inline (fetch() of a sidecar is blocked on file:// pages).
    photo_map_block = ''
    photo_map_path = os.path.join(thumbs_dir, '_photo_map.jpg')
    if os.path.isfile(photo_map_path):
        try:
            photo_markers = json.loads(Path(thumbs_dir, '_photo_map.json').read_text(encoding='utf-8'))
        except Exception:
            photo_markers = []
        marker_js = 'const photoMarkers = ' + json.dumps(photo_markers) + ';'
        photo_map_block = ('        <div class="slideshow-header">'
                           '<button class="slideshow-btn" onclick="togglePhotoMap()">Photo map</button></div>'
                           '        <div id="photo-map-panel" style="display:none;max-width:720px;margin:0 auto 1em">'
                           '<div style="position:relative">'
                           '<img src=".thumbs/_photo_map.jpg" alt="Map of photos in this folder" style="width:100%;display:block">'
                           '<div id="photo-map-markers"></div></div></div>'
                           '        <script>' + marker_js +
                           'function togglePhotoMap(){'
                           "var p=document.getElementById('photo-map-panel');"
                           "if(p.style.display!=='block'){p.style.display='block';"
                           "var layer=document.getElementById('photo-map-markers');"
                           "if(!layer.dataset.built){layer.dataset.built='1';"
                           "photoMarkers.forEach(function(m){"
                           "var b=document.createElement('button');"
                           "b.textContent='.';b.title=m.file;"
                           "b.style.cssText='position:absolute;left:'+(m.x*100)+'%;top:'+(m.y*100)+'%;"
                           "transform:translate(-50%,-50%);width:14px;height:14px;padding:0;"
                           "border-radius:50%;border:2px solid #fff;background:#dc1414;color:#fff;cursor:pointer';"
                           "b.onclick=function(){var i=imageList.findIndex(function(im){return im.filename===m.file});"
                           "if(i>=0)openLightbox(i);};"
                           "layer.appendChild(b);});}}"
                           "else p.style.display='none';"
                           '}</script>')
    
    # Pre-compute JS blocks to avoid nested f-string issues (Python 3.10)
    sequential_js_block = ''
    if enable_slideshow:
        sequential_js_block = '''// Directory tree with all images and subdirs (embedded, no AJAX needed)
        const dirTreeData = ''' + dir_tree_json + ''';
        
        // Sequential slideshow pool (all images for full traversal)
        const sequentialRecursivePoolData = ''' + sequential_recursive_json + ''';
        if (sequentialRecursivePoolData && sequentialRecursivePoolData.length > 0) {
            sequentialImageList = sequentialRecursivePoolData;
        }

        // Subdirectories for depth-first traversal
        currentSubdirs = ''' + embed_json(subdirs_list) + ''' || [];'''
    
    # Location-snapshot overlay (html lightbox): plain strings, injected via
    # placeholders below - same pattern as the js blocks above.
    map_css_block = '''
        .lightbox-mapstack {
            position: absolute;
            display: none;
            flex-direction: column;
            z-index: 6;
            pointer-events: none;
        }
        .lightbox-mapstack img {
            display: block;
        }
        .lightbox-infotext {
            position: absolute;
            top: 14px;
            left: 14px;
            z-index: 7;
            max-width: 46%;
            color: #fff;
            font-size: 0.95em;
            line-height: 1.5;
            text-shadow: 0 1px 2px rgba(0,0,0,.95), 0 0 8px rgba(0,0,0,.55);
            pointer-events: none;
        }
        .lightbox-status {
            position: absolute;
            top: 14px;
            right: 14px;
            z-index: 8;
            display: none;
            color: #fff;
            font-size: 0.9em;
            background: rgba(0,0,0,.55);
            padding: 4px 10px;
            border-radius: 4px;
            pointer-events: none;
        }
        .lightbox-help {
            position: absolute;
            top: 50%;
            left: 50%;
            transform: translate(-50%, -50%);
            z-index: 9;
            display: none;
            background: rgba(10,10,14,.92);
            border: 1px solid rgba(255,255,255,.25);
            border-radius: 8px;
            padding: 18px 24px;
            color: #eee;
            font-size: 0.95em;
            line-height: 1.7;
            white-space: pre;
        }
    '''
    map_js_block = '''
        // Location-snapshot overlay - viewer parity (stack arrangement).
        // Mirrors photoshow's map_layout_stack (owner rulings 2026-12-17/19):
        // squares bottom-left in the photo column, near over mid over far;
        // quarter-viewport size with ch/16 floor; ladder fit-3 -> shrink-3 ->
        // drop-far -> near-only -> skip; ruling-B right-shift capped at the
        // free right space; a missing tier file draws no box. The viewer's
        // width-limited bottom band is NOT mirrored: the lightbox bottom is
        // occupied by the filename, so the stack always rides (ruling A).
        const mapStack = document.getElementById('lightbox-mapstack');
        const mapTierCache = {};
        let mapReqSeq = 0;
        let mapRetrySeq = -1;
        let lastMapImage = null;
        let mapResizeTimer = null;

        function mapLocFor(imageData) {
            const src = (imageData && imageData.thumb) || '';
            if (!src.endsWith('_thumb.jpg')) return null;
            const slash = src.lastIndexOf('/');
            const key = src.slice(slash + 1, -10);
            return src.slice(0, slash + 1) + key;
        }

        function mapTierLoad(prefix, tier) {
            return new Promise(resolve => {
                const im = new Image();
                im.onload = () => resolve(true);
                im.onerror = () => resolve(false);
                im.src = prefix + '_map_' + tier + '.jpg';
            });
        }

        async function mapTiersFor(imageData) {
            const prefix = mapLocFor(imageData);
            if (!prefix) return null;
            if (mapTierCache[prefix]) return mapTierCache[prefix];
            let tiers;
            if (imageData && imageData.maps) {
                // The generator embedded which tiers exist: trust it and
                // skip HTTP probes for tiers that are not on disk.
                tiers = {
                    near: imageData.maps.includes('near'),
                    mid: imageData.maps.includes('mid'),
                    far: imageData.maps.includes('far')
                };
            } else {
                tiers = {
                    near: await mapTierLoad(prefix, 'near'),
                    mid: await mapTierLoad(prefix, 'mid'),
                    far: await mapTierLoad(prefix, 'far')
                };
            }
            mapTierCache[prefix] = tiers;
            return tiers;
        }

        function hideMapStack() {
            mapStack.style.display = 'none';
            mapStack.innerHTML = '';
            lightboxImg.style.transform = '';
            lastMapImage = null;
        }

        // Viewer-parity extras (owner 2026-12-19: "as many features as
        // possible from the Windows app, without too much bloat"): the
        // corner info text (the Windows overlay text), the T/M/R/G/?-H
        // keys, and a transient status toast. Kept lean on purpose -
        // the pool JSON is the page's real weight, this block is ~3KB.
        const infoTextEl = document.getElementById('lightbox-infotext');
        const statusEl = document.getElementById('lightbox-status');
        const helpEl = document.getElementById('lightbox-help');
        let hideInfoText = false;
        let hideExif = false;
        let hideMapTiles = false;
        let helpOpen = false;
        let lastInfoData = null;
        let lastInfoCounter = '';
        let statusTimer = null;

        function showStatus(msg) {
            statusEl.textContent = msg;
            statusEl.style.display = 'block';
            clearTimeout(statusTimer);
            statusTimer = setTimeout(() => { statusEl.style.display = 'none'; }, 1600);
        }

        function updateInfoText(imageData, counter) {
            lastInfoData = imageData || null;
            lastInfoCounter = counter || '';
            if (!imageData || hideInfoText) { infoTextEl.innerHTML = ''; return; }
            const lines = [];
            if (imageData.filename) lines.push(imageData.filename);
            if (lastInfoCounter) lines.push(lastInfoCounter);
            if (imageData.exif && !hideExif) {
                try {
                    const ex = JSON.parse(imageData.exif);
                    if (ex.width && ex.height) lines.push(ex.width + '×' + ex.height);
                    if (ex.filesize) lines.push(ex.filesize);
                    if (ex.camera) lines.push(ex.camera);
                    if (ex.focal_length) lines.push(ex.focal_length);
                    if (ex.aperture) lines.push(ex.aperture);
                    if (ex.shutter) lines.push(ex.shutter);
                    if (ex.iso) lines.push(ex.iso);
                    if (ex.exposure_bias) lines.push(ex.exposure_bias);
                    if (ex.lat != null && ex.lon != null) lines.push('GPS');
                } catch (e) { /* bad exif json: show the lines we have */ }
            }
            infoTextEl.innerHTML = lines.map(l => '<div>' + escapeHtml(l) + '</div>').join('');
        }

        helpEl.innerHTML = [
            'SPACE  play / pause (slideshow)',
            '← →   previous / next',
            'T      overlay text on / off',
            'X      EXIF info on / off',
            'M      map tiles on / off',
            'R      pace: 4 or 8 seconds',
            "G      the photo's GPS fix, on the map",
            '?/H    this panel         ESC close'
        ].join('<br>');

        function toggleHelp() {
            helpOpen = !helpOpen;
            helpEl.style.display = helpOpen ? 'block' : 'none';
        }

        function toggleInfoText() {
            hideInfoText = !hideInfoText;
            updateInfoText(lastInfoData, lastInfoCounter);
            showStatus(hideInfoText ? 'overlay text hidden' : 'overlay text shown');
        }

        function toggleExif() {
            hideExif = !hideExif;
            updateInfoText(lastInfoData, lastInfoCounter);
            showStatus(hideExif ? 'EXIF info hidden' : 'EXIF info shown');
        }

        function toggleMapTiles() {
            hideMapTiles = !hideMapTiles;
            if (hideMapTiles) {
                hideMapStack();
            } else {
                const d = lastMapImage || lastInfoData;
                if (d) updateMapStack(d);
            }
            showStatus(hideMapTiles ? 'map tiles hidden' : 'map tiles shown');
        }

        function cyclePace() {
            slideshowPaceMs = slideshowPaceMs === 4000 ? 8000 : 4000;
            showStatus((slideshowPaceMs / 1000) + ' s per slide');
            if (slideshowInterval) resetSlideshowTimer();
        }

        function openGpsMap() {
            if (!lastInfoData || !lastInfoData.exif) { showStatus('no GPS fix'); return; }
            try {
                const ex = JSON.parse(lastInfoData.exif);
                if (ex.lat == null || ex.lon == null) { showStatus('no GPS fix'); return; }
                window.open('https://www.openstreetmap.org/?mlat=' + ex.lat +
                            '&mlon=' + ex.lon + '&zoom=15', '_blank', 'noopener');
            } catch (e) { showStatus('no GPS fix'); }
        }

        async function updateMapStack(imageData) {
            lastMapImage = imageData || null;
            const my = ++mapReqSeq;
            // Browse lightbox: 'active' only arrives in img.onload for a new
            // src, so measure nothing before then - a cache-hit tier lookup
            // otherwise resolves before onload and would measure a hidden,
            // zero-rect lightbox. (The slideshow path adds 'active'
            // synchronously at open; the zero-rect retry below covers it.)
            for (let i = 0; i < 60 && !lightbox.classList.contains('active'); i++) {
                await new Promise(r => requestAnimationFrame(r));
            }
            if (my !== mapReqSeq) return;
            const tiers = await mapTiersFor(imageData);
            if (my !== mapReqSeq) return;
            if (!tiers) { hideMapStack(); return; }
            const present = ['near', 'mid', 'far'].filter(t => tiers[t]);
            if (!present.length) { hideMapStack(); return; }

            const wrap = document.querySelector('.lightbox-content-wrapper');
            const cont = document.querySelector('.lightbox-image-container');
            if (!wrap || !cont) return;
            const wr = wrap.getBoundingClientRect();
            const cr = cont.getBoundingClientRect();
            const ir = lightboxImg.getBoundingClientRect();
            const cw = wr.width, ch = wr.height;
            const iw = ir.width, ih = ir.height;
            if (!cw || !ch || !iw || !ih) {
                // Zero rect: the photo/layout has not painted yet (slow load).
                // Retry once when the image loads instead of hiding the maps
                // for good (2026-12-19 audit). Bounded: armed once per
                // request seq (mapRetrySeq). A retry that measures zero again
                // does re-arm - but only on a FUTURE load event, and any new
                // photo bumps mapReqSeq so the stale retry bails: no tight
                // loop is possible.
                hideMapStack();
                if (my === mapReqSeq && mapRetrySeq !== my) {
                    mapRetrySeq = my;
                    const retryFor = imageData;
                    lightboxImg.addEventListener('load', function retryOnce() {
                        lightboxImg.removeEventListener('load', retryOnce);
                        if (my === mapReqSeq && retryFor) updateMapStack(retryFor);
                    });
                }
                return;
            }

            const landscape = lightbox.classList.contains('landscape');
            // The legacy EXIF top band was retired (owner 2026-12-19: the
            // corner info text supersedes it), so nothing reserves space
            // above the photo in landscape any more.
            const textBottom = 0;
            const pad = Math.max(8, Math.round(ch * 0.015));
            const gap = pad;
            const floor = Math.floor(ch / 16);
            const photoLeft = (cr.left - wr.left) + (cr.width - iw) / 2;

            // Ladder (map_layout_stack mirror), capped by tiers present.
            const s = Math.min(Math.floor(ch / 4), cw - 2 * pad);
            let size = 0, count = 0;
            if (s >= floor) {
                const avail = ch - (pad + textBottom + gap) - pad;
                if (3 * s + 2 * gap <= avail) { size = s; count = 3; }
                else {
                    const s2 = Math.floor((avail - 2 * gap) / 3);
                    if (s2 >= floor) { size = s2; count = 3; }
                    else {
                        const s3 = Math.min(s, Math.floor((avail - gap) / 2));
                        if (s3 >= floor) { size = s3; count = 2; }
                        else {
                            const s4 = Math.min(s, avail);
                            if (s4 >= floor) { size = s4; count = 1; }
                        }
                    }
                }
            }
            const n = Math.min(count, present.length);
            if (!n) { hideMapStack(); return; }
            const drawn = present.slice(0, n);

            const stackH = n * size + (n - 1) * gap;
            const stackTop = ch - pad - stackH;
            const x = Math.max(pad, (cr.left - wr.left) + pad);
            mapStack.style.left = x + 'px';
            mapStack.style.top = stackTop + 'px';
            mapStack.style.gap = gap + 'px';
            // Build with createElement + properties: innerHTML string
            // concatenation would let a filename containing a quote escape
            // the src attribute (DOM XSS; 2026-12-19 audit).
            mapStack.textContent = '';
            drawn.forEach(t => {
                const im = document.createElement('img');
                im.src = mapLocFor(imageData) + '_map_' + t + '.jpg';
                im.width = size;
                im.height = size;
                im.alt = '';
                mapStack.appendChild(im);
            });
            mapStack.style.display = 'flex';

            // Ruling B: shift the photo right until the stack clears it,
            // capped at the free right space; riding where it doesn't.
            const want = pad + size + pad - photoLeft;
            const room = (wr.width - iw) - photoLeft;
            const shift = Math.min(Math.max(0, want), room);
            lightboxImg.style.transform =
                shift > 0 ? 'translateX(' + shift + 'px)' : '';
        }

        window.addEventListener('resize', () => {
            if (!lightbox.classList.contains('active')) return;
            clearTimeout(mapResizeTimer);
            mapResizeTimer = setTimeout(() => {
                if (lastMapImage) updateMapStack(lastMapImage);
            }, 150);
        });
    '''

    random_js_block = ''
    if enable_random:
        random_js_block = '''// Random slideshow pool (recursive from current dir)
        const randomPoolData = ''' + random_json + ''';
        if (randomPoolData) {
            randomPool = randomPoolData;
       }'''
    
    # Browse mode directory navigation (sibling-level)
    browse_dir_nav_block = ''
    if browse_prev or browse_next:
        browse_dir_nav_block = '''// Browse mode sibling directory navigation
        const browsePrevPath = ''' + embed_json(browse_prev) + ''';
        const browseNextPath = ''' + embed_json(browse_next) + ''';
        
        document.addEventListener('DOMContentLoaded', function() {
            const prevBtn = document.getElementById('browse-dir-prev');
            const nextBtn = document.getElementById('browse-dir-next');
            
            if (prevBtn) {
                if (!browsePrevPath) {
                    prevBtn.classList.add('disabled');
                } else {
                    prevBtn.addEventListener('click', function(e) {
                        e.preventDefault();
                        window.location.href = browsePrevPath;
                    });
                }
            }
            
            if (nextBtn) {
                if (!browseNextPath) {
                    nextBtn.classList.add('disabled');
                } else {
                    nextBtn.addEventListener('click', function(e) {
                        e.preventDefault();
                        window.location.href = browseNextPath;
                    });
                }
            }
        });'''
    
    # Generate complete HTML
    html_content = f'''<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{dir_name_safe} - Gallery</title>
    <style>
        * {{
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }}
        
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, sans-serif;
            background: #1a1a2e;
            color: #eee;
            min-height: 100vh;
            padding: 20px;
        }}
        
        .container {{
            max-width: 1600px;
            margin: 0 auto;
        }}
        
        header {{
            margin-bottom: 30px;
            display: flex;
            justify-content: space-between;
            align-items: flex-start;
            flex-wrap: wrap;
            gap: 15px;
        }}
        
        .header-main {{
            flex: 1;
            min-width: 200px;
        }}
        
        h1 {{
            font-size: 2em;
            margin-bottom: 15px;
            color: #fff;
        }}
        
        .browse-dir-nav {{
            display: flex;
            align-items: center;
            gap: 10px;
            margin-bottom: 15px;
        }}
        
        .browse-dir-btn {{
            background: none;
            border: 1px solid #444;
            color: #4fc3f7;
            font-size: 1.2em;
            cursor: pointer;
            padding: 4px 8px;
            line-height: 1;
            opacity: 0.5;
            transition: opacity 0.2s, color 0.2s, border-color 0.2s;
            border-radius: 3px;
        }}
        
        .browse-dir-btn:hover {{
            opacity: 1;
            color: #fff;
            border-color: #4fc3f7;
        }}
        
        .browse-dir-btn.disabled {{
            visibility: hidden;
            pointer-events: none;
        }}
        
        .breadcrumbs {{
            color: #888;
            font-size: 0.9em;
        }}
        
        .breadcrumbs a {{
            color: #4fc3f7;
            text-decoration: none;
        }}
        
        .breadcrumbs a:hover {{
            text-decoration: underline;
        }}
        
        .breadcrumbs .current {{
            color: #888;
        }}
        
        .stats {{
            margin-top: 10px;
            color: #666;
            font-size: 0.9em;
        }}
        
        /* Slideshow button */
        .slideshow-btn {{
            display: inline-block;
            margin-top: 12px;
            padding: 8px 16px;
            background: rgba(79, 195, 247, 0.2);
            border: 1px solid #4fc3f7;
            color: #4fc3f7;
            border-radius: 4px;
            cursor: pointer;
            font-size: 0.85em;
            transition: all 0.2s;
        }}
        
        .slideshow-btn:hover {{
            background: rgba(79, 195, 247, 0.3);
        }}
        
        .slideshow-header {{
            display: flex;
            gap: 10px;
            align-items: center;
            flex-wrap: wrap;
        }}
        
        .slideshow-btn.random-btn {{
            background: rgba(108, 92, 231, 0.2);
            border-color: #6c5ce7;
            color: #a29bfe;
        }}
        
        .slideshow-btn.random-btn:hover {{
            background: rgba(108, 92, 231, 0.3);
        }}
        

        .gallery-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
            grid-auto-rows: auto;
            gap: 15px;
            padding-bottom: 20px;
        }}
        
        .gallery-item {{
            position: relative;
            border-radius: 8px;
            overflow: hidden;
            cursor: pointer;
            transition: transform 0.2s, box-shadow 0.2s;
            background: #16213e;
        }}
        
        .gallery-item img {{
            width: 100%;
            height: auto;
            display: block;
        }}
        
        .gallery-item:hover {{
            transform: translateY(-4px);
            box-shadow: 0 8px 25px rgba(0, 0, 0, 0.4);
        }}
        
        /* Landscape items span 2 columns */
        .gallery-item.landscape {{
            grid-column: span 2;
        }}
        
        .gallery-item.folder {{
            cursor: pointer;
            background: #16213e;
            border: 2px solid #2a2a4e;
        }}
        
        .gallery-item.folder:hover {{
            border-color: #4fc3f7;
        }}
        
        .folder-overlay {{
            position: absolute;
            bottom: 0;
            left: 0;
            right: 0;
            background: linear-gradient(transparent, rgba(0,0,0,0.9));
            padding: 40px 15px 12px;
            text-align: center;
        }}
        
        .folder-name {{
            display: block;
            font-size: 1em;
            font-weight: 600;
            color: #fff;
            text-shadow: 0 2px 4px rgba(0,0,0,0.8);
            margin-bottom: 6px;
            word-break: break-word;
        }}
        
        .folder-stats {{
            display: block;
            font-size: 0.8em;
            color: #bbb;
            text-shadow: 0 1px 2px rgba(0,0,0,0.8);
        }}
        
        .gallery-item.folder:hover {{
            border-color: #4fc3f7;
        }}
        
        .folder-content {{
            text-align: center;
        }}
        
        .folder-icon {{
            font-size: 3em;
            display: block;
            margin-bottom: 8px;
        }}
        
        .folder-name {{
            font-size: 0.9em;
            color: #ccc;
            word-break: break-word;
        }}
        
        .overlay {{
            position: absolute;
            bottom: 0;
            left: 0;
            right: 0;
            background: linear-gradient(transparent, rgba(0,0,0,0.8));
            padding: 30px 10px 10px;
            opacity: 1;
            transition: opacity 0.2s;
        }}

        .gallery-item:hover .overlay {{
            opacity: 1;
        }}
        
        .filename {{
            font-size: 0.8em;
            color: #fff;
            display: block;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }}

        /* Lightbox Modal */
        .lightbox {{
            display: none;
            position: fixed;
            top: 0;
            left: 0;
            width: 100%;
            height: 100%;
            background: rgba(0, 0, 0, 0.95);
            z-index: 1000;
        }}
        
        .lightbox.active {{
            display: flex !important;
        }}
        
        .lightbox-content-wrapper {{
            position: relative;
            width: 100%;
            height: 100%;
            display: flex;
            align-items: center;
            justify-content: center;
        }}
        
        /* Landscape layout */
        .lightbox.landscape .lightbox-content-wrapper {{
            flex-direction: column;
        }}
        
        .lightbox.landscape .lightbox-image-container {{
            width: 100%;
            display: flex;
            flex-direction: column;
            justify-content: center;
            align-items: center;
            padding-bottom: 10px;
            flex-grow: 1;
        }}
        
        .lightbox.landscape .lightbox-image-container img {{
            max-width: 90vw !important;
            max-height: calc(75vh - 80px) !important;
            width: auto !important;
            height: auto !important;
            display: block !important;
        }}
        
        /* Portrait layout */
        .lightbox.portrait .lightbox-content-wrapper {{
            flex-direction: row;
            align-items: flex-start;
        }}

        .lightbox.portrait .lightbox-image-container {{
            display: flex;
            flex-direction: column;
            justify-content: center;
            align-items: center;
            flex: 1;
            min-width: 0;
        }}
        
        .lightbox.portrait .lightbox-image-container img {{
            /* the -300px used to reserve the retired EXIF left column */
            max-width: 90vw !important;
            max-height: 85vh !important;
            width: auto !important;
            height: auto !important;
            display: block !important;
        }}
        
        /* Default image sizing - applies to all lightbox images */
        .lightbox-image-container img {{
            max-width: 100%;
            max-height: 90vh;
            width: auto;
            height: auto;
            display: block;
        }}

        {map_css_block}
        
        .lightbox-close {{
            position: absolute;
            top: 20px;
            right: 30px;
            font-size: 3em;
            color: #fff;
            cursor: pointer;
            line-height: 1;
            z-index: 1001;
        }}
        
        .lightbox-close:hover {{
            color: #4fc3f7;
        }}
        
        /* Navigation arrows */
        .lightbox-nav {{
            position: absolute;
            top: 50%;
            transform: translateY(-50%);
            background: rgba(255, 255, 255, 0.1);
            border: none;
            color: #fff;
            font-size: 3em;
            padding: 20px 15px;
            cursor: pointer;
            border-radius: 8px;
            transition: background 0.2s;
            z-index: 1001;
        }}
        
        .lightbox-nav:hover {{
            background: rgba(79, 195, 247, 0.3);
        }}
        
        .lightbox-nav.prev {{
            left: 20px;
        }}
        
        .lightbox-nav.next {{
            right: 20px;
        }}
        
        /* Filename display below image */
        .lightbox-filename {{
            text-align: center;
            padding: 10px 0;
            color: #aaa;
            font-size: 0.85em;
            letter-spacing: 0.5px;
            white-space: nowrap;
            z-index: 1002;
        }}

        /* Video lightbox */
        .video-lightbox {{
            display: none;
            position: fixed;
            top: 0; left: 0; right: 0; bottom: 0;
            background: rgba(0, 0, 0, 0.95);
            z-index: 10000;
            justify-content: center;
            align-items: center;
            flex-direction: column;
        }}
        .video-lightbox.active {{ display: flex; }}
        .video-lightbox video {{
            max-width: 90vw;
            max-height: 82vh;
            box-shadow: 0 0 40px rgba(0, 0, 0, 0.8);
            background: #000;
        }}
        .video-lightbox-close {{
            position: absolute;
            top: 15px; right: 25px;
            font-size: 42px;
            color: #fff;
            cursor: pointer;
            line-height: 1;
            z-index: 10001;
        }}
        .video-lightbox-close:hover {{ color: #4fc3f7; }}
        .video-badge {{
            position: absolute;
            top: 8px; right: 8px;
            background: rgba(0, 0, 0, 0.7);
            color: #fff;
            padding: 3px 8px;
            border-radius: 4px;
            font-size: 0.75em;
            z-index: 2;
        }}

        /* Slideshow controls overlay */
        .slideshow-controls {{
            position: absolute;
            top: 20px;
            left: 50%;
            transform: translateX(-50%);
            display: flex;
            align-items: center;
            gap: 20px;
            background: rgba(0, 0, 0, 0.7);
            padding: 10px 20px;
            border-radius: 30px;
            z-index: 1002;
            opacity: 0;
            transition: opacity 0.3s;
        }}
        
        .lightbox.slideshow-active .slideshow-controls {{
            opacity: 1;
        }}
        
        .slideshow-progress {{
            color: #fff;
            font-size: 0.9em;
            min-width: 80px;
            text-align: center;
        }}
        
        .slideshow-playpause {{
            background: none;
            border: none;
            color: #4fc3f7;
            font-size: 1.5em;
            cursor: pointer;
            padding: 0 5px;
            line-height: 1;
        }}
        
        .slideshow-playpause:hover {{
            color: #fff;
        }}

        .slideshow-dir-nav {{
            display: flex;
            align-items: center;
            gap: 4px;
        }}

        .slideshow-dir-name {{
            color: #bbb;
            font-size: 0.85em;
            max-width: 200px;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            min-width: 60px;
        }}

        .slideshow-dir-btn {{
            background: none;
            border: none;
            color: #4fc3f7;
            font-size: 1.2em;
            cursor: pointer;
            padding: 0 2px;
            line-height: 1;
            opacity: 0.6;
            transition: opacity 0.2s, color 0.2s;
        }}

        .slideshow-dir-btn:hover {{
            opacity: 1;
            color: #fff;
        }}

        .slideshow-dir-btn.disabled {{
            visibility: hidden;
            pointer-events: none;
        }}
        
        /* Timer progress bar */
        .slideshow-timer-bar {{
            position: absolute;
            bottom: 0;
            left: 0;
            height: 3px;
            background: #4fc3f7;
            width: 0%;
            transition: width 0.1s linear;
        }}
        
        .lightbox.slideshow-active {{
            cursor: default;
        }}
        
        /* No EXIF orientation CSS transforms: browsers auto-apply EXIF orientation
           to JPEGs, and thumbnails/LR images have orientation baked in at
           generation time — manual transforms here would double-rotate images. */
        
        @media (max-width: 768px) {{
            body {{
                padding: 15px;
            }}
            
            h1 {{
                font-size: 1.5em;
            }}
            
            .gallery-grid {{
                grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
                gap: 10px;
            }}
            
            .lightbox-content img {{
                 max-height: 70vh;
             }}
             
             .lightbox.portrait .lightbox-image-container img {{
                 max-width: 85vw;
             }}
          }}
        
        /* Cover toast notification */
        #cover-toast {{
            position: fixed;
            bottom: 30px;
            left: 50%;
            transform: translateX(-50%);
            background: rgba(0, 0, 0, 0.85);
            color: #fff;
            padding: 10px 20px;
            border-radius: 6px;
            font-size: 0.9em;
            z-index: 9999;
            opacity: 0;
            transition: opacity 0.3s;
            pointer-events: none;
            white-space: nowrap;
        }}
        
        #cover-toast.visible {{
            opacity: 1;
        }}
    </style>
</head>
<body>
    <div class="container">
        <header>
            <div class="header-main">
                <div class="browse-dir-nav">
                    <button class="browse-dir-btn" id="browse-dir-prev" title="Previous Directory">&#8592;</button>
                    <h1>{dir_name_safe}</h1>
                    <button class="browse-dir-btn" id="browse-dir-next" title="Next Directory">&#8594;</button>
                </div>
                <nav class="breadcrumbs">{breadcrumb_html}</nav>
                <div class="stats">
                    {total_folders} folder{'s' if total_folders != 1 else ''}, 
                    {total_images} image{'s' if total_images != 1 else ''}
                </div>
            </div>
            {slideshow_header_block}
        </header>
        {dir_map_block}
        {photo_map_block}
        
        <div class="gallery-grid">
{grid_html if grid_html.strip() else '            <p style="color: #666; grid-column: 1/-1; text-align: center;">No images or folders found.</p>'}
        </div>
    </div>
    
    <div id="cover-toast"></div>
    
   <!-- Lightbox Modal -->
    <div class="lightbox" id="lightbox">
        <span class="lightbox-close">&times;</span>
        <button class="lightbox-nav prev" id="prev-btn">&#10094;</button>
        <button class="lightbox-nav next" id="next-btn">&#10095;</button>
        
        <!-- Slideshow controls -->
        <div class="slideshow-controls" id="slideshow-controls">
            <span class="slideshow-progress" id="slideshow-progress">1 / 10</span>
            <div class="slideshow-dir-nav">
                <button class="slideshow-dir-btn" id="dir-prev-btn" title="Previous Directory">&#8592;</button>
                <span class="slideshow-dir-name" id="slideshow-dir-name"></span>
                <button class="slideshow-dir-btn" id="dir-next-btn" title="Next Directory">&#8594;</button>
            </div>
            <button class="slideshow-playpause" id="slideshow-playpause" title="Pause">⏸</button>
        </div>
        <div class="slideshow-timer-bar" id="slideshow-timer-bar"></div>
        
        <div class="lightbox-content-wrapper">
            <div class="lightbox-image-container">
                <img id="lightbox-img" src="" alt="">
            </div>
            <div class="lightbox-mapstack" id="lightbox-mapstack"></div>
            <div class="lightbox-infotext" id="lightbox-infotext"></div>
            <div class="lightbox-status" id="lightbox-status"></div>
            <div class="lightbox-help" id="lightbox-help"></div>
            <div class="lightbox-filename" id="lightbox-filename"></div>
        </div>
    </div>

    <!-- Video lightbox -->
    <div class="video-lightbox" id="video-lightbox">
        <span class="video-lightbox-close">&times;</span>
        <video id="video-player" controls autoplay playsinline></video>
    </div>

    <script>
        // HTML escape function for EXIF display
        function escapeHtml(text) {{
            if (!text) return '';
            const div = document.createElement('div');
            div.textContent = text;
            return div.innerHTML;
        }}
        
        const lightbox = document.getElementById('lightbox');
        const lightboxImg = document.getElementById('lightbox-img');
        const lightboxFilename = document.getElementById('lightbox-filename');
        const closeBtn = document.querySelector('.lightbox-close');
        const prevBtn = document.getElementById('prev-btn');
        const nextBtn = document.getElementById('next-btn');
        
       // Slideshow controls
        const slideshowControls = document.getElementById('slideshow-controls');
        const slideshowProgress = document.getElementById('slideshow-progress');
        const slideshowPlaypause = document.getElementById('slideshow-playpause');
        const slideshowTimerBar = document.getElementById('slideshow-timer-bar');
        const dirPrevBtn = document.getElementById('dir-prev-btn');
        const dirNextBtn = document.getElementById('dir-next-btn');
        const slideshowDirName = document.getElementById('slideshow-dir-name');
        
        // Image navigation state
        let imageList = [];
        let currentIndex = 0;
        
        // Slideshow state
        let sequentialImageList = [];
        let randomPool = [];
        let currentMode = null;
        let slideshowIndex = 0;
        let slideshowInterval = null;
        let slideshowPlaying = false;
        let slideshowPaceMs = 4000;  // R cycles 4000 <-> 8000 (Windows parity)
        
       // Sequential traversal state (depth-first)
         let currentDirPath = '';
         let lastSlideshowData = null;  // current slideshow entry, for the
                                        // random-mode dir readout
         let subdirQueue = [];
         let currentSubdirs = [];
         let subdirIndex = 0;

         // Track loaded image src (element .src is absolute; our paths are relative)
         let lastLightboxSrc = '';
         let lastSlideshowSrc = '';

         // Directory navigation (sequential mode)
         let dirNavList = [];
         let currentDirIndex = -1;

         // Open a URL in a new tab via a temp <a> (avoids popup blockers).
         // Single definition for every full-res affordance (2026-12-19 audit:
         // this block was copy-pasted three times).
         function openFullRes(url) {{
             const a = document.createElement('a');
             a.href = url;
             a.target = '_blank';
             a.rel = 'noopener noreferrer';
             a.style.display = 'none';
             document.body.appendChild(a);
             a.click();
             document.body.removeChild(a);
         }}
        
        // Build image list for navigation
        const images = document.querySelectorAll('.gallery-item img[data-full]');
        imageList = Array.from(images).map(img => ({{
            full: img.getAttribute('data-full'),
            fullRes: img.getAttribute('data-full-res'),
            exif: img.getAttribute('data-exif'),
            filename: img.alt || '',
            thumb: img.getAttribute('src') || '',
            // Generation-time tier manifest; null when the attribute is
            // absent (older pages) so mapTiersFor falls back to probing.
            maps: img.hasAttribute('data-maps')
                ? img.getAttribute('data-maps').split(',').filter(Boolean)
                : null
        }}));
        
       {sequential_js_block}
         
         {random_js_block}
         
         {browse_dir_nav_block}
         {map_js_block}
         
         // Set lightbox orientation based on image dimensions
        function setOrientation(width, height) {{
            if (height > width) {{
                lightbox.classList.add('portrait');
                lightbox.classList.remove('landscape');
            }} else {{
                lightbox.classList.add('landscape');
                lightbox.classList.remove('portrait');
            }}
        }}
        
        // Open lightbox with full HD image at specific index
        function openLightbox(index) {{
            if (index < 0 || index >= imageList.length) return;
            
            currentIndex = index;
            const imageData = imageList[currentIndex];
            
            // Clear previous state but keep 'active' off until image loads
            lightbox.classList.remove('active', 'portrait', 'landscape');
            
            // Set default to landscape until orientation is determined
            lightbox.classList.add('landscape');
            
             // Set up image loading (compare against the attribute we set, not the absolute element URL)
             const newSrc = imageData.full;
             if (lastLightboxSrc === newSrc) {{
                 // Image already loaded from cache
                 if (lightboxImg.naturalWidth && lightboxImg.naturalHeight) {{
                     setOrientation(lightboxImg.naturalWidth, lightboxImg.naturalHeight);
                     lightbox.classList.add('active');
                     document.body.style.overflow = 'hidden';
                 }}
             }} else {{
                 // New image, wait for load
                 lightboxImg.onload = function() {{
                     setOrientation(lightboxImg.naturalWidth, lightboxImg.naturalHeight);
                     lightbox.classList.add('active');
                     document.body.style.overflow = 'hidden';
                 }};
                 lastLightboxSrc = newSrc;
                 lightboxImg.src = newSrc;
             }}
            
            // The legacy EXIF panel is retired (owner 2026-12-19): the
            // corner info text (updateInfoText below) is the only EXIF
            // display now; the data-exif attribute still feeds it.

            // Display filename at bottom
            lightboxFilename.textContent = imageData.filename || '';
            updateInfoText(imageData, (index + 1) + ' / ' + imageList.length);
            
            // Set up click handler for full-res if available
            if (imageData.fullRes && imageData.fullRes !== imageData.full) {{
                lightboxImg.style.cursor = 'pointer';
                lightboxImg.onclick = function(e) {{
                    e.stopPropagation();
                    // opening the original is a manual act: pause the show
                    // first (owner 2026-12-19), same ruling as arrows
                    pauseForManualNav();
                    openFullRes(imageData.fullRes);
                }};
                
                // Show hint for full-res click
                lightboxFilename.innerHTML = `${{escapeHtml(imageData.filename || '')}} <span style="color:#4fc3f7;font-size:0.85em;margin-left:8px">(click image for original)</span>`;
            }} else {{
                lightboxImg.style.cursor = 'default';
                lightboxImg.onclick = null;
                lightboxFilename.textContent = imageData.filename || '';
            }}

            updateMapStack(imageData);
        }}
        
        // Navigate to next/previous image
        function showNext() {{
            currentIndex = (currentIndex + 1) % imageList.length;
            openLightbox(currentIndex);
        }}
        
        function showPrev() {{
            currentIndex = (currentIndex - 1 + imageList.length) % imageList.length;
            openLightbox(currentIndex);
        }}
        
    // ========== Slideshow Functions ==========
        
       function findSubdirInTree(tree, path) {{
            if (path === '') return tree;
            const parts = path.split('/').filter(Boolean);
            let current = tree;
            for (const part of parts) {{
                let found = null;
                for (const subdir of current.subdirs || []) {{
                    if (subdir.name === part) {{
                        found = subdir;
                        break;
                    }}
                }}
                if (!found) return null;
                current = found;
            }}
            return current;
        }}
        
       function loadNextDirectory() {{
            while (subdirIndex < currentSubdirs.length) {{
                const subdir = currentSubdirs[subdirIndex];
                subdirIndex++;
                const subPath = (currentDirPath || '') + subdir + '/';
                
                // Find this subdir in the embedded tree using its full path
                const data = findSubdirInTree(dirTreeData, subPath);
                if (!data) continue;
                
                if (data.images.length > 0) {{
                    // Save parent state so we resume its siblings after this dir ends
                    subdirQueue.push({{ dirs: currentSubdirs.slice(), index: subdirIndex, path: currentDirPath }});
                    currentDirPath = subPath;
                    sequentialImageList = data.images;
                    slideshowIndex = 0;
                    currentSubdirs = (data.subdirs || []).map(s => s.name);
                    subdirIndex = 0;
                    
                    console.log('Entered dir:', subPath, 'with', sequentialImageList.length, 'images');
                    openSlideshowImage(slideshowIndex);
                    return true;
                }} else if (data.subdirs && data.subdirs.length > 0) {{
                    // Directory has no images but has children - recurse into children
                    const saved = {{ dirs: currentSubdirs, index: subdirIndex, path: currentDirPath }};
                    currentDirPath = subPath;
                    currentSubdirs = (data.subdirs || []).map(s => s.name);
                    subdirIndex = 0;
                    
                    console.log('Recurse into:', subPath, 'no direct images');
                    if (loadNextDirectory()) return true;
                    // Recursion exhausted this branch - restore and try next sibling
                    currentSubdirs = saved.dirs;
                    subdirIndex = saved.index;
                    currentDirPath = saved.path;
                }}
            }}
            
            if (subdirQueue.length > 0) {{
                const parentState = subdirQueue.pop();
                currentSubdirs = parentState.dirs;
                subdirIndex = parentState.index;
                currentDirPath = parentState.path;
                
                return loadNextDirectory();
            }}
            
            console.log('No more directories to traverse');
            return false;
        }}
        
      function startSlideshow(mode) {{
             if (mode === 'sequential') {{
                 currentMode = 'sequential';
                 slideshowIndex = 0;
                 
                 currentDirPath = '';
                 subdirQueue = [];
                 subdirIndex = 0;
                 
                 // Use the embedded recursive pool (all images)
                 if (sequentialImageList.length === 0) {{
                     alert('No images available for slideshow.');
                     return;
                 }}
                 
                 console.log('Sequential slideshow starting with', sequentialImageList.length, 'images');
                 
                 // Build directory navigation list
                 buildDirNavList();
                 
             }} else if (mode === 'random') {{
                if (randomPool.length === 0) {{
                    alert('No images available for random slideshow.');
                    return;
                }}
                currentMode = 'random';
                // Shuffle a copy into a chain, then walk it in order
                // (slideshowNext / prev / next all step +-1). Picking a
                // random start index into the unshuffled pool walked
                // album-by-album in collection order instead - every
                // album's photos in a row (owner report 2026-12-22).
                randomPool = randomPool.slice();
                for (let i = randomPool.length - 1; i > 0; i--) {{
                    const j = Math.floor(Math.random() * (i + 1));
                    [randomPool[i], randomPool[j]] = [randomPool[j], randomPool[i]];
                }}
                slideshowIndex = 0;
            }} else {{
                alert('Invalid slideshow mode.');
                return;
            }}
            
            slideshowPlaying = true;
            lightbox.classList.add('slideshow-active');
            updateSlideshowPlayPauseIcon();
            openSlideshowImage(slideshowIndex);
            startSlideshowTimer();
            updateDirNavDisplay();
        }}
        
        function stopSlideshow() {{
            slideshowPlaying = false;
            lightbox.classList.remove('slideshow-active');
            stopSlideshowTimer();
            slideshowControls.style.display = 'none';
        }}
        
        function buildDirNavList() {{
            dirNavList = [];
            currentDirIndex = -1;
            
            // Walk the embedded directory tree (DFS) collecting dirs with images
            function walk(node, path) {{
                if (!node) return;
                if (node.images && node.images.length > 0) {{
                    dirNavList.push({{ path: path, name: node.name || path.split('/').filter(Boolean).pop() || '.', imageCount: node.images.length }});
                }}
                for (const subdir of node.subdirs || []) {{
                    walk(subdir, path + subdir.name + '/');
                }}
            }}
            if (typeof dirTreeData !== 'undefined') walk(dirTreeData, '');
            
            // Find current directory index
            if (currentDirPath && dirNavList.length > 0) {{
                for (let i = 0; i < dirNavList.length; i++) {{
                    if (dirNavList[i].path === currentDirPath) {{
                        currentDirIndex = i;
                        break;
                    }}
                }}
            }}
            
            updateDirNavDisplay();
        }}
        
        function slideshowDirData(path) {{
            if (typeof dirTreeData === 'undefined') return null;
            return findSubdirInTree(dirTreeData, path);
        }}
        
        function updateDirNavDisplay() {{
            if (currentMode !== 'sequential') {{
                // random spans the whole tree, so sequential's dir nav does
                // not apply - but the control bar still showed nothing at
                // all. Owner 2026-12-19: show where the current photo lives.
                // Dir = dirname of the photo path; fullRes is the photo
                // itself, while full may point at a .thumbs LR.
                const parts = ((lastSlideshowData &&
                    (lastSlideshowData.fullRes || lastSlideshowData.full))
                    || '').split('/');
                parts.pop();
                slideshowDirName.textContent = parts.join('/') || '.';
                dirPrevBtn.style.display = 'none';
                dirNextBtn.style.display = 'none';
                return;
            }}
            
            dirPrevBtn.style.display = '';
            dirNextBtn.style.display = '';
            
            if (dirNavList.length === 0) {{
                slideshowDirName.textContent = '';
                dirPrevBtn.classList.add('disabled');
                dirNextBtn.classList.add('disabled');
                return;
            }}
            
            if (currentDirIndex >= 0 && currentDirIndex < dirNavList.length) {{
                slideshowDirName.textContent = dirNavList[currentDirIndex].name || '.';
            }} else {{
                slideshowDirName.textContent = '';
            }}
            
            dirPrevBtn.classList.toggle('disabled', currentDirIndex <= 0);
            dirNextBtn.classList.toggle('disabled', currentDirIndex >= dirNavList.length - 1);
        }}
        
        function dirNavPrev() {{
            if (currentDirIndex <= 0 || dirNavList.length === 0) return;
            
            const targetIndex = currentDirIndex - 1;
            const targetDir = dirNavList[targetIndex];
            currentDirIndex = targetIndex;
            updateDirNavDisplay();
            
            // Navigate to the target directory
            currentDirPath = targetDir.path;
            subdirQueue = [];
            subdirIndex = 0;
            
            const data = slideshowDirData(targetDir.path);
            if (data && data.images && data.images.length > 0) {{
                sequentialImageList = data.images;
                slideshowIndex = data.images.length - 1;
                currentSubdirs = (data.subdirs || []).map(s => s.name);
                openSlideshowImage(slideshowIndex);
                resetSlideshowTimer();
                return;
            }}
            
            // Fallback: use recursive pool for this directory
            if (typeof sequentialRecursivePoolData !== 'undefined' && sequentialRecursivePoolData.length > 0) {{
                sequentialImageList = sequentialRecursivePoolData;
                slideshowIndex = 0;
                openSlideshowImage(slideshowIndex);
                resetSlideshowTimer();
            }}
        }}
        
        function dirNavNext() {{
            if (currentDirIndex >= dirNavList.length - 1 || dirNavList.length === 0) return;
            
            const targetIndex = currentDirIndex + 1;
            const targetDir = dirNavList[targetIndex];
            currentDirIndex = targetIndex;
            updateDirNavDisplay();
            
            // Navigate to the target directory
            currentDirPath = targetDir.path;
            subdirQueue = [];
            subdirIndex = 0;
            
            const data = slideshowDirData(targetDir.path);
            if (data && data.images && data.images.length > 0) {{
                sequentialImageList = data.images;
                slideshowIndex = 0;
                currentSubdirs = (data.subdirs || []).map(s => s.name);
                openSlideshowImage(slideshowIndex);
                resetSlideshowTimer();
                return;
            }}
            
            // Fallback: use recursive pool for this directory
            if (typeof sequentialRecursivePoolData !== 'undefined' && sequentialRecursivePoolData.length > 0) {{
                sequentialImageList = sequentialRecursivePoolData;
                slideshowIndex = 0;
                openSlideshowImage(slideshowIndex);
                resetSlideshowTimer();
            }}
        }}
        
        // Frame chrome shared by both slideshow display paths (the cache-hit
        // and preloaded branches were ~25 near-identical lines each -
        // 2026-12-19 audit). natW/natH let the preload path pass the
        // temp image's dimensions before lightboxImg has decoded.
        function showSlideshowFrame(imageData, natW, natH) {{
            setOrientation(natW || lightboxImg.naturalWidth,
                           natH || lightboxImg.naturalHeight);
            updateSlideshowProgress();
            lightboxFilename.textContent = imageData.filename || '';
            updateMapStack(imageData);
            updateInfoText(imageData, (slideshowIndex + 1) + ' / ' +
                (currentMode === 'sequential' ? sequentialImageList.length : randomPool.length));
            lightboxImg.removeAttribute('data-orientation');
            const hasFullRes = imageData.fullRes && imageData.fullRes !== imageData.full;
            if (hasFullRes) {{
                lightboxImg.style.cursor = 'pointer';
                lightboxFilename.innerHTML = `${{escapeHtml(imageData.filename || '')}} <span style="color:#4fc3f7;font-size:0.85em;margin-left:8px">(click image for original)</span>`;
                lightboxImg.onclick = function(e) {{
                    e.stopPropagation();
                    // opening the original is a manual act: pause the show
                    // first (owner 2026-12-19), same ruling as arrows
                    pauseForManualNav();
                    openFullRes(imageData.fullRes);
                }};
            }} else {{
                lightboxImg.style.cursor = 'default';
                lightboxImg.onclick = null;
                lightboxFilename.textContent = imageData.filename || '';
            }}
        }}

        function openSlideshowImage(index) {{
            if (index < 0 || index >= (currentMode === 'sequential' ? sequentialImageList.length : randomPool.length)) return;

            slideshowIndex = index;
            const imageData = currentMode === 'sequential' ? sequentialImageList[index] : randomPool[index];
            lastSlideshowData = imageData;
            // every step re-runs the control-bar readout: in random mode the
            // dir name follows the photo on screen (sequential recomputes
            // the same values, so this is inert there)
            updateDirNavDisplay();

            lightbox.classList.add('active', 'slideshow-active');
            lightbox.classList.remove('portrait');
            lightbox.classList.add('landscape');
            slideshowControls.style.display = 'flex';
            document.body.style.overflow = 'hidden';

            const newSrc = imageData.full;
            if (lastSlideshowSrc === newSrc && lightboxImg.naturalWidth) {{
                showSlideshowFrame(imageData);
                return;
            }}

            const tempImg = new Image();
            tempImg.onload = function() {{
                lightboxImg.src = newSrc;
                lastSlideshowSrc = newSrc;
                showSlideshowFrame(imageData, tempImg.naturalWidth, tempImg.naturalHeight);
            }};
            tempImg.onerror = function() {{
                console.error('Failed to preload slideshow image:', newSrc);
                lightboxImg.src = newSrc;
                lastSlideshowSrc = newSrc;
                lightboxFilename.textContent = (imageData.filename || '') + ' [failed to load]';
                updateMapStack(imageData);
            }};
            tempImg.src = newSrc;
        }}
        
        async function slideshowNext() {{
            if (currentMode === 'sequential') {{
                if (slideshowIndex < sequentialImageList.length - 1) {{
                    slideshowIndex = slideshowIndex + 1;
                    openSlideshowImage(slideshowIndex);
                }} else {{
                    const loaded = await loadNextDirectory();
                    if (!loaded) {{
                        slideshowPlaying = false;
                        lightbox.classList.remove('slideshow-active');
                        stopSlideshowTimer();
                        slideshowControls.style.display = 'none';
                        alert('End of slideshow');
                        closeLightbox();
                    }}
                }}
            }} else {{
                // Parity with photoshow --random: play walks the shuffled
                // chain in order, so LEFT is always the previously viewed
                // slide (owner report 2026-12-19). The redraw here made the
                // play order diverge from chain order and broke backup.
                slideshowIndex = (slideshowIndex + 1) % randomPool.length;
                openSlideshowImage(slideshowIndex);
            }}
            resetSlideshowTimer();
        }}
        
        function toggleSlideshowPlayPause() {{
            slideshowPlaying = !slideshowPlaying;
            updateSlideshowPlayPauseIcon();
            if (slideshowPlaying) {{
                startSlideshowTimer();
            }} else {{
                stopSlideshowTimer();
            }}
        }}
        
        function updateSlideshowPlayPauseIcon() {{
            slideshowPlaypause.textContent = slideshowPlaying ? '⏸' : '▶';
            slideshowPlaypause.title = slideshowPlaying ? 'Pause' : 'Play';
        }}
        
       function updateSlideshowProgress() {{
            const total = currentMode === 'sequential' ? sequentialImageList.length : randomPool.length;
            slideshowProgress.textContent = `${{slideshowIndex + 1}} / ${{total}}`;
        }}
        
        function startSlideshowTimer() {{
            // Always recreate, never inherit: a still-running interval
            // carries elapsed close to pace from the previous session,
            // and inheriting that phase would fire the next slide right
            // away after a fresh start. stopSlideshowTimer also zeroes
            // the progress bar.
            stopSlideshowTimer();

            let elapsed = 0;
            const step = 50;  // Update every 50ms
            
            slideshowInterval = setInterval(() => {{
                elapsed += step;
                const progress = Math.min((elapsed / slideshowPaceMs) * 100, 100);
                slideshowTimerBar.style.width = progress + '%';
                
                if (elapsed >= slideshowPaceMs && slideshowPlaying) {{
                    slideshowNext();
                    elapsed = 0;
                }}
            }}, step);
        }}
        
        function stopSlideshowTimer() {{
            if (slideshowInterval) {{
                clearInterval(slideshowInterval);
                slideshowInterval = null;
            }}
            slideshowTimerBar.style.width = '0%';
        }}
        
        function resetSlideshowTimer() {{
            stopSlideshowTimer();
            if (slideshowPlaying) {{
                startSlideshowTimer();
            }}
        }}
        
        function pauseForManualNav() {{
            // Viewer parity (photoshow RIGHT/LEFT): manual navigation
            // pauses the show; space or the play button resumes it.
            if (slideshowPlaying) {{
                slideshowPlaying = false;
                updateSlideshowPlayPauseIcon();
                stopSlideshowTimer();
            }}
        }}

        // Click on thumbnails to open lightbox
        images.forEach((img, index) => {{
            img.addEventListener('click', (e) => {{
                e.preventDefault();
                e.stopPropagation();
                if (e.altKey) {{
                    console.log('Gallery path:', img.getAttribute('data-gallery-path'));
                    return;
                }}
                openLightbox(index);
            }});
        }});

        // Video lightbox
        const videoLightbox = document.getElementById('video-lightbox');
        const videoPlayer = document.getElementById('video-player');
        const videoCloseBtn = document.querySelector('.video-lightbox-close');

        function openVideoLightbox(src) {{
            videoPlayer.src = src;
            videoLightbox.classList.add('active');
            document.body.style.overflow = 'hidden';
            videoPlayer.play().catch(() => {{}});
        }}

        function closeVideoLightbox() {{
            videoLightbox.classList.remove('active');
            videoPlayer.pause();
            videoPlayer.removeAttribute('src');
            videoPlayer.load();
            document.body.style.overflow = '';
        }}

        // Click on video posters to open the video lightbox
        document.querySelectorAll('.gallery-item img[data-video]').forEach(img => {{
            img.addEventListener('click', (e) => {{
                e.preventDefault();
                e.stopPropagation();
                openVideoLightbox(img.getAttribute('data-video'));
            }});
        }});

        videoCloseBtn.addEventListener('click', (e) => {{
            e.stopPropagation();
            closeVideoLightbox();
        }});

        videoLightbox.addEventListener('click', (e) => {{
            if (e.target === videoLightbox) closeVideoLightbox();
        }});

        document.addEventListener('keydown', (e) => {{
            if (e.key === 'Escape' && videoLightbox.classList.contains('active')) {{
                closeVideoLightbox();
            }}
        }});

     // Navigation buttons
        prevBtn.addEventListener('click', (e) => {{
            e.stopPropagation();
            if (lightbox.classList.contains('slideshow-active')) {{
                const total = currentMode === 'sequential' ? sequentialImageList.length : randomPool.length;
                slideshowIndex = (slideshowIndex - 1 + total) % total;
                openSlideshowImage(slideshowIndex);
                pauseForManualNav();
            }} else {{
                showPrev();
            }}
        }});
        
        nextBtn.addEventListener('click', (e) => {{
            e.stopPropagation();
            if (lightbox.classList.contains('slideshow-active')) {{
                pauseForManualNav();
                if (currentMode === 'sequential') {{
                    slideshowNext();
                }} else {{
                    // random: walk the shuffled chain, never redraw
                    slideshowIndex = (slideshowIndex + 1) % randomPool.length;
                    openSlideshowImage(slideshowIndex);
                }}
            }} else {{
                showNext();
            }}
        }});
        
       // Slideshow play/pause button
        slideshowPlaypause.addEventListener('click', (e) => {{
            e.stopPropagation();
            toggleSlideshowPlayPause();
        }});
        
        // Directory navigation buttons (sequential mode only)
        dirPrevBtn.addEventListener('click', (e) => {{
            e.stopPropagation();
            if (currentMode === 'sequential') {{
                dirNavPrev();
            }}
        }});
        
      dirNextBtn.addEventListener('click', (e) => {{
            e.stopPropagation();
            if (currentMode === 'sequential') {{
                dirNavNext();
            }}
        }});
        
        // Close lightbox
        function closeLightbox() {{
            stopSlideshow();
            lightbox.classList.remove('active');
            lightbox.classList.remove('portrait');
            lightbox.classList.remove('landscape');
            document.body.style.overflow = '';
            hideMapStack();
            helpOpen = false;
            helpEl.style.display = 'none';
            infoTextEl.innerHTML = '';
            lastInfoData = null;
            setTimeout(() => {{
                lightboxImg.src = '';
                lastLightboxSrc = '';
                lastSlideshowSrc = '';
            }}, 200);
        }}
        
        closeBtn.addEventListener('click', closeLightbox);
        
        lightbox.addEventListener('click', (e) => {{
            // Don't advance if clicking on controls, buttons, or image itself
            const isControlClick = e.target.closest('.slideshow-controls') || 
                                   e.target.closest('.lightbox-nav') ||
                                   e.target.closest('.lightbox-close') ||
                                   e.target.tagName === 'IMG';
            
            if (isControlClick) return;
            
            if (e.target === lightbox || e.target.classList.contains('lightbox-image-container')) {{
                if (lightbox.classList.contains('slideshow-active')) {{
                    // In slideshow mode, clicking advances to next image
                    slideshowNext();
                }} else {{
                    closeLightbox();
                }}
            }}
        }});

    // Keyboard navigation
        document.addEventListener('keydown', (e) => {{
            if (!lightbox.classList.contains('active')) return;
            
            switch(e.key) {{
                case 'Escape':
                    if (helpOpen) toggleHelp();
                    else closeLightbox();
                    break;
                case 't': case 'T':
                    toggleInfoText();
                    break;
                case 'x': case 'X':
                    toggleExif();
                    break;
                case 'm': case 'M':
                    toggleMapTiles();
                    break;
                case 'r': case 'R':
                    cyclePace();
                    break;
                case 'g': case 'G':
                    openGpsMap();
                    break;
                case '?': case 'h': case 'H':
                    toggleHelp();
                    break;
                case 'ArrowLeft':
                    if (lightbox.classList.contains('slideshow-active')) {{
                        const total = currentMode === 'sequential' ? sequentialImageList.length : randomPool.length;
                        slideshowIndex = (slideshowIndex - 1 + total) % total;
                        openSlideshowImage(slideshowIndex);
                        pauseForManualNav();
                    }} else {{
                        showPrev();
                    }}
                    break;
                case 'ArrowRight':
                    if (lightbox.classList.contains('slideshow-active')) {{
                        pauseForManualNav();
                        if (currentMode === 'sequential') {{
                            slideshowNext();
                        }} else {{
                            // random: walk the shuffled chain, never redraw
                            slideshowIndex = (slideshowIndex + 1) % randomPool.length;
                            openSlideshowImage(slideshowIndex);
                        }}
                    }} else {{
                        showNext();
                    }}
                    break;
                case ' ':
                    if (lightbox.classList.contains('slideshow-active')) {{
                        e.preventDefault();
                        toggleSlideshowPlayPause();
                    }}
                    break;
            }}
        }});
    </script>
</body>
</html>'''
    
    # Write HTML file
    html_path = os.path.join(output_dir, 'index.html')
    try:
        with open(html_path, 'w', encoding='utf-8') as f:
            f.write(html_content)
        return True
    except IOError as e:
        print(f"  [ERROR] Failed to write {html_path}: {e}")
        return False


def process_directory(directory, output_dir, root_path, thumb_size, force, random_depth=None, enable_slideshow=False, enable_random=False, browse_prev='', browse_next=''):
    """Process a single directory and generate its index.html."""
    # Same rule as generate_html: page exists iff content exists here or below
    if not has_gallery_content(directory):
        return 0
    
    print(f"  Processing: {os.path.relpath(directory, root_path) or 'root'}")
    
    success = 0
    if generate_html(directory, output_dir, root_path, thumb_size, force=force, random_depth=random_depth, enable_slideshow=enable_slideshow, enable_random=enable_random, browse_prev=browse_prev, browse_next=browse_next):
        success += 1
    
    return success


def calculate_metrics(root_path, output_root):
    """Calculate gallery metrics."""
    metrics = {}
    
    # Total size of all index.html files
    html_files = 0
    html_size = 0
    for dirpath, _, filenames in os.walk(output_root):
        if any(d in EXCLUDED_DIRS for d in dirpath.split(os.sep)):
            continue
        for f in filenames:
            if f == 'index.html':
                try:
                    html_size += os.path.getsize(os.path.join(dirpath, f))
                    html_files += 1
                except OSError:
                    pass
    metrics['html_count'] = html_files
    metrics['html_size'] = html_size
    
    # Total size of original photos (image extensions only — counting non-photos
    # here would also double-count images that the loop adds individually)
    photo_size = 0
    metrics['photo_count'] = 0
    for dirpath, _, filenames in os.walk(root_path):
        if any(d in EXCLUDED_DIRS for d in dirpath.split(os.sep)):
            continue
        for f in filenames:
            if Path(f).suffix.lower() in IMAGE_EXTENSIONS:
                metrics['photo_count'] += 1
                try:
                    photo_size += os.path.getsize(os.path.join(dirpath, f))
                except OSError:
                    pass
    metrics['photo_size'] = photo_size
    
    # Derived-asset sizes in .thumbs/. .thumbs/ holds more than thumbs since
    # the layout move (LRs, covers, migrated captions, location maps), so
    # count by name. One walk for both classes (2026-12-19 audit: the two
    # copies were identical but for the suffix).
    thumb_size = 0
    thumb_count = 0
    lr_size = 0
    lr_count = 0
    for dirpath, _, filenames in os.walk(root_path):
        if '.thumbs' not in dirpath.split(os.sep):
            continue
        for f in filenames:
            if not (f.endswith('_thumb.jpg') or f.endswith('_LR.jpg')):
                continue
            try:
                size = os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                continue
            if f.endswith('_thumb.jpg'):
                thumb_size += size
                thumb_count += 1
            else:
                lr_size += size
                lr_count += 1
    metrics['thumb_count'] = thumb_count
    metrics['thumb_size'] = thumb_size
    metrics['lr_count'] = lr_count
    metrics['lr_size'] = lr_size
    
    return metrics


def print_metrics(metrics):
    """Print formatted metrics summary."""
    print("\n" + "=" * 50)
    print("GALLERY METRICS")
    print("=" * 50)
    print(f"Original Photos:   {metrics['photo_count']:6,} files  ({format_size(metrics['photo_size'])})")
    print(f"Thumbnails:        {metrics['thumb_count']:6,} files  ({format_size(metrics['thumb_size'])})")
    print(f"LR Images:         {metrics['lr_count']:6,} files  ({format_size(metrics['lr_size'])})")
    print(f"Index HTML Files:  {metrics['html_count']:6,} files  ({format_size(metrics['html_size'])})")
    print("-" * 50)
    total_generated = metrics['thumb_size'] + metrics['lr_size'] + metrics['html_size']
    print(f"Total Generated:   {format_size(total_generated)}")
    if metrics['photo_size'] > 0:
        ratio = (total_generated / metrics['photo_size']) * 100
        print(f"Overhead:          {ratio:.1f}% of original photos")
    print("=" * 50)


# ---------------------------------------------------------------------------
# Location snapshots (--maps): OSM tile maps for GPS photos. Owner ruling
# 2026-12-17 (3-box spec, superseding the original two-snapshot design):
# every photo with a GPS fix gets three square snapshots -
# <key>_map_near.jpg / _map_mid.jpg / _map_far.jpg - written into the
# directory's .thumbs/, drawn by the fullscreen viewers as a lower-left
# stack (near over mid over far) or, for width-limited photos, as a
# bottom band beside the text.
# ---------------------------------------------------------------------------

OSM_TILE_URL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
# OSM tile usage policy wants an identifiable user agent; the public repo URL
# is the contact. No personal data anywhere in this file.
OSM_USER_AGENT = 'simpleGraphy-gallery-generator/1.0 (https://github.com/wxqmerge/simpleGraphy)'
OSM_ATTRIBUTION = '\u00a9 OpenStreetMap contributors'
OSM_MAX_ZOOM = 19


def gps_decimal(ifd):
    """(lat, lon) in decimal degrees from a GPS IFD, or None. Mirror of
    photoshow.gps_decimal - keep the two in sync. Values are (deg, min, sec)
    rationals, refs N/S and E/W; a 0,0 pair is a fix the camera never got,
    so it counts as no data."""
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
    """A GPS hemisphere letter as a clean 'N'/'S'/'E'/'W' (mirror of
    photoshow._ref): some decode paths hand the value over as bytes, and
    str(b'S') is "b'S'", which would never match - flipping the sign of the
    wrong hemisphere."""
    v = ifd.get(tag, default)
    if isinstance(v, bytes):
        v = v.decode('ascii', 'replace')
    return str(v).strip().upper()


def _dms(v):
    """(deg, min, sec) -> decimal degrees, or None (mirror of photoshow._dms)."""
    try:
        d, m, s = (float(x) for x in v)
    except (TypeError, ValueError):
        return None
    return d + m / 60.0 + s / 3600.0


def _gps_ifd(im):
    """The GPS sub-IFD, or the legacy flat-dict equivalent on Pillow versions
    without Exif.get_ifd (that arrived in 8.3.0 - the gallery box runs
    9.0.1, where the first path is the live one). Mirror of photoshow._gps_ifd."""
    try:
        return im.getexif().get_ifd(0x8825)
    except Exception:
        try:
            return (im._getexif() or {}).get(34853) or {}
        except Exception:
            return {}


def _exif_sub_ifd(im):
    """The EXIF sub-IFD (tag 34665 / 0x8769): where iPhone and camera files
    keep the capture tags (shutter, aperture, ISO, focal length). Same shape
    and fallback as _gps_ifd for Pillow versions without get_ifd."""
    try:
        return im.getexif().get_ifd(0x8769)
    except Exception:
        try:
            return (im._getexif() or {}).get(34665) or {}
        except Exception:
            return {}


def gps_coords(path):
    """(lat, lon) for a photo, or None (mirror of photoshow.gps_coords)."""
    try:
        with Image.open(path) as im:
            return gps_decimal(_gps_ifd(im))
    except Exception:
        return None


def default_tile_cache():
    """Per-user OSM tile cache directory: %LOCALAPPDATA%\\simpleGraphy\\osm-tiles
    on Windows, ~/.cache/simpleGraphy/osm-tiles elsewhere."""
    if os.name == 'nt':
        base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
        return os.path.join(base, 'simpleGraphy', 'osm-tiles')
    return os.path.join(os.path.expanduser('~'), '.cache', 'simpleGraphy', 'osm-tiles')


def lonlat_to_tile_pixel(lon, lat, zoom):
    """Float (x, y) in global pixel space at this zoom (Web Mercator, 256px
    tiles): the pixel the snapshot centre must land on."""
    n = 256.0 * (2 ** zoom)
    x = (lon + 180.0) / 360.0 * n
    lat_rad = math.radians(lat)
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def fetch_tile(zoom, tx, ty, cache_dir, delay, tile_dir=None):
    """One OSM tile as an RGB image, or None when it could not be fetched.
    Cache-first; two attempts per tile; --map-delay sleeps only after real
    fetches (cache hits are free) - the bulk-run politeness knob.
    tile_dir (--tile-dir) switches to local-only mode: <tile_dir>/<z>/<x>/
    <y>.png, never any network - a missing or corrupt tile returns None."""
    if tile_dir:
        local_path = Path(tile_dir) / str(zoom) / str(tx) / f'{ty}.png'
        if local_path.is_file():
            try:
                with Image.open(local_path) as im:
                    return im.convert('RGB').copy()
            except Exception:
                pass  # corrupt local tile: counts as unavailable, no refetch
        return None
    cache_path = Path(cache_dir) / f'{zoom}_{tx}_{ty}.png'
    if cache_path.is_file():
        try:
            with Image.open(cache_path) as im:
                return im.convert('RGB').copy()
        except Exception:
            pass  # corrupt or partial cache entry: fall through and refetch
    url = OSM_TILE_URL.format(z=zoom, x=tx, y=ty)
    data = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': OSM_USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            break
        except Exception:
            if attempt == 1:
                return None
    if delay > 0:
        time.sleep(delay)
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(data)
    except OSError:
        pass  # the cache is an optimization, never a requirement
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.convert('RGB').copy()
    except Exception:
        return None


def zoom_for_width(lat, width_m, size):
    """Zoom level whose `size`-px box spans ~`width_m` metres of ground at
    `lat`. Web Mercator: metres per world pixel = 156543.034*cos(lat)/2**z,
    so z = log2(size * 156543.034 * cos(lat) / width_m), rounded to the
    nearest integer and clamped to 0-OSM_MAX_ZOOM. OSM runs out at z19, so
    e.g. '300 ft' lands ~380 ft at Avignon latitudes, wider near the
    equator, narrower up north - the honest Mercator answer."""
    mpp = size * 156543.034 * math.cos(math.radians(lat)) / width_m
    return max(0, min(OSM_MAX_ZOOM, int(round(math.log2(mpp)))))


def render_map(lat, lon, zoom, size, cache_dir, delay, tile_dir=None):
    """One square OSM snapshot centred on (lat, lon): tiles, red-dot/white-ring
    centre marker, attribution band burned in (OSM requirement). Returns
    (image, missing_tiles); image is None when any tile was unavailable - a
    holey map is not saved, the next run retries and the cache makes the
    retry cheap."""
    n = 2 ** zoom
    px, py = lonlat_to_tile_pixel(lon, lat, zoom)
    cx, cy = px / 256.0, py / 256.0      # lonlat_to_tile_pixel is pixel-space;
                                         # half/span/paste below are tile units
    half = size / 2.0 / 256.0            # half-span in tile units
    x0, y0 = cx - half, cy - half        # top-left corner in tile units
    tx0, ty0 = int(math.floor(x0)), int(math.floor(y0))
    span = int(math.ceil(size / 256.0)) + 1
    img = Image.new('RGB', (size, size), (180, 180, 180))
    missing = 0
    for i in range(span):
        for j in range(span):
            tx, ty = tx0 + i, ty0 + j
            wx = tx % n                       # the world repeats in x ...
            wy = max(0, min(n - 1, ty))       # ... and clamps at the poles in y
            tile = fetch_tile(zoom, wx, wy, cache_dir, delay, tile_dir)
            if tile is None:
                missing += 1
                continue
            # paste offsets keep every tile on the 256px grid; Pillow clips
            # whatever falls off the canvas
            img.paste(tile, (int(round((tx - x0) * 256)), int(round((ty - y0) * 256))))
    if missing:
        return None, missing
    # Contamination guard: a real map is never a flat single-colour field.
    # If the tile source serves placeholders (solid-colour PNGs with HTTP
    # 200), snapshots would render "successfully" and look fine in counts -
    # refuse the flat result instead of baking hundreds of blank boxes.
    if max(ImageStat.Stat(img).stddev) < 3.0:
        return None, 0
    draw = ImageDraw.Draw(img)
    c = size // 2
    r_out = max(6, size // 54)   # ~10px at the 540 default
    r_in = max(3, size // 90)    # ~6px
    draw.ellipse((c - r_out, c - r_out, c + r_out, c + r_out), fill=(255, 255, 255))
    draw.ellipse((c - r_in, c - r_in, c + r_in, c + r_in), fill=(220, 20, 20))
    band_h = max(14, size // 38)
    band = Image.new('RGBA', (size, band_h), (0, 0, 0, 150))
    img.paste(band, (0, size - band_h), band)
    try:
        font = ImageFont.load_default()
        draw.text((5, size - band_h + 2), OSM_ATTRIBUTION, fill=(255, 255, 255), font=font)
    except Exception:
        pass  # the band is burned in regardless; the text is best effort
    return img, 0


def render_dir_map(points, size, cache_dir, delay, tile_dir=None, numbered=True):
    """Overview map for one directory level: one dot per point (points =
    [(name, lat, lon), ...] in display order), framed to the points'
    bounding box. Returns (image, missing_tiles, positions); image is
    None when any tile was unavailable or the bbox is degenerate - same
    no-holey-map rule as render_map. positions = [(fx, fy), ...] in the
    same order (fractions of the image, for clickable overlay markers);
    with numbered=True each dot also gets its 1-based index drawn on it
    (subdir maps, few dots) - photo maps leave numbers off (many dots).
    """
    if len(points) < 2:
        return None, 0, []
    lats = [p[1] for p in points]
    lons = [p[2] for p in points]
    if min(lats) == max(lats) and min(lons) == max(lons):
        return None, 0, []
    mid_lat = (min(lats) + max(lats)) / 2.0
    # Zoom so the bbox fits the box in Mercator pixel terms (ground-width
    # alone underestimates height at high latitudes, where Mercator
    # stretches). Start high and drop until both spans fit with margin.
    zoom = OSM_MAX_ZOOM
    while zoom > 0:
        x0p, y0p = lonlat_to_tile_pixel(min(lons), max(lats), zoom)
        x1p, y1p = lonlat_to_tile_pixel(max(lons), min(lats), zoom)
        if x1p - x0p <= size * 0.85 and y1p - y0p <= size * 0.85:
            break
        zoom -= 1
    centre_lat = mid_lat
    centre_lon = (min(lons) + max(lons)) / 2.0
    px, py = lonlat_to_tile_pixel(centre_lon, centre_lat, zoom)
    cx, cy = px / 256.0, py / 256.0
    half = size / 2.0 / 256.0
    x0, y0 = cx - half, cy - half
    tx0, ty0 = int(math.floor(x0)), int(math.floor(y0))
    span = int(math.ceil(size / 256.0)) + 1
    img = Image.new('RGB', (size, size), (180, 180, 180))
    missing = 0
    n = 2 ** zoom
    for i in range(span):
        for j in range(span):
            tx, ty = tx0 + i, ty0 + j
            tile = fetch_tile(zoom, tx % n, max(0, min(n - 1, ty)), cache_dir, delay, tile_dir)
            if tile is None:
                missing += 1
                continue
            img.paste(tile, (int(round((tx - x0) * 256)), int(round((ty - y0) * 256))))
    if missing:
        return None, missing, []
    if max(ImageStat.Stat(img).stddev) < 3.0:
        return None, 0, []
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default()
    except Exception:
        font = None
    positions = []
    for idx, (_name, lat, lon) in enumerate(points, 1):
        px, py = lonlat_to_tile_pixel(lon, lat, zoom)
        dx = int(round((px / 256.0 - x0) * 256))
        dy = int(round((py / 256.0 - y0) * 256))
        positions.append((dx / size, dy / size))
        r_out = max(10, size // 36)
        r_in = max(6, size // 54)
        draw.ellipse((dx - r_out, dy - r_out, dx + r_out, dy + r_out), fill=(255, 255, 255))
        draw.ellipse((dx - r_in, dy - r_in, dx + r_in, dy + r_in), fill=(220, 20, 20))
        if numbered and font is not None:
            label = str(idx)
            try:
                tw = draw.textlength(label, font=font)
            except Exception:
                tw = 8
            draw.text((dx - tw / 2, dy - r_out - 12), label, fill=(0, 0, 0), font=font)
    band_h = max(14, size // 38)
    band = Image.new('RGBA', (size, band_h), (0, 0, 0, 150))
    img.paste(band, (0, size - band_h), band)
    try:
        draw.text((5, size - band_h + 2), OSM_ATTRIBUTION, fill=(255, 255, 255), font=font)
    except Exception:
        pass
    return img, 0, positions


def generate_maps_for_dir(dir_path, force, map_size, width_near, width_mid, width_far, delay, cache_dir, tile_dir=None, thumbs_dir=None):
    """Snapshot every GPS photo directly in dir_path. Returns counts:
    made / uptodate / no_gps / failed.

    thumbs_dir overrides where the maps land: photos are always read from
    dir_path, but with --output-root the derived assets belong to the
    OUTPUT tree (in place they would sit beside the source photos while
    every page resolves its assets relative to the output directory).
    Default: in place, beside the photos."""
    counts = {'made': 0, 'uptodate': 0, 'no_gps': 0, 'failed': 0}
    thumbs_dir = Path(thumbs_dir) if thumbs_dir else Path(dir_path) / '.thumbs'
    # Process-local cache of composed maps by (lat, lon, zoom, size):
    # burst photos at one location would otherwise re-paste the same
    # tiles and re-encode the same JPEG per photo. Only successful
    # renders are cached (missing/flat tiers must retry next run); the
    # tile set cannot change mid-process, so no invalidation is needed.
    # Bounded: a big album must not hold hundreds of 540px images.
    map_cache = {}
    for img_path in get_image_files(dir_path):
        coords = gps_coords(img_path)
        if coords is None:
            counts['no_gps'] += 1
            continue
        lat, lon = coords
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            counts['no_gps'] += 1
            continue
        key = asset_key(os.path.basename(img_path))
        # latitude-aware zoom per tier (owner ruling 2026-12-17): each box
        # is calibrated to a ground width at THIS photo's latitude.
        targets = ((zoom_for_width(lat, width_far, map_size), 'far'),
                   (zoom_for_width(lat, width_mid, map_size), 'mid'),
                   (zoom_for_width(lat, width_near, map_size), 'near'))
        pending = [t for t in targets
                   if should_rebuild(img_path, thumbs_dir / f'{key}_map_{t[1]}.jpg', force)]
        if not pending:
            counts['uptodate'] += 1
            continue
        try:
            thumbs_dir.mkdir(parents=True, exist_ok=True)
            mark_hidden(thumbs_dir)
        except OSError as e:
            print(f"  [WARN] cannot create {thumbs_dir}: {e}")
            counts['failed'] += 1
            continue
        made_now = 0
        had_error = False
        for zoom, suffix in pending:
            map_path = thumbs_dir / f'{key}_map_{suffix}.jpg'
            cache_key = (lat, lon, zoom, map_size)
            img = map_cache.get(cache_key)
            if img is None:
                img, missing = render_map(lat, lon, zoom, map_size, cache_dir, delay, tile_dir)
                if img is not None:
                    map_cache[cache_key] = img
                    if len(map_cache) > 64:
                        map_cache.pop(next(iter(map_cache)))
            else:
                missing = 0
            if img is None:
                if missing:
                    print(f"  [WARN] {os.path.basename(img_path)} {suffix} map: "
                          f"{missing} tile(s) unavailable - not saved "
                          f"(rerun to retry)")
                else:
                    # Flat-guard refusal is deterministic - a rerun renders
                    # the same uniform tiles - so "rerun to retry" was wrong
                    # advice here, and a leftover from an earlier spec must
                    # not survive the refusal (owner ruling 2026-12-17: a
                    # refused tier shows NO box). Remove it and say so.
                    note = ""
                    if map_path.exists():
                        try:
                            map_path.unlink()
                            note = " (stale file removed)"
                        except OSError:
                            pass
                    print(f"  [WARN] {os.path.basename(img_path)} {suffix} map: "
                          f"flat single-colour tiles (uniform area - open "
                          f"ocean/ice - or tile-source problem) - "
                          f"not saved{note}")
                had_error = True
                continue
            try:
                img.save(map_path, 'JPEG', quality=85, optimize=True)
                made_now += 1
            except OSError as e:
                print(f"  [WARN] cannot save {map_path}: {e}")
                had_error = True
        if had_error:
            counts['failed'] += 1
        elif made_now:
            counts['made'] += 1
        else:
            counts['uptodate'] += 1
    _generate_dir_map(dir_path, force, map_size, cache_dir, delay, tile_dir, thumbs_dir)
    _generate_photo_map(dir_path, force, map_size, cache_dir, delay, tile_dir, thumbs_dir)
    return counts


def _generate_photo_map(dir_path, force, map_size, cache_dir, delay, tile_dir, thumbs_dir):
    """One overview map for this album (.thumbs/_photo_map.jpg): an
    unnumbered dot per GPS photo directly in dir_path, framed to their
    bounding box, plus .thumbs/_photo_map.json
    [{"file", "lat", "lon", "x", "y"}] (x/y = dot fractions) so HTML and
    the Windows browser can draw clickable markers over the same image.
    Only with a local tile set (no network tiles, same gate as the dir
    map). Needs >=2 fixes; skipped when the file exists unless --force."""
    if not tile_dir:
        return
    out_path = thumbs_dir / '_photo_map.jpg'
    if out_path.exists() and not force:
        return
    points = []
    for p in get_image_files(dir_path):
        fix = gps_coords(p)
        if fix and -90.0 <= fix[0] <= 90.0 and -180.0 <= fix[1] <= 180.0:
            points.append((os.path.basename(p), fix[0], fix[1]))
    if len(points) < 2:
        return
    img, missing, positions = render_dir_map(
        points, map_size, cache_dir, delay, tile_dir, numbered=False)
    if img is None:
        print(f"  [WARN] {os.path.basename(dir_path.rstrip(os.sep))} photo map: "
              f"{missing} tile(s) unavailable - not saved (rerun to retry)")
        return
    try:
        thumbs_dir.mkdir(parents=True, exist_ok=True)
        img.save(out_path, 'JPEG', quality=85, optimize=True)
        (thumbs_dir / '_photo_map.json').write_text(json.dumps([
            {"file": name, "lat": lat, "lon": lon, "x": round(fx, 5), "y": round(fy, 5)}
            for (name, lat, lon), (fx, fy) in zip(points, positions)]), encoding='utf-8')
    except OSError as e:
        print(f"  [WARN] cannot save {out_path}: {e}")


def _generate_dir_map(dir_path, force, map_size, cache_dir, delay, tile_dir, thumbs_dir):
    """One overview map for this level (.thumbs/_dir_map.jpg): a dot per
    immediate subdirectory that has a GPS fix, in get_subdirectories()
    order (the HTML legend uses the same order). Only with a local tile
    set; without --tile-dir the tiles would come from the network, which
    the widen rule forbids. Skipped when the file already exists unless
    --force (subdir GPS sets change rarely)."""
    if not tile_dir:
        return
    out_path = thumbs_dir / '_dir_map.jpg'
    if out_path.exists() and not force:
        return
    points = []
    for sub in get_subdirectories(dir_path):
        if not has_gallery_content(sub):
            continue
        fix = None
        # Representative fix: the largest 0.5-degree cluster of GPS fixes
        # under the subdir (first-fix was wrong for mixed albums, e.g.
        # Paris dirs whose first fixes were London). No fixes -> no dot.
        fixes = []
        for root, _dirs, files in os.walk(sub):
            for name in sorted(files):
                if name.lower().endswith(('.jpg', '.jpeg', '.png', '.tiff', '.tif')):
                    g = gps_coords(os.path.join(root, name))
                    if g and -90.0 <= g[0] <= 90.0 and -180.0 <= g[1] <= 180.0:
                        fixes.append(g)
        if fixes:
            clusters = {}
            for g in fixes:
                clusters.setdefault((round(g[0] * 2), round(g[1] * 2)), []).append(g)
            fix = max(clusters.values(), key=len)[0]
        if fix and -90.0 <= fix[0] <= 90.0 and -180.0 <= fix[1] <= 180.0:
            points.append((os.path.basename(sub.rstrip(os.sep)), fix[0], fix[1]))
    if len(points) < 2:
        return
    img, missing, _positions = render_dir_map(points, map_size, cache_dir, delay, tile_dir)
    if img is None:
        print(f"  [WARN] {os.path.basename(dir_path.rstrip(os.sep))} dir map: "
              f"{missing} tile(s) unavailable - not saved (rerun to retry)")
        return
    try:
        thumbs_dir.mkdir(parents=True, exist_ok=True)
        img.save(out_path, 'JPEG', quality=85, optimize=True)
        # Sidecar: dotted subdir names in dot order, so the HTML legend
        # numbers exactly the dots (not every subdir).
        (thumbs_dir / '_dir_map.json').write_text(
            json.dumps([p[0] for p in points]), encoding='utf-8')
    except OSError as e:
        print(f"  [WARN] cannot save {out_path}: {e}")


def generate_maps(root_path, force, map_size, width_near, width_mid, width_far, delay, cache_dir, tile_dir=None, output_root=None):
    """The --maps / --maps-only pass over the whole tree. Same directory
    rules as the gallery walk (EXCLUDED_DIRS pruned). Returns total counts.

    output_root: with --output-root, maps land in the mirrored OUTPUT tree's
    .thumbs/ (where the generated pages reference them); None = in place."""
    print(f"\nLocation snapshots: {root_path}")
    print("-" * 50)
    totals = {'made': 0, 'uptodate': 0, 'no_gps': 0, 'failed': 0}
    for dirpath, dirnames, _ in os.walk(root_path):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIRS]
        thumbs = None
        if output_root:
            rel = os.path.relpath(dirpath, root_path)
            out_base = output_root if rel == '.' else os.path.join(output_root, rel)
            thumbs = os.path.join(out_base, '.thumbs')
        counts = generate_maps_for_dir(dirpath, force, map_size, width_near, width_mid, width_far, delay, cache_dir, tile_dir, thumbs_dir=thumbs)
        for k in totals:
            totals[k] += counts[k]
        if counts['made'] or counts['failed']:
            rel = os.path.relpath(dirpath, root_path) or 'root'
            print(f"  {rel}: {counts['made']} snapshot(s) written"
                  + (f", {counts['failed']} failed" if counts['failed'] else ""))
    print(f"Done: {totals['made']} photo(s) snapshotted, {totals['uptodate']} already up to date, "
          f"{totals['no_gps']} without GPS, {totals['failed']} failed")
    return totals


def walk_and_generate(root_path, output_root, thumb_size, force, random_depth=None, enable_slideshow=False, enable_random=False):
    """Recursively walk directory tree and generate galleries."""
    total_pages = 0
    
    # Collect all directories with images (for sibling navigation)
    all_dirs_with_images = collect_dirs_with_images(root_path)
    
    # Process directories in depth-first order (bottom-up)
    to_process = []
    
    def collect_dirs(path, depth=0, _stack=frozenset()):
        # Symlink-cycle guard (2026-12-19 audit)
        abs_path = os.path.abspath(path)
        if abs_path in _stack:
            return
        _stack = _stack | {abs_path}
        dirs = get_subdirectories(path)
        for d in dirs:
            collect_dirs(d, depth + 1, _stack)
            to_process.append((d, depth))
    
    collect_dirs(root_path)
    
    # Sort by depth (deepest first), then alphabetically
    to_process.sort(key=lambda x: (-x[1], os.path.basename(x[0]).lower()))
    
    # Add root directory
    to_process.append((root_path, 0))
    
    print(f"\nGenerating gallery for: {root_path}")
    print("-" * 50)
    
    for dir_path, _ in to_process:
        rel_dir = os.path.relpath(dir_path, root_path)
        output_dir = os.path.join(output_root, rel_dir) if rel_dir != '.' else output_root
        
        # Ensure output directory exists
        os.makedirs(output_dir, exist_ok=True)
        
        # Get sibling navigation for this directory
        browse_prev, browse_next = get_sibling_nav(dir_path, all_dirs_with_images, root_path)
        
        pages = process_directory(dir_path, output_dir, root_path, thumb_size, force, random_depth, enable_slideshow, enable_random, browse_prev=browse_prev, browse_next=browse_next)
        total_pages += pages
    
    print("-" * 50)
    print(f"\nComplete! Generated {total_pages} gallery page(s).")
    
    # Calculate metrics
    metrics = calculate_metrics(root_path, output_root)
    print_metrics(metrics)
    
    return total_pages, metrics


def fix_permissions(*paths):
    """Set shared-deploy permissions on the gallery tree (dirs 2775, files 664).

    Owner 2026-12-19: the box is worked by two users (matt and opi-adm, same
    group) - every regen must LEAVE the tree workable by both, not strip group
    write back off. Dirs get setgid so files either user creates inherit the
    directory's group; group-write on files keeps both able to edit/replace.
    nginx (www-data) still gets read access via the other/world bits. Only
    applies on POSIX; a no-op on Windows.
    """
    if os.name != 'posix':
        return
    seen = set()
    dirs = 0
    files = 0
    for root in paths:
        root = os.path.abspath(root)
        if root in seen:
            continue
        seen.add(root)
        try:
            os.chmod(root, 0o2775)
            dirs += 1
        except OSError:
            pass
        for dirpath, dirnames, filenames in os.walk(root):
            for d in dirnames:
                try:
                    os.chmod(os.path.join(dirpath, d), 0o2775)
                    dirs += 1
                except OSError:
                    pass
            for f in filenames:
                try:
                    os.chmod(os.path.join(dirpath, f), 0o664)
                    files += 1
                except OSError:
                    pass
    print(f"\nPermissions: {dirs} dir(s) -> 2775, {files} file(s) -> 664")


def apply_covers(root_path, covers_file):
    """Apply folder covers from a text file.
    
    Reads one relative path per line. For each line, splits into directory + filename,
    validates the image exists inside the gallery root, and writes a .thumbs/.folder_cover file.
    Lines that escape the root ('../' or absolute) are skipped.
    """
    if not os.path.isfile(covers_file):
        print(f"Error: Covers file not found: {covers_file}")
        return 1
    
    root_path = os.path.abspath(root_path)
    updated = 0
    skipped_not_found = 0
    skipped_invalid = 0
    skipped_no_dir = 0
    
    with open(covers_file, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip().replace('\\', '/')
            
            # Skip empty lines and comments
            if not line or line.startswith('#'):
                continue
            
            dir_part = os.path.dirname(line)
            file_part = os.path.basename(line)
            
            if not file_part:
                skipped_no_dir += 1
                continue
            
            # Resolve cover directory
            cover_dir = os.path.normpath(os.path.join(root_path, dir_part)) if dir_part else root_path
            
            # Containment: every line must stay inside the gallery tree. Without
            # this, a '../' escape (or an absolute path, which os.path.join
            # happily replaces) would write a .folder_cover file anywhere on disk.
            base = os.path.normcase(root_path)
            inside = os.path.normcase(cover_dir)
            if inside != base and not inside.startswith(base + os.sep):
                skipped_invalid += 1
                print(f"  [SKIP] Outside gallery root: {line}")
                continue
            
            # Validate cover_dir exists
            if not os.path.isdir(cover_dir):
                skipped_no_dir += 1
                print(f"  [SKIP] Directory not found: {dir_part or '.'}")
                continue
            
            # Resolve image path
            image_path = os.path.join(cover_dir, file_part)
            
            # Validate image exists
            if not os.path.isfile(image_path):
                skipped_not_found += 1
                print(f"  [SKIP] File not found: {line}")
                continue
            
            # Validate image extension
            ext = Path(image_path).suffix.lower()
            if ext not in IMAGE_EXTENSIONS:
                skipped_invalid += 1
                print(f"  [SKIP] Not an image: {line}")
                continue
            
            # Compute relative path from cover_dir to image
            rel = os.path.relpath(image_path, cover_dir).replace(os.sep, '/')
            
            # Write .thumbs/.folder_cover
            try:
                write_folder_cover(cover_dir, rel)
                updated += 1
            except (IOError, OSError) as e:
                print(f"  [ERROR] Failed to write .folder_cover for {dir_part or '.'}: {e}")
    
    print(f"\nApplied covers from {os.path.basename(covers_file)}:")
    print(f"  Updated: {updated} folder(s)")
    if skipped_not_found:
        print(f"  Skipped: {skipped_not_found} (file not found)")
    if skipped_invalid:
        print(f"  Skipped: {skipped_invalid} (not an image)")
    if skipped_no_dir:
        print(f"  Skipped: {skipped_no_dir} (directory not found)")
    
    return 0


class TeeStream:
    """Write to both stdout and a file."""
    def __init__(self, original, log_file):
        self.original = original
        self.log_file = log_file
        
    def write(self, message):
        self.original.write(message)
        self.log_file.write(message)
        self.log_file.flush()
        
    def flush(self):
        self.original.flush()
        self.log_file.flush()

    def __getattr__(self, name):
        # Anything not defined here (isatty, encoding, ...) passes through to
        # the real stream - libraries probe these on sys.stdout.
        return getattr(self.original, name)


def main():
    """Main entry point."""
    args = parse_args()
    
    root_path = os.path.abspath(args.root)
    output_root = os.path.abspath(args.output_root or args.root)

    # Validate the root BEFORE opening the log: the log is opened 'w' and
    # truncates, and an invalid root must not wipe the previous run's log.
    if not os.path.isdir(root_path):
        print(f"Error: Root directory does not exist: {root_path}")
        return 1

    # Set up logging to the parent directory. Per-root filename (2026-12-19
    # audit): generate_all runs the sites sequentially with root =
    # /var/www/www_<site>, and one shared gallery.log meant every site
    # truncated the previous site's log - only the last survived.
    log_file = None
    log_path = None
    try:
        parent_dir = os.path.dirname(root_path)
        log_path = os.path.join(parent_dir,
                                f"gallery_{os.path.basename(root_path)}.log")
        log_file = open(log_path, 'w', encoding='utf-8')
        sys.stdout = TeeStream(sys.stdout, log_file)
        sys.stderr = TeeStream(sys.stderr, log_file)
    except IOError as e:
        print(f"[WARN] Could not create log file at {log_path}: {e}")

    # Everything past log setup runs under finally so the early-return modes
    # (--apply-covers / --auto-faces) and error paths still restore stdout and
    # close the log (2026-12-19 audit).
    try:
        # Handle --apply-covers as standalone operation
        if args.apply_covers:
            return apply_covers(root_path, args.apply_covers)

        # Handle --auto-faces as standalone operation
        if args.auto_faces:
            return auto_select_covers(root_path)

        # Map-flag sanity: loud even without --maps (a typo'd flag lifted through
        # generate_all should fail, not be silently ignored)
        for name, val in (('--map-width-near', args.map_width_near),
                          ('--map-width-mid', args.map_width_mid),
                          ('--map-width-far', args.map_width_far)):
            if not 0 < val <= 40075017:
                print(f"Error: {name} must be >0 and <= 40075017 m (earth "
                      f"circumference); got {val}")
                return 1
        if not 128 <= args.map_size <= 4096:
            print(f"Error: --map-size must be 128-4096; got {args.map_size}")
            return 1
        if args.map_delay < 0:
            print(f"Error: --map-delay must be >= 0; got {args.map_delay}")
            return 1

        tile_cache_dir = args.tile_cache or default_tile_cache()
        tile_dir = args.tile_dir

        # Check for HEIF support
        if not HEIF_SUPPORT:
            print("\n[WARN] HEIF/HEIC support not available!")
            print("      Install pillow-heif or piheif for HEIF file support:")
            print("      pip install pillow-heif")
            print()

        if args.maps_only:
            # Snapshots only: no thumbnails, no LRs, no HTML
            generate_maps(root_path, args.force, args.map_size, args.map_width_near,
                          args.map_width_mid, args.map_width_far, args.map_delay,
                          tile_cache_dir, tile_dir, output_root=output_root)
        else:
            # Walk directory tree and generate galleries
            # walk_and_generate always returns (total_pages, metrics) and prints the
            # metrics itself; only the page count is needed here.
            total_pages, _ = walk_and_generate(root_path, output_root, args.thumb_size, args.force, args.random_depth, args.slideshow, args.random)

            if total_pages == 0:
                print("\nNo directories with images or subdirectories found.")

            if args.maps:
                generate_maps(root_path, args.force, args.map_size, args.map_width_near,
                              args.map_width_mid, args.map_width_far, args.map_delay,
                              tile_cache_dir, tile_dir, output_root=output_root)

        # Set web-safe permissions (dirs 755, files 644) so nginx can serve the gallery
        fix_permissions(root_path, output_root)

        return 0
    finally:
        # Restore stdout and close log file
        if log_file:
            sys.stdout = sys.__stdout__
            sys.stderr = sys.__stderr__
            log_file.close()


if __name__ == '__main__':
    sys.exit(main())
