#!/usr/bin/env python3
"""Run one command in a clean, fixed environment. The single owner of "clean-env" (UNI-3754).

The reviewer brief's clean-environment-suite item used to say `env -i HOME="$HOME"
PATH="$PATH" TERM=dumb <cmd>`. That is a POSIX shell command. On the Windows PC the Codex
reviewer runs inside a sandbox where Git Bash cannot start at all:

    CreateFileMapping S-1-5-21-...-1001.1, Win32 error 5.  Terminating.   (exit 256)

03/12/2026: two Synthex reviews hit that 8 and 11 times, burned turns retrying, and marked
the suite N/A, so the clean-environment check was never run by the reviewer on Windows.

This script needs no shell. It builds the child environment from an allow-list, never from
the caller's environment minus a few names, so a poisoned variable (NODE_OPTIONS,
PYTHONPATH, a stray token) cannot reach the suite. It runs the same on Windows, macOS and
Linux, and returns the child's exit code.

Usage:
    python3 clean_env.py -- <command> [args...]
    python3 clean_env.py --show -- <command>     # also print the env keys passed

On Windows, a few OS variables are kept because processes cannot start without them
(SYSTEMROOT for the network and crypto stacks, TEMP/TMP, USERPROFILE for HOME, PATHEXT and
COMSPEC to resolve `npm` and other .cmd launchers), and PYTHONUTF8=1 is set to a fixed value
so Python reads files as UTF-8, as it does on the Linux CI. Nothing else is passed.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import List, Mapping

# The POSIX set that `env -i HOME="$HOME" PATH="$PATH" TERM=dumb` used to pass.
BASE_KEYS = ("PATH", "HOME")
# Windows cannot start a process reliably without these. Values only, never secrets.
WINDOWS_KEYS = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "PATHEXT", "COMSPEC",
                "SYSTEMDRIVE", "PROGRAMDATA", "APPDATA", "LOCALAPPDATA")


def minimal_env(source: Mapping[str, str], windows: bool | None = None) -> dict:
    """The allow-listed environment for a clean run. Built up, never filtered down."""
    windows = (os.name == "nt") if windows is None else windows
    upper = {k.upper(): v for k, v in source.items()}  # Windows env names are case-insensitive
    keys = BASE_KEYS + (WINDOWS_KEYS if windows else ())
    env = {k: upper[k] for k in keys if k in upper}
    if "HOME" not in env and windows and "USERPROFILE" in env:
        env["HOME"] = env["USERPROFILE"]
    if windows:
        # A fixed value, never the caller's. CI runs on Linux, where Python reads files as
        # UTF-8; on Windows it would read them as cp1252, so a clean run here failed a test
        # that CI passes (03/12/2026: test_unfinished_review, byte 0x90). This matches CI.
        env["PYTHONUTF8"] = "1"
    env["TERM"] = "dumb"
    return env


def resolve(cmd: List[str], env: Mapping[str, str]) -> List[str]:
    """Find the program on the CLEAN PATH (so `npm` finds npm.cmd on Windows). No shell."""
    found = shutil.which(cmd[0], path=env.get("PATH"))
    return [found or cmd[0]] + cmd[1:]


def main(argv: List[str]) -> int:
    show = False
    if argv[:1] == ["--show"]:
        show, argv = True, argv[1:]
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    env = minimal_env(os.environ)
    if show:
        print("clean_env: passing " + ", ".join(sorted(env)), file=sys.stderr)
    try:
        return subprocess.run(resolve(argv, env), env=env).returncode
    except FileNotFoundError:
        print(f"clean_env: command not found on the clean PATH: {argv[0]}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
