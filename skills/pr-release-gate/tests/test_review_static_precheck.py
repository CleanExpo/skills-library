"""A review round never starts on a commit the receipt's own lint or type-check would refuse.

UNI-3540. On 23/11/2026 the CARSI GP-759 builder spent three Codex review rounds on commits
that `pr_release_gate.py issue` then refused in seconds: `npm run lint` failed on two unused
test helpers that had been there since the first commit. The fix changed the head, so a
fourth round was needed only to re-bind. independent_review.py and discovery_sweep.py now
run the repository's lint and type-check through `issue`'s own provision + run path before
any lane is dispatched, and refuse when either fails.

No network and no real npm: a stand-in `npm` on PATH runs `npm ci` as a no-op (logged) and
`npm run <script>` as the script from ./package.json, so the gate's real provision() and
run_tests() execute unchanged. Lanes are stubs that record whether they were called.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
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
import pr_release_gate as gate  # noqa: E402

# These cases are about lint and type-check; the test step (UNI-4023) has its own suite,
# test_review_tests_first.py, so each run here records that skip.
LINT_ONLY = ("--skip-tests", "lint/type-check fixture; tests covered by test_review_tests_first")
BRIEF = "Review this.\nFAILURE-PATH INVENTORY: not applicable - test fixture"

FAKE_NPM = """#!/bin/sh
# Stand-in for npm: `npm ci` is a logged no-op, `npm run X` runs scripts.X of ./package.json.
echo "$*" >> "{log}"
case "$1" in
  ci) exit 0 ;;
  run) script=$("{py}" -c 'import json,sys; print(json.load(open("package.json"))["scripts"][sys.argv[1]])' "$2") || exit 127
       exec /bin/sh -c "$script" ;;
