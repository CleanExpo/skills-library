#!/usr/bin/env python3
"""PreToolUse gate — RA-1457 S-slice.

Requests protected-action approval in Claude Code by default. Telegram is
optional via PICEO_APPROVAL_CHANNEL=telegram; it is never required for local work.
Requires Claude Code >= 2.1.211 for native ask enforcement in auto mode.

EXIT CODES ARE NOT SYMMETRIC. Claude Code blocks a PreToolUse call on
exit **2** only; every other non-zero exit is a non-blocking error and
the tool proceeds. So "non-zero = fail-closed" — which this docstring
used to say — is false, and the denied, expired and timeout paths
returned 1 for it. Every refusal here returns 2:

    native ask                   -> 0   JSON asks Claude Code for consent
    Telegram approved            -> 0   the call runs
    denied / expired / timeout   -> 2   the call is blocked
    backend unreachable          -> 2   the call is blocked
    payload unreadable           -> 2   the call is blocked
    ANYTHING ELSE                -> 2   the call is blocked

That last line is the invariant, and it is enforced structurally at the
entrypoint rather than restated at each return: **this process exits 0 or 2 and
nothing else.** Every other exit code is a non-blocking error under the Claude
Code hook contract, which means a crashing gate is an approving gate. See the
comment on the __main__ guard below, and hooks/phone/test_gate_exit_code_class.py.

The whole point is to not run a destructive op without user consent.

Claude Code provides the tool-call JSON on stdin:
  { "session_id": "...", "tool_name": "Bash", "tool_input": {...}, ... }
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _summarise_input(tool_name: str, tool_input: dict) -> tuple[str, str]:
    """Return (summary, reason). Redacts file contents — path + line count only."""
    if not isinstance(tool_input, dict):
        return str(tool_input)[:200], "destructive tool call"

    if tool_name == "Bash":
        cmd = str(tool_input.get("command", ""))[:300]
        return f"$ {cmd}", "destructive bash command"

    if tool_name in ("Write", "Edit"):
        path = str(tool_input.get("file_path", ""))[:180]
        content = tool_input.get("content") or tool_input.get("new_string") or ""
        lines = str(content).count("\n") + 1 if content else 0
        return f"{tool_name} {path}\n({lines} lines — content redacted)", \
               f"{tool_name} to sensitive path"

    # Default: keys only, no values
    keys = ",".join(sorted(str(k) for k in tool_input.keys()))[:200]
    return f"keys: {keys}", f"{tool_name} call"


def main() -> int:
    # Imported HERE, not at module scope. _common evaluates TIMEOUT_S and
    # POLL_INTERVAL on import; when that raised, the process died before main()
    # existed and no handler could reach it. Inside the function, an import
    # failure is just another exception the entrypoint below maps to 2.
    from _common import (
        POLL_INTERVAL,
        TIMEOUT_S,
        backend_get,
        backend_post,
        log_error,
        payload_unreadable,
        read_hook_payload,
        session_id_from_payload,
    )

    payload = read_hook_payload()
    unreadable = payload_unreadable(payload)
    if unreadable:
        # This gate exists to stop a destructive call going through without
        # consent. A payload it could not parse is not a safe payload, it is an
        # unknown one -- and it used to become tool "unknown", tier L2, allowed.
        print(f"phone-companion: BLOCKED - hook payload unreadable ({unreadable}). "
              "The tier gate cannot classify this call, so it fails closed.",
              file=sys.stderr)
        return 2
    tool_name = payload.get("tool_name") or payload.get("toolName") or "unknown"
    tool_input = payload.get("tool_input") or payload.get("toolInput") or {}
    session_id = session_id_from_payload(payload)

    # Autonomy-ladder tier gate: prompt the human ONLY for L3 (irreversible /
    # secret / prod / destructive). L0-L2 pass automatically. On any classifier
    # error, fail SAFE — treat as L3 and gate.
    try:
        from tier_classifier import classify, GATE_TIER
        tier, rule = classify(tool_name, tool_input)
    except Exception as exc:  # classifier import/exec failure → gate
        tier, rule, GATE_TIER = 3, f"classifier unavailable (fail-safe): {exc}", 3

    if tier < GATE_TIER:
        # Allowed without prompting. Announce the tier for the audit trail.
        print(f"tier-gate: L{tier} auto-allowed ({rule})", file=sys.stderr)
        return 0

    channel = os.environ.get("PICEO_APPROVAL_CHANNEL", "terminal")
    if channel == "terminal":
        # Never emit allow: the host must obtain explicit user permission.
        # Silence or a headless host is not approval. Keep bypass mode blocked.
        if payload.get("permission_mode") == "bypassPermissions":
            print("approval-gate: BLOCKED - protected actions require a permission-capable session.",
                  file=sys.stderr)
            return 2
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": f"Protected action (L{tier}: {rule}). Approve this action here; no phone required.",
        }}), flush=True)
        return 0
    if channel != "telegram":
        print("approval-gate: BLOCKED - unknown PICEO_APPROVAL_CHANNEL (use terminal or telegram).",
              file=sys.stderr)
        return 2

    summary, reason = _summarise_input(tool_name, tool_input)
    reason = f"[L{tier}: {rule}] {reason}"

    # RA-1109: every gate must have a terminal state visible on the phone.
    # We rely on the backend to edit the card when status flips.
    status_code, body = backend_post(
        "/api/phone/gate",
        {
            "session_id": session_id,
            "tool_name": tool_name,
            "tool_input_summary": summary,
            "reason": reason,
            "timeout_s": TIMEOUT_S,
        },
        timeout=10.0,
    )
    if status_code != 200 or "gate_id" not in body:
        log_error(f"gate create failed: {status_code} {body}")
        # Fail-closed on destructive gates
        print(f"phone-companion: backend unreachable ({status_code}). Blocking.", file=sys.stderr)
        return 2

    gate_id = body["gate_id"]
    deadline = time.time() + TIMEOUT_S + 5  # +5 s grace for network

    while time.time() < deadline:
        time.sleep(POLL_INTERVAL)
        sc, sbody = backend_get(f"/api/phone/gate/{gate_id}/status", timeout=8.0)
        if sc != 200:
            continue
        # backend_get returns whatever json.loads produced, which is any JSON type.
        # A 200 whose body is `7` made this AttributeError: 'int' object has no
        # attribute 'get' -> exit 1 -> the L3 call proceeded. Same shape as the 29/08
        # unreadable-payload fix, on the RESPONSE side. An unusable body is not a
        # verdict: leave st None so no branch matches and the deadline decides, which
        # now blocks.
        st = sbody.get("status") if isinstance(sbody, dict) else None
        if st == "approved":
            print(f"phone-companion: approved (gate={gate_id})", file=sys.stderr)
            return 0
        if st in ("denied", "expired"):
            # 2, NOT 1. Claude Code blocks a PreToolUse call on exit 2 and treats
            # every other non-zero exit as a non-blocking error -- the tool then
            # RUNS. Returning 1 here meant a human tapping Deny was recorded,
            # printed, and ignored. Found by independent review, 31/08/2026.
            print(f"phone-companion: BLOCKED - {st} (gate={gate_id})", file=sys.stderr)
            return 2

    # Local timeout fallback — backend should've set expired already.
    # Also 2: nobody answered is not consent. The backend being late is exactly
    # the case where the call must not slip through unapproved.
    print(f"phone-companion: BLOCKED - timeout (gate={gate_id})", file=sys.stderr)
    return 2


try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    import os as _bl_os
    sys.path.append(_bl_os.path.join(_bl_os.path.dirname(_bl_os.path.realpath(__file__)), '..', 'lib'))
    from block_log import run_logged
except ImportError:  # not installed beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


if __name__ == "__main__":
    # ONE GUARD FOR THE CLASS, not a sixth point-fix.
    #
    # Claude Code blocks a PreToolUse call on exit 2 and treats every other
    # non-zero exit as a non-blocking error -- the tool then RUNS. So an uncaught
    # traceback is not a crash, it is a silent approval. Five fail-opens of this
    # exact shape were closed one line at a time over three review rounds
    # (unreadable stdin, denied/expired/timeout, unparseable env override,
    # finite-but-huge env override, non-object status body), and the sixth was
    # found the same way: state.json is attacker-writable, so `[]` raised
    # AttributeError and {"token_exp": "never"} raised TypeError, both exiting 1.
    #
    # Fixing a sixth line predicts a seventh. Instead: every exception becomes 2,
    # and every return value that is not 0 becomes 2. BaseException, not
    # Exception -- a KeyboardInterrupt or a SystemExit(1) raised deeper in the
    # call stack is just as non-blocking as a TypeError.
    #
    # Proven by hooks/phone/test_gate_exit_code_class.py, which sweeps malformed
    # state and asserts the exit code never leaves {0, 2}.
    # ROUND 4 CLOSED THE HOLE IN THIS GUARD ITSELF. The first version printed the
    # message and THEN fell through to sys.exit. If that print raised -- stderr
    # closed, a full disk, an I/O error -- the exception escaped the handler whose
    # entire job is catching exceptions, and the process exited 1. The guard written
    # to close the class was the class's last instance. Found by independent review
    # at f7550f1b and reproduced with a stderr whose write() raises.
    #
    # So: the exit code is decided FIRST, explaining it is best-effort, and the exit
    # itself goes through os._exit. sys.exit runs interpreter shutdown, and a stream
    # that fails to flush during shutdown changes the process's exit status to 120 --
    # non-2 again, by a completely different route.
    try:
        code = run_logged("phone_pretooluse_gate", main)
    except BaseException as exc:  # noqa: BLE001 - deliberate, see above
        code = exc.code if isinstance(exc, SystemExit) else None
        try:
            print(f"phone-companion: BLOCKED - the gate failed to run "
                  f"({type(exc).__name__}: {exc}). A gate that could not run has not "
                  f"granted consent.", file=sys.stderr)
        except BaseException:
            pass  # a gate that cannot explain itself still has to block
    status = 0 if code == 0 else 2
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except BaseException:
            pass
    os._exit(status)
