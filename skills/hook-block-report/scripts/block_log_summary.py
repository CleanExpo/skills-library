#!/usr/bin/env python3
"""Count hook block events per hook and reason over the last N days.

Reads ~/.claude/state/hook-blocks/YYYY-MM.jsonl (or --dir / $HOOK_BLOCK_LOG_DIR), written by the
hooks themselves (hooks/lib/hook_block_events.py). Prints constants only: a hook id, a reason id
and a count. A line that is not a well-formed event is counted as unreadable, never guessed at,
and an empty window says so and names the folder it looked in (no events is not "no blocks" when
the folder is missing).

    block_log_summary.py [--days 7] [--dir PATH] [--json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

ID = re.compile(r"[a-z0-9-]{1,48}")
TS = "%Y-%m-%dT%H:%M:%SZ"


def default_dir() -> Path:
    override = os.environ.get("HOOK_BLOCK_LOG_DIR")
    return Path(override) if override else Path.home() / ".claude" / "state" / "hook-blocks"


def months(start: dt.datetime, end: dt.datetime) -> list[str]:
    out, year, month = [], start.year, start.month
    while (year, month) <= (end.year, end.month):
        out.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def summarise(directory: Path, days: int, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    start = now - dt.timedelta(days=days)
    counts: Counter = Counter()
    unreadable = 0
    files = 0
    failures = 0
    unreadable_files: list[str] = []

    def read(path: Path) -> bytes | None:
        """THE ONE way a log file is read. A file that exists but cannot be read is recorded,
        never raised and never treated as empty (review of a97c929c: it crashed the summary)."""
        try:
            return path.read_bytes() if path.is_file() else None
        except OSError as exc:
            unreadable_files.append(f"{path} ({exc.strerror or exc})")
            return None

    for name in months(start, now):
        # A refusal whose line could not be written is counted here by the writer (one `.` each),
        # so a total with failures behind it is a floor, never the whole truth.
        errors = read(directory / f"{name}.errors")
        if errors is not None:
            failures += errors.count(b".")
        data = read(directory / f"{name}.jsonl")
        if data is None:
            continue
        files += 1
        for line in data.decode("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                when = dt.datetime.strptime(event["ts"], TS).replace(tzinfo=dt.timezone.utc)
                hook, reason = event["hook"], event["reason"]
                if not (isinstance(hook, str) and ID.fullmatch(hook)
                        and isinstance(reason, str) and ID.fullmatch(reason)):
                    raise ValueError("id")
            except (ValueError, KeyError, TypeError):
                unreadable += 1
                continue
            if start <= when <= now:
                counts[(hook, reason)] += 1
    # `complete` is decided HERE and only here, from every gap there is. No log file at all is a
    # gap too: it is not proof of no blocks (the text view always said so; JSON now agrees).
    gaps = []
    if files == 0:
        gaps.append("no-log-file")
    if unreadable_files:
        gaps.append("unreadable-files")
    if unreadable:
        gaps.append("unreadable-lines")
    if failures:
        gaps.append("append-failures")
    return {"days": days, "directory": str(directory), "files_read": files,
            "unreadable_files": unreadable_files,
            "unreadable_lines": unreadable, "append_failures": failures,
            "gaps": gaps, "complete": not gaps, "total": sum(counts.values()),
            "counts": [{"hook": h, "reason": r, "count": n}
                       for (h, r), n in sorted(counts.items(), key=lambda kv: (kv[0][0], -kv[1], kv[0][1]))]}


def render(result: dict) -> str:
    lines = [f"Hook blocks, last {result['days']} days ({result['total']} total)"]
    for bad in result["unreadable_files"]:
        lines.append(f"  could not read {bad}: the total above is INCOMPLETE")
    if result["files_read"] == 0 and not result["append_failures"] and not result["unreadable_files"]:
        lines.append(f"  no log file for these months in {result['directory']}: NOT proof of no blocks")
    hook = None
    for row in result["counts"]:
        if row["hook"] != hook:
            hook = row["hook"]
            lines.append(f"  {hook}")
        lines.append(f"    {row['count']:5d}  {row['reason']}")
    if result["unreadable_lines"]:
        lines.append(f"  {result['unreadable_lines']} unreadable line(s) skipped")
    if result["append_failures"]:
        lines.append(f"  {result['append_failures']} block event(s) could not be written "
                     "(.errors, whole months counted): the total above is INCOMPLETE")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be at least 1")
    result = summarise(args.dir or default_dir(), args.days)
    print(json.dumps(result, indent=1) if args.json else render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
