"""RA-7257: the release gate's refusals say what is wrong.

Two reachable states used to refuse with no usable content:

1. A shallow clone (the actions/checkout default). `git merge-base origin/main HEAD` exits 1 with
   empty stderr, run_git raised a bare "git command failed", and `issue` printed only that.
2. The push hook and `issue` preflight refused "dirty worktree or empty effective content delta"
   and asserted neither half.

What these tests hold, through the real entry points (`issue` as a subprocess, `verify_receipt`):
a failing git command is named with its exit code, an uncomputable merge-base says so and, in a
shallow clone, says to fetch full history, and the dirty-tree and empty-delta conditions are
reported separately, each with its own evidence, only when it holds.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_receipt_not_retested as base  # noqa: E402

gate, git = base.gate, base.git
# Python runs only this module's own pair, and the receipt fixture needs it: see shared.Fixture.
setUpModule, tearDownModule = base.setUpModule, base.tearDownModule

SCRIPT = Path(gate.__file__).resolve()
WORK = base.WORK


def sh(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=False)
    if result.returncode:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
    return result.stdout.strip()


def new_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    sh(path, "init", "-q", "-b", "main")
    sh(path, "config", "user.email", "t@example.invalid")
    sh(path, "config", "user.name", "Test")
    return path


def add_commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text)
    sh(repo, "add", ".")
    sh(repo, "commit", "-qm", f"add {name}")


def run_issue(clone: Path, scratch: Path) -> subprocess.CompletedProcess:
    """`issue` the way an agent runs it, from inside the clone. It stops at the first refusal."""
    report = scratch / "review.json"
    report.write_text("{}")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        [sys.executable, str(SCRIPT), "issue", "--primary-agent", "claude",
         "--review-report", str(report), "--test", f"{sys.executable} -c pass"],
        cwd=clone, env=env, text=True, capture_output=True, timeout=180, check=False)


class RunGitNamesTheFailure(unittest.TestCase):
    def test_a_git_failure_with_empty_stderr_names_the_command_and_exit_code(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = new_repo(Path(raw) / "r")
            add_commit(repo, "a.txt", "one\n")
            sh(repo, "switch", "-q", "--orphan", "other")
            add_commit(repo, "b.txt", "two\n")
            with self.assertRaises(RuntimeError) as caught:
                gate.run_git("merge-base", "main", "other", cwd=repo)
            text = str(caught.exception)
            self.assertIn("git merge-base main other", text)
            self.assertIn("exit 1", text)
            self.assertIn("printed nothing on stderr", text)
            self.assertNotEqual(text, "git command failed")

    def test_unrelated_histories_are_not_blamed_on_a_shallow_clone(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = new_repo(Path(raw) / "r")
            add_commit(repo, "a.txt", "one\n")
            sh(repo, "switch", "-q", "--orphan", "other")
            add_commit(repo, "b.txt", "two\n")
            with self.assertRaises(RuntimeError) as caught:
                gate.has_content_delta(repo, "main", "other")
            text = str(caught.exception)
            self.assertIn("merge-base could not be computed", text)
            self.assertIn("no common ancestor", text)
            self.assertNotIn("fetch-depth", text)

    def test_a_fatal_git_error_keeps_gits_own_words(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = new_repo(Path(raw) / "r")
            add_commit(repo, "a.txt", "one\n")
            with self.assertRaises(RuntimeError) as caught:
                gate.has_content_delta(repo, "main", "no-such-ref")
            text = str(caught.exception)
            self.assertIn("no-such-ref", text)
            self.assertIn("exit 128", text)
            self.assertNotIn("no common ancestor", text)


class IssueRefusals(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.origin = new_repo(self.root / "origin")
        add_commit(self.origin, "a.txt", "one\n")
        add_commit(self.origin, "a.txt", "one\ntwo\n")

    def test_a_shallow_clone_says_so_and_how_to_fix_it(self):
        sh(self.origin, "switch", "-q", "-c", "feat")
        add_commit(self.origin, "f.txt", "feature\n")
        sh(self.origin, "switch", "-q", "main")
        clone = self.root / "shallow"
        sh(self.root, "init", "-q", "-b", "feat", str(clone))
        sh(clone, "config", "user.email", "t@example.invalid")
        sh(clone, "config", "user.name", "Test")
        sh(clone, "remote", "add", "origin", f"file://{self.origin.as_posix()}")
        sh(clone, "fetch", "-q", "--depth", "1", "origin", "main:refs/remotes/origin/main")
        sh(clone, "fetch", "-q", "--depth", "1", "origin", "feat")
        sh(clone, "checkout", "-q", "-B", "feat", "FETCH_HEAD")
        self.assertEqual(sh(clone, "rev-parse", "--is-shallow-repository"), "true")
        result = run_issue(clone, self.root)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("git merge-base", result.stderr)
        self.assertIn("shallow clone", result.stderr)
        self.assertIn("fetch-depth: 0", result.stderr)
        self.assertNotIn("dirty", result.stderr)

    def test_a_branch_with_nothing_new_gives_the_empty_delta_evidence_not_dirty(self):
        clone = self.root / "full"
        sh(self.root, "clone", "-q", str(self.origin), str(clone))
        sh(clone, "switch", "-q", "-c", "feat")
        result = run_issue(clone, self.root)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("no effective content delta", result.stderr)
        self.assertIn("no paths changed since the merge-base", result.stderr)
        self.assertNotIn("dirty", result.stderr)


class VerifyRefusals(base.ReceiptFixture):
    """The push hook, git's pre-push and `gh pr create` all end in verify_receipt."""

    def setUp(self):
        super().setUp()
        self.rewrite(tests=[{"command": self.runs, "exit_code": 0}])

    def refusal(self) -> str:
        with self.assertRaises(ValueError) as caught:
            self.verify(published=[WORK])
        self.assertEqual(self.ran(), 0)
        return str(caught.exception)

    def test_a_dirty_tree_alone_names_the_dirty_path_and_not_an_empty_delta(self):
        (self.work / "app.py").write_text("dirty = 1\n")
        text = self.refusal()
        self.assertIn("dirty worktree: 1 uncommitted path", text)
        self.assertIn("app.py", text)
        self.assertNotIn("empty", text)
        self.assertNotIn("content delta", text)

    def test_an_empty_delta_alone_gives_the_evidence_and_does_not_say_dirty(self):
        with mock.patch.object(gate, "has_content_delta", lambda *a, **k: False):
            text = self.refusal()
        self.assertIn("no effective content delta", text)
        self.assertIn("merge-base", text)
        self.assertNotIn("dirty", text)

    def test_both_conditions_are_both_reported(self):
        (self.work / "app.py").write_text("dirty = 1\n")
        with mock.patch.object(gate, "has_content_delta", lambda *a, **k: False):
            text = self.refusal()
        self.assertIn("dirty worktree: 1 uncommitted path", text)
        self.assertIn("no effective content delta", text)

    def test_an_uncomputable_merge_base_is_not_reported_as_an_empty_delta(self):
        def unavailable(*args, **kwargs):
            raise gate.MergeBaseUnavailable("merge-base could not be computed: shallow clone")
        with mock.patch.object(gate, "has_content_delta", unavailable):
            text = self.refusal()
        self.assertIn("merge-base could not be computed", text)
        self.assertNotIn("no effective content delta", text)
        self.assertNotIn("dirty", text)


if __name__ == "__main__":
    unittest.main()
