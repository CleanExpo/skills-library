"""`gh pr update-branch` and the receipt that follows GitHub's merge commit.

12/11/2026: RestoreAssist#2543 had every check green and a release receipt, but GitHub
showed it BEHIND main and the repository requires branches to be up to date. The gate
refused `gh pr update-branch` outright ("gh pr action must be a literal recognised
subcommand"), and the receipt was bound to the old commit, so a green, reviewed PR could not
be brought up to date without leaving the gate.

The supported path these tests pin down:
  1. `gh pr update-branch` is a GATED action: one plain command, merge mode only, the
     local HEAD must hold a valid receipt, and that receipted head must be the PR head.
  2. `pr_release_gate.py resign-after-update --repo-path <worktree>` carries the receipt
     to GitHub's merge commit only when the PR's own diff against main is byte-identical
     (git patch-id --verbatim) and GitHub's checks on the new head are green. Anything
     else needs a fresh independent review.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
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
GATE = ROOT / "scripts" / "pr_release_gate.py"
OLD_REFUSAL = "gh pr action must be a literal recognised subcommand"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = load("pr_release_gate_update_branch", GATE)
shared = load("pr_release_gate_shared_tests", ROOT / "tests" / "test_pr_release_gate.py")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, text=True,
                          capture_output=True).stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


BASE_APP = "def main():\n    return 1\n\n\nVALUE = 0\n"
PR_APP = BASE_APP.replace("return 1", "return 2")

GREEN = {"total_count": 1, "check_runs": [{
    "id": 1, "name": "ci", "status": "completed", "conclusion": "success",
    "app": {"slug": "github-actions"}}]}
RED = {"total_count": 1, "check_runs": [{
    "id": 1, "name": "ci", "status": "completed", "conclusion": "failure",
    "app": {"slug": "github-actions"}}]}


def redirects_git(name: str) -> bool:
    return (name.startswith("GIT_") and name not in ("GIT_EDITOR", "GIT_PAGER")) \
        or name in ("GH_HOST", "GH_REPO")


class Fixture:
    """A bare 'GitHub' repository, a working clone on a receipted feature branch, and a
    second clone standing in for GitHub's own update-branch merge.

    origin's configured URL is a github.com URL (the gate only accepts those); a local
    `url.<bare>.insteadOf` makes git fetch and push reach the bare repository, which is
    exactly the rewrite `config --get remote.origin.url` does not apply.
    """

    URL = "https://github.com/example/widget.git"

    def __init__(self, test: unittest.TestCase):
        # With GIT_DIR set, every git command here acts on the caller's repository. On 30/11/2026
        # that rewrote a real clone's origin address and branches. A file that imports this
        # fixture takes setUpModule and tearDownModule with it.
        redirected = sorted(filter(redirects_git, os.environ))
        if redirected:
            raise RuntimeError("git is redirected by " + ", ".join(redirected))
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.state = base / "state"
        self.state.mkdir()
        self.bare = base / "origin.git"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.work = self._clone(base / "work")
        (self.work / "app.py").write_text(BASE_APP)
        (self.work / "other.txt").write_text("one\n")
        commit(self.work, "base")
        git(self.work, "push", "-q", "origin", "main")
        git(self.work, "switch", "-qc", "feature")
        (self.work / "app.py").write_text(PR_APP)
        self.old_head = commit(self.work, "change")
        git(self.work, "push", "-q", "-u", "origin", "feature")
        self.old_base = git(self.work, "merge-base", "HEAD", "origin/main")
        self.github = self._clone(base / "github")
        self.prev = (gate.STATE_DIR, gate.KEY_PATH)
        gate.STATE_DIR, gate.KEY_PATH = self.state, self.state / "attestation.key"
        gate.KEY_PATH.write_bytes(b"test-key")
        test.addCleanup(self._restore)
        self.receipt_for(self.old_head, self.old_base)

    def _restore(self):
        gate.STATE_DIR, gate.KEY_PATH = self.prev

    def _clone(self, path: Path) -> Path:
        git(path.parent, "clone", "-q", str(self.bare), str(path))
        git(path, "config", "user.email", "test@example.com")
        git(path, "config", "user.name", "Test")
        git(path, "remote", "set-url", "origin", self.URL)
        git(path, "config", f"url.{self.bare}.insteadOf", self.URL)
        return path

    def receipt_for(self, head: str, base: str) -> dict:
        """A receipt exactly as `issue` writes one, without running the suite or mirror."""
        review = {
            "schema": gate.REVIEW_SCHEMA, "implementation_agent": "claude",
            "reviewer_agent": "codex", "reviewer_session_id": "independent",
            "base_sha": base, "head_sha": head, "verdict": "PASS", "blocking_findings": [],
            "checklist": shared.passing_checklist("app.py"),
            "coverage": {"reviewed": ["app.py"], "not_reviewed": []},
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
        }
        review_path = self.state / f"review-{head}.json"
        review_path.write_text(json.dumps(review))
        mirror_path = self.state / f"mirror-{head}.json"
        mirror_path.write_text(json.dumps({"head_sha": head, "verdict": "PASS"}))
        root = Path(git(self.work, "rev-parse", "--show-toplevel")).resolve()
        receipt = {
            "schema": gate.SCHEMA, "root": str(root), "head_sha": head, "base_sha": base,
            "primary_agent": "claude", "reviewer_agent": "codex",
            "reviewer_session_id": "independent", "review_report_path": str(review_path),
            "review_report_sha256": hashlib.sha256(review_path.read_bytes()).hexdigest(),
            "tests": [{"command": "test -d .", "exit_code": 0}],
            "ci_mirror": {"report_path": str(mirror_path), "verdict": "PASS",
                          "report_sha256": hashlib.sha256(mirror_path.read_bytes()).hexdigest()},
            "issued_at": datetime.now(timezone.utc).isoformat(),
        }
        receipt["signature"] = gate.sign(receipt)
        gate.receipt_path(self.work).write_text(json.dumps(receipt, indent=2) + "\n")
        return receipt

    def advance_main(self, path: str = "other.txt", text: str = "one\ntwo\n") -> str:
        git(self.github, "fetch", "-q", "origin")
        git(self.github, "switch", "-q", "main")
        git(self.github, "reset", "-q", "--hard", "origin/main")
        (self.github / path).write_text(text)
        tip = commit(self.github, "unrelated work on main")
        git(self.github, "push", "-q", "origin", "main")
        return tip

    def github_update_branch(self, tamper: str | None = None) -> str:
        """What GitHub's update-branch does: merge main into the PR branch, first parent the
        PR head. `tamper` rewrites app.py inside the merge (an evil or conflicted merge)."""
        git(self.github, "fetch", "-q", "origin")
        git(self.github, "switch", "-q", "-C", "feature", "origin/feature")
        git(self.github, "merge", "-q", "--no-ff", "--no-edit", "origin/main")
        if tamper is not None:
            (self.github / "app.py").write_text(tamper)
            git(self.github, "add", "app.py")
            git(self.github, "commit", "-q", "--amend", "--no-edit")
        git(self.github, "push", "-q", "origin", "feature")
        return git(self.github, "rev-parse", "HEAD")

    def push_plain_commit(self) -> str:
        git(self.github, "fetch", "-q", "origin")
        git(self.github, "switch", "-q", "-C", "feature", "origin/feature")
        (self.github / "extra.txt").write_text("unreviewed\n")
        head = commit(self.github, "unreviewed commit")
        git(self.github, "push", "-q", "origin", "feature")
        return head

    def feature_commit(self, path: str, text: str) -> str:
        """A commit of the PR branch's own, pushed straight to GitHub (no review)."""
        git(self.github, "fetch", "-q", "origin")
        git(self.github, "switch", "-q", "-C", "feature", "origin/feature")
        (self.github / path).write_text(text)
        head = commit(self.github, f"own commit {path}")
        git(self.github, "push", "-q", "origin", "feature")
        return head

    def merge_side_branch(self, path: str, text: str) -> str:
        """Merge a branch that is NOT main into the PR branch: two parents, like an update."""
        git(self.github, "fetch", "-q", "origin")
        git(self.github, "switch", "-q", "-C", "side", "origin/main")
        (self.github / path).write_text(text)
        commit(self.github, f"side {path}")
        git(self.github, "switch", "-q", "-C", "feature", "origin/feature")
        git(self.github, "merge", "-q", "--no-ff", "--no-edit", "side")
        git(self.github, "push", "-q", "origin", "feature")
        return git(self.github, "rev-parse", "HEAD")

    def remote_head(self, branch: str) -> str:
        return git(self.bare, "rev-parse", f"refs/heads/{branch}")


