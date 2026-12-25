"""release_precheck.py catches five release mistakes in seconds, before the step (UNI-3868).

Each test replays one real mistake from 10-11/12/2026 against temp git repos (a local bare repo
is origin: no network), and the matching correct form must come back READY. The gate is the real
pr_release_gate.py, called not copied; only its receipt, GitHub and ssh calls are stubbed.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
spec = importlib.util.spec_from_file_location("release_precheck_under_test", ROOT / "scripts" / "release_precheck.py")
pre = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(pre)
gate = pre.load(ROOT / "scripts" / "pr_release_gate.py", "gate_for_precheck_tests")

WT = "/Volumes/Mini Mini 2T Storage/worktrees/x"
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t"}


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, env=ENV, check=True, capture_output=True)


def commit(repo, name, text="x\n"):
    path = Path(repo, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    sh(repo, "git", "add", name)
    sh(repo, "git", "commit", "-qm", name)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.state = self.tmp / "state"
        self.state.mkdir()
        origin = self.tmp / "skills-library.git"
        sh(self.tmp, "git", "init", "-q", "--bare", "-b", "main", str(origin))
        self.repo = self.tmp / "work"
        sh(self.tmp, "git", "clone", "-q", str(origin), str(self.repo))
        sh(self.repo, "git", "checkout", "-q", "-b", "main")
        commit(self.repo, "README.md")
        sh(self.repo, "git", "push", "-q", "-u", "origin", "main")
        for patch in (mock.patch.object(gate, "STATE_DIR", self.state),
                      mock.patch.object(gate, "remote_gate_hosts", lambda: {"mini"})):
            patch.start()
            self.addCleanup(patch.stop)

    def branch(self, name):
        sh(self.repo, "git", "checkout", "-q", "-b", name)

    def problems(self, result):
        return [p for p in result[0]]


class CommandShapeTests(Base):
    def decide(self, command):
        return pre.check_command(gate, self.repo, command)

    def test_pipe_inside_ssh_is_a_problem(self):
        problems, unknown = self.decide(f"ssh mini 'git -C \"{WT}\" push -u origin b 2>&1 | tail -8'")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("command-shape", problems[0])
        self.assertIn("FIX:", problems[0])
        self.assertIn("no pipes", problems[0])

    def test_pipe_after_ssh_is_a_problem(self):
        problems, _ = self.decide(f"ssh mini 'git -C \"{WT}\" push origin b' 2>&1 | grep -v MC-LANE")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("command-shape", problems[0])

    def test_plain_ssh_push_is_ready(self):
        self.assertEqual(self.decide(f"ssh mini 'git -C \"{WT}\" push origin b'"), ([], []))

    def test_ssh_pr_create_names_pr_create(self):
        problems, _ = self.decide(f"ssh mini 'cd {WT} && gh pr create --draft --title t'")
        problems2, _ = self.decide(f"ssh mini 'gh pr create --draft --title t'")
        for found in (problems, problems2):
            self.assertEqual(len(found), 1, found)
        self.assertIn("pr_release_gate.py", problems2[0])
        self.assertIn("pr-create --repo-path", problems2[0])
        self.assertIn("--body-file", problems2[0])

    def test_plain_local_push_is_ready(self):
        self.branch("b")
        self.assertEqual(self.decide(f"git -C {self.repo} push origin b"), ([], []))

    def test_force_push_is_a_problem(self):
        self.branch("b")
        problems, _ = self.decide(f"git -C {self.repo} push --force origin b")
        self.assertEqual(len(problems), 1)

    def test_human_override_does_not_hide_a_problem(self):
        with mock.patch.dict(os.environ, {"PR_RELEASE_GATE_HUMAN_OVERRIDE": "1"}):
            problems, _ = self.decide(f"ssh mini 'git -C \"{WT}\" push origin b 2>&1 | tail -8'")
            self.assertEqual(os.environ["PR_RELEASE_GATE_HUMAN_OVERRIDE"], "1")
        self.assertEqual(len(problems), 1)

    def test_gate_is_restored_afterwards(self):
        before = (gate.verify_receipt, gate.record_block, gate.ssh_delegated_hook)
        self.decide(f"ssh mini 'git -C \"{WT}\" push origin b'")
        self.assertEqual((gate.verify_receipt, gate.record_block, gate.ssh_delegated_hook), before)


class HeavyLockTests(Base):
    def run_check(self, flags):
        return pre.check_heavy_lock(gate, self.repo, flags)

    # L27: `issue` derives the lock from origin, so typing none is ready; typing a DIFFERENT
    # file is the mistake (on 20/12 CARSI receipts ran on three spellings and excluded nobody).
    def test_affected_tests_without_a_typed_lock_is_ready(self):
        self.assertEqual(self.run_check("--primary-agent claude --affected-tests"), ([], []))

    def test_a_typed_lock_that_is_not_the_owner_is_a_problem_naming_the_owner(self):
        owner = gate.heavy_lock_for(self.repo)
        self.assertEqual(owner, self.state / "heavy" / "skills-library.lock")
        for flags in ("--affected-tests --heavy-lock /tmp/x.lock", "--affected-tests --heavy-lock=/tmp/x.lock"):
            problems, unknown = self.run_check(flags)
            self.assertEqual((len(problems), unknown), (1, []), flags)
            self.assertIn(str(owner), problems[0])
            self.assertIn("drop --heavy-lock", problems[0])

    def test_the_typed_owner_path_is_ready(self):
        owner = gate.heavy_lock_for(self.repo)
        self.assertEqual(self.run_check(f"--affected-tests --heavy-lock '{owner}'"), ([], []))

    def test_without_affected_tests_is_ready(self):
        self.assertEqual(self.run_check("--test 'npm test'"), ([], []))


class ManifestTests(Base):
    def setUp(self):
        super().setUp()
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts" / "run-estate-checks.py").write_text(
            (REPO_ROOT / "scripts" / "run-estate-checks.py").read_text())
        (self.repo / "scripts" / "test-manifest.txt").write_text("run  tests/test_old.py\n")
        commit(self.repo, "tests/test_old.py")
        sh(self.repo, "git", "add", "scripts")
        sh(self.repo, "git", "commit", "-qm", "manifest")
        sh(self.repo, "git", "push", "-q", "origin", "main")
        self.branch("b")
        commit(self.repo, "skills/x/tests/test_new.py")

    def test_new_suite_with_no_line_is_a_problem_with_the_exact_line(self):
        problems, unknown = pre.check_manifest(self.repo)
        self.assertEqual((len(problems), unknown), (1, []), problems)
        self.assertIn("run  skills/x/tests/test_new.py", problems[0])

    def test_run_or_skip_line_is_ready(self):
        manifest = self.repo / "scripts" / "test-manifest.txt"
        for line in ("run  skills/x/tests/test_new.py\n", "skip  skills/x/tests/test_new.py  # why\n"):
            manifest.write_text("run  tests/test_old.py\n" + line)
            self.assertEqual(pre.check_manifest(self.repo), ([], []), line)

    def test_uncommitted_new_suite_is_seen(self):
        Path(self.repo, "tests", "test_loose.py").write_text("x\n")
        self.assertEqual(len(pre.check_manifest(self.repo)[0]), 2)

    def test_non_suite_file_is_not_flagged(self):
        commit(self.repo, "skills/x/notes.md")
        self.assertEqual(len(pre.check_manifest(self.repo)[0]), 1)

    def test_repo_without_manifest_is_not_checked(self):
        self.assertEqual(pre.check_manifest(self.tmp), ([], []))


class ReceiptTests(Base):
    def test_missing_worktree_is_a_problem(self):
        problems, _ = pre.check_receipt(gate, self.tmp / "nope", "pr-create")
        self.assertIn("does not exist on this machine", problems[0])

    def test_no_receipt_is_a_problem_and_nothing_is_written(self):
        self.branch("b")
        commit(self.repo, "a.txt")
        with mock.patch.object(gate, "ensure_branch_not_reused", lambda *a, **k: None):
            problems, unknown = pre.check_receipt(gate, self.repo, "pr-create")
        self.assertEqual((len(problems), unknown), (1, []), problems)
        self.assertIn("missing exact-SHA PR release receipt", problems[0])
        self.assertIn("issue", problems[0])
        self.assertEqual(list(self.state.iterdir()), [])

    def test_valid_receipt_is_ready(self):
        calls = []
        with mock.patch.object(gate, "verify_receipt", lambda root, **k: calls.append(k) or 0):
            self.assertEqual(pre.check_receipt(gate, self.repo, "publish"), ([], []))
        self.assertEqual(calls, [{"rerun_tests": False}])


class FakeGh(Base):
    """GitHub's PR list is replaced at the subprocess boundary, so the gate's own parsing of
    `gh pr list` output runs unchanged. Every other command (git) still runs for real."""
    def setUp(self):
        super().setUp()
        self.gh_answers: dict[str, tuple[int, str]] = {}
        self.gh_asked: list[str] = []
        real = subprocess.run

        def fake(args, *a, **k):
            if isinstance(args, (list, tuple)) and list(args[:3]) == ["gh", "pr", "list"]:
                branch = args[list(args).index("--head") + 1]
                self.gh_asked.append(branch)
                code, out = self.gh_answers.get(branch, (0, "[]"))
                if code is None:  # gh is not installed on this machine
                    raise FileNotFoundError(2, "No such file or directory", "gh")
                return subprocess.CompletedProcess(args, code, out, "gh: HTTP 502" if code else "")
            return real(args, *a, **k)

        patch = mock.patch.object(subprocess, "run", fake)
        patch.start()
        self.addCleanup(patch.stop)

    def origin_branch(self, name):
        sh(self.repo, "git", "branch", name, "main")
        sh(self.repo, "git", "push", "-q", "origin", name)

    def cli(self, *argv):
        out, original = io.StringIO(), pre.load
        with contextlib.redirect_stdout(out), mock.patch.object(
                pre, "load", lambda path, name: gate if path.name == "pr_release_gate.py" else original(path, name)):
            code = pre.main(["--repo-path", str(self.repo), *argv])
        return code, out.getvalue()


CLOSED = '[{"number": 301, "state": "CLOSED", "mergedAt": null}]'
MERGED = '[{"number": 288, "state": "MERGED", "mergedAt": "2026-12-01T00:00:00Z"}]'


class RetiredBranchTests(FakeGh):
    """UNI-3946: an origin branch a CLOSED or MERGED PR already used is retired. The gate refuses
    every push to it (ensure_branch_not_reused), so it is not live work and the precheck must not
    tell the agent to take it over. Observed 13/12/2026: UNI-3584's re-cut was refused by the gate
    for reusing the branch of #301 (CLOSED) and by the precheck for not reusing it."""

    def setUp(self):
        super().setUp()
        self.origin_branch("uni-3584-permission-bench")
        self.branch("uni-3584-permission-bench-r2")

    def test_closed_or_merged_pr_branch_is_a_note_not_duplicate_work(self):
        for answer, label in ((CLOSED, "#301 CLOSED"), (MERGED, "#288 MERGED")):
            with self.subTest(label):
                self.gh_answers["uni-3584-permission-bench"] = (0, answer)
                self.gh_asked.clear()
                code, out = self.cli("--action", "push", "--ticket", "UNI-3584")
                self.assertEqual(code, 0, out)
                self.assertNotIn("RELEASE_PRECHECK_PROBLEM", out)
                notes = [line for line in out.splitlines() if line.startswith("RELEASE_PRECHECK_NOTE ")]
                self.assertEqual(len(notes), 1, out)
                self.assertIn("uni-3584-permission-bench", notes[0])
                self.assertIn(label, notes[0])
                self.assertNotIn("take over", notes[0])
                self.assertEqual(out.strip().splitlines()[-1], "RELEASE_PRECHECK_READY")
                self.assertEqual(self.gh_asked, ["uni-3584-permission-bench"])

    def test_open_pr_branch_is_still_duplicate_work(self):
        for answer in ('[{"number": 302, "state": "OPEN", "mergedAt": null}]',
                       '[{"number": 302, "state": "OPEN", "mergedAt": null}, '
                       '{"number": 301, "state": "CLOSED", "mergedAt": null}]'):
            with self.subTest(answer):
                self.gh_answers["uni-3584-permission-bench"] = (0, answer)
                code, out = self.cli("--action", "push", "--ticket", "UNI-3584")
                self.assertEqual(code, 1, out)
                self.assertIn("RELEASE_PRECHECK_PROBLEM duplicate-work: ", out)
                self.assertIn("origin branch uni-3584-permission-bench", out)
                self.assertNotIn("READY", out)

    def test_branch_with_no_pr_is_still_duplicate_work(self):
        self.gh_answers["uni-3584-permission-bench"] = (0, "[]")
        code, out = self.cli("--action", "push", "--ticket", "UNI-3584")
        self.assertEqual(code, 1, out)
        self.assertIn("RELEASE_PRECHECK_PROBLEM duplicate-work: ", out)
        self.assertNotIn("READY", out)

    def test_pr_lookup_failure_fails_closed_as_duplicate_work(self):
        for answer in ((1, ""), (None, ""), (0, "not json"), (0, '{"state": "CLOSED"}'),
                       (0, '[{"number": 1, "state": "DRAFT"}]')):
            with self.subTest(answer):
                self.gh_answers["uni-3584-permission-bench"] = answer
                code, out = self.cli("--action", "push", "--ticket", "UNI-3584")
                self.assertEqual(code, 1, out)
                self.assertIn("RELEASE_PRECHECK_PROBLEM duplicate-work: ", out)
                self.assertIn("could not be read", out)
                self.assertNotIn("RELEASE_PRECHECK_NOTE", out)
                self.assertNotIn("READY", out)

    def test_gate_still_refuses_the_retired_branch(self):
        """The same answer that makes the precheck call the branch retired makes the gate
        refuse a push from it: one rule, read from one place."""
        self.gh_answers["uni-3584-permission-bench"] = (0, CLOSED)
        sh(self.repo, "git", "checkout", "-q", "uni-3584-permission-bench")
        with self.assertRaisesRegex(ValueError, r"#301 CLOSED.*push from a new branch"):
            gate.ensure_branch_not_reused(self.repo)


