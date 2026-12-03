"""R1 (founder, 24/11/2026), UNI-3541 and UNI-3544: affected tests locally, full suite proven
by GitHub, the full local fallback under the heavy lock, and the Node check before any lock.

What these tests hold, each against the real code path:

1. A one-file change runs only the tests related to that file (Vitest: `vitest related --run
   <file>`, recorded by a stand-in `npx`; Python manifest repos: the runner CI uses runs only
   the suite beside the file, each suite as a script, UNI-3667).
2. A package.json change, a deleted file, a missing full-suite declaration, and an affected
   run that finds zero tests each run the FULL suite, and the full suite runs while the
   per-repo heavy lock is held (probed from inside the command with the system lock tool).
3. A receipt issued under --heavy-lock makes the pre-push re-run hold that lock too.
4. `publish` and the PR-create check refuse while the declared full-suite check on the head
   is pending, failed, skipped, cancelled or missing, and pass only on success.
5. A Node mismatch with no matching Node installed refuses without waiting for the lock or
   queueing on it, while another process holds it; a matching installed Node is picked.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "affected_tests.py"
LIBRARY = ROOT.parents[1]
ESTATE_RUNNER = LIBRARY / "scripts" / "run-estate-checks.py"
sys.path.insert(0, str(ROOT / "tests"))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = _load("pr_release_gate_affected_under_test", ROOT / "scripts" / "pr_release_gate.py")

# These fixtures have a hand-written refs/remotes/origin/main and no origin remote to fetch.
# `issue` fetches main through one owner, fetch_origin_main; its own tests (with a real
# bare origin) are in test_issue_merged_with_main.py. Here it returns the fixture's ref.
gate.fetch_origin_main = lambda root: subprocess.run(
    ["git", "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"], cwd=root,
    check=True, capture_output=True, text=True).stdout.strip()
from test_pr_release_gate import passing_checklist  # noqa: E402

os.environ.setdefault("PR_RELEASE_GATE_MIN_FREE_GB", "0")

try:
    LOCK_PROBE = gate.heavy_lock_prefix("/nonexistent/probe.lock", 0)[:-1]
    LOCK_TOOL = None
except ValueError as exc:
    LOCK_PROBE, LOCK_TOOL = [], str(exc)


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True,
                          check=True).stdout.strip()


# A stand-in `npx`: records its arguments and whether the heavy lock is held at that moment
# (the system lock tool, asked not to wait, exits 75 when another process holds the lock).
FAKE_NPX = textwrap.dedent("""\
    import json, os, subprocess, sys
    probe = json.loads(os.environ["FAKE_PROBE"])
    held = subprocess.run(probe + [os.environ["FAKE_LOCK"], "true"]).returncode == 75
    with open(os.environ["FAKE_LOG"], "a") as fh:
        fh.write(json.dumps({"argv": sys.argv[1:], "lock_held": held}) + "\\n")
    if sys.argv[1:3] == ["vitest", "related"] and os.environ.get("FAKE_NO_TESTS"):
        print("No test files found, exiting with code 0")
    """)


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test")
        self.lock = str(self.tmp / "heavy.lock")
        self.log = self.tmp / "npx.log"
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        npx = bin_dir / "npx"
        # A shebang cannot hold a space, and CI-mirror's Python lives under a spaced path,
        # so the stand-in is a /bin/sh wrapper that runs the Python body by quoted path.
        body = bin_dir / "fake_npx.py"
        body.write_text(FAKE_NPX)
        npx.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} '
                       f'{shlex.quote(str(body))} "$@"\n')
        npx.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_LOG": str(self.log), "FAKE_LOCK": self.lock,
                    "FAKE_PROBE": json.dumps(LOCK_PROBE)}

    def write(self, rel: str, text: str) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message: str) -> str:
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", message)
        return git(self.repo, "rev-parse", "HEAD")

    def run_affected(self, base: str, head: str, **env) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "run", "--root", str(self.repo), "--base", base,
             "--head", head, "--heavy-lock", self.lock, "--lock-timeout", "30"],
            cwd=self.repo, text=True, capture_output=True, timeout=300,
            env={**self.env, **env})

    def npx_calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]


class VitestSelection(Fixture):
    def setUp(self):
        super().setUp()
        self.write("package.json", json.dumps({"name": "f", "devDependencies": {"vitest": "3"}}))
        self.write(".github/pr-release-gate-full-suite", "Unit tests\n")
        self.write("src/a.ts", "export const a = 1\n")
        self.write("src/a.test.ts", "import {a} from './a'\n")
        self.write("src/b.ts", "export const b = 2\n")
        self.base = self.commit("base")

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_one_file_change_runs_only_its_related_tests(self):
        self.write("src/a.ts", "export const a = 3\n")
        head = self.commit("one file")
        done = self.run_affected(self.base, head)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        calls = self.npx_calls()
        self.assertEqual([c["argv"] for c in calls], [["vitest", "related", "--run", "src/a.ts"]])
        self.assertFalse(calls[0]["lock_held"], "an affected run must never take the heavy lock")

    # UNI-3681: in a repository whose declared GitHub check proves the full suite (declared the
    # same on main), an affected set that cannot be computed adds NO local full run. Before this
    # change each of these ran `vitest run` under the heavy lock, in `issue` and again at
    # pre-push (RestoreAssist RA-8736: 1,059 s twice for a two-file workflow change).
    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_github_only_change_in_a_declared_repo_runs_nothing_here(self):
        self.write(".github/workflows/migration-merge-gate.yml", "on: pull_request\n")
        self.write(".github/ci-mirror.exempt.json", "{}\n")
        head = self.commit("workflow only")
        done = self.run_affected(self.base, head)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.npx_calls(), [], "a declared repo ran tests locally for .github/")
        self.assertIn("Unit tests", done.stdout)
        decided = _load("affected_tests_plan_gh", SCRIPT).plan(self.repo, self.base, head)
        self.assertEqual((decided["mode"], decided["command"]), ("github", None))

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_package_json_change_in_a_declared_repo_runs_only_the_traceable_files(self):
        self.write("package.json", json.dumps({"name": "f", "version": "2",
                                               "devDependencies": {"vitest": "3"}}))
        self.write("src/a.ts", "export const a = 3\n")
        head = self.commit("config")
        done = self.run_affected(self.base, head)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        calls = self.npx_calls()
        self.assertEqual([c["argv"] for c in calls], [["vitest", "related", "--run", "src/a.ts"]])
        self.assertFalse(calls[0]["lock_held"])
        self.assertIn("package.json", done.stdout)

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_zero_tests_found_in_a_declared_repo_is_left_to_the_github_check(self):
        self.write("src/b.ts", "export const b = 4\n")
        head = self.commit("untested file")
        done = self.run_affected(self.base, head, FAKE_NO_TESTS="1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([c["argv"] for c in self.npx_calls()],
                         [["vitest", "related", "--run", "src/b.ts"]])
        self.assertIn("Unit tests", done.stdout)

    def test_mixed_change_drops_deleted_and_non_module_paths_from_the_related_run(self):
        affected = _load("affected_tests_plan_mixed", SCRIPT)
        self.write("src/a.ts", "export const a = 3\n")
        self.write("data/rates.json", "{}\n")
        git(self.repo, "rm", "-q", "src/b.ts")
        head = self.commit("mixed")
        decided = affected.plan(self.repo, self.base, head)
        self.assertEqual((decided["mode"], decided["files"]), ("affected", ["src/a.ts"]))
        self.assertEqual(decided["command"], "npx vitest related --run src/a.ts")

    def test_a_branch_that_adds_or_changes_its_declaration_runs_the_full_suite_here(self):
        # A branch cannot declare its own proof: the same rule as rerun_needed (UNI-3566).
        affected = _load("affected_tests_plan_decl", SCRIPT)
        self.write(".github/pr-release-gate-full-suite", "lint\n")
        self.write("src/a.ts", "export const a = 3\n")
        changed = self.commit("change the declaration")
        decided = affected.plan(self.repo, self.base, changed)
        self.assertEqual(decided["mode"], "full")
        self.assertIn("declaration", decided["reason"])
        git(self.repo, "rm", "-q", ".github/pr-release-gate-full-suite")
        undeclared = self.commit("drop it")
        self.write(".github/pr-release-gate-full-suite", "Unit tests\n")
        added = self.commit("add it back on the branch")
        self.assertEqual(affected.plan(self.repo, undeclared, added)["mode"], "full")

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_carried_receipt_reruns_on_a_merge_child_and_refuses_unrelated_history(self):
        self.write("src/a.ts", "export const a = 3\n")
        head = self.commit("one file")
        self.write("other.md", "merged from main\n")
        self.commit("update-branch merge stand-in")
        done = self.run_affected(self.base, head)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        git(self.repo, "checkout", "-q", "--orphan", "elsewhere")
        self.commit("unrelated")
        refused = self.run_affected(self.base, head)
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("not HEAD or an ancestor", refused.stderr)

    def test_deleted_file_and_non_module_file_in_a_declared_repo_plan_no_local_run(self):
        affected = _load("affected_tests_plan", SCRIPT)
        git(self.repo, "rm", "-q", "src/b.ts")
        head = self.commit("delete")
        decided = affected.plan(self.repo, self.base, head)
        self.assertEqual((decided["mode"], decided["command"]), ("github", None))
        self.assertIn("Unit tests", decided["reason"])
        self.write("data/rates.json", "{}\n")
        head2 = self.commit("json")
        self.assertEqual(affected.plan(self.repo, head, head2)["mode"], "github")

    def test_no_full_suite_declaration_means_the_full_suite_runs_here(self):
        affected = _load("affected_tests_plan2", SCRIPT)
        git(self.repo, "rm", "-q", ".github/pr-release-gate-full-suite")
        mid = self.commit("drop declaration")
        self.write("src/a.ts", "export const a = 5\n")
        head = self.commit("one file")
        decided = affected.plan(self.repo, mid, head)
        self.assertEqual(decided["mode"], "full")
        self.assertIn("declares no GitHub full-suite check", decided["reason"])

    def test_issue_records_the_affected_command_bound_to_base_and_head(self):
        self.write("src/a.ts", "export const a = 3\n")
        head = self.commit("one file")
        args = argparse.Namespace(heavy_lock=self.lock, lock_timeout=60.0, full_command=None)
        command = gate.affected_tests_command(args, self.repo, self.base, head)
        self.assertIn(str(SCRIPT), command)
        self.assertIn(f"--base {self.base} --head {head}", command)
        self.assertIn(f"--heavy-lock {shlex.quote(self.lock)}", command)
        words = shlex.split(command)
        self.assertEqual(words[1:3], [str(SCRIPT), "run"])


class UndeclaredVitestRunsTheFullSuiteHere(Fixture):
    """A repository that declares no GitHub full-suite check keeps every local full fallback,
    under the heavy lock: GitHub may not run its tests at all (UNI-3681 leaves this path)."""

    def setUp(self):
        super().setUp()
        self.write("package.json", json.dumps({"name": "f", "devDependencies": {"vitest": "3"}}))
        self.write("src/a.ts", "export const a = 1\n")
        self.write("src/b.ts", "export const b = 2\n")
        self.base = self.commit("base")

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_package_json_change_runs_full_suite_under_the_heavy_lock(self):
        self.write("package.json", json.dumps({"name": "f", "version": "2",
                                               "devDependencies": {"vitest": "3"}}))
        self.write("src/a.ts", "export const a = 3\n")
        head = self.commit("config")
        done = self.run_affected(self.base, head)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([c["argv"] for c in self.npx_calls()], [["vitest", "run"]])
        self.assertTrue(self.npx_calls()[0]["lock_held"], "the full suite must hold the lock")
        self.assertIn("declares no GitHub full-suite check", done.stdout)

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_github_only_change_runs_full_suite_under_the_heavy_lock(self):
        self.write(".github/workflows/ci.yml", "on: push\n")
        head = self.commit("workflow")
        done = self.run_affected(self.base, head)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([c["argv"] for c in self.npx_calls()], [["vitest", "run"]])
        self.assertTrue(self.npx_calls()[0]["lock_held"])

    def test_deleted_file_and_non_module_file_choose_the_full_suite(self):
        affected = _load("affected_tests_plan_undeclared", SCRIPT)
        git(self.repo, "rm", "-q", "src/b.ts")
        head = self.commit("delete")
        self.assertEqual(affected.plan(self.repo, self.base, head)["mode"], "full")
        self.write("data/rates.json", "{}\n")
        head2 = self.commit("json")
        self.assertEqual(affected.plan(self.repo, head, head2)["mode"], "full")


class ZeroTestsWithoutGithubProof(Fixture):
    """Zero tests found is never a pass: with no GitHub proof the full suite runs here."""

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_zero_tests_found_is_not_a_pass_it_runs_the_full_suite(self):
        # plan() is stubbed to an affected plan that names no GitHub proof, so this holds the
        # run() side of the rule on its own.
        affected = _load("affected_tests_zero", SCRIPT)
        self.write("package.json", json.dumps({"name": "f", "devDependencies": {"vitest": "3"}}))
        self.write("src/b.ts", "export const b = 2\n")
        base = self.commit("base")
        self.write("src/b.ts", "export const b = 4\n")
        head = self.commit("untested file")
        decided = {"mode": "affected", "reason": "test", "runner": "vitest",
                   "files": ["src/b.ts"], "github_checks": [],
                   "command": "npx vitest related --run src/b.ts"}
        with mock.patch.object(affected, "plan", lambda *a, **k: decided), \
                mock.patch.dict(os.environ, {**self.env, "FAKE_NO_TESTS": "1"}):
            rc = affected.run(self.repo, base, head, self.lock, 30.0, None)
        self.assertEqual(rc, 0)
        self.assertEqual([c["argv"] for c in self.npx_calls()],
                         [["vitest", "related", "--run", "src/b.ts"], ["vitest", "run"]])
        self.assertTrue(self.npx_calls()[1]["lock_held"])


class PythonManifestSelection(Fixture):
    def setUp(self):
        super().setUp()
        self.marker = self.tmp / "ran.txt"
        test = textwrap.dedent("""\
            import os
            def test_x(tmp):  # an argument no pytest fixture supplies, as in skills/guardian
                with open(os.environ["RAN_MARKER"], "a") as fh:
                    fh.write("{name}\\n")
            if __name__ == "__main__":
                test_x("tmp")
                print("1/1 passed")
            """)
        (self.repo / "scripts").mkdir()
        shutil.copy(ESTATE_RUNNER, self.repo / "scripts" / ESTATE_RUNNER.name)
        self.write("skills/a/tests/test_a.py", test.format(name="a"))
        self.write("skills/b/tests/test_b.py", test.format(name="b"))
        self.write("skills/a/tool.py", "X = 1\n")
        self.write("scripts/test-manifest.txt",
                   "run  skills/a/tests/test_a.py\nrun  skills/b/tests/test_b.py\n")
        self.write(".github/pr-release-gate-full-suite", "checks\n")
        self.base = self.commit("base")

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_one_file_change_runs_only_the_suite_beside_it(self):
        self.write("skills/a/tool.py", "X = 2\n")
        head = self.commit("one file")
        done = self.run_affected(self.base, head, RAN_MARKER=str(self.marker))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.marker.read_text().split(), ["a"])
        self.assertIn("1/1 suites passed", done.stdout)

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_a_failing_suite_fails_the_run_and_the_full_suite_does_not_replace_it(self):
        self.write("skills/a/tests/test_a.py", "print('FAIL x')\nraise SystemExit(1)\n")
        head = self.commit("broken suite")
        done = self.run_affected(self.base, head, RAN_MARKER=str(self.marker))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn("FULL suite", done.stdout)
        self.assertFalse(self.marker.exists(), "the suite of another skill ran")

    def empty_suite(self) -> str:
        """Exits 0 and runs nothing: the test is defined and never called."""
        self.write("skills/a/tests/test_a.py", "def test_x():\n    pass\n")
        return self.commit("empty suite")

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_a_suite_that_ran_no_test_is_not_a_pass_it_is_left_to_the_github_check(self):
        # The zero-tests rule of UNI-3681 for a declared repo, reached by the runner's exit 5.
        done = self.run_affected(self.base, self.empty_suite(), RAN_MARKER=str(self.marker))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("found zero tests, which is not a pass", done.stdout)
        self.assertIn("check(s) checks prove", done.stdout)
        self.assertNotIn("FULL suite", done.stdout)

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_a_suite_that_ran_no_test_without_github_proof_runs_the_full_suite(self):
        affected = _load("affected_tests_zero_manifest", SCRIPT)
        decided = affected.plan(self.repo, self.base, self.empty_suite())
        self.assertEqual(decided["mode"], "affected", decided)
        decided["github_checks"] = []  # plan() gives an affected plan only with the proof
        with mock.patch.object(affected, "plan", lambda *a, **k: decided), \
                mock.patch.dict(os.environ, {**self.env, "RAN_MARKER": str(self.marker)}):
            rc = affected.run(self.repo, self.base, "HEAD", self.lock, 30.0, None)
        self.assertEqual(rc, 0)
        self.assertEqual(self.marker.read_text().split(), ["b"])

    def test_a_runner_that_cannot_run_a_selection_is_never_given_one(self):
        # A branch cut before UNI-3667: its runner ignores --only, so it would run every suite
        # without the heavy lock. Nothing can be selected, so the one untraceable rule decides.
        affected = _load("affected_tests_plan_old_runner", SCRIPT)
        runner = self.repo / "scripts" / ESTATE_RUNNER.name
        runner.write_text("raise SystemExit('a runner with no selection')\n")
        base = self.commit("old runner")
        self.write("skills/a/tool.py", "X = 3\n")
        decided = affected.plan(self.repo, base, self.commit("one file"))
        self.assertEqual((decided["mode"], decided["command"]), ("github", None), decided)
        self.assertIn("cannot run a selection", decided["reason"])
        runner.unlink()
        base = self.commit("no runner at all")
        self.write("skills/a/tool.py", "X = 5\n")
        decided = affected.plan(self.repo, base, self.commit("one file"))
        self.assertEqual((decided["mode"], decided["command"]), ("github", None), decided)

    def test_change_outside_a_skill_in_a_declared_repo_is_left_to_the_github_check(self):
        affected = _load("affected_tests_plan3", SCRIPT)
        self.write("scripts/helper.py", "Y = 1\n")
        head = self.commit("scripts")
        decided = affected.plan(self.repo, self.base, head)
        self.assertEqual((decided["mode"], decided["command"]), ("github", None))
        self.write("skills/a/tool.py", "X = 3\n")
        self.write("scripts/helper.py", "Y = 2\n")
        mixed = self.commit("skill plus scripts")
        decided = affected.plan(self.repo, head, mixed)
        self.assertEqual((decided["mode"], decided["files"]),
                         ("affected", ["skills/a/tests/test_a.py"]))

    def test_change_outside_a_skill_in_an_undeclared_repo_runs_the_whole_manifest(self):
        affected = _load("affected_tests_plan3u", SCRIPT)
        git(self.repo, "rm", "-q", ".github/pr-release-gate-full-suite")
        base = self.commit("undeclared")
        self.write("scripts/helper.py", "Y = 1\n")
        head = self.commit("scripts")
        decided = affected.plan(self.repo, base, head)
        self.assertEqual(decided["mode"], "full")
        self.assertEqual(decided["command"], "python3 scripts/run-estate-checks.py")


class GuardianChange(Fixture):
    """UNI-3667, measured 30/11/2026 on 6fd433c3: the plan for a change in skills/guardian was
    `python3 -m pytest`, every test stopped with "fixture 'tmp' not found", and no receipt could
    be issued, while the same suites passed in CI, which runs them as scripts.

    The real skill, the real runner, a manifest holding the skill's two quickest suites."""

    SUITES = ("skills/guardian/tests/test_jobs_lock.py",
              "skills/guardian/tests/test_review_supersede.py")

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_a_guardian_change_passes_the_run_ci_would_pass(self):
        shutil.copytree(LIBRARY / "skills" / "guardian", self.repo / "skills" / "guardian",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (self.repo / "scripts").mkdir()
        shutil.copy(ESTATE_RUNNER, self.repo / "scripts" / ESTATE_RUNNER.name)
        tests = sorted(p.relative_to(self.repo).as_posix()
                       for p in (self.repo / "skills").rglob("test_*.py"))
        self.assertLessEqual(set(self.SUITES), set(tests))
        self.write("scripts/test-manifest.txt", "".join(
            f"run  {t}\n" if t in self.SUITES else f"skip {t}  # not needed here\n"
            for t in tests))
        self.write(".github/pr-release-gate-full-suite", "checks\n")
        base = self.commit("base")
        with open(self.repo / "skills" / "guardian" / "SKILL.md", "a") as fh:
            fh.write("\nchanged\n")
        done = self.run_affected(base, self.commit("guardian change"))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("affected-tests: affected", done.stdout)
        self.assertNotIn("FULL suite", done.stdout)
        for suite in self.SUITES:
            self.assertIn(f"PASS  {suite}", done.stdout)


@unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
class PrePushRerunHoldsTheLock(Fixture):
    def test_rerun_of_a_receipt_issued_under_the_lock_holds_it(self):
        out = self.tmp / "held.txt"
        probe = " ".join(shlex.quote(w) for w in LOCK_PROBE)
        command = f"{probe} {shlex.quote(self.lock)} true; echo $? > {shlex.quote(str(out))}"
        gate.run_tests(self.repo, [{"command": command, "exit_code": 0}],
                       {"path": self.lock, "timeout": 30.0})
        self.assertEqual(out.read_text().strip(), "75", "the re-run did not hold the lock")


class FullSuiteProof(Fixture):
    NAME = "Unit tests"

    def setUp(self):
        super().setUp()
        self.write(".github/pr-release-gate-full-suite", f"{self.NAME}  # RA-8625 aggregate\n")
        self.write("x.txt", "x\n")
        self.head = self.commit("declare")

    def runs(self, **state) -> list[dict]:
        other = {"id": 1, "name": "lint", "status": "completed", "conclusion": "success",
                 "head_sha": self.head, "app": {"slug": "github-actions", "id": 15368}}
        suite = {"id": 2, "name": self.NAME, "head_sha": self.head,
                 "app": {"slug": "github-actions", "id": 15368}, **state}
        return [other, suite] if state else [other]

    def cases(self):
        return {
            "pending": self.runs(status="in_progress", conclusion=None),
            "failed": self.runs(status="completed", conclusion="failure"),
            "skipped": self.runs(status="completed", conclusion="skipped"),
            "cancelled": self.runs(status="completed", conclusion="cancelled"),
            "missing": self.runs(),
        }

    def test_pr_create_check_refuses_unless_the_full_suite_check_succeeded(self):
        for label, runs in self.cases().items():
            with self.subTest(label):
                api = lambda path, cwd, runs=runs: (  # noqa: E731
                    {"total_count": len(runs), "check_runs": runs} if "check-runs" in path
                    else {"steps": [1], "runner_name": "r"})
                problems = gate.head_github_problems(self.head, str(self.repo), api=api)
                self.assertTrue(any(self.NAME in p for p in problems), (label, problems))
        good = self.runs(status="completed", conclusion="success")
        api = lambda path, cwd: {"total_count": 2, "check_runs": good}  # noqa: E731
        self.assertEqual(gate.head_github_problems(self.head, str(self.repo), api=api), [])

    def test_publish_refuses_and_never_attests_unless_the_full_suite_check_succeeded(self):
        saved = {n: getattr(gate, n) for n in (
            "publication_environment", "verify_receipt", "publication_identity",
            "publication_policy", "_publication_api", "publication_checks", "attest")}
        self.addCleanup(lambda: [setattr(gate, n, f) for n, f in saved.items()])
        receipt = {"head_sha": self.head, "base_sha": "b" * 40, "reviewer_agent": "codex",
                   "review_report_sha256": "0" * 64}
        attested: list = []

        def fake_verify(root=None, rerun_tests=True, validated=None, **_):
            if validated is not None:
                validated["receipt"] = dict(receipt)
            return 0

        gate.publication_environment = lambda: None
        gate.verify_receipt = fake_verify
        gate.publication_identity = lambda root: ("o/r", "b", self.head, "b" * 40, "c" * 40)
        gate.publication_policy = lambda root, repo: ([("lint", None)], "fp")
        gate._publication_api = lambda path, root: {"id": 7}
        gate.attest = lambda args: attested.append(args) or 0
        for label, runs in self.cases().items():
            with self.subTest(label):
                gate.publication_checks = lambda root, repo, head, runs=runs: (runs, [])
                rc = gate.publish(argparse.Namespace(repo_path=str(self.repo)))
                self.assertEqual(rc, 2, label)
                self.assertEqual(attested, [], f"{label}: attested without the full suite")


class NodeBeforeAnyLock(Fixture):
    def setUp(self):
        super().setUp()
        self.write("package.json", json.dumps({"name": "f", "engines": {"node": "7.x"}}))
        self.write("base.txt", "base\n")
        self.commit("base")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "switch", "-qc", "feature")
        self.write("change.txt", "change\n")
        self.head = self.commit("change")
        self.base = git(self.repo, "rev-parse", "origin/main")
        review = {
            "schema": gate.REVIEW_SCHEMA, "implementation_agent": "claude",
            "reviewer_agent": "codex", "reviewer_session_id": "independent",
            "base_sha": self.base, "head_sha": self.head, "verdict": "PASS",
            "blocking_findings": [], "checklist": passing_checklist("change.txt"),
            "coverage": {"reviewed": ["change.txt"], "not_reviewed": []},
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
        }
        self.review = self.tmp / "review.json"
        self.review.write_text(json.dumps(review))
        self.queued: list = []
        saved = (gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused,
                 gate.run_under_heavy_lock, gate.NODE_SEARCH_GLOBS, os.getcwd(),
                 os.environ["PATH"])
        state = self.tmp / "state"
        state.mkdir()
        gate.STATE_DIR, gate.KEY_PATH = state, state / "attestation.key"
        gate.KEY_PATH.write_bytes(b"test-key")
        gate.ensure_branch_not_reused = lambda *a, **k: None
        gate.run_under_heavy_lock = lambda *a: self.queued.append(a) or 0

        def restore():
            (gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused,
             gate.run_under_heavy_lock, gate.NODE_SEARCH_GLOBS, cwd, path) = saved
            os.chdir(cwd)
            os.environ["PATH"] = path
        self.addCleanup(restore)
        os.chdir(self.repo)

    def args(self) -> argparse.Namespace:
        return argparse.Namespace(primary_agent="claude", review_report=str(self.review),
                                  test=["true"], expect_branch=None, heavy_lock=self.lock,
                                  lock_timeout=600.0, affected_tests=False, full_command=None,
                                  held_heavy_lock=None)

    def fake_node(self, version: str) -> Path:
        bin_dir = self.tmp / "nodes" / f"v{version}" / "bin"
        bin_dir.mkdir(parents=True)
        node = bin_dir / "node"
        node.write_text(f"#!/bin/sh\necho v{version}\n")
        node.chmod(0o755)
        return bin_dir

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_mismatch_with_no_matching_node_refuses_before_waiting_for_the_lock(self):
        # UNI-3655: no clock. A 5-second limit here went red on a busy Mini at 10.5 s. The
        # holder keeps the lock until it is let go, and it is let go the moment the gate
        # starts any command on the lock. So "the holder is still running" when the refusal
        # arrives means nothing waited, however long the refusal took; a wait that gives up
        # is seen too, and a gate that does wait is never left hanging.
        gate.NODE_SEARCH_GLOBS = (str(self.tmp / "nodes" / "*" / "bin" / "node"),)
        self.fake_node("9.1.0")
        with subprocess.Popen([*LOCK_PROBE, self.lock, "sh", "-c", "echo held; exec cat"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as holder:
            self.assertEqual(holder.stdout.readline(), "held\n")

            class LetGoOnWait(subprocess.Popen):
                def __init__(proc, argv, *args, **kwargs):
                    if self.lock in str(argv):
                        holder.stdin.close()
                        holder.wait()
                    super().__init__(argv, *args, **kwargs)

            refusal = ""
            with mock.patch.object(subprocess, "Popen", LetGoOnWait):
                try:
                    gate.issue(self.args())
                except ValueError as exc:
                    refusal = str(exc)
            still_held = holder.poll() is None
        self.assertTrue(still_held, "the lock was waited for before the Node mismatch refused")
        self.assertEqual(self.queued, [], "a Node mismatch must refuse before queueing")
        self.assertIn("NODE VERSION MISMATCH", refusal)

    def test_a_matching_installed_node_is_picked_and_put_first_on_path(self):
        gate.NODE_SEARCH_GLOBS = (str(self.tmp / "nodes" / "*" / "bin" / "node"),)
        self.fake_node("9.1.0")
        wanted = self.fake_node("7.4.0")
        gate.issue(self.args())
        self.assertEqual(len(self.queued), 1)
        self.assertTrue(os.environ["PATH"].startswith(str(wanted.resolve())), os.environ["PATH"])



sys.path.insert(0, str(ROOT / "scripts"))
import ci_mirror as mirror  # noqa: E402


def git_root(case: unittest.TestCase) -> Path:
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name).resolve()
    git(root, "init", "-q")
    return root


class ShardedMatrixIsNeverFullSuite(unittest.TestCase):
    """Coordinator, 24/11/2026: once RestoreAssist splits unit tests into a 4-way
    `vitest --shard i/4` matrix (RA-8625), `first_matrix` would run one shard and a local PASS
    would read as the whole job. No local path may record it as full-suite coverage."""

    WF = {"jobs": {
        "lint": {"runs-on": "ubuntu-latest", "steps": [{"name": "Lint", "run": "true"}]},
        "unit-tests": {"runs-on": "ubuntu-latest",
                       "strategy": {"matrix": {"shard": [1, 2, 3, 4]}},
                       "steps": [{"name": "Unit",
                                  "run": "npx vitest run --shard ${{ matrix.shard }}/4"}]},
        "unit-tests-aggregate": {"name": "Unit tests", "needs": ["unit-tests"],
                                 "runs-on": "ubuntu-latest",
                                 "steps": [{"name": "All shards", "run": "true"}]},
    }}

    def run_workflow(self, gaps=()) -> list[dict]:
        root = git_root(self)
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        ctx.full_suite_gaps = frozenset(gaps)
        results: list[dict] = []
        for job_id, job in mirror.jobs_in_need_order(self.WF["jobs"]):
            mirror.run_job("ci.yml", self.WF, job_id, job, root, ctx, [], results)
        return results

    def test_a_shard_matrix_job_is_partial_and_the_report_is_not_full(self):
        results = self.run_workflow()
        unit = [r for r in results if r["job"] == "unit-tests"]
        self.assertEqual([r["status"] for r in unit], ["SKIP-test-gap"], unit)
        self.assertTrue(unit[0].get("partial"))
        self.assertIn("PARTIAL", unit[0]["detail"])
        self.assertFalse(mirror.full_suite_covered(results))
        self.assertEqual(mirror.mirror_verdict(results), "PASS")  # lint ran; the gap is counted

    def test_affected_mode_marks_the_declared_full_suite_job_partial(self):
        wf = {"jobs": {"unit": {"name": "Unit tests", "runs-on": "ubuntu-latest",
                                "steps": [{"name": "Unit tests", "run": "true # vitest run"}]}}}
        root = git_root(self)
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        results: list[dict] = []
        ctx.full_suite_gaps = frozenset({"Unit tests"})
        mirror.run_job("ci.yml", wf, "unit", wf["jobs"]["unit"], root, ctx, [], results)
        self.assertEqual([r["status"] for r in results], ["SKIP-test-gap"])
        self.assertFalse(mirror.full_suite_covered(results))
        ctx.full_suite_gaps = frozenset()
        plain: list[dict] = []
        mirror.run_job("ci.yml", wf, "unit", wf["jobs"]["unit"], root, ctx, [], plain)
        self.assertTrue(mirror.full_suite_covered(plain), plain)


class VitestConfigFromTheRepoScript(Fixture):
    def test_related_uses_the_config_test_unit_names_and_full_is_the_npm_script(self):
        affected = _load("affected_tests_plan_cfg", SCRIPT)
        self.write("package.json", json.dumps({
            "name": "f", "devDependencies": {"vitest": "3"},
            "scripts": {"test:unit": "vitest run --config config/vitest.config.js"}}))
        self.write(".github/pr-release-gate-full-suite", "Unit tests\n")
        self.write("src/a.ts", "export const a = 1\n")
        base = self.commit("base")
        self.write("src/a.ts", "export const a = 2\n")
        head = self.commit("one")
        decided = affected.plan(self.repo, base, head)
        self.assertEqual(decided["command"],
                         "npx vitest related --run --config config/vitest.config.js src/a.ts")
        self.assertEqual(affected.full_command(self.repo, "vitest", None), "npm run test:unit")


class IssueFixture(Fixture):
    """End to end: `issue --affected-tests` records the command. A `verify` that re-runs it
    (no published refs given, so the destination is unknown) makes the same selection; a
    work-branch push does not re-run it (UNI-3566)."""

    DECLARATION: str | None = "Unit tests\n"

    def setUp(self):
        super().setUp()
        self.write("package.json", json.dumps({"name": "f", "devDependencies": {"vitest": "3"}}))
        if self.DECLARATION:
            self.write(".github/pr-release-gate-full-suite", self.DECLARATION)
        self.write("src/a.ts", "export const a = 1\n")
        self.commit("base")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "switch", "-qc", "feature")
        state = self.tmp / "state"
        state.mkdir()
        self.queued: list = []
        saved = {n: getattr(gate, n) for n in (
            "STATE_DIR", "KEY_PATH", "ensure_branch_not_reused", "run_under_heavy_lock",
            "provision", "run_ci_mirror", "persist_review_report")}
        saved_env = dict(os.environ)
        cwd = os.getcwd()

        def restore():
            for n, f in saved.items():
                setattr(gate, n, f)
            os.environ.clear()
            os.environ.update(saved_env)
            os.chdir(cwd)
        self.addCleanup(restore)
        gate.STATE_DIR, gate.KEY_PATH = state, state / "attestation.key"
        gate.KEY_PATH.write_bytes(b"test-key")
        gate.ensure_branch_not_reused = lambda *a, **k: None
        gate.run_under_heavy_lock = lambda *a: self.queued.append(a) or 0
        gate.provision = lambda root: None
        gate.persist_review_report = lambda path, head: path
        self.mirror_gaps: list = []

        def fake_mirror(root, head, gaps=(), **_mirror_kwargs):
            self.mirror_gaps.append(list(gaps))
            report = state / f"{head}.json"
            report.write_text(json.dumps({"head_sha": head, "verdict": "PASS", "results": []}))
            import hashlib
            return {"report_path": str(report), "verdict": "PASS", "steps": 0,
                    "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
                    "full_suite": True}
        gate.run_ci_mirror = fake_mirror
        os.environ.update({k: v for k, v in self.env.items() if k.startswith("FAKE_")})
        os.environ["PATH"] = self.env["PATH"]
        os.chdir(self.repo)

    def review(self, changed: str) -> Path:
        head = git(self.repo, "rev-parse", "HEAD")
        base = git(self.repo, "merge-base", "HEAD", "origin/main")
        path = self.tmp / f"review-{head[:8]}.json"
        path.write_text(json.dumps({
            "schema": gate.REVIEW_SCHEMA, "implementation_agent": "claude",
            "reviewer_agent": "codex", "reviewer_session_id": "independent",
            "base_sha": base, "head_sha": head, "verdict": "PASS", "blocking_findings": [],
            "checklist": passing_checklist(changed),
            "coverage": {"reviewed": [changed], "not_reviewed": []},
            "reviewed_at": datetime.now(timezone.utc).isoformat()}))
        return path

    def args(self, review: Path, lock: str | None) -> argparse.Namespace:
        return argparse.Namespace(primary_agent="claude", review_report=str(review), test=[],
                                  expect_branch=None, heavy_lock=lock, lock_timeout=30.0,
                                  affected_tests=True, full_command=None, held_heavy_lock=None)


