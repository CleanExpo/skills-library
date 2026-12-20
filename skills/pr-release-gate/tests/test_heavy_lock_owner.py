"""One owner for the per-repo heavy-lock path (LIMITS L27, 21/12/2026).

On 20/12/2026 CARSI release receipts ran beside each other on two different lock files:
release_precheck told agents to use <state>/CARSI-heavy.lock, bot_receipt built
<pr-shepherd state>/bot-receipt/heavy/CARSI.lock, and queue jobs typed a third spelling by
hand (<state>/heavy/CARSI.lock). A lock that two holders name differently serialises nothing.

The rule these tests hold: pr_release_gate.heavy_lock_for(root) derives the path from the
repository's origin slug, never the worktree folder name, and every entry point uses it:
`issue`/`preflight` when --heavy-lock is not typed, independent_review's test step,
bot_receipt's lane and release_precheck's advice. A typed path that differs is named loudly.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pr_release_gate as gate  # noqa: E402  the same module object bot_receipt imports lazily
import release_precheck as pre  # noqa: E402

ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, env=ENV, check=True, capture_output=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = self.tmp / "state"
        patch = mock.patch.object(gate, "STATE_DIR", self.state)
        patch.start()
        self.addCleanup(patch.stop)

    def repo(self, folder: str, origin: str | None) -> Path:
        path = self.tmp / folder
        path.mkdir()
        sh(path, "git", "init", "-q")
        if origin is not None:
            sh(path, "git", "remote", "add", "origin", origin)
        return path

    def owner(self) -> Path:
        return self.state / "heavy" / "CARSI.lock"


class OnePathPerRepo(Base):
    def test_every_origin_spelling_and_worktree_name_gives_one_path(self):
        origins = ("https://github.com/CleanExpo/CARSI.git", "git@github.com:CleanExpo/CARSI.git",
                   "https://github.com/CleanExpo/CARSI", "ssh://git@github.com/CleanExpo/CARSI.git/")
        for i, origin in enumerate(origins):
            root = self.repo(f"carsi-1480-p{i}", origin)
            self.assertEqual(gate.heavy_lock_for(root), self.owner(), origin)

    def test_bot_receipt_uses_the_owner(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp)}):
            import bot_receipt
        self.assertEqual(bot_receipt.heavy_lock("CleanExpo/CARSI"), self.owner())

    def test_no_origin_is_refused_not_guessed_from_the_folder(self):
        root = self.repo("CARSI", None)
        with self.assertRaisesRegex(ValueError, "origin"):
            gate.heavy_lock_for(root)

    def test_path_is_absolute(self):
        self.assertTrue(gate.heavy_lock_for(self.repo("w", "x:y/CARSI.git")).is_absolute())


class IssueDerivesTheLock(Base):
    def args(self, **kw):
        base = dict(affected_tests=True, heavy_lock=None, held_heavy_lock=None)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_affected_tests_without_a_typed_lock_gets_the_owner_path(self):
        root = self.repo("carsi-wt", "https://github.com/CleanExpo/CARSI.git")
        args = self.args()
        gate.derive_heavy_lock(args, root)
        self.assertEqual(args.heavy_lock, str(self.owner()))

    def test_child_holding_the_lock_does_not_derive_again(self):
        root = self.repo("carsi-wt", "https://github.com/CleanExpo/CARSI.git")
        args = self.args(held_heavy_lock=str(self.owner()))
        gate.derive_heavy_lock(args, root)
        self.assertIsNone(args.heavy_lock, "the child would wait on its own parent's lock")

    def test_plain_test_run_is_unchanged(self):
        root = self.repo("carsi-wt", "https://github.com/CleanExpo/CARSI.git")
        args = self.args(affected_tests=False)
        gate.derive_heavy_lock(args, root)
        self.assertIsNone(args.heavy_lock)

    def test_a_typed_path_that_differs_is_named_on_stderr(self):
        root = self.repo("carsi-wt", "https://github.com/CleanExpo/CARSI.git")
        args = self.args(heavy_lock=str(self.tmp / "CARSI-heavy.lock"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            gate.derive_heavy_lock(args, root)
        self.assertIn(str(self.owner()), err.getvalue())
        self.assertIn("CARSI-heavy.lock", err.getvalue())

    def test_the_typed_owner_path_is_silent(self):
        root = self.repo("carsi-wt", "https://github.com/CleanExpo/CARSI.git")
        args = self.args(heavy_lock=str(self.owner()))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            gate.derive_heavy_lock(args, root)
        self.assertEqual(err.getvalue(), "")


class ReviewAndPrecheckUseTheOwner(Base):
    def test_review_test_step_without_a_typed_lock_uses_the_owner(self):
        import independent_review as review
        root = self.repo("carsi-wt", "https://github.com/CleanExpo/CARSI.git")
        seen = {}

        def fake(ns, *_):
            seen["lock"] = ns.heavy_lock
            return "true"

        with mock.patch.object(gate, "affected_tests_command", fake):
            _stamp, command, refusal = review._test_command(
                root, "a" * 40, "b" * 40, {"heavy_lock": None, "full_command": None})
        self.assertIsNone(refusal)
        self.assertEqual(seen["lock"], str(self.owner()))

    def test_precheck_no_longer_asks_for_a_typed_lock(self):
        root = self.repo("carsi-wt", "https://github.com/CleanExpo/CARSI.git")
        self.assertEqual(pre.check_heavy_lock(gate, root, "--affected-tests"), ([], []))

    def test_precheck_flags_a_typed_lock_that_is_not_the_owner(self):
        root = self.repo("carsi-wt", "https://github.com/CleanExpo/CARSI.git")
        problems, _ = pre.check_heavy_lock(
            gate, root, "--affected-tests --heavy-lock ~/.local/state/pr-release-gate/CARSI-heavy.lock")
        self.assertEqual(len(problems), 1)
        self.assertIn(str(self.owner()), problems[0])


@unittest.skipUnless(sys.platform == "darwin" or shutil.which("flock"), "needs lockf or flock")
class TwoEntryPointsExcludeEachOther(Base):
    def test_a_second_holder_through_the_other_entry_point_is_refused(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp)}):
            import bot_receipt
        root = self.repo("carsi-1480-p1", "git@github.com:CleanExpo/CARSI.git")
        first = gate.heavy_lock_for(root)
        first.parent.mkdir(parents=True, exist_ok=True)
        ready = self.tmp / "held"
        holder = subprocess.Popen([*gate.heavy_lock_prefix(str(first), 5), "sh", "-c",
                                   f"touch '{ready}'; sleep 5"])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(ready.exists(), "the first holder never won the lock")
        second = str(bot_receipt.heavy_lock("CleanExpo/CARSI"))
        status = subprocess.run([*gate.heavy_lock_prefix(second, 0), "true"]).returncode
        self.assertEqual(status, gate.HEAVY_LOCK_BUSY_EXIT)


if __name__ == "__main__":
    unittest.main()