@contextlib.contextmanager
def github(fx: Fixture, checks: dict, published: list):
    """Stand in for the three GitHub reads and the status post; everything git does is real."""
    saved = (gate._publication_api, gate._gh_api, gate.publish_if_required, gate.pr_head_oid)

    def publication_api(path, root):
        if "/branches/" in path:
            branch = path.rsplit("/branches/", 1)[1]
            return {"commit": {"sha": fx.remote_head(branch)}}
        raise AssertionError(f"unexpected publication read {path}")

    def gh_api(path, cwd):
        if "/check-runs" in path:
            return checks
        if "/actions/jobs/" in path:
            return {"steps": [{"name": "test"}], "runner_name": "runner-1"}
        raise AssertionError(f"unexpected api read {path}")

    gate._publication_api = publication_api
    gate._gh_api = gh_api
    gate.publish_if_required = lambda root: published.append(Path(root)) or 0
    gate.pr_head_oid = lambda selector, cwd: fx.remote_head("feature")
    try:
        yield
    finally:
        (gate._publication_api, gate._gh_api, gate.publish_if_required, gate.pr_head_oid) = saved


def run_hook(command: str, cwd: Path) -> tuple[int, str]:
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command, "cwd": str(cwd)}})
    err = io.StringIO()
    old_cwd, old_stdin = os.getcwd(), sys.stdin
    sys.stdin = io.StringIO(payload)
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = gate._hook()
    finally:
        sys.stdin = old_stdin
        os.chdir(old_cwd)
    return rc, err.getvalue()


