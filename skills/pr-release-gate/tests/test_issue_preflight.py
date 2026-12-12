"""RA-8585: `issue` refuses every cheap failure BEFORE it queues on a heavy lock.

On 23/11/2026 RestoreAssist receipt runs waited one to two hours on ra-heavy.lock and were
then refused in two seconds for a reason that was knowable before the wait: HEAD detached in
the release worktree, a dirty tree. Each refusal cost the whole queue wait again.

What these tests hold:

1. `issue --heavy-lock PATH` runs the cheap checks first. A detached HEAD, a dirty tree, a
   review for another head or a branch other than --expect-branch is refused and NOTHING is
   queued: the queueing function is replaced by a recorder, so "never called" is exact and
   no wall-clock bound is involved.
2. Once the checks pass, exactly one queue entry is made, and what runs under the lock is
   `issue` again WITHOUT --heavy-lock, so its first act is the same cheap checks (the
   re-check after a wait of hours). Naming --heavy-lock in the child would recurse.
3. The lock itself is the system tool (BSD lockf, or flock on Linux), exercised for real:
   a lock not won in time refuses before the command runs; a waiter that queues behind a
   lockf holder (which deletes the lock file when it ends) runs afterwards and EXCLUDES the
   next waiter while it runs; the command's exit status comes back. A flock of the gate's
   own failed the second of those on 23/11/2026 (it locked the deleted file).
4. `preflight` is the same checks on their own.
5. RA-7254: a --test command that is a pipeline fails when any stage fails.

The checks live in one function (`issue_preflight`); `issue` and `preflight` both call it.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = _load("pr_release_gate_preflight_under_test", ROOT / "scripts" / "pr_release_gate.py")

# These fixtures have a hand-written refs/remotes/origin/main and no origin remote to fetch.
# `issue` fetches main through one owner, fetch_origin_main; its own tests (with a real
# bare origin) are in test_issue_merged_with_main.py. Here it returns the fixture's ref.
gate.fetch_origin_main = lambda root: subprocess.run(
    ["git", "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"], cwd=root,
    check=True, capture_output=True, text=True).stdout.strip()
from test_pr_release_gate import passing_checklist  # noqa: E402

os.environ.setdefault("PR_RELEASE_GATE_MIN_FREE_GB", "0")

try:
    gate.heavy_lock_prefix("/nonexistent/probe.lock", 0)
    LOCK_TOOL = None
except ValueError as exc:  # no lockf and no flock: the real-tool tests cannot run here
    LOCK_TOOL = str(exc)


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True)
    return done.stdout.strip()


def real_symbolic_ref_check(root, *_):
    """What `ensure_branch_not_reused` does first, with no network: ask git for the branch.
    On a detached HEAD that is the `fatal: ref HEAD is not a symbolic ref` of 23/11/2026."""
    subprocess.run(["git", "symbolic-ref", "--short", "HEAD"], cwd=root, check=True,
                   capture_output=True, text=True)
    raise AssertionError("a detached HEAD must have been refused before this ran")


class IssuePreflightTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name).resolve()
        self.repo = tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test")
        (self.repo / "base.txt").write_text("base\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "switch", "-qc", "feature")
        (self.repo / "change.txt").write_text("change\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "change")
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.base = git(self.repo, "rev-parse", "origin/main")
        self.state = tmp / "state"
        self.state.mkdir()
        self.lock = str(tmp / "heavy.lock")
        self.marker = tmp / "tests-ran"
        review = {
            "schema": gate.REVIEW_SCHEMA, "implementation_agent": "claude",
            "reviewer_agent": "codex", "reviewer_session_id": "independent",
            "base_sha": self.base, "head_sha": self.head,
            "verdict": "PASS", "blocking_findings": [],
            "checklist": passing_checklist("change.txt"),
            "coverage": {"reviewed": ["change.txt"], "not_reviewed": []},
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
        }
        self.review = tmp / "reviewer-report.json"
        self.review.write_text(json.dumps(review))

        self.queued: list[tuple] = []
        saved = (gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused,
                 gate.run_under_heavy_lock, os.getcwd())
        gate.STATE_DIR = self.state
        gate.KEY_PATH = self.state / "attestation.key"
        gate.KEY_PATH.write_bytes(b"test-key")
        # `gh` has nothing to talk to in a throwaway repo.
        gate.ensure_branch_not_reused = lambda root, *_: None
        # Recorder, not a lock: a refusal that reached it is a refusal that queued.
        gate.run_under_heavy_lock = lambda *call: self.queued.append(call) or 0
        os.chdir(self.repo)

        def restore():
            os.chdir(saved[4])
            (gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused,
             gate.run_under_heavy_lock) = saved[:4]
        self.addCleanup(restore)

    def args(self, **extra) -> argparse.Namespace:
        values = dict(primary_agent="claude", review_report=str(self.review),
                      test=[f"touch {shlex.quote(str(self.marker))}"],
                      heavy_lock=self.lock, lock_timeout=60.0, expect_branch=None)
        values.update(extra)
        return argparse.Namespace(**values)

    def refused_before_queueing(self, args, needle: str) -> None:
        with self.assertRaises((ValueError, RuntimeError)) as caught:
            gate.issue(args)
        self.assertIn(needle, str(caught.exception))
        self.assertEqual(self.queued, [], "the run queued on the heavy lock before refusing")
        self.assertFalse(self.marker.exists(), "a --test command ran before the refusal")

    # 1. cheap refusals come before the queue ---------------------------------------------

    def test_detached_head_is_refused_before_queueing(self):
        git(self.repo, "checkout", "-q", "--detach", "HEAD")
        gate.ensure_branch_not_reused = real_symbolic_ref_check  # the 23/11 failure, unpatched
        self.refused_before_queueing(self.args(), "detached")

    def test_dirty_tree_is_refused_before_queueing(self):
        (self.repo / "stray.txt").write_text("stray\n")
        self.refused_before_queueing(self.args(), "dirty")

    def test_a_dirty_done_contract_file_is_refused_too(self):
        # No allowed-dirty list exists, and RA-8585's second refusal was .claude/done/ACTIVE.json.
        done = self.repo / ".claude" / "done"
        done.mkdir(parents=True)
        (done / "ACTIVE.json").write_text("{}\n")
        self.refused_before_queueing(self.args(), "dirty")

    def test_a_branch_other_than_the_expected_one_is_refused_before_queueing(self):
        self.refused_before_queueing(self.args(expect_branch="ra-9999-other"), "ra-9999-other")

    def test_a_review_for_another_head_is_refused_before_queueing(self):
        review = json.loads(self.review.read_text())
        review["head_sha"] = "0" * 40
        self.review.write_text(json.dumps(review))
        self.refused_before_queueing(self.args(), "stale")

    # 2. one queue entry, and the child re-checks ------------------------------------------

    def test_a_good_state_queues_once_and_the_child_runs_the_checks_again(self):
        self.assertEqual(gate.issue(self.args(expect_branch="feature")), 0)
        self.assertEqual(len(self.queued), 1)
        lock, timeout, argv = self.queued[0]
        self.assertEqual((lock, timeout), (self.lock, 60.0))
        self.assertEqual(argv[2], "issue")
        self.assertNotIn("--heavy-lock", argv, "the child would queue on its own lock")
        self.assertEqual(argv[argv.index("--expect-branch") + 1], "feature")
        self.assertEqual(argv[argv.index("--review-report") + 1], str(self.review))
        self.assertEqual(argv[argv.index("--test") + 1], self.args().test[0])
        self.assertFalse(self.marker.exists(), "the parent ran a --test command itself")

    def test_without_the_flag_nothing_queues_and_the_tests_run(self):
        class Stop(Exception):
            pass

        def stop_after_tests(*_, **__):
            raise Stop()
        saved = gate.run_ci_mirror
        gate.run_ci_mirror = stop_after_tests
        self.addCleanup(setattr, gate, "run_ci_mirror", saved)
        with self.assertRaises(Stop):
            gate.issue(self.args(heavy_lock=None))
        self.assertEqual(self.queued, [])
        self.assertTrue(self.marker.exists(), "the control run never reached the tests")

    # 4. preflight on its own -------------------------------------------------------------

    def test_preflight_passes_a_good_state_and_runs_no_test(self):
        self.assertEqual(gate.preflight(self.args(heavy_lock=None)), 0)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.queued, [])

    def test_preflight_refuses_a_detached_head(self):
        git(self.repo, "checkout", "-q", "--detach", "HEAD")
        with self.assertRaisesRegex(ValueError, "detached"):
            gate.preflight(self.args(heavy_lock=None))

    def test_the_cli_accepts_the_new_flags(self):
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "pr_release_gate.py"), "preflight",
             "--primary-agent", "claude", "--review-report", str(self.review),
             "--test", "test -d .", "--expect-branch", "ra-9999-other"],
            cwd=self.repo, text=True, capture_output=True)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("ra-9999-other", done.stderr)

    # 5. RA-7254 --------------------------------------------------------------------------

    def test_a_failed_stage_of_a_pipeline_fails_the_test_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "verification failed"):
                gate.run_tests(Path(tmp), [{"command": "false | cat", "exit_code": 0}])

    # RA-7254 leftover / RA-7255: a --test that cannot fail is not verification.
    NO_OPS = ["true", " true ", ":", "exit 0", "exit  0 ", "exit", "true;", "  ; : ;", "",
              "   ", "\t\n"]

    def test_a_test_command_that_cannot_fail_is_refused_before_queueing(self):
        for command in self.NO_OPS:
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    gate.issue(self.args(test=[command]))
                self.assertEqual(self.queued, [], "queued on the heavy lock before refusing")

    def test_a_no_op_beside_a_real_test_is_still_refused(self):
        self.refused_before_queueing(self.args(test=["test -d .", "true"]), "cannot fail")

    def test_a_no_op_never_runs_and_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "cannot fail"):
                gate.run_tests(Path(tmp), [{"command": "true", "exit_code": 0}])

    def test_control_real_commands_that_look_like_no_ops_are_not_refused(self):
        # The list is exact: `true | cat` and `test -d .` run; only the bare no-ops refuse.
        gate.check_recorded_tests([{"command": "true | cat", "exit_code": 0},
                                   {"command": "test -d .", "exit_code": 0},
                                   {"command": "exit 1 || true", "exit_code": 0}])

    def test_chained_or_commented_no_ops_are_refused(self):
        # RA-9097: `true && true` and `true # placeholder` cannot fail either.
        for command in ("true && true", "true # placeholder", "true;true", ": || true",
                        "true ; exit 0", "TRUE && :", "true && true # still nothing",
                        "# only a comment", "true;"):
            with self.subTest(command=command):
                with self.assertRaisesRegex(ValueError, "cannot fail"):
                    gate.check_recorded_tests([{"command": command, "exit_code": 0}])

    def test_control_a_chain_with_a_real_part_is_not_refused(self):
        for command in ("pytest -q; true", "true && pytest -q", "pytest -q || true",
                        "test -d . # real check", "exit 1 || true"):
            with self.subTest(command=command):
                gate.check_recorded_tests([{"command": command, "exit_code": 0}])

    def test_control_a_pipeline_that_succeeds_still_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate.run_tests(Path(tmp), [{"command": "true | cat", "exit_code": 0}])


@unittest.skipIf(LOCK_TOOL, f"no system lock tool here: {LOCK_TOOL}")
class RealLockToolTests(unittest.TestCase):
    """The lock is the system tool, run for real (point 3 in the module docstring)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name).resolve()
        self.lock = str(self.dir / "heavy.lock")
        self.marker = self.dir / "started"
        self.holders: list[subprocess.Popen] = []
        self.addCleanup(self._stop_holders)

    def _stop_holders(self):
        for proc in self.holders:
            try:  # the whole group: a long `sleep` must not outlive the test holding the lock
                os.killpg(proc.pid, 9)
            except (OSError, AttributeError):
                proc.kill()
            proc.wait()

    def probe(self) -> int:
        """Try to take the lock without waiting; 0 means it was free (and is free again)."""
        return subprocess.run([*gate.heavy_lock_prefix(self.lock, 0), "true"],
                              capture_output=True).returncode

    def hold(self, seconds: float) -> None:
        # The same shape every real holder has: the lock tool wrapped around a command.
        # The holder says when it has the lock by creating `held`: the test waits on that
        # event, not on a short deadline. 120 s is a HANG limit only a stuck holder reaches.
        held = self.dir / "held"
        holder = subprocess.Popen(
            [*gate.heavy_lock_prefix(self.lock, 600), "sh", "-c",
             f"touch {shlex.quote(str(held))}; sleep {seconds}"], start_new_session=True)
        self.holders.append(holder)
        hang = time.monotonic() + 120
        while not held.exists():
            self.assertIsNone(holder.poll(), "the holder ended without taking the lock")
            self.assertLess(time.monotonic(), hang, "HANG: the holder never took the lock")
            time.sleep(0.1)

    def test_a_lock_not_won_in_time_refuses_and_runs_nothing(self):
        # The holder does not end by itself within the test (cleanup kills it), so a call that
        # returns at all was stopped by the lock's own limit. No clock is read; 120 s is a
        # HANG limit only a call with no working limit reaches.
        self.hold(3600)
        result: dict = {}

        def call():
            try:
                gate.run_under_heavy_lock(self.lock, 1, ["touch", str(self.marker)])
            except ValueError as exc:
                result["error"] = str(exc)

        caller = threading.Thread(target=call, daemon=True)
        caller.start()
        caller.join(120)
        self.assertFalse(caller.is_alive(), "HANG: nothing stopped the wait for the lock")
        self.assertIn("timed out", result.get("error", "no ValueError was raised"))
        self.assertFalse(self.marker.exists())

    def test_a_waiter_runs_after_the_holder_and_excludes_the_next_one_while_it_runs(self):
        self.hold(2)  # lockf deletes the lock file when this ends: the handoff that broke flock
        # The waiter keeps the lock until the test releases it by creating `release`, so the
        # exclusion check below does not race a timer. Waits are on events (the marker
        # appearing); 120 s limits are HANG limits only a stuck process reaches.
        release = self.dir / "release"
        result: dict = {}
        worker = threading.Thread(target=lambda: result.update(status=gate.run_under_heavy_lock(
            self.lock, 120, ["sh", "-c",
                             f"touch {shlex.quote(str(self.marker))}; "
                             f"while [ ! -e {shlex.quote(str(release))} ]; do sleep 0.1; done"])))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(release.touch)  # runs before the join: a failed test cannot hang it
        hang = time.monotonic() + 120
        while not self.marker.exists():
            self.assertTrue(worker.is_alive(), "the waiter ended without running its command")
            self.assertLess(time.monotonic(), hang, "HANG: the waiter never got the lock")
            time.sleep(0.1)
        self.assertNotEqual(self.probe(), 0, "a second run got the lock while the first held it")
        release.touch()
        worker.join(120)
        self.assertEqual(result.get("status"), 0)
        self.assertEqual(self.probe(), 0, "the lock was not released afterwards")

    def test_the_commands_exit_status_comes_back(self):
        self.assertEqual(gate.run_under_heavy_lock(self.lock, 5, ["sh", "-c", "exit 3"]), 3)


if __name__ == "__main__":
    unittest.main()
