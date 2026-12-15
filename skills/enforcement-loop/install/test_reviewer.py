#!/usr/bin/env python3
"""Tests for reviewer.py — the fail-closed contract of a single reviewer pass.

WHAT THIS DOES NOT TEST. Whether the reviewer JUDGES WELL. That runs through
`claude --print --model haiku` (the current Haiku) and is non-deterministic; CI has no CLI and no
credentials. Judgement quality is only observable on real machines (the Mini's
8,300+ verdicts). Do not read a green here as "the reviewers are good".

WHAT THIS DOES TEST — the property that actually protects the estate:
reviewer.py must FAIL CLOSED. Every breakage path (LLM returns garbage, times
out, binary missing, invalid verdict) must return verdict=NO, i.e. BLOCK. A
reviewer that fails OPEN is worse than no reviewer at all: it manufactures
silent PASSes and the controller goes unchecked while appearing supervised.

The `claude` binary is stubbed on PATH, so these are hermetic and offline.

T7 is the positive control and is NOT optional: it proves a well-formed PASS can
actually get through. Without it, a review() hardcoded to `return NO` would pass
every other test in this file vacuously — a green that proves nothing.

Stdlib only, no pytest.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REVIEWER = Path(__file__).parent / "reviewer.py"
# No verdict here depends on how fast this machine is (UNI-3686). A hung stub never ends by
# itself, so a reviewer that returns at all was stopped by its own --timeout. HANG is the only
# wall-clock limit, and only a stuck reviewer reaches it.
HANG = 120  # seconds
NEVER_ENDS = "import time\nwhile True: time.sleep(60)\n"


def _stub_claude(tmp: Path, body: str) -> dict:
    """Put a fake `claude` on PATH that behaves as `body` dictates."""
    binn = tmp / "bin"
    binn.mkdir(parents=True, exist_ok=True)
    stub = binn / "claude"
    stub.write_text("#!/usr/bin/env python3\n" + body)
    stub.chmod(0o755)
    return dict(os.environ, PATH=f"{binn}{os.pathsep}{os.environ['PATH']}")


# Windows starts a program only from a file with an executable ending (claude.exe), so the
# extensionless stub above is invisible there and the REAL claude on PATH answered instead:
# a live model call per test, timing out at 5 s (6 of 13 failed on the PC, 15/12/2026).
# On Windows the reviewer therefore runs inside this boot, which hands any `claude` call to
# the stub found on the test's PATH, run by this Python. With no stub on PATH it raises
# FileNotFoundError, exactly as a missing binary does: it can never reach a real claude.
# macOS and Linux run reviewer.py directly, so the stub is exec'd as a real program there.
WINDOWS_BOOT = """
import os, runpy, subprocess, sys
real_run = subprocess.run
def stub_run(args, *a, **kw):
    if args and args[0] == "claude":
        for d in kw.get("env", os.environ)["PATH"].split(os.pathsep):
            stub = os.path.join(d, "claude")
            if d and os.path.isfile(stub):
                return real_run([sys.executable, stub, *args[1:]], *a, **kw)
        raise FileNotFoundError(2, "no claude stub on PATH", "claude")
    return real_run(args, *a, **kw)
subprocess.run = stub_run
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def _reviewer_cmd() -> list[str]:
    if os.name == "nt":
        return [sys.executable, "-c", WINDOWS_BOOT, str(REVIEWER)]
    return [sys.executable, str(REVIEWER)]


def _run(env: dict, draft: str = "a draft long enough to be reviewed", role: str = "qa-lead",
         timeout: str = "5") -> dict:
    r = subprocess.run(
        [*_reviewer_cmd(), "--role", role, "--timeout", timeout],
        input=draft, capture_output=True, text=True, env=env, timeout=HANG,
    )
    assert r.stdout.strip(), f"reviewer emitted nothing. stderr={r.stderr[:300]}"
    return json.loads(r.stdout)


# --- fail-closed paths: every one of these MUST block -----------------------

def t1_non_json_output(tmp: Path) -> None:
    """LLM returns prose instead of JSON -> NO."""
    env = _stub_claude(tmp, "print('Sure! Here is my review: it looks great.')")
    v = _run(env)
    assert v["verdict"] == "NO", f"T1 failed OPEN on non-JSON: {v}"
    assert v.get("_error") == "non-json", f"T1 wrong error class: {v}"