def resign(fx: Fixture) -> tuple[int, str]:
    err = io.StringIO()
    old_cwd = os.getcwd()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = gate.resign_after_update(argparse.Namespace(repo_path=str(fx.work)))
    finally:
        os.chdir(old_cwd)
    return rc, err.getvalue()


_AMBIENT: dict[str, str] = {}
_SAVED: dict[str, object] = {}


def setUpModule() -> None:
    # The pre-push hook runs this suite with GIT_EXEC_PATH, GIT_DIR and friends set. Those
    # belong to the harness, and publication correctly refuses them, so clear them here as
    # test_publish.py and test_attest.py do. Restored after the module.
    for k in list(os.environ):
        if redirects_git(k):
            _AMBIENT[k] = os.environ.pop(k)
    # Main's branch-reuse check (inside verify_receipt since 13/11/2026) asks GitHub whether a
    # closed or merged PR used this branch name. The fixture's remote is a local bare repository
    # whose PR is open, so the answer is "no prior PR". Stubbed for the whole module because
    # several tests call verify_receipt after the github() stand-in has closed, and only where
    # the gate has the check, so the suite runs on either side of that change.
    if hasattr(gate, "ensure_branch_not_reused"):
        _SAVED["ensure_branch_not_reused"] = gate.ensure_branch_not_reused
        gate.ensure_branch_not_reused = lambda root, *_: None


def tearDownModule() -> None:
    os.environ.update(_AMBIENT)
    for name, value in _SAVED.items():
        setattr(gate, name, value)


class FixtureIsolationTests(unittest.TestCase):
    def test_it_refuses_to_start_while_git_is_redirected(self):
        """Another file that imports Fixture without this file's setUpModule, under a git hook."""
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_EXEC_PATH", "GH_REPO"):
            with self.subTest(name), mock.patch.dict(os.environ, {name: "/nonexistent"}):
                with self.assertRaisesRegex(RuntimeError, name):
                    Fixture(self)


