#!/usr/bin/env python3
"""Install the ollama-serve keepalive LaunchAgent. Idempotent; safe to re-run.

Why this exists: Ollama.app runs `ollama serve` as a child of the Electron process, so
quitting the app kills the model server. `com.ollama.ollama` is Squirrel (Electron's
auto-updater), not a keepalive for the server — verified 2026-08-10, `job state = exited`.
Without this agent there is no permanence, only a running app.

Ships under skills/ so it reaches every machine: `~/Library/LaunchAgents/` is not synced,
and a hook or agent that bootstrap.sh does not install does not exist on a fresh machine.
"""
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "com.unite.ollama-serve"
HOME = Path.home()
SRC = Path(__file__).parent / "ollama-serve-standby.sh"
DEST = HOME / ".local" / "bin" / "ollama-serve-standby.sh"
PLIST = HOME / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOGDIR = HOME / ".ollama" / "logs"


def main() -> int:
    if sys.platform != "darwin":
        print(f"skip: {LABEL} is macOS-only (launchd); this host is {sys.platform}")
        return 0

    if not Path("/usr/local/bin/ollama").exists():
        print("skip: /usr/local/bin/ollama not present — install Ollama first")
        return 0

    DEST.parent.mkdir(parents=True, exist_ok=True)
    LOGDIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SRC, DEST)
    DEST.chmod(0o755)

    spec = {
        "Label": LABEL,
        "ProgramArguments": ["/bin/sh", str(DEST)],
        "RunAtLoad": True,
        "KeepAlive": True,
        # The standby loop polls every 10s; restarting faster than that just burns cycles.
        "ThrottleInterval": 15,
        "StandardOutPath": str(LOGDIR / "keepalive.out.log"),
        "StandardErrorPath": str(LOGDIR / "keepalive.err.log"),
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            **(
                {"OLLAMA_MODELS": "/Volumes/Storage Unit/AI-Models/Ollama"}
                if Path("/Volumes/Storage Unit/AI-Models/Ollama").exists()
                else {}
            ),
        },
    }

    PLIST.parent.mkdir(parents=True, exist_ok=True)
    existing = None
    if PLIST.exists():
        try:
            existing = plistlib.loads(PLIST.read_bytes())
        except Exception:
            existing = None

    if existing == spec:
        print(f"ok: {LABEL} already installed and current")
    else:
        PLIST.write_bytes(plistlib.dumps(spec))
        print(f"wrote {PLIST}")

    uid = os.getuid()
    # bootout then bootstrap so a changed plist actually takes effect. bootout on a
    # not-loaded label returns non-zero; that is expected, not a failure.
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"],
                   capture_output=True, check=False)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)],
                       capture_output=True, text=True, check=False)
    if r.returncode != 0:
        print(f"FAIL: launchctl bootstrap exited {r.returncode}: {r.stderr.strip()}")
        return 1

    print(f"ok: {LABEL} loaded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
