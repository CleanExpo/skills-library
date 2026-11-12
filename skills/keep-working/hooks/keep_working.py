"""Stop hook: keep working while the Live Desk still lists open work (CLAUDE.md section 7).

Founder authorised 15/10/2026: "install the don't-stop Stop hook ... fail-open, counter-capped
and marker-gated ... wire it through bootstrap.sh".

- Marker-gated: does nothing unless ~/.claude/state/keep-working.on exists.
- Counter-capped: at most MAX_CONSECUTIVE blocks in a row per session, so a session whose
  open items all wait on background jobs or on the founder can still stop.
- Fail-open: any error means "allow the stop", never a trapped session.

Founder, 08/11/2026: nothing writes live-desk.json, so on its own this hook never kept a session
going. It now also lists this machine's open board items: the jobs `sot_hook.py board` shows
(status todo or doing), read through sot_hook's own filter, minus any whose blocker names Phill
or the founder. Off the Mini the board is read over ssh. An unreadable board adds nothing.

12/11/2026 (card 1PCT-KEEP-WORKING-OTHER-LANE-LOOP): every session on a machine was re-blocked with
the same cards on every stop, most of them claimed by other sessions. A card claimed by another
session is no longer listed. An unclaimed card is shown to a session once (Phill: "Show once") and
blocks again only when a card is added or its `updated` time changes; only cards the message
actually prints count as shown. A card whose claimed_by contains this session's 8-character id
still blocks every time, under the same cap. LIMIT: claimed_by is free text that sessions write by
hand, and on 12/11 no live claim held a session id, so a session's own descriptive claim is treated
like any other session's (it is left out, not nagged).
"""
from __future__ import annotations
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

MAX_CONSECUTIVE = 3
HOME = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
STATE = HOME / ".claude" / "state"
MARKER = STATE / "keep-working.on"
DESK = STATE / "live-desk.json"
COUNTS = STATE / "keep-working"
# sot_hook.py holds the job filter (my_jobs). On the Mini it is read locally: the synced skills-library
# copy first, then ~/.local/bin. Off the Mini the filter runs on the Mini over ssh, because the MacBook's
# and the PC's own copies predate my_jobs.
SOT = [Path(os.environ["KEEP_WORKING_SOT"])] if os.environ.get("KEEP_WORKING_SOT") else [
    HOME / ".claude" / "skills" / "shared-knowledge" / "scripts" / "sot_hook.py", HOME / ".local" / "bin" / "sot_hook.py"]
OPS = os.environ.get("SOT_OPS", "/Volumes/Mini Mini 2T Storage/ops")
WAITING_ON_FOUNDER = re.compile(r"\b(phill|founder)\b", re.I)
REMOTE = """import importlib.util, json, os, sys
sys.argv = ["keep-working"]
spec = importlib.util.spec_from_file_location("sot", os.path.expanduser("~/.local/bin/sot_hook.py"))
sot = importlib.util.module_from_spec(spec); spec.loader.exec_module(sot); sot.MACHINE = %r
print(json.dumps(sot.my_jobs(json.load(open(sot.OPS + "/jobs.json")))))
"""


def _machine() -> str:
    """The name sot_hook maps to Mini / Mac / PC (a bare hostname like Phills-Mac-mini maps to none)."""
    if os.environ.get("KEEP_WORKING_MACHINE"):
        return os.environ["KEEP_WORKING_MACHINE"]
    host = socket.gethostname().lower()
    return "pc" if os.name == "nt" else "mini" if "mini" in host else "macbook" if "macbook" in host else host


def _mini_host() -> str:
    """SOT_MINI, else the --mini this machine's own sot_hook is registered with (the PC uses macmini)."""
    if os.environ.get("SOT_MINI"):
        return os.environ["SOT_MINI"]
    found = re.search(r"sot_hook\.py[^\"]*?--mini\s+([A-Za-z0-9._-]+)", (HOME / ".claude" / "settings.json").read_text(
        encoding="utf-8")) if (HOME / ".claude" / "settings.json").is_file() else None
    return found.group(1) if found else "mini"