class UpdateBranchHookTests(unittest.TestCase):
    def test_old_refusal_is_gone_for_a_plain_update_branch(self):
        """The defect itself. Before: refused as an unknown action, receipt or not."""
        with tempfile.TemporaryDirectory() as outside:
            proc = subprocess.run(
                [sys.executable, str(GATE), "hook"], text=True, capture_output=True,
                input=json.dumps({"tool_name": "Bash", "tool_input": {
                    "command": "gh pr update-branch 2543", "cwd": outside}}))
        self.assertNotIn(OLD_REFUSAL, proc.stderr)
        # Not a repository: still refused, but by the receipt check, not the action list.
        self.assertEqual(proc.returncode, 2, proc.stderr)

    def test_receipted_head_that_is_the_pr_head_may_be_updated(self):
        fx = Fixture(self)
        with github(fx, GREEN, []):
            rc, err = run_hook("gh pr update-branch 2543", fx.work)
        self.assertEqual(rc, 0, err)
        self.assertIn("resign-after-update", err)

    def test_update_branch_without_a_receipt_is_refused(self):
        fx = Fixture(self)
        gate.receipt_path(fx.work).unlink()
        with github(fx, GREEN, []):
            rc, err = run_hook("gh pr update-branch 2543", fx.work)
        self.assertEqual(rc, 2)
        self.assertIn("receipt", err)

    def test_update_branch_when_pr_head_is_not_the_receipted_head_is_refused(self):
        fx = Fixture(self)
        fx.push_plain_commit()
        with github(fx, GREEN, []):
            rc, err = run_hook("gh pr update-branch 2543", fx.work)
        self.assertEqual(rc, 2)
        self.assertIn("is not the receipted head", err)

    def test_pr_head_two_main_merges_ahead_may_be_updated_again(self):
        """23/11/2026, CARSI #1254 and five more: the first update's checks went red with
        main, so the receipt could not follow; main's fix then needed a second update, which
        the hook refused because the PR head was GitHub's first merge, not the receipt."""
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch()
        fx.advance_main("third.txt", "three\n")
        git(fx.work, "fetch", "-q", "origin")
        with github(fx, GREEN, []):
            rc, err = run_hook("gh pr update-branch 1254", fx.work)
        self.assertEqual(rc, 0, err)
        self.assertIn("resign-after-update", err)

    def test_pr_head_merge_not_in_clone_asks_for_a_fetch(self):
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch()
        with github(fx, GREEN, []):
            rc, err = run_hook("gh pr update-branch 1254", fx.work)
        self.assertEqual(rc, 2)
        self.assertIn("git fetch origin", err)

    def test_pr_head_with_a_side_branch_merge_is_refused(self):
        fx = Fixture(self)
        fx.merge_side_branch("side.txt", "side\n")
        git(fx.work, "fetch", "-q", "origin")
        with github(fx, GREEN, []):
            rc, err = run_hook("gh pr update-branch 1254", fx.work)
        self.assertEqual(rc, 2)
        self.assertIn("which is not on main", err)

    def test_rebase_repo_and_chained_forms_are_refused(self):
        fx = Fixture(self)
        for command, words in (
            ("gh pr update-branch 2543 --rebase", "--rebase"),
            ("gh pr update-branch 2543 --repo example/widget", "--repo"),
            ("gh pr update-branch 2543 && git push origin feature", "one plain command"),
            # Since the founder ruling of 24/11/2026 (R2) any agent `gh pr merge` is refused
            # before the update-branch path, so this chain is refused by that rule first.
            ("gh pr update-branch 2543; gh pr merge 2543", "never run by an agent"),
        ):
            with self.subTest(command=command), github(fx, GREEN, []):
                rc, err = run_hook(command, fx.work)
                self.assertEqual(rc, 2, command)
                self.assertIn(words, err, command)


