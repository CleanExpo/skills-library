#!/usr/bin/env python3
"""Install the Claude and global Git PR release interlocks idempotently."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

HOME = Path.home()
SETTINGS = HOME / ".claude" / "settings.json"
GATE = HOME / ".claude" / "skills" / "pr-release-gate" / "scripts" / "pr_release_gate.py"
HOOKS = HOME / ".config" / "git" / "hooks"
PRE_PUSH = HOOKS / "pre-push"


def install_claude_hook() -> None:
    data = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    command = f"/usr/bin/env python3 {GATE} hook"
    entry = {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": command}],
    }
    pre = data.setdefault("hooks", {}).setdefault("PreToolUse", [])
    if not any(
        any(h.get("command") == command for h in item.get("hooks", []))
        for item in pre
    ):
        pre.append(entry)
    SETTINGS.write_text(json.dumps(data, indent=2) + "\n")


def install_git_hook() -> None:
    HOOKS.mkdir(parents=True, exist_ok=True)
    script = f'''#!/bin/sh
set -eu

# Permit tag-only pushes; gate every branch update. Agents may never set the override.
needs_gate=0
while read local_ref local_sha remote_ref remote_sha; do
  case "$remote_ref" in
    refs/heads/*) needs_gate=1 ;;
  esac
done
[ "$needs_gate" -eq 0 ] && exit 0
[ "${{PR_RELEASE_GATE_HUMAN_OVERRIDE:-0}}" = "1" ] && exit 0
exec /usr/bin/env python3 "{GATE}" verify
'''
    PRE_PUSH.write_text(script)
    PRE_PUSH.chmod(PRE_PUSH.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    subprocess.run(["git", "config", "--global", "core.hooksPath", str(HOOKS)], check=True)


def main() -> None:
    if not GATE.exists():
        raise SystemExit(f"missing gate: {GATE}")
    install_claude_hook()
    install_git_hook()
    print("pr-release-gate: Claude PreToolUse and global Git pre-push interlocks installed")


if __name__ == "__main__":
    main()

