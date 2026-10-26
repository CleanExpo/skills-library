#!/usr/bin/env python3
"""Idempotent installer for the Guardian watchers (macOS only). Copies guardian-watcher.py, jev-cap-watcher.py
and jobs_lock.py from ../scripts to ~/.local/bin. A differing existing file is first saved as <name>.bak-<YYYYMMDD-HHMMSS>.
Never touches launchd: the plists in ../launchd are reference copies; loading them is a separate, deliberate step.
Usage: install_guardian.py [--dry-run]"""
import datetime, filecmp, os, shutil, sys

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
FILES = ("guardian-watcher.py", "jev-cap-watcher.py", "jobs_lock.py")

def main(argv):
    dry = "--dry-run" in argv
    if sys.platform != "darwin":
        print("install_guardian: macOS only, nothing done"); return 1
    dest = os.path.join(os.path.expanduser("~"), ".local", "bin")
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"{'DRY RUN: ' if dry else ''}installing to {dest}")
    if not dry:
        os.makedirs(dest, exist_ok=True)
    for name in FILES:
        src, dst = os.path.join(SRC, name), os.path.join(dest, name)
        if not os.path.exists(src):
            print(f"MISSING source {src}"); return 1
        if os.path.exists(dst) and filecmp.cmp(src, dst, shallow=False):
            print(f"unchanged  {name}"); continue
        if os.path.exists(dst):
            print(f"backup     {name} -> {name}.bak-{stamp}")
            if not dry:
                shutil.copy2(dst, f"{dst}.bak-{stamp}")
        print(f"{'would copy' if dry else 'copied    '} {name}")
        if not dry:
            shutil.copyfile(src, dst)
            os.chmod(dst, 0o755 if name.endswith("-watcher.py") else 0o644)
    print("launchd not touched")
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
