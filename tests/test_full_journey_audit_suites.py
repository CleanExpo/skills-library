"""Runs the full-journey-audit skill's own pytest suites in CI (UNI-4148).

WHY A SEPARATE RUNNER. scripts/run-estate-checks.py runs every listed suite as
`python <file>`. The seven suites in skills/full-journey-audit/scripts/ are plain
pytest files with no `__main__` block, so run that way they collect nothing and exit 0:
a check that cannot fail. The skill is a word-for-word copy of the canonical
engine/skills/full-journey-audit, and its tests are locked (nobody edits them to pass a
gate), so the footer is not added there. This file runs them under pytest instead and
fails the build when any of them fails, or when fewer tests than expected were collected.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "full-journey-audit"
SUITES = ("test_inventory.py", "test_signoff_gate.py", "test_signoff_gate_model.py", "test_signoff_gate_holes.py",
          "test_signoff_gate_devices.py", "test_cursor_verify_trust.py", "test_signoff_gate_rereview.py")
MIN_TESTS = 175  # the count at canonical commit 1f6d4e4 (114 at 7d35e99, 85 at c816f8b, 32 at dbd70f3); fewer means a suite went missing


def main() -> int:
    paths = [str(SKILL / "scripts" / name) for name in SUITES]
    missing = [p for p in paths if not Path(p).is_file()]
    if missing:
        print("FAIL: missing suite(s): " + ", ".join(missing))
        return 1
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", *paths],
        cwd=str(SKILL), env=env, capture_output=True, text=True,
    )
    print(proc.stdout[-4000:])
    print(proc.stderr[-2000:])
    if proc.returncode != 0:
        print(f"FAIL: pytest exited {proc.returncode}")
        return 1
    match = re.search(r"(\d+) passed", proc.stdout)
    passed = int(match.group(1)) if match else 0
    if passed < MIN_TESTS:
        print(f"FAIL: {passed} passed, expected at least {MIN_TESTS}")
        return 1
    print(f"OK: {passed} passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