class IssueThenPrePushVerify(IssueFixture):
    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_one_file_change_issue_and_verify_run_only_related_tests(self):
        self.write("src/a.ts", "export const a = 2\n")
        self.commit("one file")
        self.assertEqual(gate.issue(self.args(self.review("src/a.ts"), self.lock)), 0)
        self.assertEqual(self.queued, [], "an affected plan must not queue on the lock")
        self.assertEqual(self.mirror_gaps, [["Unit tests"]])
        self.assertEqual(gate.verify_receipt(Path(self.repo), rerun_tests=True), 0)
        calls = self.npx_calls()
        self.assertEqual([c["argv"] for c in calls],
                         [["vitest", "related", "--run", "src/a.ts"]] * 2)
        self.assertFalse(any(c["lock_held"] for c in calls))
        self.assertEqual(gate.verify_receipt(Path(self.repo), published=[
            "refs/heads/uni-3566-slug"]), 0)
        self.assertEqual(len(self.npx_calls()), 2, "a work-branch push ran the tests again")

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_workflow_only_change_runs_no_suite_in_issue_or_verify_and_gaps_the_mirror(self):
        # UNI-3681, the RA-8736 shape: a .github/-only change in a declared repo. Before, issue
        # and the pre-push re-run each ran `vitest run` under the heavy lock and the mirror ran
        # the declared job too. Now nothing runs here and the mirror leaves that job to GitHub.
        self.write(".github/workflows/migration-merge-gate.yml", "on: pull_request\n")
        self.commit("workflow only")
        review = self.review(".github/workflows/migration-merge-gate.yml")
        self.assertEqual(gate.issue(self.args(review, self.lock)), 0)
        self.assertEqual(self.queued, [])
        self.assertEqual(self.mirror_gaps, [["Unit tests"]], "the mirror ran the full suite")
        self.assertEqual(gate.verify_receipt(Path(self.repo), rerun_tests=True), 0)
        self.assertEqual(self.npx_calls(), [], "a test suite ran on the Mac")

    def test_affected_tests_without_a_heavy_lock_refuses_before_any_work(self):
        self.write("src/a.ts", "export const a = 2\n")
        self.commit("one file")
        with self.assertRaisesRegex(ValueError, "needs --heavy-lock"):
            gate.issue(self.args(self.review("src/a.ts"), None))
        self.assertEqual(self.npx_calls(), [])
        self.assertEqual(self.mirror_gaps, [])


