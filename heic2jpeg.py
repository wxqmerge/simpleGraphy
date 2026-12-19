#!/usr/bin/env python3
"""heic2jpeg.py - convert HEIC/HEIF photos in a gallery tree to JPEG.

Browsers cannot display HEIC, and neither can the slideshow apps or GDI+, so any
HEIC that reaches a gallery has to become a JPEG. This is the converter the
generator's warning asks for ("convert with heic2jpeg and delete the source").

It is deliberately careful: nothing is written unless --apply is given, an
existing file is skipped rather than converted over, output is written to a
.part file and only moved into place after it has been read back and checked,
and sources are only removed or archived after that same check. One honest
caveat: a file appearing at the target between the check and the move would
be replaced - the window is milliseconds wide, and closing it fully would
mean locking, which these trees do not need.

HEIC decoding needs pillow-heif. Ubuntu 22.04's system libheif (1.12) rejects
modern iPhone files ("Too many auxiliary image references" - they carry
MiHB/MiHE/MiPr plus a tmap gain map), so use a pinned pair in its own directory
and run with PYTHONPATH, which leaves the distro Pillow alone:

  pip3 install --target ~/heic_tools/lib 'pillow>=11,<12' 'pillow-heif==1.8.1'
  PYTHONPATH=~/heic_tools/lib python3 heic2jpeg.py /data/www/www_sothh --dry-run
  PYTHONPATH=~/heic_tools/lib python3 heic2jpeg.py /data/www/www_sothh --apply --jobs 4

Examples
  heic2jpeg.py GALLERIES --dry-run             what would change (default)
  heic2jpeg.py GALLERIES --apply               write <name>.jpg next to each HEIC
  heic2jpeg.py GALLERIES --apply --delete-source   ... and drop the HEIC after
  heic2jpeg.py GALLERIES --apply --archive-source ~/heic_kept   ... or store it
  heic2jpeg.py . --fix-ext --apply       also fix lying extensions both ways
"""

import argparse
import csv
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    from PIL import Image, ImageOps
except ImportError as exc:
    sys.exit(f"needs Pillow + pillow-heif (see this file's docstring): {exc}")

# Junk/derived dirs never scanned. Any OTHER dot-dir (.svn, .idea, ...) IS
# walked, but derived asset names (LR_MARKERS) are skipped as files, so
# nothing the generator owns gets fed back in.
SKIP_DIRS = {'.thumbs', 'thumbs', '.lr', '.git', '.Trash', '.Trashes', '@eaDir'}
LR_MARKERS = ('_LR.jpg', '_LR.jpeg', '_thumb.jpg', '_dir_thumb.jpg', '_video_thumb.jpg')
HEIC_EXTS = {'.heic', '.heif', '.heics', '.heifs', '.hif'}
JPEG_EXTS = {'.jpg', '.jpeg'}
# ISO-BMFF brands that mean "this is a HEIF container".
HEIF_BRANDS = {b'heic', b'heix', b'heim', b'heis', b'hevc', b'hevx', b'mif1', b'msf1'}
MIN_BYTES_AFTER = 1024


def is_heif_content(path):
    """True if the file's own bytes say HEIF, whatever the extension claims."""
    try:
        with open(path, 'rb') as fh:
            head = fh.read(64)
    except OSError:
        return False
    if len(head) < 12 or head[4:8] != b'ftyp':
        return False
    return head[8:12] in HEIF_BRANDS or b'tmap' in head


def is_jpeg_content(path):
    """True if the file starts with a JPEG SOI marker."""
    try:
        with open(path, 'rb') as fh:
            return fh.read(3) == b'\xff\xd8\xff'
    except OSError:
        return False


def find_sources(roots, fix_ext):
    """HEIF files under roots, plus (with fix_ext) files whose name lies.

    Returns (heif_to_convert, named_jpg_but_heif, named_heic_but_jpeg).
    """
    found, heif_in_jpg, jpeg_in_heic = [], [], []
    for root in roots:
        root = Path(root)
        if not root.exists():
            print(f"  SKIP (not found): {root}", file=sys.stderr)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames
                                 if d not in SKIP_DIRS and not d.startswith('.Trash'))
            for name in sorted(filenames):
                p = Path(dirpath) / name
                ext = p.suffix.lower()
                if any(m in name.lower() for m in (s.lower() for s in LR_MARKERS)):
                    continue
                if ext in HEIC_EXTS:
                    # A JPEG wearing a .HEIC name is not a conversion job, just a lie.
                    if fix_ext and is_jpeg_content(p):
                        jpeg_in_heic.append(p)
                    else:
                        found.append(p)
                elif fix_ext and ext in JPEG_EXTS and is_heif_content(p):
                    heif_in_jpg.append(p)
    return found, heif_in_jpg, jpeg_in_heic


