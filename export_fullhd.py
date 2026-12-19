#!/usr/bin/env python3
"""Export a web-serving copy of a gallery site: FullHD-capped photos + maps,
no originals, no LR tier.

Owner 2026-12-19: the data lives on the gallery box; another box serves a
"safer" copy - only FullHD-capped photos, so a scraper of the served site can
never walk away with a bigger original than the cap. The .lr tier goes away
with it: every gallery HTML reference to the .lr file is rewritten to point
at the capped photo instead - both the grid tags' data-full attributes AND
the slideshow pools' embedded JSON "full" values (2026-12-19: rewriting
only the attributes left the slideshow 404ing on every photo - the pools
kept their .lr paths and the .lr tier is not exported). 354 of 356 pages on
the first site checked used the .lr tier; the two that do not are listing
pages.

What lands in the output tree (mirroring the site layout):
  <photo>            re-encoded JPEG, longest side <= --cap (default 1920),
                     orientation applied, alpha flattened on white, quality
                     85 optimize - the same treatment generate_gallery.py
                     gives its LR, so served photos match the thumbs' look
  .thumbs/*_thumb    copied as-is (400px grid tiles)
  .thumbs/*_dir_thumb copied as-is
  .thumbs/*_map_*    copied as-is (the near/mid/far snapshot squares)
  .folder_cover      copied as-is
  *.html             copied with data-full attributes and pool-JSON "full"
                     values rewritten to the capped photo
  everything else    skipped: the originals, the .lr tier, *_LR.jpg, videos,
                     logs, sources

Plus export.db at the output root: a SQLite
manifest - one row per photo (source path, source mtime+size, output path,
cap, drawn w/h, GPS fix, shot time, bytes), one per map square, one per
copied asset. It is bookkeeping, not a serving format: nginx serves the tree,
the db only makes re-runs incremental (a photo is skipped when its source
mtime+size and its manifest row still agree and the output exists).

The site directory is opened read-only; the output directory is created fresh
and nothing outside it is ever deleted. Re-running after new photos land
re-encodes only what changed. Photos DELETED from the site stay served from
the export tree otherwise (2026-12-19 audit): --prune reports - and only
with the flag removes - export files whose source is gone.

Pillow 9.0.1 compatible (the gallery box): _getexif() behind a guard,
module-level transpose constants, no Pillow >= 9.1 API.

Usage:
  export_fullhd.py [SITE] [--out DIR] [--cap PX] [--dry-run] [--prune]
  SITE defaults to /data/www/www_sothh, OUT to /data/sothh_export.
"""

import argparse
import html
import os
import posixpath
import re
import shutil
import sqlite3
import sys
import time

from PIL import Image

# The source tree is the owner's own photos, not untrusted input: Pillow's
# decompression-bomb guard (default ~178.9M pixels) refused a genuine
# 185.5M-pixel panorama on the first export run, so raise the ceiling
# instead of silently dropping photos from the export.
Image.MAX_IMAGE_PIXELS = 400_000_000

try:
    from PIL.ExifTags import TAGS
except ImportError:                                    # pragma: no cover
    TAGS = {}

PHOTO_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.tiff', '.tif'}
THUMB_KEEP = ('_thumb.jpg', '_dir_thumb.jpg')          # .thumbs entries kept
MAP_MARKERS = ('_map_near', '_map_mid', '_map_far')    # snapshot squares kept
SKIP_DIR_PARTS = ('.lr',)                              # tiers that go away
# Tag pattern that tolerates '>' inside quoted attribute values (alt="a > b"):
# the old r'<img\b[^>]*>' split such a tag in half and the rewrite silently
# skipped it (2026-12-19 audit).
IMG_TAG = re.compile(r'<img\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*>', re.I)
DATA_FULL = re.compile(r'data-full="([^"]*)"')
DATA_PATH = re.compile(r'data-gallery-path="([^"]*)"')
# Pool-JSON reference, e.g. "full":".lr/IMG_1_jpg_LR.jpg". Matches on EVERY
# page: album grids carry img tags, but the listing pages embed the whole
# directory tree as JSON with no img tags at all (2026-12-19: an
# img-tag-anchored rewrite missed those entirely - galleries/index.html
# alone held 16,965 .lr refs).
FULL_JSON = re.compile(r'"full":"([^"\\]*)"')


