#!/usr/bin/env python3
"""Run cleanup_gallery.py over every www_* directory under a base path.

Companion to generate_all.py (same CLI shape). Intended for the server, where
the site repos live beside each other under the web root: www_chess, www_daa,
www_family, www_misc ... The default base is /var/www, the conventional web root
that Debian/Ubuntu ship for both apache2 and nginx. This fleet's Apache serves
DocumentRoot /data/www, which /var/www is a symlink to, so the default finds
those site dirs too. When the configured base holds nothing matching, the run
names the base that does rather than reporting zero.

For each matching directory it runs cleanup_gallery.py in place, reporting
orphaned .thumbs/.lr assets. PREVIEW IS THE DEFAULT (2026-12-19 audit: the
bare run used to delete, against the repo's "deletion tools preview unless
told to apply" rule) - pass --apply for real deletion. Failures are logged
and the run continues; exit code is non-zero if any directory failed.

Examples (on the server):
  python3 cleanup_all.py                         # preview all sites
  python3 cleanup_all.py --apply                 # actually clean all sites
  python3 cleanup_all.py --dry-run               # preview (explicit)
  python3 cleanup_all.py --base /data/www        # name the DocumentRoot directly
  python3 cleanup_all.py --base /var/www/html    # a stock box's document root
  python3 cleanup_all.py --only www_daa          # just one
  python3 cleanup_all.py --exclude www_sothh     # everything except
  python3 cleanup_all.py -- --all --apply        # remove ALL generated files

Cron (after the generation job) - nightly PREVIEW by default, so the log
fills with what would be deleted and nothing is removed unattended; add
--apply only when unattended deletion is wanted:
  45 1 * * * cd /var/www && /usr/bin/python3 cleanup_all.py >> /var/www/gallery_clean_cron.log 2>&1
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
ENV_BASE = 'CLEANUP_BASE'
SCRIPT_CANDIDATES = [
    '/data/www/simpleGraphy/cleanup_gallery.py',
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
        sys.exit(f'ERROR: cleanup_gallery.py not found at {explicit}')
    candidates = [Path(__file__).resolve().parent / 'cleanup_gallery.py']
    candidates.extend(Path(c) for c in SCRIPT_CANDIDATES)
    env = os.environ.get('CLEANUP_SCRIPT')
    if env:
        candidates.insert(0, Path(env))
    for c in candidates:
        if c.is_file():
            return c
    sys.exit('ERROR: cleanup_gallery.py not found (use --script or CLEANUP_SCRIPT)')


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


def main():
    argv = sys.argv[1:]
    passthrough = []
    if '--' in argv:
        i = argv.index('--')
        argv, passthrough = argv[:i], argv[i + 1:]

    parser = argparse.ArgumentParser(
        description='Run cleanup_gallery.py over every www_* directory.',
        epilog='Flags after -- are passed through to cleanup_gallery.py '
               '(e.g. -- --all --apply or -- --verbose)')
    parser.add_argument('--base', default=os.environ.get(ENV_BASE, DEFAULT_BASE),
                        help=f'Base directory to scan (default: {DEFAULT_BASE}, '
                             f'or ${ENV_BASE})')
    parser.add_argument('--pattern', default=DEFAULT_PATTERN,
                        help=f'Glob for subdirectories (default: {DEFAULT_PATTERN})')
    parser.add_argument('--script', default=None,
                        help='Path to cleanup_gallery.py (default: auto-detect)')
    # nargs='+' so a value-less --only is an argparse error: with '*' an
    # empty list is falsy and the run silently fell through to the full
    # pattern scan - a scope-narrowing flag that silently broadened, on a
    # deletion tool (2026-12-19 audit)
    parser.add_argument('--only', nargs='+', metavar='NAME',
                        help='Process only these directory names')
    parser.add_argument('--exclude', nargs='*', metavar='PATTERN',
                        help='Skip directories matching these glob patterns')
    parser.add_argument('--dry-run', '-n', action='store_true',
                        help='Forward --dry-run to cleanup_gallery.py (the '
                             'default is preview anyway; explicit is fine)')
    parser.add_argument('--apply', action='store_true',
                        help='Forward --apply to cleanup_gallery.py (actually '
                             'delete; without it every site is preview only)')
    parser.add_argument('--all', action='store_true',
                        help='Pass --all to cleanup_gallery.py (remove all generated files)')
    parser.add_argument('--verbose', '-v', action='store_true',
                        help='Pass --verbose to cleanup_gallery.py')
    parser.add_argument('--timeout', type=int, default=0,
                        help='Per-directory timeout in seconds (0 = none)')
    parser.add_argument('names', nargs='*', metavar='DIR',
                        help='Explicit directory names to process (overrides --pattern)')
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        parser.error(f"unrecognized arguments before '--': {' '.join(unknown)} "
                     f"(flags for cleanup_gallery.py belong after --)")

    if args.dry_run:
        passthrough.append('--dry-run')
    if args.apply:
        passthrough.append('--apply')
    if args.all:
        passthrough.append('--all')
    if args.verbose:
        passthrough.append('--verbose')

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

    log(f'cleanup_all: {len(targets)} director'
        f'{"y" if len(targets) == 1 else "ies"} under {base} | script={script}')

    # (The old pre-loop that logged "SKIP ... not a directory" was redundant:
    # the main loop below records non-dirs as 'missing' anyway - 2026-12-19
    # audit. cleanup_gallery.py prints its own plan per directory.)

    results = []
    for t in targets:
        if not t.is_dir():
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
