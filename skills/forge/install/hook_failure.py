#!/usr/bin/env python3
"""hook_failure.py — durable failure/skip recorder for the Stop/UserPromptSubmit hooks.

04_evidence_gate.py imports record_failure/record_skip from here and falls back to
a stderr shim when the import fails. The shim keeps the gate alive but writes to a
stream nothing durably reads, so a gate that never ran leaves no trace. This module
gives those events a file an operator can actually grep.

Contract is fixed by the caller's fallback definitions — do not change the
signatures without updating every hook that imports them.

Stdlib only. Never raises: a logger that can take the hook down is worse than no
logger, which is the whole reason the fallback exists.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

LOG_PATH = Path.home() / "Pi-CEO" / ".harness" / "swarm" / "hook-failures.jsonl"
MAX_BYTES = 2_000_000


def _write(record: dict) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Truncate rather than rotate: this is a diagnostic breadcrumb trail, not an
        # audit log, and an unbounded file on the Stop path is its own failure mode.
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > MAX_BYTES:
            LOG_PATH.unlink()
        record["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        record["pid"] = os.getpid()
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"[hook-failure:unloggable] {record!r} {e!r}\n")


def record_failure(hook, where, exc=None, note=None):
    _write({
        "kind": "failure",
        "hook": hook,
        "where": where,
        "exc": repr(exc) if exc is not None else None,
        "note": note,
    })


def record_skip(hook, reason):
    _write({"kind": "skip", "hook": hook, "reason": reason})