def build_lr_map(photos):
    """Map every possible site-relative LR path to its photo's site-relative
    path, so a pool-JSON "full" value can be resolved without any img-tag
    context. Keys cover both LR layouts (.lr/ tier and post-migration
    .thumbs/). Mirrors generate_gallery's asset_key/lr_name_for naming."""
    lr_map = {}
    for rel in photos:
        d, base = posixpath.split(rel.replace(os.sep, '/'))
        stem, ext = posixpath.splitext(base)
        key = stem + '_' + ext.lower().lstrip('.')
        lr_name = key + '_LR.jpg'
        photo_rel = rel.replace(os.sep, '/')
        for sub in ('.lr', '.thumbs'):
            lr_rel = posixpath.join(d, sub, lr_name) if d else sub + '/' + lr_name
            lr_map.setdefault(lr_rel, photo_rel)
    return lr_map


def orientation_of(img):
    """EXIF orientation 1-8, or 0/none. The gallery box runs Pillow 9.0.1,
    where _getexif() is the only door; a broken exif must never kill the run."""
    try:
        exif = img._getexif() or {}
    except Exception:
        return 0, {}
    d = {TAGS.get(k, k): v for k, v in exif.items()}
    o = d.get('Orientation') or 0
    return (o if isinstance(o, int) and 1 <= o <= 8 else 0), d


def apply_orientation(img, o):
    if o == 3:
        img = img.transpose(Image.ROTATE_180)
    elif o == 6:
        img = img.transpose(Image.ROTATE_270)
    elif o == 8:
        img = img.transpose(Image.ROTATE_90)
    elif o == 2:
        img = img.transpose(Image.FLIP_LEFT_RIGHT)
    elif o == 4:
        img = img.transpose(Image.FLIP_TOP_BOTTOM)
    elif o == 5:
        img = img.transpose(Image.ROTATE_270).transpose(Image.FLIP_LEFT_RIGHT)
    elif o == 7:
        img = img.transpose(Image.ROTATE_90).transpose(Image.FLIP_LEFT_RIGHT)
    return img


def to_rgb(img):
    """Same flattening generate_gallery.py does: alpha lands on white."""
    if img.mode in ('RGBA', 'P', 'LA'):
        background = Image.new('RGB', img.size, (255, 255, 255))
        if img.mode == 'P':
            img = img.convert('RGBA')
        background.paste(img, mask=img.split()[-1] if img.mode == 'RGBA' else None)
        return background
    return img if img.mode == 'RGB' else img.convert('RGB')


def dms_to_dec(value, ref):
    try:
        d, m, s = (float(x) for x in value[:3])
    except Exception:
        return None
    dec = d + m / 60.0 + s / 3600.0
    # Bytes-typed refs (some cameras) would fail the tuple test silently
    if isinstance(ref, bytes):
        ref = ref.decode('ascii', 'ignore')
    if str(ref).strip().upper() in ('S', 'W'):
        dec = -dec
    return dec


def gps_of(exif_d):
    """Decimal lat/lon from the EXIF GPS block, or (None, None). The block
    keeps integer keys even after the outer dict was TAGS-remapped."""
    g = exif_d.get('GPSInfo')
    if not isinstance(g, dict):
        return None, None
    try:
        lat = dms_to_dec(g[3], g.get(2, 'N'))
    except Exception:
        lat = None
    try:
        lon = dms_to_dec(g[5], g.get(4, 'E'))
    except Exception:
        lon = None
    return lat, lon


def classify(site_rel):
    """What role a site file plays in the export, or None to skip."""
    parts = site_rel.replace(os.sep, '/').split('/')
    name = parts[-1]
    low = name.lower()
    if any(p in SKIP_DIR_PARTS for p in parts[:-1]):
        return None
    if low.endswith('.html'):
        return 'html'
    if 'folder_cover' in low:
        return 'cover'
    if '.thumbs' in parts:
        # (the '.lr' half of this test used to be unreachable: anything
        # under a .lr directory already returned None above)
        if low.endswith('_lr.jpg'):
            return None
        # The map marker sits mid-name (stem_map_near.jpg), so substring,
        # not endswith; inside .thumbs only generator assets live, so a
        # substring match cannot hit a photo.
        if any(m in low for m in MAP_MARKERS) or low.endswith(THUMB_KEEP):
            return 'asset'
        return None
    ext = os.path.splitext(low)[1]
    return 'photo' if ext in PHOTO_EXTS else None


def encode_capped(src, dst, cap):
    """Orientation, RGB, longest-side cap, q85 - generate_gallery's treatment.
    Returns (w, h, bytes, lat, lon, shot_at)."""
    with Image.open(src) as img:
        o, exif_d = orientation_of(img)
        img = apply_orientation(img, o)
        img = to_rgb(img)
        w, h = img.size
        long_side = max(w, h)
        if long_side > cap:
            scale = cap / float(long_side)
            img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                             Image.LANCZOS)
            w, h = img.size
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        img.save(dst, 'JPEG', quality=85, optimize=True)
    lat, lon = gps_of(exif_d)
    shot = exif_d.get('DateTime')
    return w, h, os.path.getsize(dst), lat, lon, (str(shot) if shot else None)


