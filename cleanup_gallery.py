#!/usr/bin/env python3
"""
Gallery Cleanup - Removes orphaned generated assets.

All generated content lives in each directory's .thumbs/ (thumbnails, LR
images, location snapshots; .folder_cover choices moved there too). Orphan
mode deletes .thumbs/ files whose source photo/video is gone. Legacy .lr/
directories from older generations are reported, never deleted here -
migrate_layout.py moves their contents into .thumbs/ (or cleanup --all
removes them).

User content is never deleted: .folder_cover (a broken one is reported as a
warning so it can be fixed by hand - 2026-12-15 audit: this tool used to
delete covers with unparseable content, contradicting the never-auto-delete
rule) and retired .caption sidecars. Both may sit inside .thumbs/ now.

PREVIEW IS THE DEFAULT (2026-12-19 audit: deletion used to need no flag at
all, inverting the repo's "deletion tools preview unless told to apply"
rule). Nothing is removed unless --apply is given.

Usage:
    python cleanup_gallery.py galleries/              # Preview orphans
    python cleanup_gallery.py galleries/ --apply      # Actually delete them
    python cleanup_gallery.py galleries/ --dry-run    # Same preview, explicit
    python cleanup_gallery.py galleries/ --all        # Preview removing everything
    python cleanup_gallery.py galleries/ --all --apply # Remove all generated files
"""

import argparse
import os
import sys
from pathlib import Path

# Supported image/video extensions and excluded dirs (mirror generate_gallery.py)
IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.heic', '.heif'}
VIDEO_EXTENSIONS = {'.mp4', '.webm', '.m4v'}
EXCLUDED_DIRS = {'.thumbs', '.lr', '.git', '__pycache__', 'node_modules'}

# Marker present in every index.html produced by generate_gallery.py
GENERATED_HTML_MARKER = 'cover-toast'


def asset_key(basename):
    """Mirror of generate_gallery.asset_key - keep the two in sync."""
    p = Path(basename)
    return p.stem + '_' + p.suffix.lower().lstrip('.')


def _cover_target_ok(subdir, rel_path):
    """True when a cover's relative path stays inside its directory - the same
    containment generate_gallery.get_folder_cover enforces, so cleanup and the
    generator can never disagree about what a cover points at."""
    rel_path = rel_path.replace('\\', '/')
    if not rel_path or os.path.isabs(rel_path):
        return False
    resolved = os.path.normpath(os.path.join(str(subdir), rel_path))
    root = os.path.normpath(str(subdir))
    if os.path.commonpath([root, os.path.dirname(resolved)]) != root:
        return False
    if not os.path.isfile(resolved):
        return False
    return Path(resolved).suffix.lower() in IMAGE_EXTENSIONS


def resolve_cover(subdir):
    """Resolve a subdirectory's .folder_cover to an image path, or None.

    Mirrors generate_gallery.get_folder_cover: .thumbs/ first, with the
    legacy <dir>/.folder_cover as fallback.
    """
    cover_file = subdir / '.thumbs' / '.folder_cover'
    if not cover_file.is_file():
        cover_file = subdir / '.folder_cover'
    try:
        rel_path = cover_file.read_text(encoding='utf-8', errors='replace').strip()
    except (IOError, OSError):
        return None
    if not _cover_target_ok(subdir, rel_path):
        return None
    return os.path.normpath(os.path.join(str(subdir), rel_path.replace('\\', '/')))


def collect_expected(dirpath):
    """Compute the set of .thumbs/ filenames generate_gallery.py owns here
    (thumbnails, LRs, location snapshots; video thumbs and cover dir-thumbs
    included).

    Returns None when the source directory cannot be scanned - callers MUST
    then skip the directory instead of treating every asset as orphaned.
    """
    expected_thumbs = set()
    expected_lr = set()
    expected_maps = set()
    unknown_dir_thumbs = False
    source_count = 0
    try:
        entries = list(os.scandir(dirpath))
    except (PermissionError, OSError) as e:
        print(f"  [WARN] Error scanning {dirpath}: {e}")
        return None
    for entry in entries:
        try:
            if entry.is_file():
                ext = Path(entry.name).suffix.lower()
                if ext in IMAGE_EXTENSIONS:
                    source_count += 1
                    expected_thumbs.add(asset_key(entry.name) + '_thumb.jpg')
                    expected_lr.add(asset_key(entry.name) + '_LR.jpg')
                    # Superset rule for maps: GPS state is not knowable here
                    # without opening every file, so a map is expected for
                    # EVERY image - orphan means "source gone", never "no GPS".
                    expected_maps.add(asset_key(entry.name) + '_map_near.jpg')
                    expected_maps.add(asset_key(entry.name) + '_map_mid.jpg')
                    expected_maps.add(asset_key(entry.name) + '_map_far.jpg')
                elif ext in VIDEO_EXTENSIONS:
                    expected_thumbs.add(asset_key(entry.name) + '_video_thumb.jpg')
            elif entry.is_dir() and entry.name not in EXCLUDED_DIRS:
                cover = resolve_cover(Path(entry.path))
                if cover:
                    expected_thumbs.add(asset_key(os.path.basename(cover)) + '_dir_thumb.jpg')
                else:
                    # No resolvable cover: we cannot know which file the folder
                    # preview uses, so never orphan dir thumbs here.
                    unknown_dir_thumbs = True
        except OSError as e:
            print(f"  [WARN] Error scanning {dirpath}: {e}")
            return None
    return {'thumbs': expected_thumbs, 'lr': expected_lr, 'maps': expected_maps,
            'unknown_dir_thumbs': unknown_dir_thumbs, 'source_count': source_count}


