#!/usr/bin/env python3
"""Generate galleries for every www_* directory under a base path.

Intended for the server, where the site dirs live beside each other under the web
root: www_chess, www_daa, www_family, www_misc, www_sothh ... The default base is
/var/www, the conventional web root that Debian/Ubuntu ship for both apache2 and
nginx. This fleet's Apache serves DocumentRoot /data/www, which /var/www is a
symlink to, so the default finds those site dirs too. When the configured base
holds nothing matching, the run names the base that does rather than reporting zero.

For each matching directory it runs generate_gallery.py in place, so every
directory with images gets an index.html + .thumbs/. Failures are logged and
the run continues; exit code is non-zero if any directory failed.

Examples (on the server):
  python3 generate_all.py                          # all www_* under /var/www
  python3 generate_all.py --dry-run                # show what would run
  python3 generate_all.py --base /data/www         # name the DocumentRoot directly
  python3 generate_all.py --base /var/www/html     # a stock box's document root
  python3 generate_all.py --only www_daa www_misc  # just these
  python3 generate_all.py --exclude www_sothh      # everything except
  python3 generate_all.py --slideshow --random  # common flags work directly
  python3 generate_all.py --maps                 # location snapshots too
  python3 generate_all.py --force -- --thumb-size 300

Cron (daily 01:30, after the main gallery job):
  30 1 * * * cd /var/www && /usr/bin/python3 generate_all.py >> /var/www/gallery_all_cron.log 2>&1
"""

import argparse
import fnmatch
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_BASE = '/var/www'
DEFAULT_PATTERN = 'www_*'
ENV_BASE = 'GALLERY_BASE'
# The script's own directory is searched first (appended in find_script);
# this list is the fallback for when it runs from somewhere else.
SCRIPT_CANDIDATES = [
    '/data/www/simpleGraphy/generate_gallery.py',
]
# The bases worth naming in a hint when the configured one turns up empty.
# /var/www is the default because it is the conventional web root: Debian/Ubuntu
# ship it for both apache2 and nginx. On this fleet's server /var/www is a symlink
# to /data/www, where Apache's DocumentRoot actually lives, so the default finds the
# site dirs there as well - and because the two are one tree, the hint collapses
# them instead of offering the same directory twice.
ALT_BASES = ('/var/www', '/var/www/html', '/data/www')


def ts():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def log(msg):
    print(f'[{ts()}] {msg}', flush=True)


def base_hints(base, pattern):
    """A one-line hint naming the other plausible bases that do hold directories
    matching `pattern`, or '' when there is nothing useful to suggest."""
    # resolve() with the default strict=False never raises on a missing base
    # (the old try/except handler was unreachable - 2026-12-19 audit)
    here = base.resolve()
    hits, seen = [], set()
    for cand in ALT_BASES:
        p = Path(cand)
        if not p.is_dir():
            continue
        try:
            real = p.resolve()
            if real in seen or (here is not None and real == here):
                continue
            seen.add(real)
            n = sum(1 for d in p.iterdir()
                    if d.is_dir() and not d.is_symlink()
                    and fnmatch.fnmatch(d.name, pattern))
        except OSError:
            continue
        if n:
            hits.append(f'{p} ({n} matching)')
    if not hits:
        return ''
    return (f'hint: no {pattern!r} directories under {base}, but '
            f'{" and ".join(hits)} do; rerun with --base DIR'
            f' or set {ENV_BASE}')


def find_script(explicit):
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p
        sys.exit(f'ERROR: generate_gallery.py not found at {explicit}')
    candidates = []
    here = Path(__file__).resolve().parent / 'generate_gallery.py'
    candidates.append(here)
    candidates.extend(Path(c) for c in SCRIPT_CANDIDATES)
    env = os.environ.get('GALLERY_SCRIPT')
    if env:
        candidates.insert(0, Path(env))
    for c in candidates:
        if c.is_file():
            return c
    sys.exit('ERROR: generate_gallery.py not found (use --script or GALLERY_SCRIPT)')


def run_with_timeout(cmd, timeout):
    """Run cmd, killing the whole process tree on timeout (not just the direct child)."""
    kwargs = {}
    if os.name == 'posix':
        kwargs['start_new_session'] = True
    else:
        kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        proc.communicate(timeout=timeout or None)
        return proc.returncode
    except subprocess.TimeoutExpired:
        if os.name == 'posix':
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                proc.kill()
        else:
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)],
                           capture_output=True)
        proc.communicate()
        raise


# generate_gallery.py flags accepted directly on generate_all.py (before --).
# Only flags generate_gallery.py actually defines may be lifted: a name it does
# not accept would be forwarded and exit the child with argparse error 2.
GEN_BOOL_FLAGS = {'--slideshow', '--random', '--auto-faces', '--maps', '--maps-only'}
GEN_VALUE_FLAGS = {'--thumb-size', '--random-depth', '--map-size', '--map-width-near',
                   '--map-width-mid', '--map-width-far', '--map-delay', '--tile-cache'}


