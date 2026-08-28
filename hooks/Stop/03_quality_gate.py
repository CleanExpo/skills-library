"""Stop-hook L6 Tier-1: Haiku-3 minority-veto quality gate.

Per Pi-CEO Board memo 2026-05-15 (Supabase board_directives id
a3c493cc-055f-44ef-b646-28950e1b55ee). Layer 6 of the enforcement
loop. Closes the TPR>96%/TNR<25% TNR gap identified in research
finding Q1.5 by running 3 specialist reviewers in parallel with
minority-veto aggregation.

Mechanism:
  1. Read last assistant emit from transcript
  2. Fork 3 background subprocesses, one per reviewer role
     (qa-lead, brand-guardian, contrarian) via reviewer.py
  3. Each subprocess writes its verdict to reviewer-verdict.jsonl
  4. Subprocess also writes to pending-rewrite.json if its verdict
     was the deciding NO (minority-veto)
  5. The UserPromptSubmit hook (decision_rights_matrix.py) reads
     pending-rewrite.json on the next prompt and injects a REWRITE
     instruction into additionalContext

This hook itself exits in milliseconds (fork-and-forget) — the
reviewers complete async over the next 10-60 seconds while the
user is reading the original emit. By the time the user submits
their next prompt (or autonomous-continue fires), verdicts are
typically ready.

Stdlib only. Default-safe: any unexpected error → silent exit 0.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# The reporter must never take the hook down with it: if hook_failure.py is
# missing, fall back to stderr rather than raising.
try:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from hook_failure import (CHILD_APPEND_SRC, FAILURE_LOG, record_failure,
                              record_skip)
except Exception:  # noqa: BLE001
    FAILURE_LOG = Path.home() / "Pi-CEO" / ".harness" / "swarm" / "hook-failures.jsonl"
    CHILD_APPEND_SRC = "\ndef _hook_fail(where, exc=None, note=None):\n    pass\n"

    def record_failure(hook, where, exc=None, note=None):
        sys.stderr.write(f"[hook-failure:no-module] {hook} {where} {exc!r} {note!r}\n")

    def record_skip(hook, reason):
        sys.stderr.write(f"[hook-skip:no-module] {hook} {reason}\n")

SWARM_DIR = Path.home() / "Pi-CEO" / ".harness" / "swarm"
VERDICT_PATH = SWARM_DIR / "reviewer-verdict.jsonl"
PENDING_PATH = SWARM_DIR / "pending-rewrite.json"
REVIEWER_SCRIPT = Path.home() / ".claude" / "hooks" / "discipline" / "reviewer.py"
DRAFT_STAGE_DIR = SWARM_DIR / "drafts"
ROLES = ("qa-lead", "brand-guardian", "contrarian")
TIMEOUT_S = 90
MIN_DRAFT_LEN = 200  # skip gate for trivial emits

SKIP_PHRASES = (
    "brief received. convening the board",
    "holding. research agent",
    "stage 1.5 skipped",
)


def _read_stdin_json() -> dict:
    if sys.stdin.isatty():
        return {}
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def _last_assistant_text(transcript_path: str | None) -> str:
    if not transcript_path:
        return ""
    p = Path(transcript_path).expanduser()
    if not p.exists():
        return ""
    last = ""
    try:
        # Explicit encoding: a cp1252 UnicodeDecodeError on the transcript was one
        # of the two causes that made this gate write zero verdicts for months.
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("type") == "assistant":
                msg = obj.get("message", {})
                for part in msg.get("content", []):
                    if part.get("type") == "text":
                        last = part.get("text", "")
    except (OSError, UnicodeDecodeError) as e:
        record_failure("03_quality_gate", "_last_assistant_text", e,
                       note=str(transcript_path))
        return ""
    return last


def _should_skip(text: str) -> str | None:
    """Return skip reason if gate should NOT fire for this emit, else None."""
    if len(text) < MIN_DRAFT_LEN:
        return f"draft-too-short ({len(text)} < {MIN_DRAFT_LEN})"
    lower = text.strip().lower()
    for phrase in SKIP_PHRASES:
        if phrase in lower[:200]:
            return f"skip-phrase: {phrase}"
    return None


def _stage_draft(draft: str) -> Path:
    DRAFT_STAGE_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"draft-{int(time.time())}-{os.getpid()}.txt"
    path = DRAFT_STAGE_DIR / fname
    # Explicit utf-8: the child reads utf-8, and Python's default here is the
    # locale encoding on any interpreter not in UTF-8 mode. Verified utf-8 on this
    # box, which is exactly why it must not be left to the environment.
    path.write_text(draft, encoding="utf-8")
    return path


def _spawn_reviewer(role: str, draft_path: Path, session_id: str) -> None:
    """Fork a background subprocess that runs reviewer.py for this role
    and appends its verdict to reviewer-verdict.jsonl."""
    # Every interpolated value is emitted as a json.dumps literal, never as
    # "{{value}}". A Windows path inside a plain double-quoted literal makes
    # C:\\Users… parse as a truncated \\U escape, so the child dies with a
    # SyntaxError before it runs — invisible, because stderr is DEVNULL.
    draft_lit = json.dumps(str(draft_path))
    script_lit = json.dumps(str(REVIEWER_SCRIPT))
    verdict_lit = json.dumps(str(VERDICT_PATH))
    pending_lit = json.dumps(str(PENDING_PATH))
    failure_lit = json.dumps(str(FAILURE_LOG))
    role_lit = json.dumps(str(role))
    session_lit = json.dumps(str(session_id))

    wrapper = f"""
