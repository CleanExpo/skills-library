#!/usr/bin/env python3
"""Install (idempotently) the launchd agent that runs receipt_autopublish.py every 2 minutes.

macOS only. Re-running rewrites the plist and reloads it. `--uninstall` removes it.
Log: ~/Library/Logs/receipt-autopublish.log
"""
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "com.unitegroup.receipt-autopublish"
HOME = Path.home()
PLIST = HOME / "Library/LaunchAgents" / f"{LABEL}.plist"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts/receipt_autopublish.py"
LOG = HOME / "Library/Logs/receipt-autopublish.log"


def main() -> int:
    if sys.platform != "darwin":
        print("receipt-autopublish: launchd install is macOS only; skipped")
        return 0
    uid = str(os.getuid())
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    if "--uninstall" in sys.argv:
        PLIST.unlink(missing_ok=True)
        print(f"receipt-autopublish: removed {PLIST}")
        return 0
    python = shutil.which("python3", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin") or "/usr/bin/python3"
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open("wb") as fh:
        plistlib.dump({
            "Label": LABEL,
            "ProgramArguments": [python, str(SCRIPT)],
            "StartInterval": 120,
            "RunAtLoad": True,
            "StandardOutPath": str(LOG),
            "StandardErrorPath": str(LOG),
            "EnvironmentVariables": {
                "PATH": f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
                "HOME": str(HOME),
            },
        }, fh)
    cp = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)], capture_output=True, text=True)
    if cp.returncode:
        print(f"receipt-autopublish: bootstrap failed: {cp.stderr.strip()}")
        return 1
    print(f"receipt-autopublish: loaded {LABEL} (every 120s), log {LOG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