esac
exit 2
"""


def _git(repo: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


def _fixture(root: Path, scripts: dict | None, manifest_extra: dict | None = None,
             lockfile: str | None = "package-lock.json") -> tuple[Path, str, str]:
    """A repo whose head commit carries `scripts` in package.json (None: no package.json)."""
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "one.py").write_text("x = 1\n")
    if scripts is not None:
        manifest = {"name": "fixture", "version": "1.0.0", "scripts": scripts,
                    **(manifest_extra or {})}
        (repo / "package.json").write_text(json.dumps(manifest))
        if lockfile:
            (repo / lockfile).write_text(json.dumps({
                "name": "fixture", "version": "1.0.0", "lockfileVersion": 3,
                "packages": {"": {"name": "fixture", "version": "1.0.0"}}}))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "one.py").write_text("x = 2\n")
    _git(repo, "commit", "-qam", "head")
    return repo, base, _git(repo, "rev-parse", "HEAD")


class _Case(unittest.TestCase):
    SCRIPTS: dict | None = {"type-check": "true", "lint": "true"}
    MANIFEST: dict | None = None
    LOCKFILE: str | None = "package-lock.json"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, self.base, self.head = _fixture(self.root, self.SCRIPTS, self.MANIFEST,
                                                   self.LOCKFILE)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.npm_log = self.root / "npm.log"
        npm = bin_dir / "npm"
        npm.write_text(FAKE_NPM.format(log=self.npm_log, py=sys.executable))
        npm.chmod(0o755)
        env = patch.dict(os.environ, {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            "PR_GATE_DISCOVERY_DIR": str(self.root / "discovery-state")})
        env.start()
        self.addCleanup(env.stop)
        self.brief = self.root / "brief.md"
        self.brief.write_text(BRIEF)
        self.out = self.root / "out.json"
        self.lane_calls: list[str] = []

    def npm_calls(self) -> list[str]:
        return self.npm_log.read_text().splitlines() if self.npm_log.exists() else []

    def run_review(self, *extra: str) -> tuple[int, str]:
        def lane(brief, workdir, out, base, head):
            self.lane_calls.append(head)
            out.write_text(json.dumps({"stub": True}))
            return True, "stub report"

        if self.out.exists():
            self.out.unlink()
        argv = ["independent_review.py", "--brief", str(self.brief), "--repo", str(self.repo),
                "--base", self.base, "--head", self.head, "--out", str(self.out),
                "--skip-discovery", "test fixture", *LINT_ONLY, *extra]
        buf = io.StringIO()
        with patch.object(sys, "argv", argv), patch.object(runner, "SCOPE_PATHS", []), \
                patch.object(runner, "LANES", [("stub", lane)]), \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                code = runner.main()
            except SystemExit as exc:
                code = exc.code
        return code, buf.getvalue()


class LintFailureRefusesTheReview(_Case):
    SCRIPTS = {"type-check": "true", "lint": "echo 'unused var refund' >&2; exit 1"}

    def test_failing_lint_is_refused_before_any_lane_is_called(self):
        code, output = self.run_review()
        self.assertEqual(self.lane_calls, [], f"a lane ran on a lint-failing head:\n{output}")
        self.assertEqual(code, 3, output)
        self.assertIn("npm run lint", output)
        self.assertIn("REFUSING TO START", output)
        # The same provision step `issue` runs happened first, then type-check, then lint.
        self.assertEqual(self.npm_calls(), ["ci", "run type-check", "run lint"])
        self.assertFalse(self.out.exists())


class TypeCheckFailureRefusesTheReview(_Case):
    SCRIPTS = {"typecheck": "exit 2", "lint": "true"}

    def test_failing_type_check_is_refused_and_named(self):
        code, output = self.run_review()
        self.assertEqual(self.lane_calls, [], output)
        self.assertEqual(code, 3, output)
        self.assertIn("npm run typecheck", output)


class CleanRepoProceeds(_Case):
    def test_passing_checks_reach_the_lane_and_are_recorded(self):
        code, output = self.run_review()
        self.assertEqual(code, 0, output)
        self.assertEqual(self.lane_calls, [self.head])
        self.assertEqual(self.npm_calls(), ["ci", "run type-check", "run lint"])
        stamp = json.loads(self.out.read_text())["static_precheck"]
        self.assertEqual(stamp["commands"], ["npm run type-check", "npm run lint"])
        self.assertEqual(stamp["head_sha"], self.head)

    def test_an_explicit_static_check_replaces_the_derived_ones(self):
        code, output = self.run_review("--static-check", "exit 1")
        self.assertEqual((code, self.lane_calls), (3, []), output)
        self.assertIn("exit 1", output)
        self.assertNotIn("run lint", self.npm_calls())

    def test_skip_with_a_reason_runs_nothing_and_records_the_reason(self):
        code, output = self.run_review("--skip-static-check", "checked by hand")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.npm_calls(), [])
        self.assertEqual(json.loads(self.out.read_text())["static_precheck"],
                         {"skipped": "checked by hand"})

    def test_skip_needs_a_reason_and_excludes_explicit_checks(self):
        code, _ = self.run_review("--skip-static-check", "  ")
        self.assertEqual((code, self.lane_calls), (2, []))
        code, _ = self.run_review("--skip-static-check", "x", "--static-check", "test -d .")
        self.assertEqual((code, self.lane_calls), (2, []))

    def test_a_dirty_tree_is_refused_because_it_is_not_the_head_under_review(self):
        (self.repo / "one.py").write_text("x = 3\n")
        code, output = self.run_review()
        self.assertEqual((code, self.lane_calls), (3, []), output)
        self.assertIn("not clean", output)

    def test_a_worktree_at_another_commit_is_refused(self):
        _git(self.repo, "checkout", "-q", "--detach", self.base)
        code, output = self.run_review()
        self.assertEqual((code, self.lane_calls), (3, []), output)
        self.assertIn(self.head, output)


class NoNodeProjectProceeds(_Case):
    SCRIPTS = None

    def test_no_package_json_proceeds_and_says_nothing_was_checked(self):
        code, output = self.run_review()
        self.assertEqual(code, 0, output)
        self.assertEqual(self.lane_calls, [self.head])
        self.assertIn("no lint or type-check was run", output)
        self.assertEqual(self.npm_calls(), [])
        self.assertIn("no package.json",
                      json.loads(self.out.read_text())["static_precheck"]["not_applicable"])


class UndeclaredChecksRefuse(_Case):
    """Unite-Group's shape: a root package.json with no lint or type-check script."""
    SCRIPTS = {"verify:web": "cd apps/web && pnpm run lint"}

    def test_a_package_json_without_lint_or_type_check_refuses_and_names_the_flags(self):
        code, output = self.run_review()
        self.assertEqual((code, self.lane_calls), (3, []), output)
        self.assertIn("--static-check", output)
        self.assertIn("--skip-static-check", output)

    def test_explicit_commands_cover_it(self):
        code, output = self.run_review("--static-check", "test -d .", "--static-check", "test -d .")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.lane_calls, [self.head])