def main():
    argv = sys.argv[1:]
    passthrough = []
    if '--' in argv:
        i = argv.index('--')
        argv, passthrough = argv[:i], argv[i + 1:]

    # Lift the common generator flags out of our own argv so the frequent
    # invocation works: `generate_all.py --slideshow --random`. Unknown flags
    # still error below, so typos can't silently reach the generator.
    head = []
    seen = set()
    j = 0
    while j < len(argv):
        a = argv[j]
        if a in GEN_BOOL_FLAGS:
            # A repeated flag used to be silently deduped for bools and
            # SILENTLY VALUE-DROPPED for value flags (the second occurrence's
            # argument was consumed and thrown away). Now it is an error.
            if a in seen:
                sys.exit(f'duplicate flag {a} - pass it once')
            seen.add(a)
            if a not in passthrough:
                passthrough.append(a)
            j += 1
            continue
        if a in GEN_VALUE_FLAGS and j + 1 < len(argv):
            if a in seen:
                sys.exit(f'duplicate flag {a} - pass it once')
            seen.add(a)
            if a not in passthrough:
                passthrough.extend([a, argv[j + 1]])
            j += 2
            continue
        head.append(a)
        j += 1
    argv = head

    parser = argparse.ArgumentParser(
        description='Run generate_gallery.py over every www_* directory.',
        epilog='Common generate_gallery.py flags (--slideshow --random '
               '--auto-faces --maps --maps-only --thumb-size N --random-depth N '
               '--map-size N --map-width-near M --map-width-mid M --map-width-far M --map-delay S '
               '--tile-cache DIR) work directly; all others go after -- '
               '(e.g. -- --some-flag)')
    parser.add_argument('--base', default=os.environ.get(ENV_BASE, DEFAULT_BASE),
                        help=f'Base directory to scan (default: {DEFAULT_BASE}, '
                             f'or ${ENV_BASE})')
    parser.add_argument('--pattern', default=DEFAULT_PATTERN,
                        help=f'Glob for subdirectories (default: {DEFAULT_PATTERN})')
    parser.add_argument('--script', default=None,
                        help='Path to generate_gallery.py (default: auto-detect)')
    # nargs='+' so a value-less --only is an argparse error: with '*' an
    # empty list is falsy and the run silently falls through to the full
    # pattern scan - a scope-narrowing flag that silently broadens (the same
    # trap cleanup_all.py had; 2026-12-19 audit)
    parser.add_argument('--only', nargs='+', metavar='NAME',
                        help='Process only these directory names')
    parser.add_argument('--exclude', nargs='*', metavar='PATTERN',
                        help='Skip directories matching these glob patterns')
    parser.add_argument('--force', '-f', action='store_true',
                        help='Pass --force to generate_gallery.py')
    parser.add_argument('--timeout', type=int, default=0,
                        help='Per-directory timeout in seconds (0 = none)')
    parser.add_argument('--dry-run', action='store_true',
                        help='List what would be processed, run nothing')
    parser.add_argument('names', nargs='*', metavar='DIR',
                        help='Explicit directory names to process (overrides --pattern)')
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        # Don't silently forward typo'd flags meant for generate_gallery.py;
        # those must go after an explicit --
        parser.error(f"unrecognized arguments before '--': {' '.join(unknown)} "
                     f"(known flags: --slideshow --random --auto-faces --maps "
                     f"--maps-only --thumb-size N --random-depth N --map-size N "
                     f"--map-width-near M --map-width-mid M --map-width-far M --map-delay S "
                     f"--tile-cache DIR; other generate_gallery.py flags belong "
                     f"after --)")
    if args.force:
        passthrough.append('--force')

    base = Path(args.base)
    if not base.is_dir():
        hint = base_hints(base, args.pattern)
        sys.exit(f'ERROR: base directory not found: {base}\n     '
                 + (hint or f'hint: pass --base DIR or set {ENV_BASE}'))

    script = find_script(args.script)

    if args.names:
        targets = [base / n for n in args.names]
    elif args.only:
        targets = [base / n for n in args.only]
    else:
        targets = sorted(p for p in base.iterdir()
                         if p.is_dir() and not p.is_symlink()
                         and fnmatch.fnmatch(p.name, args.pattern))

    if args.exclude:
        targets = [t for t in targets
                   if not any(fnmatch.fnmatch(t.name, pat) for pat in args.exclude)]

    if not targets:
        log(f'No directories matching {args.pattern!r} in {base}')
        hint = base_hints(base, args.pattern)
        if hint:
            log(hint)
        return 0

    log(f'generate_all: {len(targets)} director'
        f'{"y" if len(targets) == 1 else "ies"} under {base} | script={script}')

    if args.dry_run:
        for t in targets:
            status = 'OK' if t.is_dir() else 'MISSING'
            log(f'  [{status}] would run: {sys.executable} {script} {t}'
                + (f' {" ".join(passthrough)}' if passthrough else ''))
        return 0

    results = []
    for t in targets:
        if not t.is_dir():
            log(f'SKIP {t.name}: not a directory')
            results.append((t.name, 'missing', 0.0))
            continue
        cmd = [sys.executable, str(script), str(t)] + passthrough
        log(f'RUN {t.name} ...')
        t0 = time.time()
        try:
            returncode = run_with_timeout(cmd, args.timeout)
            dt = time.time() - t0
            if returncode == 0:
                log(f'DONE {t.name} ({dt:.1f}s)')
                results.append((t.name, 'ok', dt))
            else:
                log(f'FAIL {t.name} (exit {returncode}, {dt:.1f}s)')
                results.append((t.name, f'exit {returncode}', dt))
        except subprocess.TimeoutExpired:
            dt = time.time() - t0
            log(f'FAIL {t.name} (timeout after {dt:.0f}s)')
            results.append((t.name, 'timeout', dt))
        except Exception as e:
            dt = time.time() - t0
            log(f'FAIL {t.name}: {e}')
            results.append((t.name, 'error', dt))

    ok = sum(1 for _, s, _ in results if s == 'ok')
    log(f'=== Summary: {ok}/{len(results)} ok ===')
    for name, status, dt in results:
        log(f'  {name:<20} {status:<10} {dt:>7.1f}s')
    return 0 if ok == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