def rewrite_html(text, site_rel, site_root, lr_map):
    """Point every .lr reference at the capped photo: the .lr tier is not
    exported. Two reference kinds carry the same page-relative path:
    the grid tags' data-full attributes (HTML-escaped) and the slideshow
    pools' embedded JSON "full" values (raw). Rewriting only the attributes
    left the slideshow 404ing on every photo (2026-12-19 owner report);
    anchoring the JSON pass to img tags then missed the LISTING pages,
    whose directory-tree pools have no img tags at all - hence the
    path-map pass below. "fullRes"/data-full-res stay: they name the
    original photo, which the export re-encodes IN PLACE, so the path
    remains valid. Returns (text, attribute_hits, json_hits)."""
    page_dir = posixpath.dirname(site_rel.replace(os.sep, '/')) or '.'
    hits = [0]

    def fix_tag(m):
        tag = m.group(0)
        full = DATA_FULL.search(tag)
        path = DATA_PATH.search(tag)
        if not full or not path:
            return tag
        # Attribute values carry HTML escapes (&amp; in folder names with
        # an ampersand); the disk path needs the unescaped form. (The old
        # comment here carried a real album title - genericised before any
        # commit to the public repo, 2026-12-19 audit.)
        rel = html.unescape(path.group(1))
        photo = None
        for cand in ('galleries/' + rel, rel):
            if os.path.exists(os.path.join(site_root, cand.replace('/', os.sep))):
                photo = cand
                break
        if not photo:
            return tag
        # Pure posix: both sides are already '/'-joined site-relative paths
        # and the output is an HTML href, so os.sep never enters.
        new = posixpath.relpath(photo, page_dir)
        hits[0] += 1
        # quote=True: a '"' in a path must not be able to end the attribute
        # (2026-12-19 audit)
        return tag.replace(full.group(0),
                           'data-full="%s"' % html.escape(new))

    out = IMG_TAG.sub(fix_tag, text)

    # Pool JSON pass: resolve each "full" value against the page dir to a
    # site-relative path and look it up in lr_map. FULL_JSON excludes
    # backslash/quote so JSON-escaped values are left alone (they cannot
    # be resolved safely, and real gallery paths carry neither).
    json_hits = [0]

    def fix_full(m):
        val = m.group(1)
        site_rel_path = posixpath.normpath(posixpath.join(page_dir, val))
        photo = lr_map.get(site_rel_path)
        if not photo:
            return m.group(0)        # not an LR of an exported photo: leave
        new = posixpath.relpath(photo, page_dir)
        if new == val:
            return m.group(0)        # photo without an LR already points at
                                     # its capped photo - no-op, not a hit
        json_hits[0] += 1
        return '"full":"%s"' % new

    out = FULL_JSON.sub(fix_full, out)

    return out, hits[0], json_hits[0]


