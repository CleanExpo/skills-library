#!/usr/bin/env python3
"""BOARD_QUOTA_CMD source: the Claude Max limits Claude Code hands its status line.

statusline.py copies the `rate_limits` it receives on stdin into
~/.claude/.statusline-cache/ratelimits.json. Prints {"used_pct", "ts"} where used_pct is the
higher of the five-hour and seven-day windows and ts is the file's mtime, so the scorer's
600-second rule refuses a snapshot no live session has refreshed. Any missing piece exits 1:
an unreadable quota is unknown, never zero.
"""
import json
import os
import sys

PATH = os.environ.get("BOARD_RATELIMITS_FILE",
                      os.path.expanduser("~/.claude/.statusline-cache/ratelimits.json"))


def main() -> int:
    try:
        ts = os.stat(PATH).st_mtime
        with open(PATH) as f:
            limits = json.load(f)["rate_limits"]
        used = max(float(limits[w]["used_percentage"]) for w in ("five_hour", "seven_day"))
    except (OSError, ValueError, KeyError, TypeError) as e:
        print("quota unknown: %s: %s" % (PATH, e), file=sys.stderr)
        return 1
    print(json.dumps({"used_pct": used, "ts": ts}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