def strip_orientation(exif_blob):
    """The EXIF blob without tag 274 (Orientation). The pixels are transposed
    before saving, so a surviving orientation tag would make EXIF-respecting
    viewers rotate the photo a second time. A blob that cannot be parsed is
    dropped entirely: it might carry exactly the tag we could not strip, and
    losing incidental EXIF is cheaper than a double-rotated photo."""
    if not exif_blob:
        return b''
    try:
        exif = Image.Exif()
        exif.load(exif_blob)
        if 274 in exif:
            del exif[274]
        return exif.tobytes()
    except Exception:
        return b''


def verify_jpeg(path, want_size):
    """Re-read the finished JPEG: real header, decodable, right dimensions,
    and no orientation tag left behind (the pixels are already baked in)."""
    with open(path, 'rb') as fh:
        if fh.read(3) != b'\xff\xd8\xff':
            raise ValueError('missing JPEG header')
    if os.path.getsize(path) < MIN_BYTES_AFTER:
        raise ValueError('suspiciously small output')
    with Image.open(path) as im:
        im.verify()
    with Image.open(path) as im:
        got = im.size
        orient = im.getexif().get(274, 1)
    if got != want_size:
        raise ValueError(f'size changed: {want_size} -> {got}')
    if orient != 1:
        raise ValueError(f'orientation tag {orient} survived the transpose')
    return got


def convert_one(job):
    """Convert one HEIC to a sibling JPEG. Returns a manifest row dict.

    Source disposal (delete/archive) is NOT done here: it runs serially in
    main() after the pool, because parallel workers racing for the same
    archive name would check-then-move, and a POSIX move silently
    overwrites (2026-12-15 audit)."""
    src, quality, apply_ = job
    src = Path(src)
    dst = src.with_suffix('.jpg')
    row = {'src': str(src), 'dst': str(dst), 'bytes_in': src.stat().st_size,
           'bytes_out': '', 'status': '', 'note': ''}

    if dst.exists():
        row['status'] = 'skip'
        row['note'] = 'target exists'
        return row
    if not is_heif_content(src):
        row['status'] = 'skip'
        row['note'] = 'not a HEIF container'
        return row
    if not apply_:
        row['status'] = 'dry-run'
        return row

    part = dst.with_name(dst.name + '.part')
    try:
        with Image.open(src) as im:
            # Baking the orientation in means nothing downstream has to read tag 274,
            # so the tag itself must not survive into the saved blob.
            exif = strip_orientation(im.info.get('exif') or b'')
            im = ImageOps.exif_transpose(im)
            want = im.size
            if im.mode != 'RGB':
                im = im.convert('RGB')
            im.save(part, 'JPEG', quality=quality, optimize=True, exif=exif)
        got = verify_jpeg(part, want)
        shutil.copystat(src, part)
        os.replace(part, dst)
        row['bytes_out'] = dst.stat().st_size
        row['status'] = 'ok'
        row['note'] = f'{got[0]}x{got[1]} q{quality}'
    except Exception as exc:
        row['status'] = 'error'
        row['note'] = f'{type(exc).__name__}: {exc}'
        try:
            part.unlink()
        except OSError:
            pass
    return row


