#!/usr/bin/env python3
"""SessionStart hook (matcher "compact"): point the compacted session at its checkpoint.

hooks/PreCompact/checkpoint.py writes <root>/<session_id>/latest.md before compaction.
After compaction this prints one line naming that file, which Claude Code adds to the
new context. If no checkpoint exists it says so, so a failed write never reads as a
clean one. Always exits 0.
"""
import json
import os
import re
import sys

ROOT = os.environ.get("SESSION_CHECKPOINT_DIR") or os.path.expanduser(
    "~/.local/state/session-checkpoints")


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return
    if not isinstance(data, dict) or data.get("source") != "compact":
        return
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or ""))[:80] or "unknown"
    latest = os.path.join(ROOT, sid, "latest.md")
    if os.path.isfile(latest):
        print("Checkpoint written before compaction: %s. Read it if the summary misses anything."
              % os.path.realpath(latest))
    else:
        print("No pre-compaction checkpoint was found for this session (looked for %s)." % latest)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
