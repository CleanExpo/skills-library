#!/usr/bin/env python3
"""Install the PreModelSwitch / PostModelSwitch hooks into ~/.claude/settings.json.

Why this exists: hooks/ and settings.json are gitignored, so they never sync.
A hook only exists on a fresh machine if bootstrap.sh installs it here. Same
wired-is-not-synced class as the other installers bootstrap.sh calls.

Idempotent. Re-running replaces only the entries this script owns, identified
by the marker below. Every other hook event and setting is left untouched.

Requires Claude Code >= 2.1.251 (the release that added both events).
"""
import json
import os
import shutil
import sys

# Where the home folder is has one owner. It stops when HOME and the Windows profile differ (UNI-3643).
sys.path.insert(0, os.path.normpath(os.path.join(os.path.realpath(__file__), *[os.pardir] * 2, "hooks", "lib")))
from user_home import user_home  # noqa: E402

MARKER = "model-switch"  # our scripts live in scripts/model-switch/
HOME = user_home()
SETTINGS = os.path.join(HOME, ".claude", "settings.json")
SCRIPT_DIR = os.path.join(HOME, ".claude", "scripts", "model-switch")

EVENTS = {
    "PreModelSwitch": ("pre_model_switch_guard.py", "Checking model switch..."),
    "PostModelSwitch": ("post_model_switch_log.py", None),
}


def owned_by_us(group):
    """True if this hook group is one we installed (safe to replace)."""
    for hook in group.get("hooks", []):
        blob = json.dumps(hook)
        if MARKER in blob:
            return True
    return False


def main():
    if not os.path.isfile(SETTINGS):
        sys.stderr.write("no settings.json at %s\n" % SETTINGS)
        return 1

    missing = [f for f, _ in EVENTS.values()
               if not os.path.isfile(os.path.join(SCRIPT_DIR, f))]
    if missing:
        sys.stderr.write("hook scripts missing from %s: %s\n" % (SCRIPT_DIR, missing))
        return 1

    with open(SETTINGS, encoding="utf-8") as fh:
        settings = json.load(fh)

    hooks = settings.setdefault("hooks", {})
    changed = []

    for event, (filename, status) in EVENTS.items():
        entry = {
            "type": "command",
            "command": sys.executable,
            "args": [os.path.join(SCRIPT_DIR, filename)],
            "timeout": 10,
        }
        if status:
            entry["statusMessage"] = status
        group = {"hooks": [entry]}

        existing = [g for g in hooks.get(event, []) if not owned_by_us(g)]
        hooks[event] = existing + [group]
        changed.append(event)

    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2)
        fh.write("\n")

    with open(tmp, encoding="utf-8") as fh:      # prove it re-parses before swapping
        json.load(fh)

    backup = SETTINGS + ".bak-model-switch"
    shutil.copy2(SETTINGS, backup)
    os.replace(tmp, SETTINGS)

    print("model-switch hooks installed: %s" % ", ".join(changed))
    print("  interpreter: %s" % sys.executable)
    print("  scripts    : %s" % SCRIPT_DIR)
    print("  backup     : %s" % backup)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.stderr.write("install-model-switch-hooks: %s\n" % exc)
        sys.exit(1)
