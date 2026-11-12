#!/usr/bin/env python3
"""Fail a grill transcript whose recommendation carries no cited source.

    check_grill_sources.py TRANSCRIPT.md [...]

A recommendation block is a line with `**My recommendation:**`, `**Re-asked recommendation`
or `**Draft recommendation`, in a `## Q` section. The section passes when the recommendation
starts with WITHDRAWN, or the section holds a `Source:` / `Sources:` line naming a URL or a
file path, and a date (YYYY-MM-DD or DD/MM/YYYY).

Exit 0 all pass. Exit 1 any block lacks a source. Exit 2 unreadable file or no
recommendation block at all (an empty read is not a pass). Stdlib only.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REC = re.compile(r"\*\*(My recommendation|Re-asked recommendation|Draft recommendation)[^*]*:\*\*\s*(.*)")
SRC = re.compile(r"^\s*[-*]?\s*(\*\*)?sources?:(\*\*)?\s*(.+)$", re.I)
LOC = re.compile(r"https?://\S+|\bcommit [0-9a-f]{7,40}\b|(?:~|\.{0,2})/[\w.\-~ ]+/[\w.\-/ ]+\.\w+|\b[\w\-]+/[\w.\-/]+\.\w{1,5}\b")
DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{2}/\d{2}/\d{4}\b")


def sections(text: str) -> list[tuple[str, list[str]]]:
    out, cur = [], None
    for ln in text.splitlines():
        if ln.startswith("## Q"):
            cur = (ln, [])
            out.append(cur)
        elif ln.startswith("## ") or ln.startswith("---"):
            cur = None
        elif cur:
            cur[1].append(ln)
    return out


def check(text: str) -> tuple[int, list[str]]:
    """Return (recommendation blocks seen, failures)."""
    seen, bad = 0, []
    for head, body in sections(text):
        recs = [m for ln in body if (m := REC.search(ln))]
        if not recs:
            continue
        seen += len(recs)
        if all(m.group(2).strip().upper().startswith("WITHDRAWN") for m in recs):
            continue
        ok = any(
            (m := SRC.match(ln)) and LOC.search(m.group(3)) and DATE.search(m.group(3))
            for ln in body
        )
        if not ok:
            bad.append(f"NO SOURCE (url or path, plus date) in: {head.strip()}")
    return seen, bad


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    code = 0
    for p in argv:
        try:
            seen, bad = check(Path(p).read_text(encoding="utf-8"))
        except OSError as e:
            print(f"ERROR {p}: {e}")
            return 2
        if not seen:
            print(f"ERROR {p}: no recommendation block found; nothing was checked")
            code = max(code, 2)
            continue
        for b in bad:
            print(f"FAIL {p}: {b}")
        print(f"{p}: {seen} recommendation block(s), {len(bad)} without a source")
        if bad:
            code = max(code, 1) if code != 2 else 2
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
