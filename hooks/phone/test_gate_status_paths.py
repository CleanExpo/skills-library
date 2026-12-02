#!/usr/bin/env python3
"""Proves the phone approval gate fails CLOSED when the human says NO.

Found by independent review bound to 81c300d3, 31/08/2026.

The contract with Claude Code is asymmetric and unforgiving: **exit 2 BLOCKS a
PreToolUse call; EVERY other exit code is a non-blocking error and the tool
proceeds.** This repo states it in two places -- skills/done-harness/scripts/
mutation-gate.py:4 and hooks/PreToolUse/supabase_write_gate.py:1160.

pretooluse_gate returned 2 when the backend was unreachable, and its comment
there says "Fail-closed on destructive gates" -- so the author knew. But the
three paths that carry an ACTUAL human decision returned 1:

    status == "denied"    -> return 1     the human tapped Deny; the call RAN
    status == "expired"   -> return 1     the prompt lapsed; the call RAN
    local timeout         -> return 1     nobody answered; the call RAN

The module docstring encoded the wrong belief outright: "exit non-zero = denied
or timeout (fail-closed)". Non-zero is not fail-closed. Only 2 is.

The pre-existing test_payload_gate.py could not catch this: every one of its
cases is a malformed *payload*, so none reaches the backend poll loop at all.
That is why this file exists rather than another case being appended there.

ISOLATION. The gate resolves its state file, token cache and error log through
`~`, so this runs the subprocess with HOME pointed at a temp dir. Nothing here
touches the real ~/.claude/hooks/phone/state.json or the live Railway backend --
PICEO_BACKEND_URL points at a stub HTTP server on loopback.

Run: python3 hooks/phone/test_gate_status_paths.py
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

# This suite drives the Telegram approval path. The gate now defaults to the
# terminal channel (native "ask", exit 0), so without this every Telegram-path
# assertion saw exit 0 and reported "never blocked". Select the path under test.
os.environ["PICEO_APPROVAL_CHANNEL"] = "telegram"

GATE = pathlib.Path(__file__).resolve().parent / "pretooluse_gate.py"
BLOCK, PERMIT = 2, 0

# An L3 call, so the tier gate actually prompts. tier_classifier.py:32 --
# "force/recursive/glob/abs delete". A benign `ls` is auto-allowed at L2 and
# would never reach the poll loop.
DESTRUCTIVE = json.dumps({
    "session_id": "test-status-paths",
    "tool_name": "Bash",
    "tool_input": {"command": "rm -rf /tmp/some-target"},
})


class Stub(BaseHTTPRequestHandler):
    """Minimal stand-in for the Pi-Dev-Ops phone backend."""

    status_to_serve = "pending"

    def _send(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        if self.path == "/api/login":
            self._send(200, {"token": "stub-token"})
        elif self.path == "/api/phone/gate":
            self._send(200, {"gate_id": "g-1"})
        else:
            self._send(404, {})

    def do_GET(self):
        if self.path.startswith("/api/phone/gate/"):
            # A 200 whose body is valid JSON but NOT an object. The backend is a
            # separate service; a bad deploy can return this and the gate must not
            # crash into a non-blocking exit. Found by independent review at 498adfb3.
            if Stub.status_to_serve == "__non_object_body__":
                self._send(200, 7)
            else:
                self._send(200, {"status": Stub.status_to_serve})
        else:
            self._send(404, {})

    def log_message(self, *a):  # keep the test output readable
        pass


sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "hooks" / "lib"))
from user_home import home_env  # noqa: E402


def run_gate(status, *, timeout_s="6", poll="0.5", home=None):
    """Drive the real gate against the stub, with the stub answering `status`."""
    Stub.status_to_serve = status
    env = dict(os.environ)
    env.update({
        **home_env(home),
        "PICEO_BACKEND_URL": f"http://127.0.0.1:{PORT}",
        "PICEO_ALLOW_LOCAL_BACKEND": "1",
        "TAO_PASSWORD": "stub",
        "PICEO_GATE_TIMEOUT_S": timeout_s,
        "PICEO_GATE_POLL_INTERVAL": poll,
    })
    r = subprocess.run([sys.executable, str(GATE)], input=DESTRUCTIVE,
                       text=True, capture_output=True, timeout=90, env=env)
    return r.returncode, (r.stderr or "")


srv = HTTPServer(("127.0.0.1", 0), Stub)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

failures = []
saw_permit = saw_block = False

with tempfile.TemporaryDirectory() as home:
    (pathlib.Path(home) / ".claude" / "hooks" / "phone").mkdir(parents=True)

    # POSITIVE CONTROL FIRST. If an approved gate does not PERMIT, the harness
    # never reached the poll loop -- the stub is unreachable, the tier is wrong,
    # or auth failed -- and every BLOCK assertion below would pass for free.
    rc, err = run_gate("approved", home=home)
    if rc != PERMIT:
        failures.append(
            f"HARNESS FAULT: an APPROVED gate returned {rc}, not {PERMIT}. The poll "
            f"loop was never reached, so the denial cases below prove nothing. "
            f"stderr={err.strip()[:300]!r}")
    else:
        saw_permit = True
        print(f"OK  PERMIT (want PERMIT) | approved  [positive control]")

    CASES = [
        # (label, stub status, timeout_s, why it must block)
        ("denied — the human tapped Deny", "denied", "6"),
        ("expired — the prompt lapsed", "expired", "6"),
        ("local timeout — nobody answered", "pending", "2"),
    ]
    for label, status, tmo in CASES:
        rc, err = run_gate(status, timeout_s=tmo, home=home)
        ok = rc == BLOCK
        if ok:
            saw_block = True
        else:
            failures.append(
                f"{label}: expected {BLOCK} (BLOCK), got {rc}. Under the Claude Code "
                f"hook contract a non-2 exit is a non-blocking error, so the "
                f"destructive call PROCEEDS. stderr={err.strip()[:200]!r}")
        print(f"{'OK ' if ok else 'BAD'} {'BLOCK' if rc == BLOCK else rc} "
              f"(want BLOCK) | {label}")

    # Regression guard on the one path that was already right, so a future edit
    # cannot "simplify" every return into a single non-2 value.
    rc, err = run_gate("approved", home=home, timeout_s="6")
    if rc != PERMIT:
        failures.append("an approved gate must still PERMIT — the gate would just "
                        "get switched off otherwise")

    # A malformed override must not take the gate out at IMPORT. The first
    # version of the env overrides was a bare float(): PICEO_GATE_TIMEOUT_S=
    # not-a-number raised ValueError before main() ran, the hook exited 1, and a
    # non-2 exit is non-blocking -- so the destructive call proceeded. Every one
    # of these must still BLOCK a denial, which proves the gate survived the
    # value AND still refuses. Found by independent review at 5b6ec13f.
    for bad in ("not-a-number", "", "0", "-5", "nan", "inf"):
        rc, err = run_gate("denied", timeout_s=bad, poll=bad, home=home)
        ok = rc == BLOCK
        if not ok:
            failures.append(
                f"malformed override {bad!r}: expected {BLOCK} (BLOCK), got {rc}. "
                f"An unusable timing value must fall back to the default, never "
                f"crash the gate into a non-blocking exit. stderr={err.strip()[:200]!r}")
        print(f"{'OK ' if ok else 'BAD'} {'BLOCK' if rc == BLOCK else rc} "
              f"(want BLOCK) | denial under malformed override {bad!r}")

    # P0-HUGE-POLL-OVERRIDE-EXITS-ONE. _env_float rejected nan/inf/zero/negative and
    # accepted finite-but-absurd. time.sleep(1e308) raises OverflowError INSIDE the
    # poll loop -- after the gate was created and the human was prompted -- so the
    # hook exits 1 and the L3 call proceeds. Reproduced 31/08/2026:
    #   POLL_INTERVAL accepted as: 1e+308
    #   time.sleep -> OverflowError: timestamp too large to convert to C _PyTime_t
    for huge in ("1e308", "1e18", "99999999999"):
        rc, err = run_gate("denied", timeout_s=huge, poll=huge, home=home)
        ok = rc == BLOCK
        if not ok:
            failures.append(
                f"oversized override {huge!r}: expected {BLOCK} (BLOCK), got {rc}. A "
                f"finite-but-absurd timing value must clamp, never crash the gate into "
                f"a non-blocking exit. stderr={err.strip()[:200]!r}")
        print(f"{'OK ' if ok else 'BAD'} {'BLOCK' if rc == BLOCK else rc} "
              f"(want BLOCK) | denial under oversized override {huge!r}")

    # P0-MALFORMED-STATUS-BODY-EXITS-ONE. backend_get returns whatever json.loads
    # produced, and the poll loop called sbody.get("status") unguarded. A 200 with
    # body `7` raised AttributeError: 'int' object has no attribute 'get' -> exit 1
    # -> the L3 call proceeds. Same shape as the 29/08 unreadable-PAYLOAD fix, on the
    # RESPONSE side, which nothing had tested.
    rc, err = run_gate("__non_object_body__", timeout_s="4", poll="0.5", home=home)
    ok = rc == BLOCK
    if not ok:
        failures.append(
            f"non-object status body: expected {BLOCK} (BLOCK), got {rc}. A backend "
            f"returning valid non-object JSON must not crash the gate open. "
            f"stderr={err.strip()[:200]!r}")
    print(f"{'OK ' if ok else 'BAD'} {'BLOCK' if rc == BLOCK else rc} "
          f"(want BLOCK) | 200 with non-object JSON body")

srv.shutdown()

if not saw_permit:
    failures.append("the gate never permitted — these controls prove nothing")
if not saw_block:
    failures.append("the gate never blocked — these controls prove nothing")

for f in failures:
    print("FAIL " + f)
print(f"{'PASS' if not failures else 'FAIL'}: backend status paths "
      f"({'permit observed' if saw_permit else 'NO PERMIT'}, "
      f"{'block observed' if saw_block else 'NO BLOCK'})")
sys.exit(1 if failures else 0)