class DuplicateWorkTests(FakeGh):
    def test_other_worktree_with_ticket_is_a_problem(self):
        other = self.tmp / "other"
        sh(self.repo, "git", "worktree", "add", "-q", "-b", "uni-3859-fix", str(other), "main")
        self.branch("uni-3868-precheck")
        problems, unknown, notes = pre.check_duplicates(gate, self.repo, "UNI-3859")
        self.assertEqual((len(problems), unknown, notes), (1, [], []), problems)
        self.assertIn(str(other), problems[0])
        self.assertIn("never start a second branch", problems[0])

    def test_remote_branch_with_ticket_is_a_problem(self):
        self.branch("uni-3859-remote")
        commit(self.repo, "a.txt")
        sh(self.repo, "git", "push", "-q", "origin", "uni-3859-remote")
        sh(self.repo, "git", "checkout", "-q", "main")
        self.branch("uni-3868-x")
        problems, _, _ = pre.check_duplicates(gate, self.repo, "uni-3859")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("origin branch uni-3859-remote", problems[0])
        self.assertEqual(self.gh_asked, ["uni-3859-remote"])

    def test_only_the_current_branch_is_ready(self):
        self.branch("uni-3859-mine")
        commit(self.repo, "a.txt")
        sh(self.repo, "git", "push", "-q", "origin", "uni-3859-mine")
        self.assertEqual(pre.check_duplicates(gate, self.repo, "UNI-3859"), ([], [], []))
        self.assertEqual(self.gh_asked, [])

    def test_longer_number_is_not_a_match(self):
        sh(self.repo, "git", "branch", "uni-38590-other")
        sh(self.repo, "git", "push", "-q", "origin", "uni-38590-other")
        self.branch("uni-3859-mine")
        self.assertEqual(pre.check_duplicates(gate, self.repo, "UNI-3859"), ([], [], []))

    def test_unreadable_origin_is_unknown_not_ready(self):
        sh(self.repo, "git", "remote", "set-url", "origin", str(self.tmp / "missing.git"))
        problems, unknown, notes = pre.check_duplicates(gate, self.repo, "UNI-3859")
        self.assertEqual((problems, len(unknown), notes), ([], 1, []))


