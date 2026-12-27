"""The three Senior Harness slots belong to Pi-Dev-Ops, and this repo must leave them alone.

WHY (RA-8663, Phill 28/11/2026). Pi-Dev-Ops owns senior-harness, model-router and unlazy:
its setup receipt binds the three folders as one control stack, and its installer
(skills/senior-harness/scripts/install_senior_harness.sh) links them into ~/.codex/skills,
~/.claude/skills and ~/.agents/skills. On a machine where ~/.claude is this checkout, a
tracked copy at any of those paths is a second home that drifts, and the installer
refuses it. This repo tracked model-router and unlazy, plus senior-harness-control, a
vendored rename of the harness that needed them. All three were retired here.

These tests fail if any of that can come back: a tracked file at a slot, an ignore rule
that does not match the slot as a symlink (a trailing slash matches directories only),
or the retired skill coming back or being routed to.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OWNED_BY_PI_DEV_OPS = ("senior-harness", "model-router", "unlazy")
RETIRED = "senior-harness-control"


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)


def test_no_file_is_tracked_at_a_pi_dev_ops_slot() -> None:
    for name in OWNED_BY_PI_DEV_OPS:
        listed = _git("ls-files", "--", f"skills/{name}")
        assert listed.returncode == 0, listed.stderr
        assert listed.stdout == "", f"skills/{name} is tracked here; Pi-Dev-Ops owns it"


def test_every_pi_dev_ops_slot_is_ignored_as_a_symlink() -> None:
    # --no-index asks the rules alone. The slot is checked as a bare path that does not
    # exist in a fresh clone, so a directory-only pattern (`skills/x/`) does not match it,
    # exactly as it would not match the symlink the installer places there.
    for name in OWNED_BY_PI_DEV_OPS:
        result = _git("check-ignore", "-q", "--no-index", "--", f"skills/{name}")
        assert result.returncode == 0, f"skills/{name} is not ignored (exit {result.returncode})"


def test_the_retired_vendored_harness_is_gone_and_nothing_routes_to_it() -> None:
    listed = _git("ls-files", "--", f"skills/{RETIRED}")
    assert listed.returncode == 0, listed.stderr
    assert listed.stdout == "", f"skills/{RETIRED} is tracked again"
    for doc in ("skills/index.md", "skills/README.md", "skills/HOMES.json"):
        assert RETIRED not in (ROOT / doc).read_text(encoding="utf-8"), f"{doc} still names {RETIRED}"


# CI runs this file as `python3 <path>`. Without this block it ran no test and passed (UNI-3690).
if __name__ == "__main__":
    tests = [fn for name, fn in sorted(globals().items()) if name.startswith("test_")]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print(f"{len(tests)}/{len(tests)} passed")