# Suffixes of every file the generator owns in .thumbs/ (2026-12-19 audit:
# the three orphan scanners were near-identical copies that had already
# drifted). DERIVED_SUFFIXES drives the --all sweep; the individual orphan
# scanners pass the matching per-kind tuples below (_thumb.jpg / _LR.jpg /
# _MAP_SUFFIXES) - keep them in sync with this list when adding a kind.
_MAP_SUFFIXES = ('_map_near.jpg', '_map_mid.jpg', '_map_far.jpg')
DERIVED_SUFFIXES = ('_thumb.jpg', '_LR.jpg') + _MAP_SUFFIXES


def _scan_orphans(directory, suffixes, expected_set, keep_suffixes=()):
    """Files in `directory` matching `suffixes` whose names the generator no
    longer owns (not in `expected_set`). Names ending in `keep_suffixes` are
    always spared (the dir-thumb guard). A scan failure is never evidence of
    orphanhood: it returns [] after warning."""
    orphans = []
    try:
        for entry in os.scandir(directory):
            name = entry.name
            if not entry.is_file() or not name.endswith(suffixes):
                continue
            if name in expected_set:
                continue
            if name.endswith(keep_suffixes):
                continue
            orphans.append(entry.path)
    except (PermissionError, OSError) as e:
        print(f"  [WARN] Error scanning {directory}: {e}")
        return []
    return orphans


def cleanup_thumbs(thumbs_dir, expected):
    """Return orphaned thumbnails (names not owned by the generator anymore)."""
    keep = ('_dir_thumb.jpg',) if expected['unknown_dir_thumbs'] else ()
    return _scan_orphans(thumbs_dir, ('_thumb.jpg',), expected['thumbs'], keep)


def cleanup_lr(lr_dir, expected):
    """Return orphaned LR files. Location-agnostic: filters by _LR.jpg name,
    and LRs live in .thumbs/ since the layout move."""
    return _scan_orphans(lr_dir, ('_LR.jpg',), expected['lr'])


def cleanup_maps(thumbs_dir, expected):
    """Return orphaned location-snapshot files (<key>_map_near/mid/far.jpg).
    Superset rule from collect_expected: a map is expected for every image,
    so a map is orphaned exactly when its source image is gone."""
    return _scan_orphans(thumbs_dir, _MAP_SUFFIXES, expected['maps'])


def find_broken_covers(dirpath):
    """Report .folder_cover files that point nowhere sensible.

    Returns a list of BROKEN (0 or 1 per directory) - reported, never
    deleted: a cover is user config, and the generator already falls
    through to a default cover when one is broken. The lenient read
    matches resolve_cover, so a cover is 'broken' for the same reason
    here as anywhere else.
    """
    cover_file = dirpath / '.thumbs' / '.folder_cover'
    if not cover_file.is_file():
        cover_file = dirpath / '.folder_cover'
    if not cover_file.is_file():
        return []

    try:
        rel_path = cover_file.read_text(encoding='utf-8', errors='replace').strip()
    except (IOError, OSError):
        # Transient I/O failure is not evidence of anything
        return []

    if not _cover_target_ok(dirpath, rel_path):
        return [str(cover_file)]
    return []


