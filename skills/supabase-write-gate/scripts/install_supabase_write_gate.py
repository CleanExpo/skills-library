#!/usr/bin/env python3
"""Install the Supabase write gate into this machine's settings.json.

Idempotent. Backs up first. Validates the JSON before and after writing.

This exists because ~/.claude/hooks/ and settings.json are gitignored, so the gate
does not propagate by syncing the repo. Every machine has to run this, and
bootstrap.sh calls it so a fresh machine gets it without anyone remembering.

ONE MATCHER (UNI-3634, 30/11/2026). Until then this installer registered a list: the word
"supabase" in a server's name, Bash and PowerShell. A connector named by an id and every other
shell were on no list. The gate is now registered once, for every tool that can act
(hooks/lib/tool_call.py), and decides from the call itself. The old entries are moved, not kept.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# The shared rule for which hook entry is ours. No fallback: an installer that cannot
# load the rule must stop, not guess.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "hooks" / "lib"))
from hook_entry import home, register, serves_every_tool  # noqa: E402
from tool_call import MATCHER, RETIRED_SHELLS, RETIRED_SUPABASE  # noqa: E402

SETTINGS = home() / ".claude" / "settings.json"     # HOME first on every OS (hook_entry.home)
HOOK = home() / ".claude" / "hooks" / "PreToolUse" / "supabase_write_gate.py"
MATCHERS = (MATCHER,)
RETIRED = (RETIRED_SUPABASE, *RETIRED_SHELLS)
# Asks the installed hook whether it passes a call with no command (hooks/lib/hook_entry.py).
PROBE = serves_every_tool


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
    command = hook_command()
    if PROBE(command):
        register(SETTINGS, MATCHERS, command, RETIRED)
        return 0
    # An installed hook that refuses a call with no command would block every tool under
    # MATCHER. Keep the old list until the installed hook is updated.
    print(f"supabase-write-gate: the installed hook judges commands only; keeping {RETIRED}. "
          f"Update {HOOK} and rerun to cover every tool.", file=sys.stderr)
    register(SETTINGS, RETIRED, command)
    return 0


if __name__ == "__main__":
    sys.exit(main())
