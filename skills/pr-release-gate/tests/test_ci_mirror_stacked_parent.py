"""A branch built on another open pull request can name that parent (UNI-4133).

20/12/2026, RestoreAssist `fix/account-closure` on draft pull request 2902: the mirror set
`github.event.pull_request.changed_files` from the diff against main, 101 files, 78 of them
the parent's, and the repository's own 100-file step refused. GitHub counts a pull request's
files against its base BRANCH, which for a stacked pull request is the parent's.

What these tests hold:

1. With `--parent-pr`, that one value is the child's own count, in the branch run and in the
   run merged with main. Nothing else moves: path filters, base SHA, additions, the review
   range and the merge with main all still come from main.
2. The parent is refused unless it is an open pull request of this repository, from a branch
   of this repository, whose head is an ancestor of HEAD and carries the gate's own receipt.
   An unreadable answer refuses. A branch may not name its own pull request.
3. The parent is read again whenever the receipt is verified, and the child's pull request
   may only be opened against the parent's branch.
4. With no parent, the mirror's arguments, its report and the receipt are as they were.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from test_pr_release_gate import git, isolate_mirror_home, passing_checklist  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "pr_release_gate_stacked_under_test", ROOT / "scripts" / "pr_release_gate.py")
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

os.environ.setdefault("PR_RELEASE_GATE_MIN_FREE_GB", "0")

PARENT_FILES = [f"parent/{n}.txt" for n in range(4)]
CHILD_FILES = ["child/a.txt", "child/b.txt"]
ALL_FILES = sorted(PARENT_FILES + CHILD_FILES)
RECEIPT = "nexus/release-receipt"

# The limit is 3: the child's own 2 files pass it, the 6 counted from main do not.
# The other steps fail if the base, the additions or the diff range leave main.
SCOPE = """name: Scope
on:
  pull_request:
jobs:
  scope:
    runs-on: ubuntu-latest
    steps:
      - name: File limit
        env:
          COUNT: ${{ github.event.pull_request.changed_files }}
        run: test "$COUNT" -le 3
      - name: Additions still come from main
        env:
          ADDED: ${{ github.event.pull_request.additions }}
        run: test "$ADDED" -ge 6
      - name: Base is still main's merge-base
        env:
          BASE: ${{ github.event.pull_request.base.sha }}
        run: test "$(git diff --name-only "$BASE...HEAD" | wc -l | tr -d ' ')" = 6
"""
NO_LIMIT = SCOPE.replace("-le 3", "-le 100")
PARENT_PATHS = """name: Parent paths
on:
  pull_request:
    paths: ["parent/**"]
jobs:
  parent:
    runs-on: ubuntu-latest
    steps:
      - name: Parent files are still checked
        run: test -f parent/0.txt