def _rows(machine: str) -> list[dict]:
    if (Path(OPS) / "jobs.json").is_file():
        spec = importlib.util.spec_from_file_location("sot_hook_for_keep_working", next(p for p in SOT if p.is_file()))
        sot = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sot)
        sot.MACHINE = machine
        return sot.my_jobs(json.loads((Path(OPS) / "jobs.json").read_text(encoding="utf-8")))
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", _mini_host(), "python3 -"],
                       input=REMOTE % machine, capture_output=True, text=True, timeout=6)
    if r.returncode != 0:
        raise RuntimeError("board unreadable")
    return json.loads(r.stdout)


def board_items(sid: str) -> tuple[list[dict], list[dict]]:
    """This machine's open board items not waiting on the founder, as (claimed by this session, unclaimed).

    A card whose claimed_by is set and does not name this session (the first 8 characters of its
    session_id) is another session's work and is left out (12/11/2026, card
    1PCT-KEEP-WORKING-OTHER-LANE-LOOP). Both lists are empty when the board cannot be read."""
    try:
        rows = _rows(_machine())
    except Exception:  # noqa: BLE001 - an unreadable board adds nothing; the stop is decided by the desk
        return [], []
    mine, unclaimed = [], []
    for j in rows:
        if j.get("status") not in ("todo", "doing") or WAITING_ON_FOUNDER.search(str(j.get("blocker") or "")):
            continue
        item = {"title": f"board {j.get('id')}", "detail": str(j.get("title") or "")[:90],
                "key": f"{j.get('id')}@{j.get('updated') or ''}"}
        claim = str(j.get("claimed_by") or "").strip().lower()
        if not claim:
            unclaimed.append(item)
        elif sid and sid in claim:
            mine.append(item)
    return mine, unclaimed


def _shown(path: Path) -> list[str]:
    """Card id@updated keys this session was already shown; [] when none or unreadable."""
    try:
        return [str(k) for k in json.loads(path.read_text(encoding="utf-8"))]
    except Exception:  # noqa: BLE001 - a lost record only means a card is shown once more
        return []


def decide(event: dict) -> dict | None:
    """Return the block payload, or None to allow the stop."""
    if not MARKER.exists():
        return None
    session = "".join(c for c in str(event.get("session_id", "")) if c.isalnum() or c in "-_")[:80]
    counter = COUNTS / f"{session or 'unknown'}.count"
    # stop_hook_active is true when this stop follows a stop this hook already blocked.
    n = int(counter.read_text()) if event.get("stop_hook_active") and counter.exists() else 0
    queue = json.loads(DESK.read_text(encoding="utf-8")).get("queue") or [] if DESK.exists() else []
    # Phill, 12/11/2026 ("Show once"): an unclaimed card is shown to a session one time. It blocks again
    # only when a card is added or its `updated` time changes. Cards this session claimed always count.
    sid = session[:8].lower() if len(session) >= 8 else ""
    mine, unclaimed = board_items(sid)
    shown_file = COUNTS / f"{session or 'unknown'}.shown.json"
    shown = _shown(shown_file)
    fresh = [c for c in unclaimed if c["key"] not in shown]
    queue = list(queue) + mine + fresh
    if n >= MAX_CONSECUTIVE or not queue:
        counter.unlink(missing_ok=True)
        return None
    COUNTS.mkdir(parents=True, exist_ok=True)
    counter.write_text(str(n + 1))
    printed = queue[:8]
    shown_now = [c["key"] for c in fresh if any(c is p for p in printed)]
    if shown_now:  # only cards the message below actually prints count as shown
        shown_file.write_text(json.dumps((shown + shown_now)[-500:]), encoding="utf-8")
    items = "; ".join(f"{q.get('title', '?')}: {q.get('detail', '')}" for q in printed)
    return {
        "decision": "block",
        "reason": (
            "Keep-working hook (founder directive, CLAUDE.md section 7). The Live Desk and this "
            f"machine's board still list open work: {items}. Pick the next safe item and do it now, and "
            "update the board card or ~/.claude/state/live-desk.json as items finish. If every remaining "
            "item is waiting on "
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
