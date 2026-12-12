#!/usr/bin/env python3
"""Install (idempotently) the launchd agent that runs receipt_autopublish.py every 2 minutes.

macOS only. Re-running replaces our own plist and reloads it. `--uninstall` removes it.
Log: ~/Library/Logs/receipt-autopublish.log

Safety: a file already at the plist path is replaced only if it is ours (same Label and it
runs receipt_autopublish.py). Anything else is left untouched and the install refuses. The
new plist is written to a temp file and swapped in atomically; if launchd rejects it, the
previous plist is restored and reloaded, so a failed install never leaves the job stopped.
"""
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

LABEL = "com.unitegroup.receipt-autopublish"
HOME = Path.home()
PLIST = HOME / "Library/LaunchAgents" / f"{LABEL}.plist"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts/receipt_autopublish.py"
LOG = HOME / "Library/Logs/receipt-autopublish.log"
# Ownership proof: a foreign plist cannot carry our marker by accident.
MARKER_KEY = "X-Installed-By"
MARKER = "pr-release-gate/install-receipt-autopublish.py"
SCRIPT_SUFFIX = "skills/pr-release-gate/scripts/receipt_autopublish.py"
# The job runs the script from the verified read-only copy of origin/main through the stable
# launcher release_copy.py install puts here (UNI-3944), never from the live ~/.claude.
LAUNCHER = HOME / ".claude-release" / "release_copy.py"


def is_ours(path: Path) -> bool:
    """True when the plist at path is one this installer wrote."""
    try:
        data = plistlib.loads(path.read_bytes())
    except Exception:
        return False
    args = data.get("ProgramArguments")
    if not (data.get("Label") == LABEL and data.get(MARKER_KEY) == MARKER and isinstance(args, list)):
        return False
    live = len(args) == 2 and str(args[1]).endswith(SCRIPT_SUFFIX)  # written before UNI-3944
    copy = len(args) == 4 and args[2] == "run" and args[3] == SCRIPT_SUFFIX
    return live or copy


def launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def stop_job(domain: str) -> bool:
    """Unload our job. A bootout that fails while the job is still loaded is a failure;
    one that fails because nothing was loaded is fine."""
    if launchctl("bootout", f"{domain}/{LABEL}").returncode == 0:
        return True
    return launchctl("print", f"{domain}/{LABEL}").returncode != 0


def main() -> int:
    if sys.platform != "darwin":
        print("receipt-autopublish: launchd install is macOS only; skipped")
        return 0
    domain = f"gui/{os.getuid()}"
    occupied = os.path.lexists(PLIST)  # a dangling symlink counts as occupied
    if occupied and (PLIST.is_symlink() or not PLIST.is_file() or not is_ours(PLIST)):
        print(f"receipt-autopublish: {PLIST} exists and is not ours (or is a symlink); refusing to touch it")
        return 1
    previous = PLIST.read_bytes() if occupied else None
    if "--uninstall" in sys.argv:
        if not occupied:
            print("receipt-autopublish: no plist of ours to remove; nothing done")
            return 0
        if not stop_job(domain):
            print("receipt-autopublish: could not unload the running job; plist kept")
            return 1
        PLIST.unlink(missing_ok=True)
        print(f"receipt-autopublish: removed {PLIST}")
        return 0
    if not LAUNCHER.is_file():
        print(f"receipt-autopublish: no release copy launcher at {LAUNCHER}; run "
              f"python3 {SCRIPT.with_name('release_copy.py')} install first. Nothing changed.")
        return 1
    python = shutil.which("python3", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin") or "/usr/bin/python3"
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    payload = plistlib.dumps({
        "Label": LABEL,
        MARKER_KEY: MARKER,
        "ProgramArguments": [python, str(LAUNCHER), "run", SCRIPT_SUFFIX],
        "StartInterval": 120,
        "RunAtLoad": True,
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
        "EnvironmentVariables": {
            "PATH": f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "HOME": str(HOME),
        },
    })
    fd, tmp = tempfile.mkstemp(dir=PLIST.parent, prefix=f".{LABEL}.", suffix=".tmp")
    failure = None
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        if occupied and not stop_job(domain):  # only ever stop a job whose plist we proved is ours
            Path(tmp).unlink(missing_ok=True)
            print("receipt-autopublish: could not unload the running job; left as it was")
            return 1
        os.replace(tmp, PLIST)
        cp = launchctl("bootstrap", domain, str(PLIST))
        if cp.returncode:
            failure = f"bootstrap failed: {cp.stderr.strip()}"
    except BaseException as exc:  # any failure after bootout must put the old job back
        failure = f"{type(exc).__name__}: {exc}"
    if failure:
        print(f"receipt-autopublish: install failed ({failure}); rolling back")
        Path(tmp).unlink(missing_ok=True)
        if previous is None:
            PLIST.unlink(missing_ok=True)
        else:
            PLIST.write_bytes(previous)
            back = launchctl("bootstrap", domain, str(PLIST))
            if back.returncode:
                print(f"receipt-autopublish: ROLLBACK FAILED, previous job is not loaded: {back.stderr.strip()}")
            else:
                print("receipt-autopublish: restored and reloaded the previous plist")
        return 1
    print(f"receipt-autopublish: loaded {LABEL} (every 120s), log {LOG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
