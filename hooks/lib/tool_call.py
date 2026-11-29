"""What a tool call does, read from the call and never from its server's name (UNI-3634).

A guard that was chosen by a list of tool names left every unlisted door open: a connector named
by an id, and every shell that is not called Bash or PowerShell. So the two gates that stop writes
ask this file instead, and both installers register MATCHER.

MATCHER names only the tools that cannot run a command or call a service. Every other tool, and
every tool added later, goes through the gates. The named ones stay out so that a broken gate can
still be read and repaired.
"""
from __future__ import annotations

import re
import shlex

QUIET_TOOLS = ("Read", "Edit", "Write", "NotebookEdit", "Glob", "Grep")
# Claude Code reads a matcher with any other character in it as an unanchored JavaScript pattern
# (code.claude.com/docs/en/hooks, read 30/11/2026), so both ends are anchored here.
MATCHER = "^(?!(?:" + "|".join(QUIET_TOOLS) + ")$)"
# What the installers registered before. MATCHER covers each of these.
RETIRED_SHELLS = ("Bash", "PowerShell")
RETIRED_SUPABASE = "mcp__.*[Ss]upabase.*"

COMMAND_KEYS = ("command", "cmd")


def tool_input(payload: dict) -> dict:
    value = payload.get("tool_input")
    return value if isinstance(value, dict) else {}


def command_text(given: dict) -> str:
    """The shell command a call carries, or "" when it carries none."""
    for key in COMMAND_KEYS:
        value = given.get(key)
        if isinstance(value, list) and all(isinstance(word, str) for word in value):
            value = shlex.join(value)
        if value and str(value).strip():
            return str(value)
    return ""


def action(tool: str) -> str:
    """The action's name with the server taken off, in one spelling: `x__apply-migration` and
    `x__applyMigration` are both apply_migration."""
    bare = tool.rsplit("__", 1)[-1]
    bare = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", bare)
    return bare.replace("-", "_").lower()
