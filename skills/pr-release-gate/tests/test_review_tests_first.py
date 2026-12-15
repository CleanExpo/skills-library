"""A review round never starts on a commit whose own tests are red.

WHY. On 14/12/2026 Unite-Group PR 1485 spent a whole Codex verdict round (round 4, FAIL) on
head 381b6db79 while its own legal-parity test was already red: independent_review.py and
discovery_sweep.py ran only lint and type-check before a lane (UNI-3540), and tests ran only
later, in `pr_release_gate.py issue`. A one-second test run would have shown the same finding.

Both runners now also run the tests the change can affect before any lane is called, through
the command `issue --affected-tests` records (pr_release_gate.affected_tests_command, which
calls affected_tests.py run with its heavy-lock handling), never a copy of it. They take the
same --heavy-lock and --full-command strings `issue` takes, or a recorded --skip-tests reason.

The fixture is a git repo with no package.json (so no lint step) whose runner is the Python
manifest; the full-suite command is a script that passes or fails on what the head commits.
No repo-level GitHub full-suite check is declared, so affected_tests.py runs the full command
under the heavy lock, exactly as `issue` would. Lanes are stubs that record whether they ran.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import discovery_sweep as sweep  # noqa: E402
import independent_review as runner  # noqa: E402

BRIEF = "Review this.\nFAILURE-PATH INVENTORY: not applicable - test fixture"
GREEN = "raise SystemExit(0)\n"
RED = "print('legal-parity: expected 3 rows, got 2'); raise SystemExit(1)\n"


def _git(repo: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


def _fixture(root: Path, head_suite: str) -> tuple[Path, str, str]:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "test-manifest.txt").write_text("run suite.py\n")
    (repo / "suite.py").write_text(GREEN)
    (repo / "app.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("x = 2\n")
    (repo / "suite.py").write_text(head_suite)
    _git(repo, "commit", "-qam", "head")
    return repo, base, _git(repo, "rev-parse", "HEAD")


# These run the real issue command, whose full-suite plan takes the heavy lock. Windows has no
# lockf or flock, so the gate refuses there before any test starts (named limit, UNI-4022).
needs_heavy_lock = unittest.skipIf(
    os.name == "nt", "no lockf or flock on Windows: a full-suite run refuses before it starts")


class _Case(unittest.TestCase):
    HEAD_SUITE = GREEN

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Every path this suite puts into a shell command sits under a folder with a space:
        # the repo, the lock and the interpreter (a link to this one). An unquoted path then
        # fails on every machine, not only on those whose checkout or Python path happens to
        # need quoting (UNI-4023 review rounds on 9364b0cf and ab614394).
        self.root = Path(tmp.name).resolve() / "has space"
        self.root.mkdir()
        self.repo, self.base, self.head = _fixture(self.root, self.HEAD_SUITE)
        py_dir = self.root / "py dir"
        py_dir.mkdir()
        self.python = py_dir / "python3"
        self.python.symlink_to(sys.executable)
        env = patch.dict(os.environ, {"PR_GATE_DISCOVERY_DIR": str(self.root / "discovery")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("PR_RELEASE_GATE_HEAVY_LOCK_HELD", None)
        self.brief = self.root / "brief.md"
        self.brief.write_text(BRIEF)
        self.out = self.root / "out.json"
        self.lock = str(self.root / "heavy.lock")
        self.full = shlex.join([str(self.python), "suite.py"])
        self.lane_calls: list[str] = []

    def assert_issue_command(self, command: str) -> None:
        """Parsed, never matched as text: shlex.quote adds quotes only when the checkout path
        needs them (a path with a space), so a substring check passes on one machine and
        fails on another."""
        self.assertIn(" ", self.full, "the fixture must put a space in the command's paths")
        words = shlex.split(command)
        self.assertEqual(Path(words[1]).name, "affected_tests.py", command)
        self.assertEqual(words[2], "run", command)
        options = dict(zip(words[3::2], words[4::2]))
        self.assertEqual(options.get("--base"), self.base, command)
        self.assertEqual(options.get("--head"), self.head, command)
        self.assertEqual(options.get("--heavy-lock"), self.lock, command)
        self.assertEqual(options.get("--full-command"), self.full, command)

    def _test_args(self) -> list[str]:
        return ["--heavy-lock", self.lock, "--full-command", self.full, "--lock-timeout", "30"]

    def run_review(self, *extra: str) -> tuple[int, str]:
        def lane(brief, workdir, out, base, head):
            self.lane_calls.append(head)
            out.write_text(json.dumps({"stub": True}))
            return True, "stub report"

        if self.out.exists():
            self.out.unlink()
        argv = ["independent_review.py", "--brief", str(self.brief), "--repo", str(self.repo),
                "--base", self.base, "--head", self.head, "--out", str(self.out),
                "--skip-discovery", "test fixture", *extra]
        buf = io.StringIO()
        with patch.object(sys, "argv", argv), patch.object(runner, "SCOPE_PATHS", []), \
                patch.object(runner, "LANES", [("stub", lane)]), \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                code = runner.main()
            except SystemExit as exc:
                code = exc.code
        return code, buf.getvalue()

    def run_sweep(self, *extra: str) -> tuple[int, str, list]:
        """Returns (exit code, output, the lane_test_skip each launched lane was given)."""
        launched: list = []

        def fake_job(job, args, repo, out_dir, scratch):
            launched.append(args.lane_test_skip)
            return {"job": job["id"], "lane": job["lane"], "status": "unavailable",
                    "reason": "stub"}

        argv = ["--brief", str(self.brief), "--base", self.base, "--head", self.head,
                "--repo", str(self.repo), "--out-dir", str(self.root / "sweep"), *extra]
        buf = io.StringIO()
        with patch.object(sweep, "plan_jobs", lambda lanes=None: [
                {"id": "stub", "lane": "stub", "env": {}}]), \
                patch.object(sweep, "run_job", fake_job), \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                code = sweep.main(argv)
            except SystemExit as exc:
                code = exc.code
        return code, buf.getvalue(), launched


class RedTestRefusesBeforeAnyLane(_Case):
    HEAD_SUITE = RED

    @needs_heavy_lock
    def test_review_with_a_failing_test_calls_no_lane(self):
        code, output = self.run_review(*self._test_args())
        self.assertEqual(self.lane_calls, [], f"a lane ran on a head with a red test:\n{output}")
        self.assertEqual(code, 3, output)
        self.assertIn("REFUSING TO START", output)
        self.assertIn("verification failed (1)", output)
        self.assertIn("affected_tests.py", output)
        self.assertFalse(self.out.exists())

    def test_sweep_with_a_failing_test_launches_no_lane(self):
        code, output, launched = self.run_sweep(*self._test_args())
        self.assertEqual(launched, [], f"a lane was launched on a red head:\n{output}")
        self.assertEqual(code, 3, output)
        self.assertIn("REFUSING TO START", output)


class GreenTestProceeds(_Case):
    @needs_heavy_lock
    def test_review_runs_the_issue_command_then_the_lane_and_records_it(self):
        code, output = self.run_review(*self._test_args())
        self.assertEqual(code, 0, output)
        self.assertEqual(self.lane_calls, [self.head])
        stamp = json.loads(self.out.read_text())["test_precheck"]
        # The very command `issue --affected-tests` records: affected_tests.py run, with the
        # same base, head, heavy lock and full-suite command. Reused, never copied.
        self.assert_issue_command(stamp["command"])
        self.assertEqual(stamp["mode"], "full")
        self.assertEqual(stamp["head_sha"], self.head)

    @needs_heavy_lock
    def test_sweep_runs_the_tests_once_then_tells_each_lane_they_ran(self):
        code, output, seen = self.run_sweep(*self._test_args())
        self.assertEqual(code, 2, output)  # the stub lane produced no report
        self.assertEqual(len(seen), 1, output)
        prefix = f"discovery_sweep tested once at {self.head}: "
        self.assertTrue(seen[0].startswith(prefix), seen[0])
        self.assert_issue_command(seen[0][len(prefix):])


class NoLockAndNoSkipRefuses(_Case):
    def test_review_needs_the_heavy_lock_or_a_recorded_skip(self):
        code, output = self.run_review()
        self.assertEqual((code, self.lane_calls), (3, []), output)
        self.assertIn("--heavy-lock", output)
        self.assertIn("--skip-tests", output)

    def test_sweep_needs_the_heavy_lock_or_a_recorded_skip(self):
        code, output, launched = self.run_sweep()
        self.assertEqual((code, launched), (3, []), output)
        self.assertIn("--skip-tests", output)


class RecordedSkip(_Case):
    HEAD_SUITE = RED

    def test_skip_with_a_reason_runs_no_test_and_records_the_reason(self):
        code, output = self.run_review("--skip-tests", "docs-only change")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.lane_calls, [self.head])
        self.assertEqual(json.loads(self.out.read_text())["test_precheck"],
                         {"skipped": "docs-only change"})

    def test_a_skipped_sweep_tells_each_lane_it_skipped_not_that_it_tested(self):
        code, output, seen = self.run_sweep("--skip-tests", "docs-only change")
        self.assertEqual((code, len(seen)), (2, 1), output)
        self.assertEqual(seen[0], f"discovery_sweep skipped tests at {self.head}: docs-only change")

    def test_skip_needs_a_reason_and_excludes_the_test_options(self):
        code, _ = self.run_review("--skip-tests", "  ")
        self.assertEqual((code, self.lane_calls), (2, []))
        code, _ = self.run_review("--skip-tests", "x", "--heavy-lock", self.lock)
        self.assertEqual((code, self.lane_calls), (2, []))
        for flag in ("--heavy-lock", "--full-command"):
            code, _ = self.run_review("--skip-tests", "x", flag, "")
            self.assertEqual((code, self.lane_calls), (2, []), flag)


if __name__ == "__main__":
    unittest.main()
