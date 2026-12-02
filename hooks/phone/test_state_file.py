#!/usr/bin/env python3
"""Controls for the shared state file, at its source rather than downstream.

WHY THIS FILE EXISTS — a surviving mutant, 31/08/2026.

`_load_state()` returned whatever json.loads produced, so a state.json containing
`[]` handed callers a list and the next `state.get("token")` raised. That was fixed
alongside the exit-code guard in pretooluse_gate.py, and test_gate_exit_code_class.py
was taken as its control.

It is not. Reverting the isinstance check and re-running that suite leaves it GREEN:
the entrypoint guard catches the AttributeError and returns 2, which is the right
OUTCOME for the gate and total blindness for everything else. The mutant survived its
supposed control because the control was measuring a different thing one layer down.

That matters because `_load_state` has two other callers — posttooluse_progress.py and
session_lifecycle.py — and NEITHER has the exit-code guard. The fix is load-bearing
for them and nothing was asserting it.

So these are unit assertions on the state layer itself. state.json is
attacker-writable, which is why its shape is a security property and not a tidiness
one.

Run: python3 hooks/phone/test_state_file.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hooks" / "lib"))
from user_home import home_env  # noqa: E402
# _common resolves its paths from HOME (USERPROFILE on Windows) at import time, so redirect it BEFORE importing.
_tmp = tempfile.mkdtemp()
os.environ.update(home_env(_tmp))
(Path(_tmp) / ".claude" / "hooks" / "phone").mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(HERE))
import _common  # noqa: E402

failures = []


def check(ok, label, detail=""):
    print(f"{'OK ' if ok else 'BAD'} | {label}")
    if not ok:
        failures.append(f"{label}: {detail}")


def with_state(text):
    if text is None:
        _common.STATE_FILE.unlink(missing_ok=True)
    else:
        _common.STATE_FILE.write_text(text)
    return _common._load_state()


# ---- _load_state ALWAYS returns a dict. Valid JSON of the wrong shape is not state.
SHAPES = [
    ("a JSON list", "[]"),
    ("a populated list", '[1, 2, 3]'),
    ("a bare string", '"token"'),
    ("a bare number", "7"),
    ("a bare bool", "true"),
    ("JSON null", "null"),
    ("unparseable text", "{not json"),
    ("empty file", ""),
    ("no file at all", None),
]
for label, text in SHAPES:
    got = with_state(text)
    check(isinstance(got, dict), f"_load_state returns a dict for {label}",
          f"returned {type(got).__name__}: a caller's next .get() raises")

# ---- POSITIVE CONTROL. If a well-formed state did not survive, every assertion
# above would pass on a function that simply returns {} and never works at all.
got = with_state(json.dumps({"token": "abc", "token_exp": 123}))
check(got.get("token") == "abc",
      "[positive control] a well-formed state is still READ, not discarded",
      f"returned {got!r} — _load_state would be returning {{}} unconditionally")

# ---- get_token must not raise on an uncomparable expiry. It has no exit-code guard
# in two of its three callers.
_common.STATE_FILE.write_text(json.dumps({"token": "t", "token_exp": "never"}))
os.environ["PICEO_BACKEND_URL"] = "http://127.0.0.1:1"
os.environ["PICEO_ALLOW_LOCAL_BACKEND"] = "1"
os.environ.pop("TAO_PASSWORD", None)
# Never reach the real 1Password CLI from a test: `op read` prompts on the TTY
# (capture_output does not stop it), which stalled the handoff gate on
# "add an account manually now? [Y/n]". Login still fails against 127.0.0.1:1,
# so the path under test (uncomparable expiry -> re-login -> None) is unchanged.
_common.backend_password = lambda: "test-only-not-a-secret"
try:
    tok = _common.get_token()
    check(tok is None,
          "get_token treats an uncomparable expiry as no cached token",
          f"returned {tok!r} — a token whose expiry cannot be compared is not valid")
except Exception as exc:
    check(False, "get_token does not raise on an uncomparable expiry",
          f"raised {type(exc).__name__}: {exc}")

for bad in ("never", None, [], {}, True):
    _common.STATE_FILE.write_text(json.dumps({"token": "t", "token_exp": bad}))
    try:
        _common.get_token()
    except Exception as exc:
        check(False, f"get_token survives token_exp={bad!r}",
              f"raised {type(exc).__name__}: {exc}")
        break
else:
    check(True, "get_token survives every uncomparable token_exp shape")

for f in failures:
    print("FAIL " + f)
print(f"{'PASS' if not failures else 'FAIL'}: state file shape "
      f"({len(failures)} failing assertion(s))")
sys.exit(1 if failures else 0)