def main():
    ap = argparse.ArgumentParser(description='Convert HEIC/HEIF to JPEG in a gallery tree.')
    ap.add_argument('roots', nargs='+', help='folders to walk (recursive)')
    ap.add_argument('--dry-run', action='store_true', help='plan only (the default)')
    ap.add_argument('--apply', action='store_true', help='actually write files')
    ap.add_argument('--quality', type=int, default=92, help='JPEG quality 1-95 (default 92)')
    ap.add_argument('--jobs', type=int, default=4, help='worker processes (default 4)')
    ap.add_argument('--delete-source', action='store_true',
                    help='remove the HEIC after its JPEG is verified')
    ap.add_argument('--archive-source', metavar='DIR',
                    help='move the HEIC into DIR instead of deleting it')
    ap.add_argument('--fix-ext', action='store_true',
                    help='also fix lying extensions: .jpg/.jpeg that are really HEIF get '
                         'renamed to .HEIC (and then converted), .heic that are really '
                         'JPEG get renamed to .jpg')
    ap.add_argument('--csv', metavar='FILE', help='write a manifest of every action')
    ap.add_argument('--max', type=int, default=0, help='stop after N conversions (0 = no limit)')
    a = ap.parse_args()

    if a.apply and a.dry_run:
        ap.error('--apply and --dry-run are mutually exclusive')
    if a.delete_source and a.archive_source:
        ap.error('--delete-source and --archive-source are mutually exclusive')
    if not 1 <= a.quality <= 95:
        ap.error('--quality must be 1-95')
    apply_ = a.apply
    if a.delete_source or a.archive_source:
        if not apply_:
            ap.error('--delete-source/--archive-source need --apply')

    sources, heif_in_jpg, jpeg_in_heic = find_sources(a.roots, a.fix_ext)
    total_in = sum(p.stat().st_size for p in sources if p.exists())
    print(f"HEIF files found : {len(sources)}  ({total_in / 1048576:.1f} MB)")
    if a.fix_ext:
        print(f"mislabelled      : {len(heif_in_jpg)} named .jpg that are HEIF, "
              f"{len(jpeg_in_heic)} named .heic that are really JPEG")
    if not sources and not heif_in_jpg and not jpeg_in_heic:
        print('Nothing to do.')
        # A successful no-op is 0: this repo uses 2 for missing-tree
        # failures elsewhere (2026-12-19 audit)
        return 0
    print(f"mode             : {'APPLY' if apply_ else 'dry-run'}"
          f"  quality {a.quality}  jobs {a.jobs}"
          + ('  delete-source' if a.delete_source else '')
          + (f"  archive-source {a.archive_source}" if a.archive_source else ''))

    rows = []

    def rename_into(p, suffix, note, becomes_source):
        """Fix a lying extension; optionally feed the renamed HEIF into the queue."""
        target = p.with_suffix(suffix)
        try:
            size = p.stat().st_size        # read it before the rename, while p exists
        except OSError:
            size = ''
        if target.exists():
            rows.append({'src': str(p), 'dst': str(target), 'bytes_in': size,
                         'bytes_out': '', 'status': 'skip', 'note': 'rename target exists'})
            print(f"  skip     {p}  rename target already there: {target.name}")
            return
        if apply_:
            os.rename(p, target)
            if becomes_source:
                sources.append(target)
        rows.append({'src': str(p), 'dst': str(target), 'bytes_in': size,
                     'bytes_out': '', 'status': ('renamed' if apply_ else 'dry-run'),
                     'note': note})
        print(f"  {'rename' if apply_ else 'would rename'}  {p} -> {target.name}")

    for p in heif_in_jpg:
        rename_into(p, '.HEIC', 'HEIF content wearing a .jpg name', True)
    for p in jpeg_in_heic:
        rename_into(p, '.jpg', 'JPEG content wearing a .heic name', False)
    # Re-total AFTER the fix-ext renames appended their files to `sources`,
    # so the final "from X MB" summary is not an undercount (2026-12-19
    # audit; dry-run renames do not append, and the count only feeds the
    # display line).
    total_in = sum(p.stat().st_size for p in sources if p.exists())

    todo = sources[:a.max] if a.max else sources
    jobs = [(str(s), a.quality, apply_) for s in todo]
    started = time.time()
    counts = {}
    with ProcessPoolExecutor(max_workers=max(1, a.jobs)) as ex:
        for i, row in enumerate(ex.map(convert_one, jobs), 1):
            rows.append(row)
            counts[row['status']] = counts.get(row['status'], 0) + 1
            if row['status'] in ('error', 'skip') or not apply_:
                print(f"  {row['status']:<8} {row['src']}  {row['note']}")
            elif i % 25 == 0 or i == len(jobs):
                print(f"  ... {i}/{len(jobs)} done, {time.time() - started:.0f}s elapsed")

    # Source disposal, serially: two workers archiving into the same
    # directory can pick the same free name, and on POSIX the move would
    # silently overwrite the other's file. One thread, one at a time.
    if apply_ and (a.delete_source or a.archive_source):
        for row in rows:
            if row['status'] != 'ok':
                continue
            src = Path(row['src'])
            if not src.exists():
                continue
            try:
                if a.delete_source:
                    os.remove(src)
                    row['note'] += '; source deleted'
                else:
                    adir = Path(a.archive_source) / src.parent.name
                    adir.mkdir(parents=True, exist_ok=True)
                    dest = adir / src.name
                    n = 1
                    while dest.exists():
                        dest = adir / f'{src.stem}-{n}{src.suffix}'
                        n += 1
                    shutil.move(str(src), str(dest))
                    row['note'] += f'; source archived to {dest}'
            except OSError as exc:
                row['note'] += f'; source disposal failed: {type(exc).__name__}: {exc}'
                print(f"  ERROR     disposal failed for {src}: {exc}", file=sys.stderr)

    if a.csv:
        with open(a.csv, 'w', newline='') as fh:
            w = csv.DictWriter(fh, fieldnames=['status', 'src', 'dst', 'bytes_in',
                                               'bytes_out', 'note'])
            w.writeheader()
            for r in rows:
                w.writerow(r)
        print(f"manifest: {a.csv}")

    out_bytes = sum(int(r['bytes_out']) for r in rows if str(r['bytes_out']).isdigit())
    print(f"\nsummary: " + ', '.join(f'{k}={v}' for k, v in sorted(counts.items())))
    if out_bytes:
        print(f"         wrote {out_bytes / 1048576:.1f} MB of JPEG "
              f"from {total_in / 1048576:.1f} MB of HEIF")
    if not apply_:
        print('         nothing written yet; re-run with --apply')
    print(f"         {time.time() - started:.0f}s elapsed")
    return 1 if counts.get('error') else 0


if __name__ == '__main__':
    sys.exit(main())