def open_db(out_dir):
    path = os.path.join(out_dir, 'export.db')
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE IF NOT EXISTS photos(
        src_rel TEXT PRIMARY KEY, src_mtime INTEGER, src_size INTEGER,
        out_rel TEXT, cap INTEGER, w INTEGER, h INTEGER,
        lat REAL, lon REAL, shot_at TEXT, bytes INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS assets(
        src_rel TEXT PRIMARY KEY, kind TEXT, bytes INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS html(
        src_rel TEXT PRIMARY KEY, rewrites INTEGER)""")
    return db


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('site', nargs='?', default='/data/www/www_sothh',
                    help='gallery site directory (default %(default)s)')
    ap.add_argument('--out', default='/data/sothh_export',
                    help='output tree (default %(default)s)')
    ap.add_argument('--cap', type=int, default=1920,
                    help='longest-side pixel cap (default 1920)')
    ap.add_argument('--dry-run', action='store_true',
                    help='print the plan, write nothing')
    ap.add_argument('--prune', action='store_true',
                    help='remove export files whose source photo/asset is '
                         'gone from the site (without it they are only '
                         'reported - deletion stays opt-in)')
    a = ap.parse_args()

    if a.cap < 1:
        ap.error('--cap must be >= 1')

    site = os.path.abspath(a.site)
    if not os.path.isdir(site):
        print('not a directory: %s' % site)
        return 1
    out = os.path.abspath(a.out)

    photos, assets, htmls = [], [], []
    for root, dirs, files in os.walk(site):
        dirs.sort()
        for name in sorted(files):
            rel = os.path.relpath(os.path.join(root, name), site)
            kind = classify(rel)
            if kind == 'photo':
                photos.append(rel)
            elif kind in ('asset', 'cover'):
                assets.append(rel)
            elif kind == 'html':
                htmls.append(rel)

    if not a.dry_run:
        os.makedirs(out, exist_ok=True)
    db = None if a.dry_run else open_db(out)
    done = seen = 0
    todo = []
    for rel in photos:
        p = os.path.join(site, rel)
        try:
            st = os.stat(p)
        except OSError:
            continue        # vanished between the walk and this stat
        row = db.execute('SELECT src_mtime, src_size FROM photos '
                         'WHERE src_rel=?', (rel,)).fetchone() if db else None
        dst = os.path.join(out, rel)
        fresh = row and row[0] == int(st.st_mtime) and row[1] == st.st_size \
            and os.path.exists(dst)
        if fresh:
            done += 1
        else:
            todo.append((rel, p, st, dst))
    print('%d photos (%d already exported, %d to do), %d assets, %d html'
          % (len(photos), done, len(todo), len(assets), len(htmls)))
    if a.dry_run:
        src_bytes = 0
        for r, _, _, _ in todo:
            try:
                src_bytes += os.path.getsize(os.path.join(site, r))
            except OSError:
                pass
        print('dry run: nothing written; %d photo(s) to encode, '
              '%.1f GB of source pixels' % (len(todo), src_bytes / 2**30))
        return 0

    t0 = time.time()
    for i, (rel, p, st, dst) in enumerate(todo, 1):
        try:
            w, h, nbytes, lat, lon, shot = encode_capped(p, dst, a.cap)
        except Exception as exc:
            print('  [ERROR] %s: %s' % (rel, exc))
            continue
        db.execute('INSERT OR REPLACE INTO photos VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (rel, int(st.st_mtime), st.st_size, rel, a.cap, w, h,
                    lat, lon, shot, nbytes))
        seen += 1
        if i % 200 == 0:
            # Periodic commit (2026-12-19 audit): a single deferred commit
            # lost ALL manifest rows when an 80+ minute run was interrupted,
            # so the next run re-encoded everything.
            db.commit()
            print('  %d/%d encoded (%.0fs)' % (i, len(todo), time.time() - t0),
                  flush=True)

    copied = 0
    for rel in assets:
        dst = os.path.join(out, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(site, rel), dst)
        db.execute('INSERT OR REPLACE INTO assets VALUES (?,?,?)',
                   (rel, os.path.splitext(rel)[1].lower(),
                    os.path.getsize(dst)))
        copied += 1
    db.commit()

    rewrites = 0
    json_rewrites = 0
    lr_map = build_lr_map(photos)
    for rel in htmls:
        src = os.path.join(site, rel)
        with open(src, 'r', encoding='utf-8', errors='replace') as fh:
            text = fh.read()
        text, n, n_json = rewrite_html(text, rel, site, lr_map)
        dst = os.path.join(out, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)
        db.execute('INSERT OR REPLACE INTO html VALUES (?,?)', (rel, n))
        rewrites += n
        json_rewrites += n_json
    db.commit()

    # Stale-output pass (2026-12-19 audit): without it, photos deleted from
    # the site stay served from the export tree forever. Deletion stays
    # opt-in (--prune) - the repo's never-auto-delete rule applies to the
    # export tree's own files too until the owner says otherwise.
    current = set(photos) | set(assets) | set(htmls)
    stale = []
    for root, dirs, files in os.walk(out):
        dirs.sort()
        for name in sorted(files):
            if name == 'export.db':
                continue        # the manifest, not an export file
            rel = os.path.relpath(os.path.join(root, name), out)
            if rel in current or classify(rel) is None:
                continue
            stale.append(rel)
    if stale:
        print('%d stale export file(s) whose source is gone:' % len(stale))
        for rel in stale[:10]:
            print('  ' + rel)
        if len(stale) > 10:
            print('  ... and %d more' % (len(stale) - 10))
        if a.prune:
            removed = 0
            for rel in stale:
                try:
                    os.remove(os.path.join(out, rel))
                    removed += 1
                except OSError as exc:
                    print('  [ERROR] %s: %s' % (rel, exc))
            print('pruned %d stale file(s)' % removed)
        else:
            print('(report only - rerun with --prune to remove them)')

    db.close()
    print('done: %d encoded, %d copied, %d data-full links rewritten, '
          '%d pool full refs rewritten, %.0fs -> %s'
          % (seen, copied, rewrites, json_rewrites, time.time() - t0, out))
    return 0


if __name__ == '__main__':
    sys.exit(main())