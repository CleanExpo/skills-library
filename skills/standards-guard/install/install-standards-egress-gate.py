#!/usr/bin/env python3
"""Idempotently install the standards-claim egress interlock on this machine.

Copies standards_claim_egress_gate.py into ~/.claude/hooks/PreToolUse/ and
registers a PreToolUse hook that inspects publish-class tool calls (the browser
composer + social/publish MCPs) and fails closed on an unverified standards
claim. Safe to re-run: does nothing if already registered. Run by bootstrap.sh.

The 2026-07-15 CARSI incident (a scraped "S520 never mentions ozone/hydroxyl"
almost published as a brand post; S520:2024 §9.1.7 names both) proved the softer
controls all guard surfaces the failure bypassed. This is the egress interlock.
"""
import json
import os
import shutil
import sys

HOME = os.path.expanduser("~")
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "standards_claim_egress_gate.py")
DST_DIR = os.path.join(HOME, ".claude", "hooks", "PreToolUse")
DST = os.path.join(DST_DIR, "standards_claim_egress_gate.py")
SETTINGS = os.path.join(HOME, ".claude", "settings.json")

# Publish-class tools this gate inspects. The browser `computer` tool is the
# incident vector; the rest are common social/publish MCP surfaces.
MATCHER = (
    r"mcp__claude-in-chrome__computer"
    r"|mcp__plugin_telegram_telegram__reply"
    r"|mcp__.*__(post|publish|tweet|create_post|send_message|create_draft)"
)
CMD = f'/usr/bin/env python3 {DST}'


def main() -> int:
    os.makedirs(DST_DIR, exist_ok=True)
    shutil.copyfile(SRC, DST)
    os.chmod(DST, 0o755)

    if not os.path.exists(SETTINGS):
        print("note: no settings.json — hook copied but not registered (register manually)")
        return 0
    try:
        s = json.load(open(SETTINGS))
    except Exception as e:
        print(f"note: settings.json unreadable ({e}) — hook copied, not registered")
        return 0

    pre = s.setdefault("hooks", {}).setdefault("PreToolUse", [])
    # Already registered? (match on the command path)
    for group in pre:
        for h in group.get("hooks", []):
            if "standards_claim_egress_gate.py" in h.get("command", ""):
                print("standards-egress-gate: already registered — nothing to do.")
                return 0

    pre.append({"matcher": MATCHER, "hooks": [{"type": "command", "command": CMD}]})
    # backup then write
    shutil.copyfile(SETTINGS, SETTINGS + ".bak-standards-egress")
    with open(SETTINGS, "w") as f:
        json.dump(s, f, indent=2)
    print("standards-egress-gate: registered PreToolUse hook in settings.json.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
