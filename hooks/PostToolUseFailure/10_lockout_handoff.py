"""PostToolUseFailure hook: when auto mode locks a session, write a handoff file for the next one.

15/10/2026: auto mode refused every action in a session "because of earlier conversation
content", for the rest of that conversation. The session could not write a handoff itself,
so the founder had to copy notes between chats by hand. This hook runs outside the
classifier, so it can still write. No installer wires a reader of the folder
(hooks/SessionStart/20_context_handoff_resume.py is one, UNI-3642): the next session is pointed
at the file (see the additionalContext below).

Fail-open: any error exits 0 and changes nothing. One file per session (rewritten, not
appended), so a locked session that keeps retrying cannot flood the folder.

Private to the account (Codex review of 840624ac, 28/11/2026): the file carries Live Desk
text, so the folder is 0700 and the file 0600 whatever the umask or the old copy's mode.
That recipe has one owner, state_write.write_private in skills/pr-release-gate/scripts
(repeated-finding rule, 28/11/2026: this hook and bin/heygen-key-setup each had their own
copy and each was found exposed in review); this hook calls it and holds no copy.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "pr-release-gate" / "scripts"))
from state_write import write_private  # noqa: E402  the one owner of "private to this account"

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
    write_private(HANDOFFS / f"handoff-lockout-{session}.md", ("\n".join(lines) + "\n").encode("utf-8"))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUseFailure", "additionalContext": (
        "Lockout handoff written to ~/.claude/handoffs/handoff-lockout-" + session + ".md. Tell Phill in one "
        "line to open a new chat and paste that path as its first message; nothing reads the folder on its own.")}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 - fail open
        sys.exit(0)
