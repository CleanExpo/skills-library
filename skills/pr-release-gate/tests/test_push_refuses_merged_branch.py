"""A push must be refused when the branch's pull request is already MERGED or CLOSED.

WHY (card 1PCT-PUSH-GATE-ALLOWS-PUSH-TO-A-MERGED-PULL-REQUEST-BRANCH, 12/11/2026): skills-library
PR 212 merged and GitHub deleted its branch; the builder then pushed a newer local head with a
receipt issued BEFORE the merge, and git answered "* [new branch]". The rule "a branch used by a
closed or merged PR is not reused" existed, but ran only when the receipt was issued and when a
PR was opened, never at push time. On 13/11 122 merged branches were deleted on GitHub while
their local branches remain, so any push from one of them re-creates it.

These tests drive verify_receipt (the function both the PreToolUse hook and git's pre-push hook
call) with a fake `gh` on PATH, so the real subprocess path is exercised, including failure.
"""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "gate_push_merged", Path(__file__).resolve().parents[1] / "scripts/pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

BRANCH = "feat/already-merged"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True).stdout.strip()


class PushRefusesMergedBranch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t",
            "commit", "-q", "--allow-empty", "-m", "base")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "-b", BRANCH)
        (self.repo / "f.txt").write_text("change\n")
        git(self.repo, "add", "f.txt")
        git(self.repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t",
            "commit", "-q", "-m", "change")
        # No remote branch named BRANCH exists here, exactly as after GitHub deleted it.
        self.bin = base / "bin"
        self.bin.mkdir()
        self.argv_log = base / "gh-argv.txt"
        self.old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{self.old_path}"
        self.old_state, self.old_key = gate.STATE_DIR, gate.KEY_PATH
        gate.STATE_DIR = base / "state"
        gate.KEY_PATH = base / "state" / "key"

    def tearDown(self):
        os.environ["PATH"] = self.old_path
        gate.STATE_DIR, gate.KEY_PATH = self.old_state, self.old_key
        self.tmp.cleanup()

    def fake_gh(self, stdout: str = "", rc: int = 0, stderr: str = "") -> None:
        script = self.bin / "gh"
        script.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$*\" >> '{self.argv_log}'\n"
            f"printf '%s' '{stdout}'\n"
            f"printf '%s' '{stderr}' >&2\n"
            f"exit {rc}\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)

    def verify_error(self) -> str:
        with self.assertRaises(Exception) as caught:
            gate.verify_receipt(self.repo, rerun_tests=False)
        return str(caught.exception)

    def test_merged_pr_refuses_and_names_it(self):
        self.fake_gh(json.dumps([{"number": 212, "state": "MERGED", "mergedAt": "2026-11-12T12:37:23Z"}]))
        message = self.verify_error()
        self.assertIn("closed, merged or superseded PR", message)
        self.assertIn("#212", message)
        self.assertIn(BRANCH, message)
        argv = self.argv_log.read_text()
        self.assertIn(f"--head {BRANCH}", argv)
        self.assertIn("--state all", argv)

    def test_closed_pr_refuses(self):
        self.fake_gh(json.dumps([{"number": 213, "state": "CLOSED", "mergedAt": None}]))
        message = self.verify_error()
        self.assertIn("#213", message)

    def test_failed_read_refuses_as_unknown(self):
        self.fake_gh("", rc=1, stderr="HTTP 403: Resource not accessible")
        message = self.verify_error()
        self.assertIn("could not verify", message)
        self.assertNotIn("missing exact-SHA PR release receipt", message)

    def test_unparseable_read_refuses(self):
        self.fake_gh("not json")
        message = self.verify_error()
        self.assertIn("could not verify", message)

    def test_open_pr_reaches_the_receipt_check(self):
        # An OPEN PR (or none) is the normal case: the merged-branch check passes and the
        # gate goes on to the receipt check, which fails here only because none was issued.
        self.fake_gh(json.dumps([{"number": 300, "state": "OPEN", "mergedAt": None}]))
        self.assertIn("missing exact-SHA PR release receipt", self.verify_error())
        self.fake_gh("[]")
        self.assertIn("missing exact-SHA PR release receipt", self.verify_error())

    def test_detached_head_refuses(self):
        self.fake_gh("[]")
        git(self.repo, "checkout", "-q", "--detach")
        message = self.verify_error()
        self.assertNotIn("missing exact-SHA PR release receipt", message)


if __name__ == "__main__":
    unittest.main(verbosity=2)
