#!/usr/bin/env python3
"""Install the Supabase write gate into this machine's settings.json.

Idempotent. Backs up first. Validates the JSON before and after writing.

This exists because ~/.claude/hooks/ and settings.json are gitignored, so the gate
does not propagate by syncing the repo. Every machine has to run this, and
bootstrap.sh calls it so a fresh machine gets it without anyone remembering.

MATCHERS (grill 18, 07/11/2026). The gate reads the Supabase MCP tools AND the two shell
tools. This installer used to register only the MCP matcher and stop at the first match;
the Bash matcher was added by hand on some machines and PowerShell on none, so a command
refused under Bash ran through PowerShell unchecked. Each matcher is now ensured on its
own, so re-running upgrades a machine that has only some of them.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

SETTINGS = Path.home() / ".claude" / "settings.json"
HOOK = Path.home() / ".claude" / "hooks" / "PreToolUse" / "supabase_write_gate.py"
MATCHERS = ("mcp__.*[Ss]upabase.*", "Bash", "PowerShell")


def hook_command() -> str:
    # Quoted for homes with spaces. On Windows /usr/bin/env resolves to nothing useful
    # (or the WindowsApps stub), so name this interpreter, as install_pr_release_gate does.
    if os.name == "nt":
        return f'"{sys.executable}" "{HOOK}"'
    return f'/usr/bin/env python3 "{HOOK}"'


def main() -> int:
    if not HOOK.exists():
        print(f"FAIL: hook not found at {HOOK}", file=sys.stderr)
        return 1
    if not SETTINGS.exists():
        print(f"FAIL: no settings.json at {SETTINGS}", file=sys.stderr)
        return 1

    data = json.loads(SETTINGS.read_text(encoding="utf-8"))  # fail fast on a broken file
    pre = data.setdefault("hooks", {}).setdefault("PreToolUse", [])

    # Installed means: the hook entry EQUALS the one this installer writes, whole, not a field of
    # it. Reviews of a7ea0f3b and db611864 found a name match (not_a_real_supabase_write_gate.py,
    # `echo supabase_write_gate.py`); the review of 5b79b600 found the exact command with
    # `"async": true` (cannot block) or `"type": "prompt"`. Comparing the whole entry leaves no
    # field to get wrong. Any other shape gets this installer's entry beside it; the gate then
    # runs twice, which is safe.
    written = {"type": "command", "command": hook_command()}

    def registered(matcher: str) -> bool:
        return any(item.get("matcher") == matcher and written in item.get("hooks", [])
                   for item in pre)

    missing = [m for m in MATCHERS if not registered(m)]
    if not missing:
        print(f"ALREADY REGISTERED under every matcher: {', '.join(MATCHERS)}")
        return 0

    backup = SETTINGS.with_suffix(f".json.bak.{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(SETTINGS, backup)
    print(f"backup: {backup}")

    for matcher in missing:
        pre.append({"matcher": matcher, "hooks": [dict(written)]})

    out = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    json.loads(out)  # never write what will not parse

    tmp = SETTINGS.with_suffix(".json.tmp")
    tmp.write_text(out, encoding="utf-8")
    os.replace(tmp, SETTINGS)
    for matcher in missing:
        print(f"REGISTERED PreToolUse[{matcher}] -> supabase_write_gate.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
