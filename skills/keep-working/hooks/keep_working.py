"""Stop hook: keep working while the Live Desk still lists open work (CLAUDE.md section 7).

Founder authorised 15/10/2026: "install the don't-stop Stop hook ... fail-open, counter-capped
and marker-gated ... wire it through bootstrap.sh".

- Marker-gated: does nothing unless ~/.claude/state/keep-working.on exists.
- Counter-capped: at most MAX_CONSECUTIVE blocks in a row per session, so a session whose
  open items all wait on background jobs or on the founder can still stop.
- Fail-open: any error means "allow the stop", never a trapped session.
"""
from __future__ import annotations
import json
import os
import sys
from pathlib import Path

MAX_CONSECUTIVE = 3
HOME = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
STATE = HOME / ".claude" / "state"
MARKER = STATE / "keep-working.on"
DESK = STATE / "live-desk.json"
COUNTS = STATE / "keep-working"


def decide(event: dict) -> dict | None:
    """Return the block payload, or None to allow the stop."""
    if not MARKER.exists():
        return None
    session = "".join(c for c in str(event.get("session_id", "")) if c.isalnum() or c in "-_")[:80]
    counter = COUNTS / f"{session or 'unknown'}.count"
    # stop_hook_active is true when this stop follows a stop this hook already blocked.
    n = int(counter.read_text()) if event.get("stop_hook_active") and counter.exists() else 0
    queue = json.loads(DESK.read_text(encoding="utf-8")).get("queue") or [] if DESK.exists() else []
    if n >= MAX_CONSECUTIVE or not queue:
        counter.unlink(missing_ok=True)
        return None
    COUNTS.mkdir(parents=True, exist_ok=True)
    counter.write_text(str(n + 1))
    items = "; ".join(f"{q.get('title', '?')}: {q.get('detail', '')}" for q in queue[:8])
    return {
        "decision": "block",
        "reason": (
            "Keep-working hook (founder directive, CLAUDE.md section 7). The Live Desk still lists "
            f"open work: {items}. Pick the next safe item and do it now, and update "
            "~/.claude/state/live-desk.json as items finish. If every remaining item is waiting on "
            "a running background job or on a founder-only action, say which in one line and stop."
        ),
    }


def main() -> int:
    payload = decide(json.loads(sys.stdin.read() or "{}"))
    if payload:
        print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 - fail open: never trap a session
        sys.exit(0)
