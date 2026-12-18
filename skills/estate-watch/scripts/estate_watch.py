#!/usr/bin/env python3
"""estate-watch: three read-only estate reports for Phill and Mission Control.

    python3 estate_watch.py red-mains      # ~/session-handoffs/RED-MAINS.md
    python3 estate_watch.py key-health     # ~/session-handoffs/KEY-HEALTH.md
    python3 estate_watch.py decisions      # ~/session-handoffs/DECISIONS.md
    python3 estate_watch.py all            # all three, in that order

Read-only: every GitHub call is a GET through `gh api` or `gh run view --log-failed`.
Secret hygiene: secret VALUES are never requested (the secrets endpoint returns names only),
workflow log text is scanned in memory and only the NAME of a matched pattern and the run id
are kept, CLI probes keep only a derived state (ok / dead / unknown), names copied from GitHub
pass through redact(), and other people's free text is never copied (see ew_common.py).

A source that cannot be read is reported as UNAVAILABLE with its reason, never as an empty
success. Every external command goes through RUN so the tests can stub it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tempfile
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ew_common  # noqa: E402
from ew_common import *  # noqa: E402,F401,F403
from ew_red import *  # noqa: E402,F401,F403
from ew_keys import *  # noqa: E402,F401,F403
from ew_decisions import *  # noqa: E402,F401,F403
from ew_red import red_mains, ticket_drafts, load_ledger, render_red_mains  # noqa: E402
from ew_keys import key_health, render_key_health  # noqa: E402
from ew_decisions import pr_waiting, build_decisions, render_decisions, covered_note, \
    queue_waiting, handoff_waiting  # noqa: E402


# ---------------------------------------------------------------- files

def write(path: str, text: str) -> None:
    """The one place a report or state file is written: redacted, atomic, private temp name."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(redact(text))
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _json_default(o):
    if isinstance(o, dt.datetime):
        return o.isoformat()
    raise TypeError(type(o))


def _revive(data):
    for r in data.get("repos", []):
        for f in r.get("failing", []):
            for k in ("red_since", "last_green"):
                if isinstance(f.get(k), str):
                    f[k] = dt.datetime.fromisoformat(f[k])
    return data


def load_json(name: str) -> Dict[str, Any]:
    try:
        with open(os.path.join(STATE_DIR, name)) as fh:
            return _revive(json.load(fh))
    except (OSError, ValueError):
        return {}


def cmd_red_mains() -> Dict[str, Any]:
    data = red_mains()
    write(os.path.join(STATE_DIR, "red-mains.json"), json.dumps(data, default=_json_default, indent=1))
    drafts = ticket_drafts(data) if not data.get("error") else []
    ledger = load_ledger()
    write(os.path.join(STATE_DIR, "linear-drafts.json"), json.dumps(
        [dict(d, ticket=ledger.get(d["key"])) for d in drafts], indent=1))
    write(os.path.join(OUT_DIR, "RED-MAINS.md"), render_red_mains(data, ledger))
    return data


def cmd_key_health(red: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    red = red if red is not None else load_json("red-mains.json")
    kh = key_health(red)
    write(os.path.join(STATE_DIR, "key-health.json"), json.dumps(kh, indent=1))
    write(os.path.join(OUT_DIR, "KEY-HEALTH.md"), render_key_health(kh))
    return kh


def cmd_decisions(red=None, kh=None) -> None:
    red = red if red is not None else load_json("red-mains.json")
    kh = kh if kh is not None else load_json("key-health.json")
    seed, unavailable = [], []
    try:
        with open(os.path.join(STATE_DIR, "decisions-seed.json")) as fh:
            seed = json.load(fh)
    except FileNotFoundError:
        pass                                   # no seeded items yet is a real empty state
    except (OSError, ValueError) as e:
        unavailable.append("decisions-seed.json unreadable (%s): seeded items not shown"
                           % e.__class__.__name__)
    prs, err = pr_waiting()
    if err:
        unavailable.append(err)
    if not red.get("repos"):
        unavailable.append("red-mains data missing or unreadable")
    items, dropped = build_decisions(seed, red, kh, prs)
    notes = [n for n in queue_waiting() + handoff_waiting() if not covered_note(n[1], seed)]
    write(os.path.join(OUT_DIR, "DECISIONS.md"), render_decisions(items, dropped, notes, unavailable))


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=["red-mains", "key-health", "decisions", "all"])
    a = ap.parse_args(argv)
    if a.command == "red-mains":
        d = cmd_red_mains()
        return 1 if d.get("error") else 0
    if a.command == "key-health":
        cmd_key_health()
        return 0
    if a.command == "decisions":
        cmd_decisions()
        return 0
    red = cmd_red_mains()
    kh = cmd_key_health(red)
    cmd_decisions(red, kh)
    print("estate-watch: wrote RED-MAINS.md, KEY-HEALTH.md, DECISIONS.md in %s" % OUT_DIR)
    return 1 if red.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