class ResignAfterUpdateTests(unittest.TestCase):
    def test_unchanged_diff_and_green_checks_carry_the_receipt(self):
        fx = Fixture(self)
        fx.advance_main()
        new_head = fx.github_update_branch()
        published: list = []
        with github(fx, GREEN, published):
            rc, err = resign(fx)
        self.assertEqual(rc, 0, err)
        self.assertEqual(git(fx.work, "rev-parse", "HEAD"), new_head)
        validated: dict = {}
        self.assertEqual(gate.verify_receipt(fx.work, rerun_tests=False, validated=validated), 0)
        receipt = validated["receipt"]
        self.assertEqual(receipt["head_sha"], new_head)
        self.assertEqual(receipt["carried"]["reviewed_head"], fx.old_head)
        self.assertEqual(receipt["carried"]["previous_head"], fx.old_head)
        self.assertEqual(published, [fx.work.resolve()])
        ledger = (fx.state / "ledger.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(ledger[-1])["event"], "resign-after-update")

    def test_a_failed_ledger_append_prints_no_pass_line(self):
        """UNI-3922: the read-back verify printed PR_RELEASE_GATE_PASS before the ledger
        append, so a refused carry still showed a PASS line to anyone reading the output."""
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch()
        original = gate.append_ledger

        def broken(line):
            raise OSError(28, "No space left on device")
        gate.append_ledger = broken
        out, err = io.StringIO(), io.StringIO()
        old_cwd = os.getcwd()
        try:
            with github(fx, GREEN, []), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                rc = gate.resign_after_update(argparse.Namespace(repo_path=str(fx.work)))
        finally:
            gate.append_ledger = original
            os.chdir(old_cwd)
        self.assertEqual(rc, 2, err.getvalue())
        self.assertIn("carried receipt NOT issued", err.getvalue())
        self.assertNotIn("PR_RELEASE_GATE_PASS", out.getvalue())
        self.assertNotIn("PR_RELEASE_GATE_RESIGNED", out.getvalue())

    def test_a_second_update_still_binds_to_the_original_review(self):
        fx = Fixture(self)
        fx.advance_main()
        first = fx.github_update_branch()
        with github(fx, GREEN, []):
            self.assertEqual(resign(fx)[0], 0)
        fx.advance_main("third.txt", "three\n")
        second = fx.github_update_branch()
        with github(fx, GREEN, []):
            rc, err = resign(fx)
        self.assertEqual(rc, 0, err)
        validated: dict = {}
        gate.verify_receipt(fx.work, rerun_tests=False, validated=validated)
        self.assertEqual(validated["receipt"]["head_sha"], second)
        self.assertEqual(validated["receipt"]["carried"]["reviewed_head"], fx.old_head)
        self.assertEqual(validated["receipt"]["carried"]["previous_head"], first)

    def test_two_main_merges_without_a_resign_between_carry_the_receipt(self):
        """The stranded case: update, checks red (no resign), main moves, update again."""
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch()
        fx.advance_main("third.txt", "three\n")
        second = fx.github_update_branch()
        with github(fx, GREEN, []):
            rc, err = resign(fx)
        self.assertEqual(rc, 0, err)
        self.assertEqual(git(fx.work, "rev-parse", "HEAD"), second)
        validated: dict = {}
        self.assertEqual(gate.verify_receipt(fx.work, rerun_tests=False, validated=validated), 0)
        self.assertEqual(validated["receipt"]["head_sha"], second)
        self.assertEqual(validated["receipt"]["carried"]["reviewed_head"], fx.old_head)
        self.assertEqual(validated["receipt"]["carried"]["previous_head"], fx.old_head)

    def test_a_commit_of_its_own_hidden_inside_the_chain_is_refused(self):
        """The hidden commit's change later lands on main identically, so the final patch-id
        is unchanged: only the chain rule can see it."""
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch()
        fx.feature_commit("hidden.txt", "hidden\n")
        fx.advance_main("hidden.txt", "hidden\n")
        fx.github_update_branch()
        self.assert_refused_untouched(fx, GREEN, "is a commit of its own, not a merge")

    def test_a_merge_of_a_branch_that_is_not_main_is_refused(self):
        """The side branch's change also lands on main (another sha), so the final patch-id
        is unchanged: only the second-parent check can see it."""
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch()
        fx.merge_side_branch("side.txt", "side\n")
        fx.advance_main("side.txt", "side\n")
        fx.github_update_branch()
        self.assert_refused_untouched(fx, GREEN, "which is not on main")

    def test_a_chain_whose_last_merge_changes_the_pr_diff_is_refused(self):
        """Clean merges of main throughout, but main's second move touches the PR hunk's
        context, so the PR's own diff changed: only the patch-id compare can see it."""
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch()
        fx.advance_main("app.py", BASE_APP.replace("VALUE = 0", "VALUE = 5"))
        fx.github_update_branch()
        self.assert_refused_untouched(fx, GREEN, "changed the PR's own diff")

    def test_an_evil_merge_hidden_inside_the_chain_is_refused(self):
        """The first merge carries an extra file that main later lands identically, so the
        structure and the final patch-id are both clean: only the merge-tree check sees it."""
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch()
        git(fx.github, "fetch", "-q", "origin")
        git(fx.github, "switch", "-q", "-C", "feature", "origin/feature")
        (fx.github / "hidden.txt").write_text("hidden\n")
        git(fx.github, "add", "hidden.txt")
        git(fx.github, "commit", "-q", "--amend", "--no-edit")
        git(fx.github, "push", "-q", "-f", "origin", "feature")
        fx.advance_main("hidden.txt", "hidden\n")
        fx.github_update_branch()
        self.assert_refused_untouched(fx, GREEN, "is an evil merge")

    def assert_refused_untouched(self, fx: Fixture, checks: dict, words: str):
        before = gate.receipt_path(fx.work).read_bytes()
        published: list = []
        with github(fx, checks, published):
            rc, err = resign(fx)
        self.assertEqual(rc, 2, err)
        self.assertIn(words, err)
        self.assertEqual(git(fx.work, "rev-parse", "HEAD"), fx.old_head, "local branch moved")
        self.assertEqual(gate.receipt_path(fx.work).read_bytes(), before, "receipt rewritten")
        self.assertEqual(published, [])

    def test_a_merge_that_changes_the_pr_diff_needs_a_fresh_review(self):
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch(tamper=PR_APP.replace("return 2", "return 3"))
        self.assert_refused_untouched(fx, GREEN, "fresh independent review")

    def test_a_whitespace_only_change_to_the_pr_diff_is_a_change(self):
        # `git patch-id --stable` ignores whitespace, so indentation (meaning, in Python)
        # would pass as unchanged. The id must be computed --verbatim.
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch(tamper=PR_APP.replace("    return 2", "        return 2"))
        self.assert_refused_untouched(fx, GREEN, "fresh independent review")

    def test_main_touching_the_pr_hunk_context_needs_a_fresh_review(self):
        fx = Fixture(self)
        fx.advance_main("app.py", BASE_APP.replace("VALUE = 0", "VALUE = 5"))
        fx.github_update_branch()
        self.assert_refused_untouched(fx, GREEN, "fresh independent review")

    def test_red_checks_on_the_new_head_refuse(self):
        fx = Fixture(self)
        fx.advance_main()
        fx.github_update_branch()
        self.assert_refused_untouched(fx, RED, "checks on the merge commit")

    def test_a_plain_commit_is_not_an_update(self):
        fx = Fixture(self)
        fx.push_plain_commit()
        self.assert_refused_untouched(fx, GREEN, "not GitHub's merge of main")

    def test_nothing_to_resign_when_the_branch_did_not_move(self):
        fx = Fixture(self)
        self.assert_refused_untouched(fx, GREEN, "has not been updated")

    def test_a_forged_carry_from_an_unrelated_review_is_refused(self):
        """verify_receipt re-derives the carry: a signed receipt claiming a reviewed head
        whose diff differs from this head's is not a receipt for this head."""
        fx = Fixture(self)
        fx.advance_main()
        new_head = fx.github_update_branch(tamper=PR_APP.replace("return 2", "return 9"))
        git(fx.work, "fetch", "-q", "origin")
        git(fx.work, "merge", "-q", "--ff-only", new_head)
        new_base = git(fx.work, "merge-base", "HEAD", "origin/main")
        receipt = fx.receipt_for(fx.old_head, fx.old_base)
        receipt.pop("signature")
        receipt.update(head_sha=new_head, base_sha=new_base, carried={
            "reviewed_head": fx.old_head, "reviewed_base": fx.old_base,
            "previous_head": fx.old_head,
            "patch_id": gate.content_patch_id(fx.work, fx.old_base, fx.old_head)})
        receipt["signature"] = gate.sign(receipt)
        gate.receipt_path(fx.work).write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError, "carried receipt"):
            gate.verify_receipt(fx.work, rerun_tests=False)


