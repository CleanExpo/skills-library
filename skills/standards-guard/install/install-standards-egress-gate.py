#!/usr/bin/env python3
"""Idempotently install the standards-claim egress interlock on this machine.

Installs the repository's canonical hook, hooks/PreToolUse/standards_claim_egress_gate.py,
into ~/.claude/hooks/PreToolUse/ and registers a PreToolUse hook that inspects
publish-class tool calls (the browser composer + social/publish MCPs) and fails
closed on an unverified standards claim. Run by bootstrap.sh.

The 2026-07-15 CARSI incident (a scraped "S520 never mentions ozone/hydroxyl"
almost published as a brand post; S520:2024 section 9.1.7 names both) proved the
softer controls all guard surfaces the failure bypassed. This is the egress interlock.

WHY THERE IS NO BUNDLED COPY ANY MORE. This directory used to hold its own
standards_claim_egress_gate.py, and the old line 36 copied it over the installed
hook UNCONDITIONALLY, before the "already registered, nothing to do" check could
return. So re-running an installer whose own docstring promised it was "safe to
re-run" silently replaced the live gate with whatever this directory contained.

That is not hypothetical. On 2026-11-02 the live hook on Phill_Desktop was found
byte-identical to the bundled copy that used to sit here (blob 64c6a729, 152 lines,
dated 3 October) while the canonical hook was 369 lines. The bundled copy predated
eight hardenings and still carried the STANDARDS_EGRESS_OVERRIDE escape hatch as
executable code, after that hatch had been deliberately removed with its reasons
recorded in the canonical file. Measured consequence: a publish carrying the banned
claim in `blocks`, or in `body` behind a bland `text`, went out instead of blocking.

Two copies of a security control will drift, and the copy that drifts is the one
that ships. So there is one copy now, this installer reads it, and if it cannot
find it this installer FAILS rather than installing something older.
"""
import filecmp
import json
import os
import shutil
import sys
import time

# Where the home folder is has one owner. It stops when HOME and the Windows profile differ (UNI-3643).
sys.path.insert(0, os.path.normpath(os.path.join(os.path.realpath(__file__), *[os.pardir] * 4, "hooks", "lib")))
from user_home import user_home  # noqa: E402

HOME = user_home()
HERE = os.path.dirname(os.path.abspath(__file__))

# The single canonical hook. Three levels up: install -> standards-guard -> skills -> repo root.
SRC = os.path.normpath(os.path.join(
    HERE, "..", "..", "..", "hooks", "PreToolUse", "standards_claim_egress_gate.py"))

DST_DIR = os.path.join(HOME, ".claude", "hooks", "PreToolUse")
DST = os.path.join(DST_DIR, "standards_claim_egress_gate.py")
SETTINGS = os.path.join(HOME, ".claude", "settings.json")

# Publish-class tools this gate inspects. The browser `computer` tool is the
# incident vector; the rest are common social/publish MCP surfaces.
#
# KNOWN GAP, not fixed here. This matcher is narrower than the one already in
# settings.json on Phill_Desktop, which also covers form_input, javascript_tool,
# browser_batch, upload_image, the slack senders, tiktok publish and bookmarks. A
# fresh machine registered from here is guarded on fewer surfaces. Widening it is
# its own change with its own test; registration is a different defect from the
# silent downgrade this file exists to stop.
MATCHER = (
    r"mcp__claude-in-chrome__computer"
    r"|mcp__plugin_telegram_telegram__reply"
    r"|mcp__.*__(post|publish|tweet|create_post|send_message|create_draft)"
)

# KNOWN GAP, not fixed here. /usr/bin/env python3 does not exist on Windows, so a
# hook registered by this installer would not run on Phill_Desktop. The live entry
# there names the interpreter by absolute path. Registration portability is its own
# change.
CMD = f'/usr/bin/env python3 {DST}'


def install_hook() -> int:
    """Put the canonical hook in place, and never replace it with something unseen."""
    if not os.path.isfile(SRC):
        sys.stderr.write(
            "standards-egress-gate: NOT INSTALLED -- the canonical hook is missing.\n"
            f"  expected at: {SRC}\n"
            "Run this installer from inside the repository that holds the hook. It will not\n"
            "fall back to a bundled copy: a stale fallback is exactly how the live gate was\n"
            "silently downgraded, found 2026-11-02.\n")
        return 1

    os.makedirs(DST_DIR, exist_ok=True)

    if os.path.isfile(DST):
        if filecmp.cmp(SRC, DST, shallow=False):
            print("standards-egress-gate: installed hook already matches the canonical source.")
        else:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup = f"{DST}.bak-before-install-{stamp}"
            shutil.copyfile(DST, backup)
            shutil.copyfile(SRC, DST)
            print("standards-egress-gate: REPLACED the installed hook, which differed from the "
                  "canonical source.")
            print(f"  previous version saved to: {backup}")
            print("  If you did not expect a replacement, diff those two files before trusting "
                  "the gate.")
    else:
        shutil.copyfile(SRC, DST)
        print(f"standards-egress-gate: installed the hook at {DST}")

    os.chmod(DST, 0o755)
    return 0


def register_hook() -> int:
    if not os.path.exists(SETTINGS):
        print("note: no settings.json -- hook installed but not registered (register manually)")
        return 0
    try:
        with open(SETTINGS) as fh:
            s = json.load(fh)
    except Exception as e:
        print(f"note: settings.json unreadable ({e}) -- hook installed, not registered")
        return 0

    pre = s.setdefault("hooks", {}).setdefault("PreToolUse", [])
    for group in pre:
        for h in group.get("hooks", []):
            if "standards_claim_egress_gate.py" in h.get("command", ""):
                print("standards-egress-gate: already registered -- registration unchanged.")
                return 0

    pre.append({"matcher": MATCHER, "hooks": [{"type": "command", "command": CMD}]})
    shutil.copyfile(SETTINGS, SETTINGS + ".bak-standards-egress")
    with open(SETTINGS, "w") as fh:
        json.dump(s, fh, indent=2)
    print("standards-egress-gate: registered PreToolUse hook in settings.json.")
    return 0


def main() -> int:
    rc = install_hook()
    if rc != 0:
        return rc
    return register_hook()


if __name__ == "__main__":
    sys.exit(main())
