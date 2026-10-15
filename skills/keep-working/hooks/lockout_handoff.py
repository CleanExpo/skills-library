"""PostToolUseFailure hook: when auto mode locks a session, write a handoff file for the next one.

15/10/2026: auto mode refused every action in a session "because of earlier conversation
content", for the rest of that conversation. The session could not write a handoff itself,
so the founder had to copy notes between chats by hand. This hook runs outside the
classifier, so it can still write. The SessionStart hook 20_context_handoff_resume.py lists
every pending ~/.claude/handoffs/*.md to the next session, which picks the work up.

Fail-open: any error exits 0 and changes nothing. One file per session (rewritten, not
appended), so a locked session that keeps retrying cannot flood the folder.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

LOCKOUT = "could not evaluate this action and is blocking it"
HOME = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
HANDOFFS = HOME / ".claude" / "handoffs"
DESK = HOME / ".claude" / "state" / "live-desk.json"


def main() -> int:
    event = json.loads(sys.stdin.read() or "{}")
    if LOCKOUT not in json.dumps(event):
        return 0
    session = "".join(c for c in str(event.get("session_id", "")) if c.isalnum() or c in "-_")[:80] or "unknown"
    try:
        desk = json.loads(DESK.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        desk = {}
    lines = [
        f"# Handoff: auto-mode lockout in session {session} ({time.strftime('%d/%m/%Y %H:%M')})",
        "",
        "Written by the lockout_handoff hook, not by the session. Auto mode refused this session's",
        "actions for the rest of its conversation. Resume the open work below in this new session;",
        "read the old session's transcript for detail:",
        f"`{event.get('transcript_path', '(transcript path not given)')}`",
        f"Working directory: `{event.get('cwd', '?')}`",
        "",
        "## Open work (Live Desk)",
    ]
    lines += [f"- {q.get('title', '?')}: {q.get('detail', '')}" for q in desk.get("queue", [])] or ["- (Live Desk queue empty)"]
    lines += ["", "## Waiting on Phill"]
    lines += [f"- {a.get('text', '')}" for a in desk.get("ask", [])] or ["- (none listed)"]
    lines += ["", f"Blocked tool: {event.get('tool_name', '?')}"]
    HANDOFFS.mkdir(parents=True, exist_ok=True)
    (HANDOFFS / f"handoff-lockout-{session}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUseFailure", "additionalContext": (
        "Lockout handoff written to ~/.claude/handoffs/handoff-lockout-" + session + ".md. Tell Phill in one "
        "line to open a new chat; it will pick the work up automatically.")}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 - fail open
        sys.exit(0)