class UndeclaredIssueThenPrePushVerify(IssueFixture):
    DECLARATION = None

    @unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
    def test_package_json_change_runs_the_full_suite_under_the_lock_in_issue_and_verify(self):
        # Only the full-suite command holds the lock; the issue (and its CI mirror) is not
        # queued as a whole (RestoreAssist lead, 24/11/2026: the mirror left ra-heavy).
        self.write("package.json", json.dumps({"name": "f", "version": "2",
                                               "devDependencies": {"vitest": "3"}}))
        self.commit("config")
        self.assertEqual(gate.issue(self.args(self.review("package.json"), self.lock)), 0)
        self.assertEqual(self.queued, [], "the whole issue must not queue on the lock")
        self.assertEqual(self.mirror_gaps, [[]], "a full plan gaps nothing in the mirror")
        self.assertEqual(gate.verify_receipt(Path(self.repo), rerun_tests=True), 0)
        calls = self.npx_calls()
        self.assertEqual([c["argv"] for c in calls], [["vitest", "run"]] * 2)
        self.assertTrue(all(c["lock_held"] for c in calls), calls)



class DeclaredJobWithOtherGuardsStillRuns(unittest.TestCase):
    """A declared full-suite job that also holds a non-test guard (skills-library's `checks`
    job runs a secret scan too) is run whole in affected mode, never skipped."""

    def test_a_lint_step_in_the_declared_job_still_runs(self):
        marker = Path(tempfile.mkdtemp()) / "guard-ran"
        wf = {"jobs": {"checks": {"runs-on": "ubuntu-latest", "steps": [
            {"name": "Secret scan", "run": f"touch {shlex.quote(str(marker))}"},
            {"name": "Unit tests", "run": "true"}]}}}
        root = git_root(self)
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        ctx.full_suite_gaps = frozenset({"checks"})
        results: list[dict] = []
        mirror.run_job("ci.yml", wf, "checks", wf["jobs"]["checks"], root, ctx, [], results)
        self.assertTrue(marker.exists(), results)
        self.assertNotIn("SKIP-test-gap", [r["status"] for r in results])

    def test_a_matrix_key_naming_a_shard_is_partial_without_the_flag_in_the_step(self):
        job = {"strategy": {"matrix": {"shardIndex": [1, 2]}},
               "steps": [{"name": "Unit", "run": "npm run test:unit"}]}
        self.assertTrue(mirror.sharded_job(job))
        self.assertFalse(mirror.sharded_job({"steps": [{"run": "npm run test:unit"}]}))


