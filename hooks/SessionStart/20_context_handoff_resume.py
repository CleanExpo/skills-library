#!/usr/bin/env python3
"""
20_context_handoff_resume.py - SessionStart hook (Linear RA-7433).

The resume half of a handover. If a predecessor session stopped and wrote
~/.claude/handoffs/<session_id>.md, tell the new session about it as additionalContext so its
first action is to read the file. Never crashes: any failure exits 0 silently, because a crashed
SessionStart hook is worse than a missed notice.

A handoff is "pending" while it is named *.md and not *.resumed.md and is under 14 days old.
The successor renames it to <name>.resumed.md when it takes the work over. The context limits
themselves are set in rules/context-ceiling.md; this file only reads what was left behind.
"""
import json
import os
import sys
import time
from pathlib import Path

MAX_AGE_S = 14 * 86400
SHOW = 5


def main() -> int:
    try:
        sys.stdin.read()
    except Exception:
        pass  # the event is not used; unreadable input must not hide a handoff
    home = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
    hd = home / ".claude" / "handoffs"
    if not hd.is_dir():
        return 0
    now = time.time()
    pending = []
    for p in hd.glob("*.md"):
        if p.name.endswith(".resumed.md"):
            continue
        try:  # one unreadable or just-renamed file must not hide the others
            age = now - p.stat().st_mtime
            if age > MAX_AGE_S:
                continue
            head = p.read_text(encoding="utf-8", errors="replace").splitlines()[:15]
        except OSError:
            continue
        hcwd = next((l.split(":", 1)[1].strip() for l in head if l.lower().startswith("cwd:")), "")
        goal = next((l.strip() for l in head if l.lower().startswith("goal:")), "")
        pending.append((age, p, hcwd, goal))
    if not pending:
        return 0
    pending.sort(key=lambda x: x[0])
    lines = ["CONTEXT-CEILING HANDOFFS PENDING (RA-7433): a predecessor session stopped and left a handoff. "
             "If one matches your task, read it BEFORE anything else, then rename it to "
             "<name>.resumed.md. Founder decisions come only from the file, never by inference."]
    for age, p, hcwd, goal in pending[:SHOW]:
        lines.append("- %s (written %dh ago; cwd: %s) %s" % (p, int(age / 3600), hcwd or "unknown", goal))
    if len(pending) > SHOW:
        lines.append("- and %d older in %s" % (len(pending) - SHOW, hd))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                             "additionalContext": "\n".join(lines)}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