class MainMergeChainTests(unittest.TestCase):
    def test_a_merge_of_main_that_bypasses_the_receipted_head_is_refused(self):
        """A merge of main whose first parent is below the receipted head (main's own
        history) never reaches that head, even though every commit is a merge of main."""
        fx = Fixture(self)
        fx.advance_main()
        git(fx.github, "fetch", "-q", "origin")
        git(fx.github, "switch", "-q", "-C", "bypass", fx.old_base)
        git(fx.github, "merge", "-q", "--no-ff", "--no-edit", "origin/main")
        git(fx.github, "push", "-q", "origin", "bypass")
        bypass = git(fx.github, "rev-parse", "HEAD")
        git(fx.work, "fetch", "-q", "origin")
        with self.assertRaisesRegex(ValueError, "does not reach that head"):
            gate.main_merge_chain(fx.work, fx.old_head, bypass)


    def _repo(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "Test")
        return repo

    def test_an_evil_merge_that_relocates_the_reviewed_edit_is_refused(self):
        """Codex round 1, 23/11/2026: two identical blocks; the reviewed edit is in block 1;
        a merge moves it to block 2. patch-id ignores line numbers, so the PR's patch-id is
        unchanged, yet the final tree is not main plus the reviewed change."""
        repo = self._repo()
        block = "".join(f"line {i}\n" for i in range(3)) + "flag=0\n" + "".join(
            f"tail {i}\n" for i in range(3))
        gap = "".join(f"gap {i}\n" for i in range(15))
        (repo / "app.txt").write_text(block + gap + block)
        base = commit(repo, "base")
        git(repo, "switch", "-qc", "feature")
        (repo / "app.txt").write_text(block.replace("flag=0", "flag=1") + gap + block)
        reviewed = commit(repo, "reviewed")
        git(repo, "switch", "-q", "main")
        (repo / "main1.txt").write_text("m1\n")
        commit(repo, "main 1")
        git(repo, "switch", "-q", "feature")
        git(repo, "merge", "-q", "--no-ff", "--no-edit", "main")
        (repo / "app.txt").write_text(block + gap + block.replace("flag=0", "flag=1"))
        git(repo, "add", "app.txt")
        git(repo, "commit", "-q", "--amend", "--no-edit")
        git(repo, "switch", "-q", "main")
        (repo / "main2.txt").write_text("m2\n")
        commit(repo, "main 2")
        git(repo, "switch", "-q", "feature")
        git(repo, "merge", "-q", "--no-ff", "--no-edit", "main")
        final = git(repo, "rev-parse", "HEAD")
        # The blind spot this test exists for: the patch-id alone cannot tell them apart.
        self.assertEqual(gate.content_patch_id(repo, base, reviewed),
                         gate.content_patch_id(repo, git(repo, "merge-base", final, "main"), final))
        with self.assertRaisesRegex(ValueError, "is an evil merge"):
            gate.main_merge_chain(repo, reviewed, final, main_ref="main")

    def test_a_merge_resolved_by_hand_is_refused(self):
        repo = self._repo()
        (repo / "app.txt").write_text("value=0\n")
        commit(repo, "base")
        git(repo, "switch", "-qc", "feature")
        (repo / "app.txt").write_text("value=1\n")
        reviewed = commit(repo, "reviewed")
        git(repo, "switch", "-q", "main")
        (repo / "app.txt").write_text("value=2\n")
        commit(repo, "main conflicts")
        git(repo, "switch", "-q", "feature")
        subprocess.run(["git", "merge", "-q", "--no-ff", "--no-edit", "main"], cwd=repo,
                       capture_output=True)
        (repo / "app.txt").write_text("value=1\n")
        git(repo, "add", "app.txt")
        git(repo, "commit", "-q", "--no-edit")
        with self.assertRaisesRegex(ValueError, "did not merge cleanly"):
            gate.main_merge_chain(repo, reviewed, git(repo, "rev-parse", "HEAD"), main_ref="main")


class PatchIdTests(unittest.TestCase):
    def test_mode_and_binary_changes_are_part_of_the_id(self):
        fx = Fixture(self)
        base = fx.old_head
        (fx.work / "app.py").chmod(0o755)
        mode = commit(fx.work, "mode")
        (fx.work / "blob.bin").write_bytes(b"\x00\x01")
        one = commit(fx.work, "bin one")
        (fx.work / "blob.bin").write_bytes(b"\x00\x02")
        two = commit(fx.work, "bin two")
        ids = {gate.content_patch_id(fx.work, base, mode),
               gate.content_patch_id(fx.work, mode, one),
               gate.content_patch_id(fx.work, mode, two)}
        self.assertEqual(len(ids), 3)


if __name__ == "__main__":
    unittest.main()
