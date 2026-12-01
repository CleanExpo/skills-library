#!/usr/bin/env python3
"""Install the shared-knowledge scripts into ~/.local/bin, or report drift from the source.

The SessionStart and Stop hooks on every machine call ~/.local/bin/sot_hook.py, and launchd on the
Mini calls ~/.local/bin/sot_compact.py. Those copies were placed by hand, so they drifted: on
20/11/2026 the MacBook copy was older than the source and had no `board` mode. bootstrap.sh runs
this on every machine.

    python3 install_shared_knowledge.py [--dest DIR]           # install; prints what changed
    python3 install_shared_knowledge.py --check [--dest DIR]   # exit 1 when any copy differs

Install copies a file only when its content differs, backs up the old copy beside it as
<name>.bak-shared-knowledge-<timestamp> (mode 0644, so it is not a command), writes through a
temp file and an atomic rename, and confirms by sha256 that the installed copy matches the
source. Safe to re-run: when everything matches, nothing is written. Exit 1 when a copy could
not be installed or verified.

Order inside one machine is reader first (sot_board, sot_compact, then sot_hook). Across
machines, run it on the Mini before the PC and MacBook (SKILL.md, "Deploying a change").
This installs the scripts only; it does not register hooks in settings.json.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "scripts"
FILES = ("sot_board.py", "sot_compact.py", "sot_hook.py")   # reader first; sot_hook imports sot_board
DEST_DEFAULT = os.path.join(os.path.expanduser("~"), ".local", "bin")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def drift(src: Path, dest: Path) -> list[tuple[str, str]]:
    """[(file, problem)] for every installed copy that is missing or differs from the source."""
    out = []
    for name in FILES:
        s, d = src / name, dest / name
        if not s.is_file():
            out.append((name, "source %s missing" % s))
        elif not d.is_file():
            out.append((name, "not installed at %s" % d))
        elif d.is_symlink():
            out.append((name, "installed %s is a symlink; replace it with a regular file" % d))
        elif not os.access(d, os.X_OK):
            out.append((name, "installed %s is not executable" % d))
        elif sha256(s) != sha256(d):
            out.append((name, "installed %s differs from source (installed %s, source %s)"
                        % (d, sha256(d)[:12], sha256(s)[:12])))
    return out


def check(src: Path, dest: Path) -> int:
    found = drift(src, dest)
    for name, why in found:
        print("shared-knowledge: DRIFT %s: %s" % (name, why))
    if found:
        print("shared-knowledge: fix with: python3 %s" % Path(__file__).resolve())
        return 1
    print("shared-knowledge: OK, %d installed copies in %s match the source" % (len(FILES), dest))
    return 0


def reserve_backup(d: Path, stamp: str) -> Path:
    """Create (exclusively) and return a backup path that did not exist, so an earlier backup is never
    overwritten, even by a second install in the same second or a concurrent installer."""
    for n in range(10000):
        b = d.with_name("%s.bak-shared-knowledge-%s%s" % (d.name, stamp, "" if n == 0 else "-%d" % n))
        try:
            os.close(os.open(b, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
            return b
        except FileExistsError:
            continue
    raise OSError("no free backup name for %s" % d)


def install_one(s: Path, d: Path, stamp: str) -> str:
    """Copy one file if it differs. Returns a line saying what happened. Raises on failure."""
    want = sha256(s)
    if d.is_symlink():
        raise OSError("%s is a symlink; refusing to replace it with a regular file" % d)
    if d.is_file() and sha256(d) == want and os.access(d, os.X_OK):
        return "unchanged %s (%s)" % (d, want[:12])
    msg = "installed %s (%s)" % (d, want[:12])
    if d.exists():
        backup = reserve_backup(d, stamp)
        with open(d, "rb") as r, open(backup, "wb") as w:
            shutil.copyfileobj(r, w)
        msg = "updated %s (%s -> %s), backup %s" % (d, sha256(backup)[:12], want[:12], backup)
    fd, tmp = tempfile.mkstemp(dir=str(d.parent), prefix=".%s-" % d.name)
    try:
        with os.fdopen(fd, "wb") as f, open(s, "rb") as r:
            shutil.copyfileobj(r, f)
        os.chmod(tmp, 0o755)
        os.replace(tmp, d)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    got = sha256(d)
    if got != want:
        raise OSError("%s sha256 %s after install, source is %s" % (d, got[:12], want[:12]))
    return msg


def install(src: Path, dest: Path) -> int:
    missing = [n for n in FILES if not (src / n).is_file()]
    if missing:
        print("shared-knowledge: source missing %s in %s; nothing installed" % (", ".join(missing), src),
              file=sys.stderr)
        return 1
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    rc = 0
    for name in FILES:
        try:
            print("shared-knowledge: " + install_one(src / name, dest / name, stamp))
        except OSError as e:
            print("shared-knowledge: FAILED %s: %s" % (name, e), file=sys.stderr)
            rc = 1
    left = drift(src, dest)
    if left:
        for name, why in left:
            print("shared-knowledge: still drifting %s: %s" % (name, why), file=sys.stderr)
        rc = 1
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dest", default=DEST_DEFAULT, help="install directory (default ~/.local/bin)")
    ap.add_argument("--src", default=str(SRC), help=argparse.SUPPRESS)
    ap.add_argument("--check", action="store_true", help="report drift only; exit 1 on drift")
    a = ap.parse_args(argv)
    src, dest = Path(a.src), Path(a.dest)
    return check(src, dest) if a.check else install(src, dest)


if __name__ == "__main__":
    sys.exit(main())
