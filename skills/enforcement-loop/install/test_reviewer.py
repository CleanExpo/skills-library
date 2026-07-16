#!/usr/bin/env python3
"""Tests for reviewer.py — the fail-closed contract of a single reviewer pass.

WHAT THIS DOES NOT TEST. Whether the reviewer JUDGES WELL. That runs through
`claude --print --model haiku-4-5` and is non-deterministic; CI has no CLI and no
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


def _stub_claude(tmp: Path, body: str) -> dict:
    """Put a fake `claude` on PATH that behaves as `body` dictates."""
    binn = tmp / "bin"
    binn.mkdir(parents=True, exist_ok=True)
    stub = binn / "claude"
    stub.write_text("#!/usr/bin/env python3\n" + body)
    stub.chmod(0o755)
    return dict(os.environ, PATH=f"{binn}{os.pathsep}{os.environ['PATH']}")


def _run(env: dict, draft: str = "a draft long enough to be reviewed", role: str = "qa-lead",
         timeout: str = "5") -> dict:
    r = subprocess.run(
        [sys.executable, str(REVIEWER), "--role", role, "--timeout", timeout],
        input=draft, capture_output=True, text=True, env=env, timeout=30,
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
    env = _stub_claude(tmp, "import time; time.sleep(30)")
    v = _run(env, timeout="1")
    assert v["verdict"] == "NO", f"T4 failed OPEN on timeout: {v}"
    assert v.get("_error") == "timeout", f"T4 wrong error class: {v}"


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
        [sys.executable, str(REVIEWER), "--role", "not-a-role"],
        input="draft", capture_output=True, text=True, env=env, timeout=30,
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


TESTS = (t1_non_json_output, t2_malformed_json, t3_invalid_verdict, t4_timeout,
         t5_binary_missing, t6_unknown_role, t7_valid_pass_passes,
         t8_json_amid_prose, t9_empty_draft_skips)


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
