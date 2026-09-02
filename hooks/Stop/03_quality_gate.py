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
# missing, fall back to stderr rather than raising. install.py proves the real
# import works, so this fallback should never be the live path.
try:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from hook_failure import CHILD_APPEND_SRC, FAILURE_LOG, record_failure, record_skip
except Exception:  # noqa: BLE001
    # The child wrapper calls _hook_fail() unconditionally in two except handlers.
    # Blanking this to "" left those calls UNDEFINED, so on the very path that
    # exists to REPORT a failure the child raised NameError instead. The child
    # still compiles without it, so nothing surfaced until runtime. The fallback
    # now supplies the same name with the stderr-only behaviour this module's own
    # fallback already uses.
    CHILD_APPEND_SRC = (
        "def _hook_fail(where, exc=None, note=None):\n"
        "    import sys as _s\n"
        "    _s.stderr.write(\"03_quality_gate child: \" + str(where) + \" failed: \"\n"
        "                    + repr(exc) + \" (\" + str(note) + \")\\n\")\n"
    )
    from pathlib import Path as _P
    FAILURE_LOG = _P.home() / "Pi-CEO" / ".harness" / "swarm" / "hook-failures.jsonl"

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
VETO_MIN_NOS = 2  # NO verdicts (high/medium confidence) needed to veto a draft

SKIP_PHRASES = (
    "brief received. convening the board",
    "holding. research agent",
    "stage 1.5 skipped",
)


def _read_stdin_json() -> dict:
    if sys.stdin.isatty():
        return {}
    # Without this the payload decodes as cp1252 on Windows and main()'s
    # default-safe handler swallows the error — the gate exits 0 having done
    # nothing, which is indistinguishable from a pass.
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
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
        # encoding is explicit, not inherited. On Windows the locale default is
        # cp1252 and this transcript is UTF-8, so the bare read_text() raised
        # UnicodeDecodeError ('charmap' codec, byte 0x8f) on every real session.
        # That is a ValueError, NOT an OSError, so the handler below missed it and
        # main()'s default-safe `except Exception: return 0` swallowed it — the
        # gate exited 0 having done nothing, which is indistinguishable from a pass.
        # PYTHONUTF8=1 also fixes it, but only on the machine where it is set;
        # this file has to be correct wherever it is deployed.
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
                       note=f"transcript={transcript_path}")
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
    # The draft is raw assistant text; cp1252 cannot encode most of what it holds.
    path.write_text(draft, encoding="utf-8")
    return path


def _spawn_reviewer(role: str, draft_path: Path, session_id: str) -> None:
    """Fork a background subprocess that runs reviewer.py for this role
    and appends its verdict to reviewer-verdict.jsonl."""
    # Every value below is embedded as a repr() literal, never as bare text inside
    # quotes. A Windows path written raw into a string literal makes "\\Users" parse
    # as a \\U escape, so the generated source died with
    #   SyntaxError: (unicode error) 'unicodeescape' codec ... truncated \\UXXXXXXXX
    # before it ran a single line — which is why reviewer-verdict.jsonl had never
    # been written. repr() emits a correctly escaped literal.
    # str() first: repr(Path(...)) is "WindowsPath('...')", and the child imports
    # Path but not WindowsPath, so a bare repr would raise NameError.
    draft_lit = repr(str(draft_path))
    script_lit = repr(str(REVIEWER_SCRIPT))
    verdict_lit = repr(str(VERDICT_PATH))
    pending_lit = repr(str(PENDING_PATH))
    role_lit = repr(role)
    session_lit = repr(session_id)
    failure_log_lit = repr(str(FAILURE_LOG))
    # The child runs via `python -c` and cannot import hook_failure, so the
    # same recorder is inlined. This is where verdicts were actually being
    # lost: a failed write to reviewer-verdict.jsonl hit `except: pass`.
    child_fail_src = CHILD_APPEND_SRC
    wrapper = f"""
import json, subprocess, sys, time
from pathlib import Path

DRAFT = Path({draft_lit}).read_text(encoding="utf-8", errors="replace")
SCRIPT = {script_lit}
VERDICT = {verdict_lit}
ROLE = {role_lit}
SESSION = {session_lit}
DRAFT_PATH = {draft_lit}
PENDING = {pending_lit}
FAILURE_LOG = {failure_log_lit}
{child_fail_src}

started = time.time()
try:
    r = subprocess.run(
        [sys.executable, SCRIPT, "--role", ROLE, "--timeout", "{TIMEOUT_S}"],
        input=DRAFT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout={TIMEOUT_S + 5},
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
v["draft_path"] = DRAFT_PATH
v["_elapsed_s"] = round(time.time() - started, 1)

try:
    with open(VERDICT, "a", encoding="utf-8") as f:
        f.write(json.dumps(v) + "\\n")
except Exception as e:
    _hook_fail("write-verdict", e, note="verdict produced but not persisted")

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
        if rec.get("draft_path") == DRAFT_PATH:
            related.append(rec)
    no_high = [x for x in related if x.get("verdict") == "NO" and x.get("confidence") in ("high", "medium")]
    if len(no_high) >= {VETO_MIN_NOS}:
        pending = {{
            "draft_path": DRAFT_PATH,
            "session_id": SESSION,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "verdicts": related,
            "veto_by": [x["reviewer"] for x in no_high],
        }}
        Path(PENDING).write_text(json.dumps(pending, indent=2), encoding="utf-8")
except Exception as e:
    _hook_fail("minority-veto", e)
"""
    # sys.executable, not "/usr/bin/env python3". Popen does not go through a
    # shell, so on Windows "/usr/bin/env" is a path that does not exist and this
    # raised FileNotFoundError [WinError 2] on every invocation. It was caught by
    # main()'s default-safe handler, so drafts were staged and no reviewer ever
    # ran — reviewer-verdict.jsonl was never written since this hook was authored.
    subprocess.Popen(
        [sys.executable, "-c", wrapper],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL, start_new_session=True,
    )


def main() -> int:
    try:
        SWARM_DIR.mkdir(parents=True, exist_ok=True)
        session = _read_stdin_json()
        tp = session.get("transcript_path") or os.environ.get("CLAUDE_TRANSCRIPT_PATH")
        text = _last_assistant_text(tp)
        if not text:
            # Distinguishable from a crash: the gate ran, the transcript had
            # nothing to review. Without this line both look like exit 0.
            record_skip("03_quality_gate", "no-assistant-text")
            return 0
        skip_reason = _should_skip(text)
        if skip_reason:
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
