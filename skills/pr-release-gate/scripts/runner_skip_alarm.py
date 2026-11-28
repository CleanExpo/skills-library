#!/usr/bin/env python3
"""Exit non-zero when the receipt runner's last runs were all skipped (UNI-3575).

The MacBook's receipt runner writes one marker line per run to its log:

    === 2026-11-28T06:13:11Z skipped: /Volumes/MacBook SSD EXT not responding (...)
    === 2026-11-28T06:30:20Z gating: CleanExpo/RestoreAssist#2728@b032b7c6ab08 ...

A skipped run exits 0, so on 28/11/2026 the runner skipped 59 times in a row over about
20 hours and nothing told anyone that no pull request was getting a receipt. This check
reads the log and turns that streak into a non-zero exit a caller can act on.

    runner_skip_alarm.py [--log PATH] [--limit N]

Exit 0  RUNNER_SKIP_OK       a run inside the last N did work, or fewer than N runs are logged
Exit 1  RUNNER_SKIP_ALARM    the last N logged runs were all skipped
Exit 2  RUNNER_SKIP_UNKNOWN  the log could not be read or is not UTF-8 text, or the arguments are wrong

Limits, named so nobody reads more into a pass than it proves:
- Only `skipped:` and `gating:` marker lines count as runs. A run that found nothing to
  gate writes no marker, so this counts logged runs, not launches.
- It does not notice a runner that has stopped writing to the log. Call it from the
  runner's own skip branch, straight after the skip line is written, not from a timer.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

DEFAULT_LOG = Path.home() / ".nexus" / "receipt-runner" / "runner.log"
DEFAULT_LIMIT = 3
# One line per run, written by the runner itself. Anchored to the line start so gate
# output that merely contains the word ("BOT_RECEIPT skipped: ...") is never read as a
# run; "=== <time> run ended (exit N)" closes a run already counted, so it is not one.
RUN_MARKER = re.compile(r"^=== (\S+) (skipped|gating):[ \t]*(.*)$", re.MULTILINE)


def runs(text: str) -> list[tuple[str, str, str]]:
    """(time, kind, detail) for each logged run, oldest first."""
    return [(m.group(1), m.group(2), m.group(3).strip()) for m in RUN_MARKER.finditer(text)]


def skip_streak(logged: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """The unbroken run of skips at the end of the log; empty when the last run did work."""
    streak: list[tuple[str, str, str]] = []
    for run in reversed(logged):
        if run[1] != "skipped":
            break
        streak.append(run)
    return streak[::-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG)
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    args = parser.parse_args(argv)
    if args.limit < 1:
        print(f"RUNNER_SKIP_UNKNOWN: --limit must be 1 or more, got {args.limit}")
        return 2
    try:
        # Strict UTF-8: a log that does not decode is not evidence of anything, so it is
        # UNKNOWN rather than read around.
        text = args.log.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"RUNNER_SKIP_UNKNOWN: cannot read {args.log}: {type(exc).__name__}: {exc}")
        return 2
    logged = runs(text)
    streak = skip_streak(logged)
    if len(streak) >= args.limit:
        print(f"RUNNER_SKIP_ALARM: the last {args.limit} logged runs were all skipped "
              f"({len(streak)} in a row since {streak[0][0]}, latest {streak[-1][0]}): "
              f"{streak[-1][2] or 'no reason logged'}")
        return 1
    print(f"RUNNER_SKIP_OK: {len(streak)} skipped in a row at the end of {len(logged)} "
          f"logged runs, under the limit of {args.limit}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
