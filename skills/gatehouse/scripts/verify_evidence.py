#!/usr/bin/env python3
"""Fail unless every named check has a passing receipt bound to one exact commit.

Usage: verify_evidence.py <results.jsonl> <expected-40-hex-sha> <max-dirty-files> <check-id>...

Exit 0 only when, for every check id given, the NEWEST receipt for that id has
exit_code 0, sha equal to the expected sha, and dirty_files <= the allowed count.
A missing receipt, an unreadable file or a malformed line is a failure, never a pass.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def problems(path: Path, sha: str, max_dirty: int, checks: list[str]) -> list[str]:
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return [f"expected sha is not 40 hex characters: {sha!r}"]
    if not checks:
        return ["no check ids were named"]
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        rows = [json.loads(ln) for ln in lines]
    except (OSError, ValueError) as exc:
        return [f"receipt file unreadable: {exc}"]
    newest = {row.get("check"): row for row in rows if isinstance(row, dict)}
    found = []
    for check in checks:
        row = newest.get(check)
        if row is None:
            found.append(f"{check}: no receipt")
            continue
        if row.get("exit_code") != 0:
            found.append(f"{check}: exit code {row.get('exit_code')}")
        if row.get("sha") != sha:
            found.append(f"{check}: receipt is for {row.get('sha')}, not {sha}")
        dirty = row.get("dirty_files")
        if not isinstance(dirty, int) or dirty > max_dirty:
            found.append(f"{check}: {dirty} uncommitted files (allowed {max_dirty})")
    return found


def main(argv: list[str]) -> int:
    if len(argv) < 5:
        print(__doc__)
        return 2
    found = problems(Path(argv[1]), argv[2], int(argv[3]), argv[4:])
    for line in found:
        print("FAIL " + line)
    if not found:
        print(f"PASS {len(argv[4:])} checks bound to {argv[2]}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