class CommandLineTests(Base):
    def cli(self, *argv):
        out, original = io.StringIO(), pre.load
        with contextlib.redirect_stdout(out), mock.patch.object(
                pre, "load", lambda path, name: gate if path.name == "pr_release_gate.py" else original(path, name)):
            code = pre.main(["--repo-path", str(self.repo), *argv])
        return code, out.getvalue()

    def test_ready_exits_zero(self):
        code, out = self.cli("--action", "issue", "--issue-args", "--test x --affected-tests")
        self.assertEqual((code, out.strip()), (0, "RELEASE_PRECHECK_READY"))

    def test_problem_exits_one_with_one_line_each(self):
        code, out = self.cli("--action", "issue", "--issue-args", "--affected-tests --heavy-lock /tmp/l")
        self.assertEqual(code, 1)
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertTrue(out.startswith("RELEASE_PRECHECK_PROBLEM heavy-lock: "))
        self.assertIn(" FIX: ", out)

    def test_unknown_exits_two_never_ready(self):
        sh(self.repo, "git", "remote", "set-url", "origin", str(self.tmp / "missing.git"))
        code, out = self.cli("--action", "push", "--ticket", "UNI-1")
        self.assertEqual(code, 2)
        self.assertNotIn("READY", out)

    def test_missing_repo_is_not_ready(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = pre.main(["--repo-path", str(self.tmp / "nope"), "--action", "push"])
        self.assertEqual(code, 2)
        self.assertNotIn("READY", out.getvalue())


if __name__ == "__main__":
    unittest.main()