def main():
    parser = argparse.ArgumentParser(
        description='Remove orphaned generated files (thumbnails, LRs) from galleries.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Preview is the default - nothing is deleted without --apply.

Examples:
  python cleanup_gallery.py galleries/               # Preview orphaned files
  python cleanup_gallery.py galleries/ --apply       # Delete them
  python cleanup_gallery.py galleries/ --all         # Preview removing everything
  python cleanup_gallery.py galleries/ --all --apply # Remove all generated files
"""
    )
    
    parser.add_argument(
        'root',
        default='galleries',
        nargs='?',
        help='Root gallery directory (default: galleries)'
    )
    
    parser.add_argument(
        '--dry-run', '-n',
        action='store_true',
        help='Preview deletions without actually deleting (the default; kept '
             'for explicitness and backwards compatibility)'
    )
    
    parser.add_argument(
        '--apply',
        action='store_true',
        help='Actually delete (without this flag the run only previews)'
    )
    
    parser.add_argument(
        '--verbose', '-v',
        action='store_true',
        help='Show detailed source file counts per directory'
    )
    
    parser.add_argument(
        '--all',
        action='store_true',
        help='Remove ALL generated files (user content in .thumbs/ is spared; '
             'add --apply to actually delete)'
    )
    
    args = parser.parse_args()
    if args.dry_run and args.apply:
        parser.error('--dry-run and --apply are mutually exclusive')
    root_path = Path(args.root).resolve()
    
    if not root_path.is_dir():
        print(f"Error: Directory not found: {root_path}")
        return 1
    
    if args.all:
        return cleanup_all(root_path, dry_run=not args.apply)
    
    # Original orphan cleanup mode
    total_source_files = 0
    total_thumbs_found = 0
    total_lr_found = 0
    total_maps_found = 0
    total_covers_found = 0
    total_thumbs_deleted = 0
    total_lr_deleted = 0
    total_maps_deleted = 0
    total_covers_broken = 0
    total_legacy_lr_dirs = 0
    total_bytes_freed = 0
    
    print(f"Scanning: {root_path}")
    print("-" * 60)
    
    # Walk through all directories. Dot dirs are pruned rather than skipped
    # after the fact: they were never processed anyway, and descending into
    # .git/objects just to discard every child is wasted work (2026-12-19
    # audit). The root itself ('.') is not a dot dir NAME and is processed.
    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = [d for d in dirnames if not d.startswith('.')]
        current_path = Path(dirpath)
        rel_path = current_path.relative_to(root_path)

        # Compute expected generated assets (None = scan failed, never delete)
        expected = collect_expected(current_path)
        if expected is None:
            continue
        total_source_files += expected['source_count']
        
        if args.verbose:
            print(f"\n{rel_path or 'root'}: {expected['source_count']} source file(s)")
        
        # Check .thumbs directory - it holds thumbnails, LRs and location
        # snapshots now
        thumbs_dir = current_path / '.thumbs'
        if thumbs_dir.is_dir():
            orphaned_thumbs = cleanup_thumbs(thumbs_dir, expected)
            orphaned_lr = cleanup_lr(thumbs_dir, expected)
            orphaned_maps = cleanup_maps(thumbs_dir, expected)
            
            # Count thumbnails, LRs and location snapshots in this directory
            try:
                thumb_count = sum(1 for e in os.scandir(thumbs_dir) if e.is_file() and e.name.endswith('_thumb.jpg'))
                lr_count = sum(1 for e in os.scandir(thumbs_dir) if e.is_file() and e.name.endswith('_LR.jpg'))
                map_count = sum(1 for e in os.scandir(thumbs_dir) if e.is_file() and (e.name.endswith('_map_near.jpg') or e.name.endswith('_map_mid.jpg') or e.name.endswith('_map_far.jpg')))
                total_thumbs_found += thumb_count
                total_lr_found += lr_count
                total_maps_found += map_count
                if args.verbose and (thumb_count or lr_count or map_count):
                    print(f"    .thumbs/: {thumb_count} thumbnail(s), {lr_count} LR file(s), {map_count} snapshot(s)")
            except (PermissionError, OSError) as e:
                # Every other scan-failure site in this file warns; silent
                # under-reporting here was the odd one out (2026-12-19 audit)
                print(f"  [WARN] Error counting {thumbs_dir}: {e}")
            
            if orphaned_thumbs:
                thumb_paths = [str(Path(p).relative_to(root_path)) for p in orphaned_thumbs]
                thumb_sizes = sum(os.path.getsize(p) for p in orphaned_thumbs if Path(p).exists())
                print(f"\n{rel_path}/.thumbs/")
                print(f"  {len(orphaned_thumbs)} orphaned thumbnail(s): {thumb_paths}")
                total_thumbs_deleted += len(orphaned_thumbs)
                total_bytes_freed += thumb_sizes
            
            if orphaned_lr:
                lr_paths = [str(Path(p).relative_to(root_path)) for p in orphaned_lr]
                lr_sizes = sum(os.path.getsize(p) for p in orphaned_lr if Path(p).exists())
                print(f"\n{rel_path}/.thumbs/")
                print(f"  {len(orphaned_lr)} orphaned LR file(s): {lr_paths}")
                total_lr_deleted += len(orphaned_lr)
                total_bytes_freed += lr_sizes
            
            if orphaned_maps:
                map_paths = [str(Path(p).relative_to(root_path)) for p in orphaned_maps]
                map_sizes = sum(os.path.getsize(p) for p in orphaned_maps if Path(p).exists())
                print(f"\n{rel_path}/.thumbs/")
                print(f"  {len(orphaned_maps)} orphaned location snapshot(s): {map_paths}")
                total_maps_deleted += len(orphaned_maps)
                total_bytes_freed += map_sizes
        
        # Legacy .lr/ directories: reported, never deleted in orphan mode -
        # LRs live in .thumbs/ now; migrate_layout.py moves them, --all removes them
        lr_dir = current_path / '.lr'
        if lr_dir.is_dir():
            try:
                legacy_lr = sum(1 for e in os.scandir(lr_dir) if e.is_file())
            except (PermissionError, OSError):
                legacy_lr = 0
            print(f"\n{rel_path}/.lr/")
            print(f"  [WARN] legacy .lr/ dir ({legacy_lr} file(s)) - run migrate_layout.py (or cleanup --all); NOT deleted here")
            total_legacy_lr_dirs += 1
        
        # Check .folder_cover - user config: reported, never deleted
        cover_file = current_path / '.thumbs' / '.folder_cover'
        if not cover_file.is_file():
            cover_file = current_path / '.folder_cover'
        if cover_file.is_file():
            total_covers_found += 1
            broken_covers = find_broken_covers(current_path)
            if broken_covers:
                cover_paths = [str(Path(p).relative_to(root_path)) for p in broken_covers]
                print(f"\n{rel_path}/.folder_cover")
                print(f"  [WARN] broken cover, NOT deleted (user config - fix by hand): {cover_paths}")
                total_covers_broken += len(broken_covers)
    
    # Summary before deletion
    print("\n" + "=" * 60)
    print(f"Summary:")
    print(f"  Source files found: {total_source_files}")
    print(f"  Thumbnails found: {total_thumbs_found} ({total_thumbs_deleted} orphaned)")
    print(f"  LR files found: {total_lr_found} ({total_lr_deleted} orphaned)")
    print(f"  Location snapshots found: {total_maps_found} ({total_maps_deleted} orphaned)")
    print(f"  Folder covers found: {total_covers_found} ({total_covers_broken} broken, reported not deleted)")
    print(f"  Legacy .lr dirs: {total_legacy_lr_dirs} (reported only - migrate_layout.py or --all)")
    print(f"  Total size to free: {total_bytes_freed / 1024 / 1024:.2f} MB")
    
    if not args.apply:
        print("\n[Preview - nothing deleted; rerun with --apply to delete]")
        return 0
    
    # Delete orphaned files
    print("\nDeleting orphaned files...")
    
    deleted = {'thumb': 0, 'LR': 0, 'map': 0}
    deleted_bytes = 0
    
    for dirpath, dirnames, filenames in os.walk(root_path):
        # Same dot-dir pruning as the preview walk - the two walks must agree
        # on scope (2026-12-19 audit)
        dirnames[:] = [d for d in dirnames if not d.startswith('.')]
        current_path = Path(dirpath)
        
        expected = collect_expected(current_path)
        if expected is None:
            # Could not scan sources - delete nothing in this directory
            continue
        
        # Delete orphaned derived files (thumbnails, LRs, location snapshots)
        thumbs_dir = current_path / '.thumbs'
        if thumbs_dir.is_dir():
            for paths, kind in ((cleanup_thumbs(thumbs_dir, expected), 'thumb'),
                                (cleanup_lr(thumbs_dir, expected), 'LR'),
                                (cleanup_maps(thumbs_dir, expected), 'map')):
                for path in paths:
                    try:
                        size = os.path.getsize(path)
                        os.remove(path)
                        deleted[kind] += 1
                        deleted_bytes += size
                    except OSError as e:
                        print(f"  [ERROR] Failed to delete {path}: {e}")
        
        # .folder_cover is never deleted here - see find_broken_covers.

    print("\nDone! Deleted:")
    print(f"  - {deleted['thumb']} thumbnail(s)")
    print(f"  - {deleted['LR']} LR file(s)")
    print(f"  - {deleted['map']} location snapshot(s)")
    print(f"  - Freed {deleted_bytes / 1024 / 1024:.2f} MB")
    
    return 0


def cleanup_all(root_path, dry_run=False):
    """Remove ALL generated files and directories."""
    deleted_files = []
    deleted_dirs = []
    total_freed = 0
    
    print(f"Removing all generated files from: {root_path}")
    print("-" * 60)
    
    # Walk through all directories
    for dirpath, dirnames, filenames in os.walk(root_path, topdown=False):
        current_path = Path(dirpath)
        rel_path = current_path.relative_to(root_path)
        
        # Skip hidden directories - .git included. (The old comment claimed
        # .git was not touched while the code let the walk descend into it;
        # 2026-12-19 audit. Pruning instead of skipping also stops the walk
        # entering .git/objects at all.) The root itself is '.' - a directory
        # to process, not one to skip.
        dirnames[:] = [d for d in dirnames if not d.startswith('.')]
        if any(part.startswith('.') for part in rel_path.parts if part != '.'):
            continue
        
        # Remove index.html files (only ones we generated, never hand-authored pages)
        if 'index.html' in filenames:
            html_file = current_path / 'index.html'
            try:
                # cover-toast sits near </body>, so scan the whole file
                content = html_file.read_text(encoding='utf-8', errors='replace')
                if GENERATED_HTML_MARKER not in content:
                    print(f"  [SKIP] Not generated by gallery tool: {html_file}")
                else:
                    size = os.path.getsize(html_file)
                    if not dry_run:
                        html_file.unlink()
                    deleted_files.append((html_file, size))
                    total_freed += size
            except OSError as e:
                print(f"  [ERROR] Failed to delete {html_file}: {e}")
        
        # Remove generated files from .thumbs/ - sparing user content that
        # may live there now. Only names the generator can own (DERIVED_
        # SUFFIXES) are deleted; anything else - .folder_cover choices,
        # retired .caption sidecars, or a file dropped in by hand - is
        # reported and spared (2026-12-19 audit: --all used to delete
        # everything except exactly two patterns, contradicting its own
        # "user content in .thumbs/ is spared" help text).
        thumbs_dir = current_path / '.thumbs'
        if thumbs_dir.is_dir():
            try:
                spared = []
                freed = 0
                for entry in os.scandir(thumbs_dir):
                    if not entry.is_file():
                        continue  # unexpected subdirs inside .thumbs: left untouched
                    if not entry.name.endswith(DERIVED_SUFFIXES):
                        spared.append(entry.name)
                        continue
                    size = os.path.getsize(entry.path)
                    if not dry_run:
                        os.remove(entry.path)
                    freed += size
                # Drop the directory only when it is provably empty after the
                # sweep (spared user content or stray subdirs keep it alive),
                # and only list it as removed when that actually happened.
                dir_removed = dry_run
                if not dry_run:
                    try:
                        if not any(True for _ in os.scandir(thumbs_dir)):
                            thumbs_dir.rmdir()
                            dir_removed = True
                    except OSError:
                        pass
                if spared:
                    print(f"  [KEEP] {rel_path}/.thumbs/: user content spared - {spared}")
                if dir_removed:
                    deleted_dirs.append((thumbs_dir, freed))
                total_freed += freed
            except OSError as e:
                print(f"  [ERROR] Failed to clean {thumbs_dir}: {e}")
        
        # Remove legacy .lr directories (LRs live in .thumbs/ now; --all
        # clears the old location too)
        lr_dir = current_path / '.lr'
        if lr_dir.is_dir():
            try:
                lr_size = sum(
                    os.path.getsize(os.path.join(dirpath2, f))
                    for dirpath2, _, files in os.walk(lr_dir)
                    for f in files
                )
                if not dry_run:
                    import shutil
                    shutil.rmtree(lr_dir)
                deleted_dirs.append((lr_dir, lr_size))
                total_freed += lr_size
            except OSError as e:
                print(f"  [ERROR] Failed to delete {lr_dir}: {e}")
    
    # Summary
    print("\n" + "=" * 60)
    print("Summary:")
    print(f"  Files deleted: {len(deleted_files)}")
    for f, size in deleted_files:
        print(f"    - {f.relative_to(root_path)} ({size:,} bytes)")
    print(f"  Directories removed: {len(deleted_dirs)}")
    for d, size in deleted_dirs:
        print(f"    - {d.relative_to(root_path)} ({size:,} bytes)")
    print(f"  Total freed: {total_freed / 1024 / 1024:.2f} MB")
    
    if dry_run:
        print("\n[Dry run - no files deleted]")
    else:
        print("\nDone! All generated files removed.")
    
    return 0


if __name__ == '__main__':
    sys.exit(main())