class DerivedCommands(unittest.TestCase):
    def manifest(self, root: Path, data: dict, lockfile: str | None = None) -> Path:
        (root / "package.json").write_text(json.dumps(data))
        if lockfile:
            (root / lockfile).write_text("{}")
        return root

    def test_npm_pnpm_and_spellings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.manifest(Path(tmp), {"packageManager": "pnpm@9.15.0",
                                             "scripts": {"lint": "x", "type-check": "y"}})
            self.assertEqual(gate.static_check_commands(root),
                             ["pnpm run type-check", "pnpm run lint"])
        with tempfile.TemporaryDirectory() as tmp:
            root = self.manifest(Path(tmp), {"scripts": {"typecheck": "y", "lint": "x"}},
                                 "pnpm-lock.yaml")
            self.assertEqual(gate.static_check_commands(root),
                             ["pnpm run typecheck", "pnpm run lint"])
        with tempfile.TemporaryDirectory() as tmp:
            root = self.manifest(Path(tmp), {"packageManager": "npm@10.9.0",
                                             "scripts": {"lint": "x", "test": "z"}})
            self.assertEqual(gate.static_check_commands(root), ["npm run lint"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(gate.static_check_commands(Path(tmp)))

    def test_an_unsupported_manager_is_refused_not_guessed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.manifest(Path(tmp), {"scripts": {"lint": "x"}}, "yarn.lock")
            with self.assertRaises(ValueError):
                gate.static_check_commands(root)


class SweepChecksOnce(_Case):
    SCRIPTS = {"type-check": "true", "lint": "exit 1"}

    def run_sweep(self) -> tuple[int, str, list[list[str]]]:
        launched: list[list[str]] = []

        def launch(cmd, env, cwd, timeout, log):
            launched.append(cmd)
            log.write_text("")
            return 2, "stub lane unavailable"

        argv = ["--brief", str(self.brief), "--base", self.base, "--head", self.head,
                "--repo", str(self.repo), "--out-dir", str(self.root / "sweep"),
                "--timeout", "7", *LINT_ONLY]
        buf = io.StringIO()
        with patch.object(runner, "LANES", [("codex", None), ("cursor", None)]), \
                patch.object(sweep, "_launch", launch), contextlib.redirect_stdout(buf):
            code = sweep.main(argv)
        return code, buf.getvalue(), launched

    def test_failing_lint_refuses_the_sweep_before_any_lane_launches(self):
        code, output, launched = self.run_sweep()
        self.assertEqual(launched, [], output)
        self.assertEqual(code, 3, output)
        self.assertIn("npm run lint", output)

    def test_passing_checks_run_once_and_lanes_skip_with_the_sweep_named(self):
        (self.repo / "package.json").write_text(json.dumps(
            {"name": "fixture", "version": "1.0.0", "scripts": {"type-check": "true",
                                                                 "lint": "true"}}))
        _git(self.repo, "commit", "-qam", "lint fixed")
        self.head = _git(self.repo, "rev-parse", "HEAD")
        code, output, launched = self.run_sweep()
        self.assertEqual(len(launched), 2, output)
        self.assertEqual(self.npm_calls(), ["ci", "run type-check", "run lint"])
        for cmd in launched:
            reason = dict(zip(cmd, cmd[1:]))["--skip-static-check"]
            self.assertIn("discovery_sweep", reason)
            self.assertIn(self.head, reason)


class BotReceiptRecordsItsSkip(unittest.TestCase):
    def test_bot_receipt_review_passes_a_recorded_skip(self):
        # Its issue binds only check-diff; without the skip a Unite-Group bot bump (root
        # package.json, no lint script) would be refused at review start.
        # The review command is built as `review_cmd` before the step runs (UNI-3874); the
        # behaviour itself is pinned in test_bot_receipt_general (pin-only lane argv).
        source = (SCRIPTS / "bot_receipt.py").read_text()
        review_call = source[source.index("review_cmd = ["):source.index('step("issue"')]
        self.assertIn('"--skip-static-check"', review_call)


if __name__ == "__main__":
    unittest.main()
