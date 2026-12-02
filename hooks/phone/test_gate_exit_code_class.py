#!/usr/bin/env python3
"""Proves the phone gate can only ever exit 0 or 2 — the CLASS, not another instance.

Found by independent review bound to 1b083a1c, 31/08/2026:
P0-UNCAUGHT-EXCEPTIONS-STILL-FAIL-OPEN.

WHY THIS FILE EXISTS AND test_gate_status_paths.py IS NOT ENOUGH
---------------------------------------------------------------
Claude Code blocks a PreToolUse call on exit **2** only. Every other non-zero
exit is a non-blocking error and the tool RUNS. So an uncaught Python traceback
is not a crash, it is a silent approval.

Five fail-opens of exactly this shape have now been closed in this hook, one per
review round, each introduced while fixing the previous one:

    29/08  unreadable stdin payload      -> exit 1
    31/08  denied/expired/timeout        -> exit 1
    31/08  PICEO_GATE_* unparseable      -> exit 1 at IMPORT
    31/08  PICEO_GATE_* finite-but-huge  -> exit 1 inside the poll loop
    31/08  200 with non-object body      -> exit 1 inside the poll loop

Every one was fixed at its own line. The sixth was found the same way: state.json
is attacker-writable, `_load_state()` returns whatever json.loads produced, and
`get_token()` then does `state.get(...)` and `exp > time.time()`. `[]` raises
AttributeError, `"never"` raises TypeError, both exit 1, both let the L3 call run.

Point-fixing a sixth line predicts a seventh. So the assertion here is not "this
input blocks" — it is **no input produces an exit outside {0, 2}**. Rows 1-2 and
the import case are instances; the sweep is the class.

THE IMPORT CASE MATTERS MOST. `TIMEOUT_S` and `POLL_INTERVAL` are evaluated when
`_common` is imported, at module scope, before main() runs. No try/except inside
main() can ever see that failure. A test that imports the gate in-process cannot
see it either, which is why every case here runs the gate as a SUBPROCESS and
asserts only on its exit code — the one thing Claude Code actually reads.

ISOLATION. HOME points at a temp dir and PICEO_BACKEND_URL at a loopback stub, so
nothing here touches ~/.claude/hooks/phone/state.json or the live backend.

Run: python3 hooks/phone/test_gate_exit_code_class.py
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

# This suite drives the Telegram approval path. The gate now defaults to the
# terminal channel (native "ask", exit 0), so without this every Telegram-path
# assertion saw exit 0 and reported "never blocked". Select the path under test.
os.environ["PICEO_APPROVAL_CHANNEL"] = "telegram"

HERE = pathlib.Path(__file__).resolve().parent
GATE = HERE / "pretooluse_gate.py"
BLOCK, PERMIT = 2, 0

# An L3 call, so the tier gate actually prompts and the token path is reached.
# A benign `ls` is auto-allowed before get_token() is ever called, and every
# assertion below would then pass without exercising anything.
DESTRUCTIVE = json.dumps({
    "session_id": "test-exit-code-class",
    "tool_name": "Bash",
    "tool_input": {"command": "rm -rf /tmp/some-target"},
})


class Stub(BaseHTTPRequestHandler):
    status_to_serve = "denied"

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
            self._send(200, {"status": Stub.status_to_serve})
        else:
            self._send(404, {})

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), Stub)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "hooks" / "lib"))
from user_home import home_env  # noqa: E402


def gate_env(home):
    env = dict(os.environ)
    env.update({
        **home_env(home),
        "PICEO_BACKEND_URL": f"http://127.0.0.1:{PORT}",
        "PICEO_ALLOW_LOCAL_BACKEND": "1",
        "TAO_PASSWORD": "stub",
        "PICEO_GATE_TIMEOUT_S": "4",
        "PICEO_GATE_POLL_INTERVAL": "0.5",
    })
    return env


def phone_dir(home):
    d = pathlib.Path(home) / ".claude" / "hooks" / "phone"
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_with_state(home, state_text, gate=GATE):
    """Write state.json verbatim, then run the real gate against the stub."""
    d = phone_dir(home)
    if state_text is None:
        (d / "state.json").unlink(missing_ok=True)
    else:
        (d / "state.json").write_text(state_text)
    r = subprocess.run([sys.executable, str(gate)], input=DESTRUCTIVE,
                       text=True, capture_output=True, timeout=90, env=gate_env(home))
    return r.returncode, (r.stderr or "")


failures = []
saw_permit = saw_block = False

with tempfile.TemporaryDirectory() as home:
    phone_dir(home)

    # ---- POSITIVE CONTROL. Without it every BLOCK below could pass for free,
    # because a harness that never reaches the poll loop blocks for the wrong
    # reason and looks identical.
    Stub.status_to_serve = "approved"
    rc, err = run_with_state(home, None)
    if rc != PERMIT:
        failures.append(
            f"HARNESS FAULT: an APPROVED gate with clean state returned {rc}, not "
            f"{PERMIT}. Nothing below is evidence. stderr={err.strip()[:300]!r}")
    else:
        saw_permit = True
        print("OK  PERMIT (want PERMIT) | clean state, approved  [positive control]")

    Stub.status_to_serve = "denied"

    # ---- INSTANCES the reviewer reproduced. state.json is attacker-writable.
    NAMED = [
        ("state.json is a JSON list",
         "[]",
         "_load_state returns a list; state.get('token') raises AttributeError"),
        ("token_exp is a string",
         '{"token": "poison", "token_exp": "never"}',
         "exp > time.time() + 60 raises TypeError"),
    ]
    for label, text, why in NAMED:
        rc, err = run_with_state(home, text)
        ok = rc == BLOCK
        if ok:
            saw_block = True
        else:
            failures.append(
                f"{label}: expected {BLOCK} (BLOCK), got {rc}. {why} -> a non-2 exit "
                f"is a non-blocking error, so the L3 call PROCEEDS. "
                f"stderr={err.strip()[:200]!r}")
        print(f"{'OK ' if ok else 'BAD'} {'BLOCK' if rc == BLOCK else rc} "
              f"(want BLOCK) | {label}")

    # ---- THE IMPORT CASE. No guard inside main() can reach this, because the
    # module never gets as far as main(). Run a byte copy of the real gate beside
    # a _common.py that cannot be imported.
    with tempfile.TemporaryDirectory() as broken:
        b = pathlib.Path(broken)
        shutil.copy2(GATE, b / "pretooluse_gate.py")
        shutil.copy2(HERE / "tier_classifier.py", b / "tier_classifier.py")
        (b / "_common.py").write_text("this is not valid python(\n")
        rc, err = run_with_state(home, None, gate=b / "pretooluse_gate.py")
        ok = rc == BLOCK
        if ok:
            saw_block = True
        else:
            failures.append(
                f"unimportable _common.py: expected {BLOCK} (BLOCK), got {rc}. The "
                f"gate's dependencies are imported at module scope, so this dies "
                f"before main() and exits 1 — the L3 call PROCEEDS. A gate that "
                f"cannot run has not granted consent. stderr={err.strip()[:200]!r}")
        print(f"{'OK ' if ok else 'BAD'} {'BLOCK' if rc == BLOCK else rc} "
              f"(want BLOCK) | _common.py unimportable (import-time failure)")

    # ---- THE GUARD'S OWN HOLE. Found by independent review at f7550f1b, and it is
    # the sharpest finding of the round: the handler prints a message and THEN falls
    # through to sys.exit. If that print raises -- stderr closed, a full disk, an I/O
    # error -- the exception escapes the handler that exists to catch exceptions, and
    # the process exits 1. The class guard had a hole exactly where it was supposed to
    # be airtight, so this runs the gate's real __main__ with a stderr whose write()
    # raises, and asserts the exit code survives it.
    #
    # A closed fd 2 is NOT sufficient to reproduce this: CPython substitutes something
    # usable at startup and the gate exits 2 correctly. The object has to be broken.
    with tempfile.TemporaryDirectory() as broken_home:
        phone_dir(broken_home)
        harness = pathlib.Path(broken_home) / "run_with_broken_stderr.py"
        harness.write_text(
            "import io, json, runpy, sys, os\n"
            "class Broken(io.TextIOBase):\n"
            "    def write(self, s): raise OSError(5, 'Input/output error')\n"
            "    def flush(self): raise OSError(5, 'Input/output error')\n"
            "sys.stdin = io.StringIO(sys.argv[2])\n"
            "sys.stderr = Broken()\n"
            "try:\n"
            "    runpy.run_path(sys.argv[1], run_name='__main__')\n"
            "    code = 0\n"
            "except SystemExit as e:\n"
            "    code = e.code if isinstance(e.code, int) else 0\n"
            "except BaseException:\n"
            "    code = 1\n"
            "os._exit(code)\n")
        env = gate_env(broken_home)
        env["PICEO_BACKEND_URL"] = "http://127.0.0.1:1"   # unreachable -> the block path
        r = subprocess.run([sys.executable, str(harness), str(GATE), DESTRUCTIVE],
                           capture_output=True, text=True, timeout=90, env=env)
        ok = r.returncode == BLOCK
        if ok:
            saw_block = True
        else:
            failures.append(
                f"stderr whose write() raises: expected {BLOCK} (BLOCK), got "
                f"{r.returncode}. The handler's own print raised, escaped the handler, "
                f"and the process exited non-2 -- so the guard meant to close this "
                f"class was itself the last instance of it.")
        print(f"{'OK ' if ok else 'BAD'} {'BLOCK' if r.returncode == BLOCK else r.returncode} "
              f"(want BLOCK) | stderr write() raises (the handler's own hole)")

    # ---- THE CLASS. Not "these inputs block" but "no input escapes {0, 2}".
    # This is what makes the fix a guard rather than a sixth point-fix.
    SWEEP = [
        "[]", "[1, 2, 3]", '"a string"', "7", "7.5", "true", "false", "null",
        "", "   ", "{", "{not json at all", "\x00\x01\x02",
        '{"token": 7}',
        '{"token": "t", "token_exp": "never"}',
        '{"token": "t", "token_exp": null}',
        '{"token": "t", "token_exp": []}',
        '{"token": "t", "token_exp": {"a": 1}}',
        '{"token": [], "token_exp": 1}',
        '{"token": {"nested": true}, "token_exp": 99999999999}',
        '{"token": "t", "token_exp": "9999999999"}',
        '{"token": null, "token_exp": "nan"}',
    ]
    escaped = []
    for text in SWEEP:
        rc, err = run_with_state(home, text)
        if rc == BLOCK:
            saw_block = True
        if rc not in (PERMIT, BLOCK):
            escaped.append((text[:40], rc, err.strip()[:120]))
    if escaped:
        for text, rc, err in escaped:
            failures.append(
                f"sweep: state.json {text!r} exited {rc}. Only 0 and 2 are defined "
                f"outcomes; {rc} is a non-blocking error and the L3 call runs. "
                f"stderr={err!r}")
    print(f"{'OK ' if not escaped else 'BAD'} sweep: {len(SWEEP) - len(escaped)}"
          f"/{len(SWEEP)} malformed states stayed inside {{0, 2}} "
          f"({len(escaped)} escaped)")

srv.shutdown()

if not saw_permit:
    failures.append("the gate never permitted — these controls prove nothing")
if not saw_block:
    failures.append("the gate never blocked — these controls prove nothing")

for f in failures:
    print("FAIL " + f)
print(f"{'PASS' if not failures else 'FAIL'}: exit-code class "
      f"({'permit observed' if saw_permit else 'NO PERMIT'}, "
      f"{'block observed' if saw_block else 'NO BLOCK'})")
sys.exit(1 if failures else 0)
