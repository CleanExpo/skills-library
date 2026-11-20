#!/usr/bin/env python3
"""One reader for the Mini's board (ops/jobs.json) and one rule for "this machine's jobs".

Shared by sot_hook.py (installed beside it in ~/.local/bin by install_shared_knowledge.py) and
skills/system-state/scripts/system_state.py. Call these; never copy them.

A board that cannot be read raises Unavailable. It never returns an empty board: on 20/11/2026
`sot_hook.py board` on the MacBook printed nothing and exited 0 because the Mini's drive is not
mounted there, which read as "no jobs". Stdlib only; any python3, including the PC's.
"""
from __future__ import annotations

import json
import os
import re
import subprocess

OPS_DEFAULT = "/Volumes/Mini Mini 2T Storage/ops"


class Unavailable(Exception):
    """The board (or another source) could not be read. The message says why."""


def run(cmd, timeout):
    """(rc, stdout, stderr). rc -1 when the command could not start or timed out."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=max(1.0, timeout),
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timed out after %.0fs" % timeout
    except OSError as e:
        return -1, "", "could not run %s: %s" % (cmd[0], e.strerror or e)


def ops_local(ops: str) -> bool:
    """True when the ops folder is on this machine. isdir alone is true for a ghost folder left on
    the internal disk when the Mini drive is unmounted, so a /Volumes path must also be a mount."""
    if not os.path.isdir(ops):
        return False
    return not ops.startswith("/Volumes/") or os.path.ismount("/".join(ops.split("/")[:3]))


def machine_pattern(machine: str):
    """Regex matching this machine's name in claimed_by / assigned_to / owner.
    MacBook matches "mac" or "macbook" but not "Mac mini"; the Mini matches "mini"; the PC "pc"."""
    m = (machine or "").lower()
    if "macbook" in m or m == "mac":
        return re.compile(r"\bmac(book)?\b(?![\s_-]*mini)", re.I)
    if "mini" in m:
        return re.compile(r"\bmini\b", re.I)
    if m == "pc":
        return re.compile(r"\bpc\b", re.I)
    return re.compile(re.escape(machine or "\x00"), re.I)


def _one_line(s: str, n: int = 200) -> str:
    return " ".join((s or "").split())[:n] or "no output"


def read_ops_file(ops: str, name: str, mini: str, timeout: float, runner=None, path: str | None = None):
    """(text, where) of one file in the Mini's ops folder: the local file when the folder is here, else
    `ssh <mini> cat <path>` with a timeout. Raises Unavailable on any failure, never returns ''."""
    runner = runner or run
    if not path:
        path = os.path.join(ops, name)
        if not ops_local(ops):
            rc, out, err = runner(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", mini,
                                   "cat '" + path.replace("'", "'\"'\"'") + "'"], timeout)
            if rc != 0:
                raise Unavailable("%s is not on this machine and ssh %s failed (exit %s): %s"
                                  % (path, mini, rc, _one_line(err or out)))
            return out, "%s:%s" % (mini, path)
    try:
        with open(path, encoding="utf-8") as f:
            return f.read(), path
    except FileNotFoundError:
        raise Unavailable("%s not found" % path)
    except OSError as e:
        raise Unavailable("%s could not be read: %s" % (path, e.strerror or e))


def load_board(ops: str, mini: str, timeout: float, runner=None, board_file: str | None = None):
    """(jobs.json as a dict, where it was read from). Raises Unavailable on any failure."""
    text, where = read_ops_file(ops, "jobs.json", mini, timeout, runner, board_file)
    try:
        return json.loads(text), where
    except ValueError:
        raise Unavailable("%s is not valid JSON" % where)


def load_jobs(ops: str, mini: str, timeout: float, runner=None, board_file: str | None = None):
    """(jobs list, board dict, where). Raises Unavailable when the board has no jobs list."""
    data, where = load_board(ops, mini, timeout, runner, board_file)
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise Unavailable("%s has no jobs list" % where)
    for i, j in enumerate(jobs):
        if not isinstance(j, dict):
            raise Unavailable("%s job %d is %s, not an object" % (where, i, type(j).__name__))
    return jobs, data, where
