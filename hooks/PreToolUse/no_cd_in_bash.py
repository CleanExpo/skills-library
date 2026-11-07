#!/usr/bin/env python3
"""Block bash commands that `cd` into the current directory unnecessarily.

Restored 2026-09-13: the original file was missing on disk, causing every
Bash tool call to fail closed (the hook errored instead of running). This
reconstruction enforces the rule in CLAUDE.md: "never prepend `cd
<current-directory>` to a git command." It blocks only a leading
`cd <path> &&`/`cd <path>;` compound where the path resolves to the
tool's own reported cwd; it does not block `cd` into a different directory.
"""
import json
import os
import re
import sys


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0

    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command")
    if not isinstance(command, str):
        return 0

    cwd = payload.get("cwd") or os.getcwd()

    match = re.match(r"^\s*cd\s+(\"[^\"]+\"|'[^']+'|\S+)\s*(?:&&|;)", command)
    if not match:
        return 0

    target = match.group(1).strip("'\"")
    try:
        resolved = os.path.abspath(os.path.expanduser(target))
    except (ValueError, OSError):
        return 0

    if resolved == os.path.abspath(cwd):
        sys.stderr.write(
            "no_cd_in_bash: command starts with `cd` into the current "
            "working directory (" + resolved + "). Drop the leading `cd` -- "
            "the tool already runs there.\n"
        )
        return 2

    return 0


try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    import os as _bl_os
    sys.path.append(_bl_os.path.join(_bl_os.path.dirname(_bl_os.path.realpath(__file__)), '..', 'lib'))
    from block_log import run_logged
except ImportError:  # not installed beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


if __name__ == "__main__":
    sys.exit(run_logged("no_cd_in_bash", main))
