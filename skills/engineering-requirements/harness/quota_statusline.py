#!/usr/bin/env python3
"""BOARD_QUOTA_CMD source: the Claude Max limits Claude Code hands its status line.

statusline.py writes the `rate_limits` it receives to ~/.claude/.statusline-cache/ratelimits.json and
the whole payload to last-input-<session>.json. Every open session writes the shared file, last writer
wins, and some sessions send only seven_day (observed 26/10/2026), so one file flips between a full
and a partial reading. This reads every payload refreshed in the last 600 seconds and takes, per
window, the highest figure any of them reports: a mix-up can only stop the run early, never let it
overspend. Prints {"used_pct", "ts"}: the higher window, and the newest file used. A window no fresh
payload reports, or no fresh payload at all, exits 1: an unreadable quota is unknown, never zero.
"""
import glob
import json
import math
import os
import sys
import time

DIR = os.environ.get("BOARD_RATELIMITS_DIR", os.path.expanduser("~/.claude/.statusline-cache"))
MAX_AGE = 600


def main() -> int:
    now, seen, newest = time.time(), {}, 0.0
    for p in [os.path.join(DIR, "ratelimits.json")] + glob.glob(os.path.join(DIR, "last-input-*.json")):
        try:
            ts = os.stat(p).st_mtime
            if now - ts > MAX_AGE:
                continue
            with open(p) as f:
                limits = json.load(f).get("rate_limits")
        except (OSError, ValueError, AttributeError):
            continue
        if not isinstance(limits, dict):
            continue
        for w in ("five_hour", "seven_day"):
            try:
                v = float(limits[w]["used_percentage"])
            except (KeyError, TypeError, ValueError):
                continue
            if not math.isfinite(v) or not 0 <= v <= 100:   # UNI-3037: NaN or out of range is no reading
                continue
            seen[w] = max(seen.get(w, v), v)
            newest = max(newest, ts)
    missing = [w for w in ("five_hour", "seven_day") if w not in seen]
    if missing:
        print("quota unknown: no payload in %s newer than %ds reports %s" % (DIR, MAX_AGE, ",".join(missing)), file=sys.stderr)
        return 1
    print(json.dumps({"used_pct": max(seen.values()), "ts": newest}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
