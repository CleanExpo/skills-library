#!/usr/bin/env python3
"""Group a week of control blocks by hook and rule (grill 18 scope change, 07/11/2026).

    python3 scripts/control-block-report.py              # last 7 days, the shared log
    python3 scripts/control-block-report.py --days 30 --legacy
    python3 scripts/control-block-report.py --json

Reads ~/.claude/logs/control-blocks.jsonl, the one format every blocking hook writes through
hooks/lib/block_log.py. --legacy also reads the two older logs (supabase-write-gate.jsonl and
cloud-secrets-gate.jsonl), whose BLOCK lines carry a reason and sometimes a time, never the
command. A legacy line with no time cannot be placed in the window: it is counted as UNDATED,
not dropped and not counted as recent.

Output per (hook, rule): blocks, distinct commands (by digest), first and last time, and how
many blocks each program had (the file name of the command's first word; the log stores no other
command text). A line in the older format, which had a `head` field, counts as "(not recorded)";
its head is never printed. The weekly read is for a person: sort each rule into "right" (it
stopped something that should not run) or "wrong" (it refused ordinary work). A rule that is
mostly wrong is replaced by the platform feature named in hooks/control-register.json, not
patched with more rules.

Exit codes: 0 report printed; 1 no log could be read (the count is UNKNOWN, not zero).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import defaultdict
from pathlib import Path

LOGS = Path.home() / ".claude" / "logs"
SHARED = LOGS / "control-blocks.jsonl"
LEGACY = {"supabase_write_gate": LOGS / "supabase-write-gate.jsonl",
          "cloud_secrets_gate": LOGS / "cloud-secrets-gate.jsonl"}


def _rule_from_reason(reason: str) -> str:
    """The block log's own rule id, so legacy reasons group the same way."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks" / "lib"))
    try:
        from block_log import rule_from_reason
    finally:
        sys.path.pop(0)
    return rule_from_reason(reason)


def _parse_ts(value) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def read(path: Path, legacy_hook: str | None = None) -> tuple[list[dict], int]:
    """Block records from one file, and the count of lines that were not JSON objects."""
    records, bad = [], 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if not isinstance(row, dict):
            bad += 1
            continue
        if legacy_hook:
            if row.get("decision") != "BLOCK":
                continue
            row = {"ts": row.get("at") or row.get("ts"), "hook": legacy_hook,
                   "rule": _rule_from_reason(str(row.get("reason") or "")),
                   "tool": row.get("tool", ""), "digest": "", "legacy": True}
        records.append(row)
    return records, bad


def report(records: list[dict], days: float, now: dt.datetime) -> dict:
    since = now - dt.timedelta(days=days)
    groups: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"blocks": 0, "digests": set(), "first": None, "last": None, "programs": defaultdict(int),
                 "legacy": False})
    undated: dict[str, int] = defaultdict(int)
    in_window = 0
    for r in records:
        hook, rule = str(r.get("hook") or "?"), str(r.get("rule") or "?")
        t = _parse_ts(r.get("ts"))
        if t is None:
            undated[hook] += 1
            continue
        if t < since:
            continue
        in_window += 1
        g = groups[(hook, rule)]
        g["blocks"] += 1
        g["legacy"] = g["legacy"] or bool(r.get("legacy"))
        if r.get("digest"):
            g["digests"].add(r["digest"])
        g["first"] = min(g["first"] or t, t)
        g["last"] = max(g["last"] or t, t)
        g["programs"][str(r["program"]) if "program" in r else "(not recorded)"] += 1
    # A legacy line never stored its command, so its distinct count is unknown, not zero.
    rows = [{"hook": h, "rule": ru, "blocks": g["blocks"],
             "distinct_commands": None if g["legacy"] else len(g["digests"]),
             "first": g["first"].strftime("%Y-%m-%dT%H:%M:%SZ"),
             "last": g["last"].strftime("%Y-%m-%dT%H:%M:%SZ"),
             "programs": dict(sorted(g["programs"].items(), key=lambda kv: (-kv[1], kv[0])))}
            for (h, ru), g in groups.items()]
    rows.sort(key=lambda x: (-x["blocks"], x["hook"], x["rule"]))
    return {"since": since.strftime("%Y-%m-%dT%H:%M:%SZ"), "until": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "blocks_in_window": in_window, "undated_by_hook": dict(sorted(undated.items())),
            "rules": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", type=Path, default=SHARED)
    ap.add_argument("--days", type=float, default=7.0)
    ap.add_argument("--legacy", action="store_true", help="also read the two older gate logs")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--now", help=argparse.SUPPRESS)  # tests pin the clock
    a = ap.parse_args(argv)
    now = _parse_ts(a.now) if a.now else dt.datetime.now(dt.timezone.utc)

    sources = [(a.log, None)] + ([(p, h) for h, p in LEGACY.items()] if a.legacy else [])
    records, read_any, notes = [], False, []
    for path, hook in sources:
        if not path.is_file():
            notes.append(f"not found: {path}")
            continue
        got, bad = read(path, hook)
        read_any = True
        records += got
        notes.append(f"read {path}: {len(got)} block line(s)" + (f", {bad} unreadable" if bad else ""))
    if not read_any:
        print("No block log could be read; the number of blocks is UNKNOWN, not zero.", file=sys.stderr)
        for n in notes:
            print("  " + n, file=sys.stderr)
        return 1
    out = report(records, a.days, now)
    out["sources"] = notes
    if a.json:
        print(json.dumps(out, indent=2))
        return 0
    print(f"Control blocks {out['since']} to {out['until']}: {out['blocks_in_window']}")
    for n in notes:
        print(f"  {n}")
    for hook, n in out["undated_by_hook"].items():
        print(f"  UNDATED (no time, outside any window): {hook} {n}")
    print()
    for r in out["rules"]:
        print(f"{r['blocks']:>5}  {r['hook']}: {r['rule']}")
        distinct = ("commands not stored (legacy log)" if r["distinct_commands"] is None
                    else f"{r['distinct_commands']} distinct command(s)")
        print(f"       {distinct}; {r['first']} .. {r['last']}")
        print("       programs: " + ", ".join(f"{p or '(none)'} {n}" for p, n in r["programs"].items()))
    if not out["rules"]:
        print("No dated blocks in this window.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