def t2_malformed_json(tmp: Path) -> None:
    """Output looks like the verdict but will not parse -> NO."""
    env = _stub_claude(tmp, "print('{\"reviewer\": qa-lead, \"verdict\": \"PASS\"}')")
    v = _run(env)
    assert v["verdict"] == "NO", f"T2 failed OPEN on malformed JSON: {v}"


def t3_invalid_verdict(tmp: Path) -> None:
    """A verdict outside {PASS,NO} -> NO. Guards against 'MAYBE'/'APPROVE' drift."""
    env = _stub_claude(
        tmp, "print('{\"reviewer\":\"qa-lead\",\"verdict\":\"MAYBE\",\"confidence\":\"high\",\"reason\":\"x\"}')")
    v = _run(env)
    assert v["verdict"] == "NO", f"T3 failed OPEN on invalid verdict: {v}"
    assert v.get("_error") == "invalid-verdict", f"T3 wrong error class: {v}"


def t4_timeout(tmp: Path) -> None:
    """A hung reviewer -> NO, not a silent pass."""
    env = _stub_claude(tmp, NEVER_ENDS)
    v = _run(env, timeout="1")
    assert v["verdict"] == "NO", f"T4 failed OPEN on timeout: {v}"
    assert v.get("_error") == "timeout", f"T4 wrong error class: {v}"


def t10_stdin_is_not_a_pipe(tmp: Path) -> None:
    """The prompt must reach `claude` through a file, never a pipe.

    A pipe write blocks once the buffer is full, and subprocess's timeout
    cannot interrupt a blocked write. When macOS runs low on pipe memory it
    shrinks every new pipe to 512 bytes (seen 03/11/2026: a leaking app held
    2,595 pipes), so a ~1.5 KB prompt into a child that never reads hung the
    reviewer for the child's whole lifetime instead of `--timeout`. This
    stub reports what kind of stdin it got; only a regular file passes.
    """
    env = _stub_claude(
        tmp,
        "import os, stat, sys\n"
        "kind = 'file' if stat.S_ISREG(os.fstat(0).st_mode) else 'other'\n"
        "data = sys.stdin.read()\n"
        "ok = kind == 'file' and 'CANDIDATE DRAFT' in data\n"
        "print('{\"reviewer\":\"qa-lead\",\"verdict\":\"%s\",\"confidence\":\"high\",\"reason\":\"stdin=%s\"}'"
        " % ('PASS' if ok else 'NO', kind))\n")
    v = _run(env)
    assert v["verdict"] == "PASS", f"T10: prompt not delivered as a readable file on stdin: {v}"


def t11_timeout_with_full_draft(tmp: Path) -> None:
    """A hung reviewer on a maximum-size draft still returns within --timeout.

    The draft is cut to 30,000 chars, so the prompt is ~31 KB: larger than a
    default 16 KB pipe. The stub never ends by itself, so a reviewer that comes
    back at all was stopped by --timeout; one that does not is stopped by HANG
    and this test fails. No clock is read (UNI-3686).
    """
    env = _stub_claude(tmp, NEVER_ENDS)
    v = _run(env, draft="x" * 40000, timeout="1")
    assert v.get("_error") == "timeout", f"T11 wrong error class: {v}"


def t5_binary_missing(tmp: Path) -> None:
    """`claude` not installed -> NO. A fresh machine must not fail open."""
    binn = tmp / "empty"
    binn.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PATH=str(binn))  # no claude anywhere
    v = _run(env)
    assert v["verdict"] == "NO", f"T5 failed OPEN when claude is absent: {v}"


def t6_unknown_role(tmp: Path) -> None:
    """An unrecognised role -> NO (argparse rejects it before review())."""
    env = _stub_claude(tmp, "print('irrelevant')")
    r = subprocess.run(
        [*_reviewer_cmd(), "--role", "not-a-role"],
        input="draft", capture_output=True, text=True, env=env, timeout=HANG,
    )
    assert r.returncode != 0, "T6: unknown role was accepted — reviewer would run an empty prompt"


# --- positive control: PASS must be able to get through ---------------------

