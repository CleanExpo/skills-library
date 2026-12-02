#!/usr/bin/env python3
"""Register guard-repo-visibility.py as a SessionStart hook.

settings.json and hooks/ are gitignored and never sync, so a guard only exists on a machine
where something installs it. bootstrap.sh calls this, same as the other installers.

Idempotent: re-running replaces only the entry this script owns, identified by MARKER.
Uses the exec `args` form so a home path containing spaces never reaches a shell parser.
"""
import json
import os
import shutil
import sys

# Where the home folder is has one owner. It stops when HOME and the Windows profile differ (UNI-3643).
sys.path.insert(0, os.path.normpath(os.path.join(os.path.realpath(__file__), *[os.pardir] * 2, "hooks", "lib")))
from user_home import user_home  # noqa: E402

MARKER = "guard-repo-visibility"
HOME = user_home()
SETTINGS = os.path.join(HOME, ".claude", "settings.json")
SCRIPT = os.path.join(HOME, ".claude", "scripts", "guard-repo-visibility.py")
EVENT = "SessionStart"


def owned_by_us(group):
    return any(MARKER in json.dumps(h) for h in group.get("hooks", []))


def main():
    if not os.path.isfile(SETTINGS):
        sys.stderr.write("no settings.json at %s\n" % SETTINGS)
        return 1
    if not os.path.isfile(SCRIPT):
        sys.stderr.write("guard script missing at %s\n" % SCRIPT)
        return 1

    with open(SETTINGS, encoding="utf-8") as fh:
        settings = json.load(fh)

    hooks = settings.setdefault("hooks", {})
    group = {"hooks": [{
        "type": "command",
        "command": sys.executable,
        "args": [SCRIPT],
        "timeout": 20,
        "statusMessage": "Checking repo visibility...",
    }]}
    existing = [g for g in hooks.get(EVENT, []) if not owned_by_us(g)]
    hooks[EVENT] = existing + [group]

    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2)
        fh.write("\n")
    with open(tmp, encoding="utf-8") as fh:
        json.load(fh)  # prove it re-parses before swapping
    shutil.copy2(SETTINGS, SETTINGS + ".bak-repo-visibility-guard")
    os.replace(tmp, SETTINGS)

    print("repo-visibility guard installed on %s" % EVENT)
    print("  interpreter: %s" % sys.executable)
    print("  script     : %s" % SCRIPT)
    print("  groups on %s: %d" % (EVENT, len(hooks[EVENT])))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.stderr.write("install-repo-visibility-guard: %s\n" % exc)
        sys.exit(1)