import json, subprocess, sys, time
from pathlib import Path

# This child runs via `python -c` and cannot import hook_failure, so the same
# failure channel is inlined. Without it, every verdict this child loses is lost
# silently — which is exactly how the gate wrote nothing for months.
FAILURE_LOG = {failure_lit}
{CHILD_APPEND_SRC}
try:
    DRAFT = Path({draft_lit}).read_text(encoding="utf-8", errors="replace")
except Exception as _e:
    # Module-level and outside any handler until now: a locked or deleted staged
    # draft killed the child here with stderr at DEVNULL, losing the verdict
    # exactly as before the patch.
    _hook_fail("read-draft", _e, note={draft_lit})
    raise SystemExit(0)
SCRIPT = {script_lit}
VERDICT = {verdict_lit}
ROLE = {role_lit}
SESSION = {session_lit}

started = time.time()
try:
    r = subprocess.run(
        [sys.executable, SCRIPT, "--role", ROLE, "--timeout", "{TIMEOUT_S}"],
        input=DRAFT, capture_output=True, text=True, timeout={TIMEOUT_S + 5},
        encoding="utf-8", errors="replace",
    )
    try:
        v = json.loads(r.stdout)
    except Exception:
        v = {{"reviewer": ROLE, "verdict": "NO", "confidence": "low",
              "reason": "reviewer wrapper json parse failed", "_raw": r.stdout[:300]}}
except Exception as e:
    v = {{"reviewer": ROLE, "verdict": "NO", "confidence": "low",
          "reason": f"reviewer wrapper error: {{type(e).__name__}}"}}

v["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
v["session_id"] = SESSION
v["draft_path"] = {draft_lit}
v["_elapsed_s"] = round(time.time() - started, 1)

try:
    with open(VERDICT, "a", encoding="utf-8") as f:
        f.write(json.dumps(v) + "\\n")
except Exception as e:
    _hook_fail("write-verdict", e, note=VERDICT)

# Apply minority-veto by reading recent verdicts for this draft.
try:
    related = []
    for line in open(VERDICT, encoding="utf-8", errors="replace").read().splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("draft_path") == {draft_lit}:
            related.append(rec)
    no_high = [x for x in related if x.get("verdict") == "NO" and x.get("confidence") in ("high", "medium")]
    if no_high and len(related) >= 1:
        pending = {{
            "draft_path": {draft_lit},
            "session_id": SESSION,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "verdicts": related,
            "veto_by": [x["reviewer"] for x in no_high],
        }}
        Path({pending_lit}).write_text(json.dumps(pending, indent=2), encoding="utf-8")
except Exception as e:
    _hook_fail("minority-veto", e, note={pending_lit})
"""
    # sys.executable, not ["/usr/bin/env", "python3", ...]: Popen does not go
    # through a shell, and /usr/bin/env is not a real executable on Windows, so
    # that form raises FileNotFoundError and no reviewer ever runs. That is one
    # of the two documented causes of this gate writing zero verdicts.
    try:
        subprocess.Popen(
            [sys.executable, "-c", wrapper],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, start_new_session=True,
        )
    except Exception as e:  # noqa: BLE001
        record_failure("03_quality_gate", "spawn-reviewer", e, note=role)


def main() -> int:
    try:
        SWARM_DIR.mkdir(parents=True, exist_ok=True)
        session = _read_stdin_json()
        tp = session.get("transcript_path") or os.environ.get("CLAUDE_TRANSCRIPT_PATH")
        text = _last_assistant_text(tp)
        if not text:
            # No text is not the same fact as a clean pass. Without this mark, a
            # moved or malformed transcript is byte-identical to "reviewed, fine".
            record_skip("03_quality_gate",
                        f"no-assistant-text (transcript_path={tp!r})")
            return 0
        skip_reason = _should_skip(text)
        if skip_reason:
            # A skipped emit and a crashed gate both produce zero verdicts. They
            # must be byte-distinguishable on disk or "no verdict" means nothing.
            record_skip("03_quality_gate", skip_reason)
            return 0
        draft_path = _stage_draft(text)
        sid = session.get("session_id", "unknown")
        for role in ROLES:
            _spawn_reviewer(role, draft_path, sid)
        return 0
    except Exception as e:  # noqa: BLE001 — default-safe, but never silent
        record_failure("03_quality_gate", "main", e)
        return 0


if __name__ == "__main__":
    sys.exit(main())
