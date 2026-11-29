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

import os
import sys
from pathlib import Path

# The shared rule for which hook entry is ours. No fallback: an installer that cannot
# load the rule must stop, not guess.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "hooks" / "lib"))
from hook_entry import register  # noqa: E402
from user_home import user_home  # noqa: E402

HOME = Path(user_home())
SETTINGS = HOME / ".claude" / "settings.json"
HOOK = HOME / ".claude" / "hooks" / "PreToolUse" / "supabase_write_gate.py"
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

    # One sound entry under each matcher, by the one shared rule (hooks/lib/hook_entry.py).
    # Reviews of a7ea0f3b, db611864, 5b79b600 and 62e07dd6 each found an entry taken for the gate
    # that was not one (lookalike name, echo, "async": true, "type": "prompt").
    register(SETTINGS, MATCHERS, hook_command())
    return 0


if __name__ == "__main__":
    sys.exit(main())
