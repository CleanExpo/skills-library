#!/usr/bin/env python3
"""Tests for estate-sync.sh — the unattended 15-minute auto-sync to origin/main.

WHY. This script runs `git add --ignore-removal .` then commits and pushes to
main, unattended, every 15 minutes. Whatever a session happens to have on disk at
minute 15 becomes a commit on main. That was tolerable while the synced surface
was inert markdown. It stopped being tolerable on 2026-07-16 when .github/ was
unignored to add CI: files under .github/workflows/ EXECUTE on push. A workflow
caught half-written by the timer would run, and a transient broken state would
land red on main — with no human having decided it was ready.

These tests drive the REAL script against a throwaway bare remote (via
ESTATE_SYNC_REPO), so the push path is genuinely exercised without touching
origin.

T2 is the positive control and is NOT optional: it proves the sync still pushes
ordinary work. Without it, a script that pushed NOTHING would satisfy T1
vacuously — "the workflow wasn't pushed" is trivially true of a broken sync.

Stdlib only, no pytest. Requires git + zsh.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).parent / "estate-sync.sh"


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args],
                       capture_output=True, text=True, timeout=60)
    return (r.stdout + r.stderr).strip()


def _make_estate(tmp: Path) -> tuple[Path, Path]:
    """A repo wired to a local bare 'origin', shaped like skills-library."""
    origin = tmp / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], check=True)

    repo = tmp / "estate"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    _git(repo, "remote", "add", "origin", str(origin))

    # deny-all + allowlist, mirroring the real .gitignore
    (repo / ".gitignore").write_text("*\n!.gitignore\n!.github/\n!.github/**\n!skills/\n!skills/**\nlogs/\n")
    (repo / "logs").mkdir()
    (repo / "skills" / "demo").mkdir(parents=True)
    (repo / "skills" / "demo" / "SKILL.md").write_text("# demo\n")
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: ci\non: [push]\n")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    _git(repo, "push", "-q", "-u", "origin", "main")
    return repo, origin


def _run_sync(repo: Path) -> str:
    r = subprocess.run(["/bin/zsh", str(SCRIPT)],
                       capture_output=True, text=True, timeout=120,
                       env={"HOME": str(repo.parent), "ESTATE_SYNC_REPO": str(repo),
                            "PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"})
    return r.stdout + r.stderr


def _pushed_files(origin: Path) -> set[str]:
    out = subprocess.run(["git", "--git-dir", str(origin), "ls-tree", "-r",
                          "--name-only", "main"],
                         capture_output=True, text=True, timeout=60).stdout
    return set(out.split())


def _origin_content(origin: Path, path: str) -> str:
    return subprocess.run(["git", "--git-dir", str(origin), "show", f"main:{path}"],
                          capture_output=True, text=True, timeout=60).stdout


def t1_workflow_edit_is_not_auto_pushed(tmp: Path) -> None:
    """THE FIX. A mid-edit workflow must never be auto-committed to main.

    Simulates the real hazard: a session is halfway through editing a workflow
    when the 15-minute timer fires.
    """
    repo, origin = _make_estate(tmp)
    broken = "name: ci\non: [push]\njobs:\n  x:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n        BROKEN"
    (repo / ".github" / "workflows" / "ci.yml").write_text(broken)
    (repo / ".github" / "workflows" / "brand-new.yml").write_text("name: half-written\n")

    _run_sync(repo)

    assert "BROKEN" not in _origin_content(origin, ".github/workflows/ci.yml"), (
        "T1: a half-edited workflow was auto-pushed to main — it would EXECUTE there")
    assert ".github/workflows/brand-new.yml" not in _pushed_files(origin), (
        "T1: a brand-new half-written workflow was auto-pushed to main")


def t2_ordinary_work_still_syncs(tmp: Path) -> None:
    """POSITIVE CONTROL. The sync must still do its job.

    Without this, a totally broken sync that pushes nothing would pass T1.
    """
    repo, origin = _make_estate(tmp)
    (repo / "skills" / "demo" / "NEW.md").write_text("# new skill\n")
    (repo / "skills" / "demo" / "SKILL.md").write_text("# demo edited\n")

    out = _run_sync(repo)

    pushed = _pushed_files(origin)
    assert "skills/demo/NEW.md" in pushed, (
        f"T2: estate-sync no longer pushes ordinary skill work — the sync is broken, "
        f"and T1's green is meaningless. out={out[-400:]}")
    assert "edited" in _origin_content(origin, "skills/demo/SKILL.md"), (
        "T2: edits to existing skills stopped propagating")


def t3_mixed_edit_pushes_skill_not_workflow(tmp: Path) -> None:
    """The discriminating case: both dirty at once, only the skill goes."""
    repo, origin = _make_estate(tmp)
    (repo / "skills" / "demo" / "SKILL.md").write_text("# demo edited\n")
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: ci\non: [push]\n# WIP\n")

    _run_sync(repo)

    assert "edited" in _origin_content(origin, "skills/demo/SKILL.md"), (
        "T3: skill work was blocked — the .github guard is over-reaching")
    assert "WIP" not in _origin_content(origin, ".github/workflows/ci.yml"), (
        "T3: workflow edit leaked to main alongside the skill edit")


def t4_skip_is_logged_not_silent(tmp: Path) -> None:
    """A skipped .github edit must be explained, or it sits dirty forever."""
    repo, _ = _make_estate(tmp)
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: ci\non: [push]\n# WIP\n")

    _run_sync(repo)

    log = (repo / "logs" / "estate-sync.log").read_text()
    assert ".github" in log, f"T4: the skip was silent. log={log[-300:]}"


TESTS = (t1_workflow_edit_is_not_auto_pushed, t2_ordinary_work_still_syncs,
         t3_mixed_edit_pushes_skill_not_workflow, t4_skip_is_logged_not_silent)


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
