#!/usr/bin/env python3
"""Idempotently wire the parse guard into this machine's settings.json.

WHY THIS IS SMALLER THAN ITS SIBLINGS. install-enforcement-loop.py and
install-phone-gate.py copy hook FILES out of the synced skills/ tree, because
they were written believing `~/.claude/hooks/` is gitignored. Measured
2026-09-16 in this repo: it is not. `git ls-files hooks/` returns 39 files and
`git check-ignore hooks/Stop/05_claim_verifier.py` exits 1. So the guard's files
already travel with the repo and there is nothing to copy.

`settings.json` IS ignored (`.gitignore:1` is a catch-all `*`), and that is the
half that does not sync. Registration is therefore the entire job of this
script, and the reason the guard would otherwise be present-but-inert on a fresh
machine — the exact wired-is-not-synced failure the estate has hit before.

SAFETY. Backs up settings.json before any write. Idempotent: it matches on the
script basename, so running it twice registers once. It APPENDS to any existing
PostToolUse entries rather than replacing them — this machine already runs a
pixel-agents PostToolUse hook that must survive.

    python3 install-parse-guard.py           # wire it
    python3 install-parse-guard.py --check   # report only, change nothing
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

# Where the home folder is has one owner. It stops when HOME and the Windows profile differ (UNI-3643).
sys.path.insert(0, os.path.normpath(os.path.join(os.path.realpath(__file__), *[os.pardir] * 4, "hooks", "lib")))
from user_home import user_home  # noqa: E402

HOME = user_home()
SETTINGS = os.path.join(HOME, ".claude", "settings.json")
HOOK = os.path.join(HOME, ".claude", "hooks", "parse-guard", "parse_guard.py")
BASENAME = "parse_guard.py"
COMMAND = f"/usr/bin/env python3 $HOME/.claude/hooks/parse-guard/{BASENAME}"

#: Tools that can leave a file on disk. A read-only tool cannot break a parse,
#: and running the guard after every Grep would be noise that gets it removed.
MATCHER = "Bash|Write|Edit|NotebookEdit"


def already_wired(settings: dict) -> bool:
    for entry in settings.get("hooks", {}).get("PostToolUse", []):
        if not isinstance(entry, dict):
            continue
        for hook in entry.get("hooks", []):
            if isinstance(hook, dict) and BASENAME in str(hook.get("command", "")):
                return True
    return False


def main(argv: list[str]) -> int:
    check_only = "--check" in argv

    if not os.path.isfile(HOOK):
        print(f"FAIL: {HOOK} is missing — nothing to register")
        return 1

    if not os.path.isfile(SETTINGS):
        print("note: no settings.json on this machine — the guard's files are "
              "present but NOT registered. Register it manually, or this is a "
              "guard that exists and never runs.")
        return 1

    try:
        with open(SETTINGS, encoding="utf-8") as fh:
            settings = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: settings.json unreadable ({exc}) — refusing to overwrite it")
        return 1

    if already_wired(settings):
        print("already wired — parse guard is registered on PostToolUse")
        return 0

    if check_only:
        print("NOT wired — the parse guard is present on disk but will never run")
        return 1

    backup = f"{SETTINGS}.bak-parse-guard-{time.strftime('%Y%m%d%H%M%S')}"
    shutil.copy2(SETTINGS, backup)

    settings.setdefault("hooks", {}).setdefault("PostToolUse", []).append({
        "matcher": MATCHER,
        "hooks": [{"type": "command", "command": COMMAND, "timeout": 20}],
    })

    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, SETTINGS)

    print(f"wired parse guard on PostToolUse (matcher: {MATCHER})")
    print(f"backup: {backup}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