@unittest.skipIf(LOCK_TOOL, LOCK_TOOL or "")
class HeldLockIsNotRetaken(Fixture):
    def test_a_full_plan_inside_a_holder_runs_instead_of_waiting_on_its_parent(self):
        self.write("package.json", json.dumps({"name": "f", "devDependencies": {"vitest": "3"}}))
        base = self.commit("base")
        self.write("package.json", json.dumps({"name": "f", "version": "2",
                                               "devDependencies": {"vitest": "3"}}))
        head = self.commit("config")
        argv = [sys.executable, str(SCRIPT), "run", "--root", str(self.repo), "--base", base,
                "--head", head, "--heavy-lock", self.lock, "--lock-timeout", "2"]
        outer = [*LOCK_PROBE[:-1], "10"] if LOCK_PROBE[0].endswith("lockf") else \
            [LOCK_PROBE[0], "-w", "10"]
        done = subprocess.run([*outer, self.lock, *argv], cwd=self.repo, text=True,
                              capture_output=True, timeout=120,
                              env={**self.env, "PR_RELEASE_GATE_HEAVY_LOCK_HELD": self.lock})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("already holds", done.stdout)
        self.assertEqual([c["argv"] for c in self.npx_calls()], [["vitest", "run"]])
        self.assertTrue(self.npx_calls()[0]["lock_held"])

if __name__ == "__main__":
    unittest.main()