"""


def commit_files(repo: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


class StackedFixture(unittest.TestCase):
    scope = SCOPE

    def setUp(self):
        isolate_mirror_home(self)
        # The gate refuses a redirected git; a hook that runs this suite may set GIT_*.
        ambient = {k: os.environ.pop(k) for k in list(os.environ)
                   if k.startswith("GIT_") and k not in ("GIT_EDITOR", "GIT_PAGER")}
        self.addCleanup(os.environ.update, ambient)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name).resolve()
        self.origin = tmp / "origin.git"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.repo = tmp / "work"
        git(tmp, "init", "-q", "-b", "main", str(self.repo))
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test")
        # origin is named as GitHub's; git reaches the bare repository through insteadOf.
        git(self.repo, "remote", "add", "origin", "https://github.com/example/widget.git")
        git(self.repo, "config", f"url.{self.origin}.insteadOf", "https://github.com/example/widget.git")

        self.base = commit_files(self.repo, {
            ".github/workflows/scope.yml": self.scope,
            ".github/workflows/parent.yml": PARENT_PATHS, "value.txt": "1\n"}, "base")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "switch", "-qc", "unrelated")
        self.unrelated = commit_files(self.repo, {"elsewhere.txt": "x\n"}, "unrelated")
        git(self.repo, "switch", "-q", "main")
        git(self.repo, "switch", "-qc", "parent")
        self.parent = commit_files(self.repo, {n: "p\n" for n in PARENT_FILES}, "parent")
        git(self.repo, "switch", "-qc", "child")
        self.head = commit_files(self.repo, {n: "c\n" for n in CHILD_FILES}, "child")

        self.state = tmp / "state"
        self.state.mkdir()
        self.review = tmp / "reviewer-report.json"
        self.write_review(ALL_FILES)

        for name, value in {"STATE_DIR": self.state, "KEY_PATH": self.state / "attestation.key",
                            "ensure_branch_not_reused": lambda root, *_: None,
                            "_publication_api": self.api}.items():
            patcher = mock.patch.object(gate, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        gate.KEY_PATH.write_bytes(b"test-key")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)

        self.pull = {"number": 7, "state": "open", "merged": False,
                     "head": {"sha": self.parent, "ref": "parent",
                              "repo": {"full_name": "example/widget"}},
                     "base": {"ref": "main", "repo": {"full_name": "example/widget"}}}
        self.statuses = [self.status()]
        self.child_pulls: list = []
        self.calls: list[str] = []

    def status(self, **changes) -> dict:
        return {"context": RECEIPT, "state": "success", "creator": {"id": 42, "login": "gate"},
                "description": "PASS reviewer=codex review=0123456789ab", **changes}

    def api(self, path, root):
        self.calls.append(path)
        if path == "user":
            return {"id": 42, "login": "gate"}
        if path == "repos/example/widget/pulls/7":
            return self.pull
        if path.startswith("repos/example/widget/pulls?"):
            self.assertIn("head=example:child", path)
            return self.child_pulls
        if path.startswith(f"repos/example/widget/commits/{self.pull['head']['sha']}/statuses"):
            return self.statuses
        raise ValueError(f"could not read publication prerequisite {path}")

    def write_review(self, reviewed: list[str]) -> None:
        self.review.write_text(json.dumps({
            "schema": gate.REVIEW_SCHEMA, "implementation_agent": "claude",
            "reviewer_agent": "codex", "reviewer_session_id": "independent",
            "base_sha": self.base, "head_sha": self.head, "verdict": "PASS",
            "blocking_findings": [], "checklist": passing_checklist(reviewed[0]),
            "coverage": {"reviewed": reviewed, "not_reviewed": []},
            "reviewed_at": datetime.now(timezone.utc).isoformat()}))

    def args(self, parent: int | None) -> argparse.Namespace:
        extra = {} if parent is None else {"parent_pr": parent}
        return argparse.Namespace(primary_agent="claude", review_report=str(self.review),
                                  test=["test -f value.txt"], heavy_lock=None,
                                  expect_branch=None, **extra)

    def issue(self, parent: int | None = 7) -> tuple[int | None, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                return gate.issue(self.args(parent)), out.getvalue()
            except ValueError as exc:
                return None, out.getvalue() + f"\nREFUSED: {exc}"

    def receipt(self) -> dict:
        return json.loads(gate.receipt_path(self.repo).read_text())

    def report(self, mirror: dict) -> dict:
        return json.loads(Path(mirror["report_path"]).read_text())

    def advance_main(self) -> str:
        """main gains five files on the origin after this branch was cut."""
        git(self.repo, "switch", "-q", "main")
        sha = commit_files(self.repo, {f"later/{n}.txt": "m\n" for n in range(5)}, "main moves")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)
        git(self.repo, "switch", "-q", "child")
        return sha


class StackedCountTests(StackedFixture):
    def test_count_is_the_childs_own_when_a_parent_is_stated(self):
        rc, out = self.issue()
        self.assertEqual(rc, 0, out)
        receipt = self.receipt()
        self.assertEqual(receipt["stacked_on"],
                         {"number": 7, "head_sha": self.parent, "head_ref": "parent"})
        report = self.report(receipt["ci_mirror"])
        self.assertEqual(report["pull_request_files"], 2)
        self.assertEqual((report["stacked_parent"], report["stacked_head"]), (self.parent, self.head))
        # The report's own count, base and the receipt's base stay against main.
        self.assertEqual((report["changed_files"], report["base_sha"]), (6, self.base))
        self.assertEqual(receipt["base_sha"], self.base)

    def test_without_the_parent_the_same_branch_is_refused(self):
        rc, out = self.issue(parent=None)
        self.assertIsNone(rc, out)
        self.assertIn("ci-mirror FAILED", out)
        # The advisory rule may still ask GitHub about main's branch protection.
        self.assertEqual([c for c in self.calls if "/pulls" in c], [], "no parent was stated")

    def test_the_run_merged_with_main_counts_the_same_files(self):
        main = self.advance_main()
        rc, out = self.issue()
        self.assertEqual(rc, 0, out)
        merged = self.receipt()["merged_with_main"]
        self.assertEqual((merged["main_sha"], merged["verdict"]), (main, "PASS"))
        report = self.report(merged)
        # Counted to the child's head: to the merge commit it would be 2 plus main's 5.
        self.assertEqual(report["pull_request_files"], 2)
        self.assertEqual((report["changed_files"], report["base_sha"]), (6, main))

    def test_a_workflow_for_the_parents_files_still_runs(self):
        rc, out = self.issue()
        self.assertEqual(rc, 0, out)
        rows = [r for r in self.report(self.receipt()["ci_mirror"])["results"]
                if r["workflow"] == "parent.yml"]
        self.assertEqual([r["status"] for r in rows], ["PASS"])

    def test_the_review_still_covers_the_parents_files(self):
        self.write_review(CHILD_FILES)
        rc, out = self.issue()
        self.assertIsNone(rc, out)
        self.assertIn("parent/0.txt", out)

    def test_the_limit_still_holds_for_the_childs_own_files(self):
        more = {f"child/more{n}.txt": "c\n" for n in range(2)}
        self.head = commit_files(self.repo, more, "child grows to four files")
        self.write_review(sorted([*ALL_FILES, *more]))
        rc, out = self.issue()
        self.assertIsNone(rc, out)
        self.assertIn("ci-mirror FAILED", out)


    def test_the_merged_runs_report_must_name_the_same_parent(self):
        self.advance_main()
        rc, out = self.issue()
        self.assertEqual(rc, 0, out)
        receipt = self.receipt()
        receipt.pop("signature")
        merged = receipt["merged_with_main"]
        for key in ("stacked_parent", "stacked_head"):
            with self.subTest(key):
                stored = gate.store_evidence("ci-mirror", merged["merged_commit"],
                                             json.dumps({**self.report(merged), key: self.base}).encode())
                digest = gate.hashlib.sha256(stored.read_bytes()).hexdigest()
                gate.write_receipt(self.repo, {**receipt, "merged_with_main": {
                    **merged, "report_path": str(stored), "report_sha256": digest}})
                with self.assertRaisesRegex(ValueError, "stacked"), \
                        contextlib.redirect_stdout(io.StringIO()):
                    gate.verify_receipt(self.repo, rerun_tests=False)


class NoParentTests(StackedFixture):
    scope = NO_LIMIT

    def test_nothing_changes_without_a_parent(self):
        main = self.advance_main()
        seen = []
        real = gate.run_ci_mirror

        def spy(*args, **kwargs):
            seen.append(kwargs["mirror_args"])
            return real(*args, **kwargs)
        with mock.patch.object(gate, "run_ci_mirror", spy):
            rc, out = self.issue(parent=None)
        self.assertEqual(rc, 0, out)
        self.assertEqual(seen, [("--head-ref", "child"),
                                ("--base", main, "--pull-request-only", "--head-ref", "child")])
        receipt = self.receipt()
        self.assertNotIn("stacked_on", receipt)
        for mirror in (receipt["ci_mirror"], receipt["merged_with_main"]):
            report = self.report(mirror)
            self.assertEqual(report["changed_files"], 6)
            self.assertFalse({"pull_request_files", "stacked_parent", "stacked_head"} & set(report))
        self.assertEqual(self.calls, [])


class ParentRefusedTests(StackedFixture):
    """Each is refused in the cheap checks: no test command, no mirror, no receipt."""

    def refused(self, *expected: str, number: int = 7) -> None:
        with mock.patch.object(gate, "run_ci_mirror", side_effect=AssertionError("mirror ran")), \
                mock.patch.object(gate, "run_tests", side_effect=AssertionError("tests ran")):
            rc, out = self.issue(number)
        self.assertIsNone(rc, out)
        for text in expected:
            self.assertIn(text, out)
        self.assertFalse(gate.receipt_path(self.repo).exists())

    def test_closed_or_merged_parent(self):
        for state, merged in (("closed", False), ("closed", True), (None, False), ("open", True)):
            with self.subTest(state=state, merged=merged):
                self.pull.update(state=state, merged=merged)
                self.refused("#7", "not open")

    def test_parent_that_is_not_an_ancestor(self):
        self.pull["head"]["sha"] = self.unrelated
        self.refused("not an ancestor")

    def test_parent_head_this_clone_does_not_have(self):
        self.pull["head"]["sha"] = "d" * 40
        self.refused("not an ancestor", "git fetch origin")

    def test_parent_that_is_this_head(self):
        self.pull["head"]["sha"] = self.head
        self.refused("is this branch's own head")

    def test_this_branchs_own_pull_request(self):
        # An earlier receipted head of the same branch would count only the newest commits.
        self.pull["head"]["ref"] = "child"
        self.refused("this branch's own pull request")

    def test_fork_or_other_repository(self):
        for side in ("head", "base"):
            for repo in ({"full_name": "someone/widget"}, None):
                with self.subTest(side=side, repo=repo):
                    before = self.pull[side]["repo"]
                    self.pull[side]["repo"] = repo
                    self.refused("same repository")
                    self.pull[side]["repo"] = before

    def test_parent_without_a_valid_receipt(self):
        bad = {
            "none": [],
            "another context": [self.status(context="ci")],
            "pending": [self.status(state="pending")],
            "failed, with an older success": [self.status(state="failure"), self.status()],
            "another publisher": [self.status(creator={"id": 9, "login": "other"})],
            "unregistered reviewer": [self.status(description="PASS reviewer=me review=0123456789ab")],
            "not a list": {"message": "Not Found"},
        }
        for name, statuses in bad.items():
            with self.subTest(name):
                self.statuses = statuses
                self.refused("receipt")

    def test_unknown_number_or_malformed_answer(self):
        self.refused("could not read", number=8)
        for answer in ([], {}, {**self.pull, "number": 9}, {**self.pull, "head": None},
                       {**self.pull, "head": {**self.pull["head"], "sha": "short"}},
                       {**self.pull, "head": {**self.pull["head"], "ref": ""}}):
            with self.subTest(answer=answer):
                whole, self.pull = self.pull, answer
                # api() reads the parent's SHA from the good answer.
                with mock.patch.object(gate, "_publication_api", lambda path, root: answer):
                    self.refused("#7")
                self.pull = whole

    def test_child_pull_request_already_open_against_another_branch(self):
        self.child_pulls = [{"number": 8, "state": "open", "base": {"ref": "main"}}]
        self.refused("#8", "main", "parent")
        self.child_pulls = {"message": "Not Found"}
        self.refused("could not read")

    def test_child_pull_request_already_open_against_the_parent(self):
        self.child_pulls = [{"number": 8, "state": "open", "base": {"ref": "parent"}}]
        rc, out = self.issue()
        self.assertEqual(rc, 0, out)


class AfterIssueTests(StackedFixture):
    def setUp(self):
        super().setUp()
        rc, out = self.issue()
        self.assertEqual(rc, 0, out)

    def verify(self) -> int:
        with contextlib.redirect_stdout(io.StringIO()):
            return gate.verify_receipt(self.repo, rerun_tests=False)

    def test_verify_reads_the_parent_again(self):
        self.assertEqual(self.verify(), 0)
        self.pull["state"] = "closed"
        with self.assertRaisesRegex(ValueError, "not open"):
            self.verify()

    def test_parent_that_moved_refuses(self):
        # Its new head is an ancestor of nothing here, or is here and is not the one counted.
        self.pull["head"]["sha"] = git(self.repo, "commit-tree", f"{self.parent}^{{tree}}",
                                       "-p", self.parent, "-m", "moved")
        with self.assertRaisesRegex(ValueError, "not an ancestor"):
            self.verify()
        receipt = self.receipt()
        receipt.pop("signature")
        receipt["stacked_on"]["head_sha"] = self.base
        gate.write_receipt(self.repo, receipt)
        self.pull["head"]["sha"] = self.parent
        with self.assertRaisesRegex(ValueError, "re-issue"):
            self.verify()

    def test_receipt_and_mirror_report_must_name_the_same_parent(self):
        receipt = self.receipt()
        receipt.pop("signature")
        stacked = receipt.pop("stacked_on")
        gate.write_receipt(self.repo, receipt)
        with self.assertRaisesRegex(ValueError, "stacked"):
            self.verify()
        receipt.pop("signature")
        receipt["stacked_on"] = stacked
        report = self.report(receipt["ci_mirror"])
        for key in ("stacked_parent", "stacked_head"):
            with self.subTest(key):
                stored = gate.store_evidence("ci-mirror", self.head,
                                             json.dumps({**report, key: self.base}).encode())
                digest = gate.hashlib.sha256(stored.read_bytes()).hexdigest()
                gate.write_receipt(self.repo, {**receipt, "ci_mirror": {
                    **receipt["ci_mirror"], "report_path": str(stored), "report_sha256": digest}})
                with self.assertRaisesRegex(ValueError, "stacked"):
                    self.verify()

    def test_pr_create_only_against_the_parents_branch(self):
        ran = []
        real = subprocess.run

        def run(argv, *args, **kwargs):
            if argv[:3] == ["gh", "pr", "create"]:
                ran.append(argv)
                return subprocess.CompletedProcess(argv, 0, "", "")
            return real(argv, *args, **kwargs)
        for base, expected in (("main", 2), ("parent", 0)):
            err = io.StringIO()
            with mock.patch.object(gate, "publish_if_required", lambda *a, **k: 0), \
                    mock.patch.object(gate, "head_github_problems", lambda *a, **k: []), \
                    mock.patch.object(gate.subprocess, "run", run), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = gate.pr_create(argparse.Namespace(
                    repo_path=str(self.repo), base=base, title="t", body_file="b"))
            self.assertEqual(rc, expected, err.getvalue())
        self.assertIn("parent", [a[a.index("--base") + 1] for a in ran])
        self.assertEqual(len(ran), 1, "a pull request was opened against main")

    def test_typed_gh_pr_create_is_sent_to_pr_create(self):
        err = io.StringIO()
        with mock.patch.object(gate, "publish_if_required", side_effect=AssertionError("published")), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = gate._hook_command("gh pr create --draft --base parent --title t --body b",
                                    "Bash", str(self.repo))
        self.assertEqual(rc, 2)
        self.assertIn("pr-create", err.getvalue())

    def test_update_branch_cannot_carry_a_stacked_receipt(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = gate.resign_after_update(argparse.Namespace(repo_path=str(self.repo)))
        self.assertEqual(rc, 2)
        self.assertIn("stacked", err.getvalue())


class CommandLineTests(StackedFixture):
    def test_the_heavy_lock_rerun_keeps_the_parent(self):
        args = self.args(7)
        args.heavy_lock = "/tmp/x.lock"
        command = gate.issue_command(args)
        self.assertEqual(command[command.index("--parent-pr") + 1], "7")
        args.parent_pr = None
        self.assertNotIn("--parent-pr", gate.issue_command(args))

    def test_issue_and_preflight_take_a_positive_number_only(self):
        for action in ("issue", "preflight"):
            for value in ("0", "-7", "main"):
                with self.subTest(action=action, value=value):
                    proc = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / "pr_release_gate.py"), action,
                         "--primary-agent", "claude", "--review-report", "x", f"--parent-pr={value}"],
                        capture_output=True, text=True)
                    self.assertEqual(proc.returncode, 2)
                    self.assertIn("--parent-pr", proc.stderr)
                    self.assertNotIn("unrecognized", proc.stderr)

    def test_the_mirror_refuses_a_parent_it_cannot_place(self):
        mirror = ROOT / "scripts" / "ci_mirror.py"
        for parent, head in ((self.unrelated, self.head), (self.head, self.head),
                             (self.parent, self.unrelated), (self.parent, None), (None, self.head),
                             ("parent", self.head)):
            with self.subTest(parent=parent, head=head):
                out = self.state / "mirror.json"
                argv = [sys.executable, str(mirror), "--repo", str(self.repo), "--json", str(out)]
                argv += ["--stacked-parent", parent] if parent else []
                argv += ["--stacked-head", head] if head else []
                proc = subprocess.run(argv, capture_output=True, text=True,
                                      env={**os.environ, "CI_MIRROR_EXEC_MIN_FREE_GB": "0"})
                self.assertNotEqual(proc.returncode, 0)
                self.assertNotIn("unrecognized", proc.stderr)
                report = json.loads(out.read_text())
                self.assertEqual(report["verdict"], "CRASH")
                self.assertIn("stacked", report["results"][0]["detail"])


if __name__ == "__main__":
    unittest.main()