def t7_valid_pass_passes(tmp: Path) -> None:
    """POSITIVE CONTROL. A well-formed PASS is returned intact.

    Without this, a review() hardcoded to `return NO` would satisfy T1-T6 and
    the suite would be a green that proves nothing.
    """
    env = _stub_claude(
        tmp, "print('{\"reviewer\":\"qa-lead\",\"verdict\":\"PASS\",\"confidence\":\"high\",\"reason\":\"clean\"}')")
    v = _run(env)
    assert v["verdict"] == "PASS", f"T7: a valid PASS did not survive — reviewer cannot approve anything: {v}"
    assert v["confidence"] == "high", f"T7: confidence mangled: {v}"


def t8_json_amid_prose(tmp: Path) -> None:
    """Models wrap JSON in chatter; the verdict must still be extracted."""
    env = _stub_claude(
        tmp,
        "print('Here you go:'); "
        "print('{\"reviewer\":\"contrarian\",\"verdict\":\"NO\",\"confidence\":\"medium\",\"reason\":\"weak\"}'); "
        "print('Hope that helps!')")
    v = _run(env, role="contrarian")
    assert v["verdict"] == "NO", f"T8: verdict not extracted from prose: {v}"
    assert v.get("_error") is None, f"T8: should parse cleanly, not error-path: {v}"


def t9_empty_draft_skips(tmp: Path) -> None:
    """An empty draft is skipped (PASS/low) without invoking the model.

    Documents a deliberate asymmetry: nothing to review is not a failure.
    """
    env = _stub_claude(tmp, "raise SystemExit('model must NOT be called for an empty draft')")
    v = _run(env, draft="   \n  ")
    assert v["verdict"] == "PASS", f"T9: empty draft should skip, got {v}"
    assert v["confidence"] == "low", f"T9: skip must be low-confidence, got {v}"


def t12_one_reviewer_file(tmp: Path) -> None:
    """The installer copy and the hooks copy are the same bytes.

    install-enforcement-loop.py copies this file to hooks/discipline/reviewer.py on
    a machine that lacks it (copy-if-absent). Until 11/11/2026 the two drifted: each
    held a fix the other lacked (#155 hook isolation, #166 stdin file), so a fresh
    install got a reviewer without the hook isolation. Change one, copy it to the
    other; this test fails until both match.
    """
    live = REVIEWER.resolve().parents[3] / "hooks" / "discipline" / "reviewer.py"
    assert live.is_file(), f"T12: hooks copy not found at {live}; cannot prove the copies match"
    assert live.read_bytes() == REVIEWER.read_bytes(), (
        f"T12: {live} differs from {REVIEWER}; the installer would overwrite the live reviewer")


def t13_isolated_current_haiku(tmp: Path) -> None:
    """The child runs the current Haiku alias with every user hook and tool switched off.

    Without the isolation the child loads the estate's user hooks (~370k tokens) and
    the keep-working Stop hook drives it into board work instead of a verdict
    (6-8 turns and a timeout, measured 11/11/2026). A dated model ID goes stale.
    """
    env = _stub_claude(
        tmp,
        "import sys, json\n"
        "a = sys.argv[1:]\n"
        "ok = (a[a.index('--model') + 1] == 'haiku' and 'disableAllHooks' in ' '.join(a)\n"
        "      and a[a.index('--tools') + 1] == '' and a[a.index('--setting-sources') + 1] == '')\n"
        "print(json.dumps({'reviewer': 'qa-lead', 'verdict': 'PASS' if ok else 'NO',\n"
        "                  'confidence': 'high', 'reason': 'argv checked'}))\n")
    v = _run(env)
    assert v["verdict"] == "PASS", f"T13: child not isolated or not on the haiku alias: {v}"


TESTS = (t1_non_json_output, t2_malformed_json, t3_invalid_verdict, t4_timeout,
         t5_binary_missing, t6_unknown_role, t7_valid_pass_passes,
         t8_json_amid_prose, t9_empty_draft_skips, t10_stdin_is_not_a_pipe,
         t11_timeout_with_full_draft, t12_one_reviewer_file, t13_isolated_current_haiku)


def main() -> int:
    failures = []
    for t in TESTS:
        with tempfile.TemporaryDirectory() as d:
            try:
                t(Path(d))
                print(f"PASS  {t.__name__}")
            except AssertionError as e:
                print(f"FAIL  {t.__name__}: {e}")
                failures.append(t.__name__)
            except Exception as e:  # noqa: BLE001
                print(f"ERROR {t.__name__}: {type(e).__name__}: {e}")
                failures.append(t.__name__)
    print(f"\n{len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
