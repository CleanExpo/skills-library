"""`take-main`: an agent brings current main into its own unreceipted PR branch (UNI-3749).

3/12/2026: RestoreAssist#2758 passed independent review and was refused a receipt because one
mirrored step, the dependency audit, failed on the branch alone. Main already held the repair.
`gh pr update-branch` needs a receipt on the PR head, a push needs a receipt, and lesson K-B3
reserved a local merge. The founder ruled that one gate command may do it.

What these tests pin down: the command makes exactly one clean merge commit (old head, GitHub's
main), pushes nothing, carries no receipt and no review, refuses everything else with nothing
changed, and never says nothing changed once it has started to move the branch.

Every refusal case starts from a state that succeeds without its one defect, and asserts that
refusal's own words, because every refusal exits 2.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


ub = load("update_branch_fixtures", TESTS / "test_update_branch.py")
gate, git, commit, Fixture = ub.gate, ub.git, ub.commit, ub.Fixture

REPO = "example/widget"
PULLS = f"repos/{REPO}/pulls?state=open&head=example:feature&per_page=100"
NO_ROUTE = "UNI-3749 BEHAVIOUR: no command lets an agent bring main into an unreceipted PR branch"
FAKE_GH = """#!/usr/bin/env python3
import os, sys
if sys.argv[1:5] != ["pr", "list", "--head", "feature"]:
    sys.exit("unexpected gh call: " + " ".join(sys.argv[1:]))
sys.stdout.write(open(os.environ["UNI3749_PR_HISTORY"]).read())
"""


def setUpModule() -> None:
    ub.setUpModule()
    # The shared fixtures stub the branch-history rule out. Here it is one of the refusals under
    # test, so the real reader goes back and `gh` is stood in for on PATH instead.
    if "ensure_branch_not_reused" in ub._SAVED:
        gate.ensure_branch_not_reused = ub._SAVED["ensure_branch_not_reused"]


def tearDownModule() -> None:
    ub.tearDownModule()


class FakeGitHub:
    """The GitHub reads take-main makes, by exact path. Everything git does is real. The record
    shape is the one `gh api repos/<repo>/pulls` returns, trimmed to the fields read."""

    def __init__(self, fx):
        self.fx = fx
        self.login = "agent"
        self.main_sha = None
        self.pulls = [self.pull(fx.remote_head("feature"))]

    def pull(self, sha, base="main", author="agent", repo=REPO, base_repo=REPO, ref="feature"):
        return {"number": 7, "state": "open",
                "base": {"ref": base, "repo": {"full_name": base_repo}},
                "head": {"ref": ref, "sha": sha, "repo": {"full_name": repo}},
                "user": {"login": author}}

    def __call__(self, path, root):
        if path == "user":
            return {"login": self.login}
        if path == PULLS:
            return self.pulls
        if path == f"repos/{REPO}/branches/main":
            return {"commit": {"sha": self.main_sha or self.fx.remote_head("main")}}
        raise AssertionError(f"unexpected GitHub read {path}")


class Case(unittest.TestCase):
    """The state of #2758: an open PR, a branch commit that was never pushed, no receipt."""

    def setUp(self):
        self.fx = Fixture(self)
        (self.fx.work / "fix.txt").write_text("unpushed fix\n")
        self.head = commit(self.fx.work, "unpushed fix")
        gate.receipt_path(self.fx.work).unlink()
        self.hub = FakeGitHub(self.fx)
        tools = self.fx.state / "bin"
        tools.mkdir()
        (tools / "gh").write_text(FAKE_GH)
        (tools / "gh").chmod(0o755)
        self.history = self.fx.state / "pr-history.json"
        self.history.write_text(json.dumps([{"number": 7, "state": "OPEN", "mergedAt": None}]))
        patch = mock.patch.dict(os.environ, {
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "UNI3749_PR_HISTORY": str(self.history)})
        patch.start()
        self.addCleanup(patch.stop)

    def take_main(self, cwd: Path | None = None):
        """Through the real entry point, so the parser and the dispatch are under test too."""
        self.assertIsNotNone(getattr(gate, "take_main", None), NO_ROUTE)
        out, err = io.StringIO(), io.StringIO()
        old_cwd = os.getcwd()
        argv = ["pr_release_gate.py", "take-main", "--repo-path", str(self.fx.work)]
        try:
            os.chdir(cwd or self.fx.work)
            with mock.patch.object(gate, "_publication_api", self.hub), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(sys, "stdin", io.StringIO("")), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = gate.main()
        finally:
            os.chdir(old_cwd)
        return code, out.getvalue(), err.getvalue()

    def ref(self, name: str) -> str:
        return git(self.fx.work, "rev-parse", name)

    def snapshot(self):
        work = self.fx.work
        receipt = gate.receipt_path(work)
        ledger = gate.STATE_DIR / "ledger.jsonl"
        return (git(work, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads",
                    "refs/tags", "refs/stash"),
                git(work, "rev-parse", "HEAD"), git(work, "status", "--porcelain"),
                git(self.fx.bare, "for-each-ref", "--format=%(refname) %(objectname)"),
                receipt.read_bytes() if receipt.exists() else None,
                ledger.read_bytes() if ledger.exists() else None)

    def assert_refused(self, words: str, cwd: Path | None = None):
        before = self.snapshot()
        code, out, err = self.take_main(cwd)
        self.assertEqual(code, 2, out + err)
        self.assertIn("PR release gate BLOCKED", err)
        self.assertIn(words, err)
        self.assertNotIn("PR_RELEASE_GATE_TOOK_MAIN", out)
        self.assertEqual(self.snapshot(), before, "a refusal must change nothing")

    def assert_incomplete(self, *words: str) -> str:
        code, out, err = self.take_main()
        self.assertEqual(code, 3, out + err)
        self.assertIn("PR release gate TAKE-MAIN INCOMPLETE", err)
        self.assertNotIn("PR_RELEASE_GATE_TOOK_MAIN", out)
        self.assertNotIn("PR release gate BLOCKED", err)
        for word in (f"git reset --keep {self.head}", *words):
            self.assertIn(word, out + err)
        return err


class TakeMain(Case):
    def test_brings_a_repair_on_main_into_the_branch_and_carries_nothing(self):
        main = self.fx.advance_main("repair.txt", "audit fixed\n")
        # What a real `git merge` of the same two commits produces, made in the second clone.
        git(self.fx.github, "fetch", "-q", str(self.fx.work), "feature")
        git(self.fx.github, "checkout", "-q", "--detach", "FETCH_HEAD")
        git(self.fx.github, "fetch", "-q", "origin")
        git(self.fx.github, "merge", "-q", "--no-ff", "--no-edit", "origin/main")
        real_tree = git(self.fx.github, "rev-parse", "HEAD^{tree}")
        refs = "--format=%(refname) %(objectname)"
        local = dict(l.split() for l in git(self.fx.work, "for-each-ref", refs).splitlines())
        bare = git(self.fx.bare, "for-each-ref", refs)
        published = []
        with mock.patch.object(gate, "publish_if_required", lambda root: published.append(root)):
            code, out, err = self.take_main()
        self.assertEqual(code, 0, err)
        new = self.ref("HEAD")
        self.assertEqual(git(self.fx.work, "rev-list", "--parents", "-n", "1", new).split()[1:],
                         [self.head, main])
        self.assertEqual(self.ref(f"{new}^{{tree}}"), real_tree)
        self.assertEqual((self.fx.work / "repair.txt").read_text(), "audit fixed\n")
        self.assertEqual((self.fx.work / "fix.txt").read_text(), "unpushed fix\n")
        self.assertEqual(git(self.fx.work, "status", "--porcelain"), "")
        self.assertEqual(git(self.fx.work, "log", "-1", "--format=%s"),
                         "Merge branch 'main' into feature")
        self.assertEqual(git(self.fx.work, "log", "-1", "--format=%an <%ae>|%cn <%ce>"),
                         "Test <test@example.com>|Test <test@example.com>")
        after = dict(l.split() for l in git(self.fx.work, "for-each-ref", refs).splitlines())
        moved = {name for name in set(local) | set(after) if local.get(name) != after.get(name)}
        self.assertEqual(moved - {"refs/remotes/origin/main"}, {"refs/heads/feature"})
        self.assertEqual(git(self.fx.bare, "for-each-ref", refs), bare)
        self.assertEqual(published, [])
        self.assertIn(f"PR_RELEASE_GATE_TOOK_MAIN branch=feature previous={self.head} "
                      f"head={new} main={main}", out)
        self.assertIn("issue", out)
        self.assertFalse(gate.receipt_path(self.fx.work).exists())
        with self.assertRaisesRegex(ValueError, "missing exact-SHA PR release receipt"):
            gate.verify_receipt(self.fx.work, rerun_tests=False)
        rc, hook_err = ub.run_hook("git push origin feature", self.fx.work)
        self.assertEqual(rc, 2, hook_err)
        lines = [json.loads(line) for line in
                 (gate.STATE_DIR / "ledger.jsonl").read_text().splitlines()]
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(
            (line["schema"], line["event"], line["repo"], line["branch"], line["pr"],
             line["previous_head"], line["head_sha"], line["main_sha"]),
            (1, "take-main", REPO, "feature", 7, self.head, new, main))
        self.assertEqual(line["root"], str(self.fx.work.resolve()))
        self.assertTrue(line["issued_at"])
        undo = re.search(r"git reset --keep ([0-9a-f]{40})", out)
        self.assertIsNotNone(undo, out)
        git(self.fx.work, "reset", "-q", "--keep", undo.group(1))
        self.assertEqual(self.ref("HEAD"), self.head)

    def test_a_receipt_for_an_older_head_is_not_carried(self):
        self.fx.receipt_for(self.fx.old_head, self.fx.old_base)
        self.fx.advance_main()
        before = gate.receipt_path(self.fx.work).read_bytes()
        code, _, err = self.take_main()
        self.assertEqual(code, 0, err)
        self.assertEqual(gate.receipt_path(self.fx.work).read_bytes(), before)
        with self.assertRaises(ValueError):
            with contextlib.redirect_stdout(io.StringIO()):
                gate.verify_receipt(self.fx.work, rerun_tests=False)

    def test_main_already_in_the_branch_is_refused(self):
        self.assert_refused("already in this branch")

    def test_a_second_run_refuses_because_main_is_already_in(self):
        self.fx.advance_main()
        self.assertEqual(self.take_main()[0], 0)
        self.assert_refused("already in this branch")

    def test_the_hook_lets_the_command_run(self):
        self.assertIsNotNone(getattr(gate, "take_main", None), NO_ROUTE)
        rc, err = ub.run_hook(f"python3 {ub.GATE} take-main --repo-path {self.fx.work}",
                              self.fx.work)
        self.assertEqual(rc, 0, err)

    def test_a_take_main_commit_is_reached_only_by_the_existing_resign_rules(self):
        """A named limit: it has the shape of GitHub's update-branch merge. If one is pushed
        without a receipt, a receipted clone at its first parent may carry to it, on the same
        patch-id and green checks as any update-branch."""
        git(self.fx.work, "reset", "-q", "--hard", self.fx.old_head)
        self.fx.advance_main()
        self.assertEqual(self.take_main()[0], 0)
        new = self.ref("HEAD")
        git(self.fx.work, "push", "-q", "origin", "feature")
        git(self.fx.work, "reset", "-q", "--hard", self.fx.old_head)
        self.fx.receipt_for(self.fx.old_head, self.fx.old_base)
        with ub.github(self.fx, ub.RED, []):
            red, _ = ub.resign(self.fx)
        self.assertEqual(red, 2)
        with ub.github(self.fx, ub.GREEN, []):
            rc, err = ub.resign(self.fx)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.ref("HEAD"), new)


class Refusals(Case):
    def setUp(self):
        super().setUp()
        self.main = self.fx.advance_main()

    def test_this_fixture_succeeds_without_a_defect(self):
        code, out, err = self.take_main()
        self.assertEqual(code, 0, out + err)

    def test_redirected_environment(self):
        with mock.patch.dict(os.environ, {"GH_REPO": "other/repo"}):
            self.assert_refused("redirected")

    def test_run_from_another_directory(self):
        self.assert_refused("from inside the worktree", cwd=self.fx.github)

    def test_exempt_repository(self):
        (self.fx.work / gate.EXEMPT_MARKER).write_text("exempt\n")
        commit(self.fx.work, "declare exempt")
        self.assert_refused("exempt")

    def test_detached_head(self):
        git(self.fx.work, "switch", "-q", "--detach")
        self.assert_refused("detached")

    def test_protected_local_branch(self):
        git(self.fx.work, "switch", "-qc", "sandbox")
        self.assert_refused("take-main never moves sandbox")

    def test_branch_that_tracks_main(self):
        git(self.fx.work, "branch", "-q", "--set-upstream-to=origin/main", "feature")
        self.assert_refused("take-main never moves main")

    def test_dirty_tree(self):
        (self.fx.work / "stray.txt").write_text("x\n")
        self.assert_refused("not clean")

    def test_head_holds_a_receipt(self):
        self.fx.receipt_for(self.head, self.fx.old_base)
        self.assert_refused("resign-after-update")

    def test_unreadable_receipt(self):
        gate.receipt_path(self.fx.work).write_text("{torn")
        self.assert_refused("cannot read this worktree's receipt")

    def test_receipt_that_names_no_commit(self):
        for named in (None, 7, "", "abc123", self.head.upper(), [self.head]):
            with self.subTest(head_sha=named):
                gate.receipt_path(self.fx.work).write_text(json.dumps({"head_sha": named}))
                self.assert_refused("names no commit")

    def test_branch_name_already_used(self):
        self.history.write_text(json.dumps([{"number": 3, "state": "MERGED", "mergedAt": "x"}]))
        self.assert_refused("closed, merged or superseded")

    def test_branch_history_unreadable(self):
        self.history.write_text("not json")
        self.assert_refused("UNKNOWN")

    def test_no_open_pull_request(self):
        self.hub.pulls = []
        self.assert_refused("exactly one open pull request")

    def test_two_open_pull_requests(self):
        self.hub.pulls = [*self.hub.pulls, self.hub.pull(self.fx.old_head, base="release")]
        self.assert_refused("exactly one open pull request")

    def test_pull_request_into_another_base(self):
        self.hub.pulls = [self.hub.pull(self.fx.old_head, base="release")]
        self.assert_refused("base branch")

    def test_pull_request_whose_base_is_another_repository(self):
        self.hub.pulls = [self.hub.pull(self.fx.old_head, base_repo="upstream/widget")]
        self.assert_refused("repository")

    def test_pull_request_from_a_fork(self):
        self.hub.pulls = [self.hub.pull(self.fx.old_head, repo="other/widget")]
        self.assert_refused("repository")

    def test_pull_request_of_another_author(self):
        self.hub.pulls = [self.hub.pull(self.fx.old_head, author="someone-else")]
        self.assert_refused("author")

    def test_record_for_another_head_branch(self):
        self.hub.pulls = [self.hub.pull(self.fx.old_head, ref="another")]
        self.assert_refused("head branch")

    def test_pull_request_head_this_branch_does_not_contain(self):
        self.hub.pulls = [self.hub.pull(self.fx.push_plain_commit())]
        self.assert_refused("is not in this branch")

    def test_conflict(self):
        self.fx.advance_main("app.py", ub.BASE_APP.replace("return 1", "return 3"))
        self.assert_refused("conflicts")

    def test_fetched_main_is_not_githubs_main(self):
        self.hub.main_sha = "0" * 40
        self.assert_refused("GitHub reports main")

    def test_github_cannot_be_read(self):
        def broken(path, root):
            raise ValueError("gh api failed")

        self.hub = broken
        self.assert_refused("gh api failed")

    def test_a_tree_that_is_not_gits_merge_fails_the_self_check(self):
        real = gate.merge_with_main

        def wrong(root, head):
            result = real(root, head)
            result["merged_tree"] = git(root, "rev-parse", f"{head}^{{tree}}")
            return result

        with mock.patch.object(gate, "merge_with_main", wrong):
            self.assert_refused("evil merge")

    def test_branch_switched_while_checking(self):
        real = gate.main_merge_chain

        def switch(root, *args, **kwargs):
            result = real(root, *args, **kwargs)
            git(root, "switch", "-qc", "elsewhere")
            return result

        with mock.patch.object(gate, "main_merge_chain", switch):
            code, out, err = self.take_main()
        self.assertEqual(code, 2, out + err)
        self.assertIn("changed while take-main was checking", err)
        self.assertEqual((self.ref("feature"), self.ref("elsewhere")), (self.head, self.head))


class AfterTheMoveStarts(Case):
    def setUp(self):
        super().setUp()
        self.fx.advance_main()

    def test_an_ignored_local_file_is_never_overwritten(self):
        (self.fx.work / ".git" / "info" / "exclude").write_text("local.env\n")
        (self.fx.work / "local.env").write_text("mine\n")
        self.fx.advance_main("local.env", "from main\n")
        self.assert_incomplete(f"HEAD is {self.head}")
        self.assertEqual((self.fx.work / "local.env").read_text(), "mine\n")
        self.assertEqual(self.ref("feature"), self.head)

    def test_a_checkout_that_fails_partway_reports_the_state(self):
        git(self.fx.work, "config", "filter.boom.clean", "cat")
        git(self.fx.work, "config", "filter.boom.smudge", "false")
        git(self.fx.work, "config", "filter.boom.required", "true")
        (self.fx.work / ".git" / "info" / "attributes").write_text("zz.bin filter=boom\n")
        self.fx.advance_main("zz.bin", "from main\n")
        err = self.assert_incomplete("HEAD is ", "ledger line written: no")
        if git(self.fx.work, "status", "--porcelain"):
            self.assertIn("do not commit", err)

    def test_repository_hooks_do_not_run(self):
        hooks = self.fx.state / "hooks"
        hooks.mkdir()
        marker = self.fx.state / "hook-ran"
        (hooks / "post-merge").write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        (hooks / "post-merge").chmod(0o755)
        git(self.fx.work, "config", "core.hooksPath", str(hooks))
        code, out, err = self.take_main()
        self.assertEqual(code, 0, out + err)
        self.assertFalse(marker.exists(), "a post-merge hook ran during take-main")

    def test_another_branch_moved_is_named_with_its_restore(self):
        real = gate.take_main_fast_forward

        def switch(root, new):
            git(root, "switch", "-qc", "elsewhere")
            return real(root, new)

        with mock.patch.object(gate, "take_main_fast_forward", switch):
            code, out, err = self.take_main()
        self.assertEqual(code, 3, out + err)
        self.assertNotIn("PR_RELEASE_GATE_TOOK_MAIN", out)
        restore = re.search(r"git update-ref refs/heads/elsewhere ([0-9a-f]{40}) ([0-9a-f]{40})", err)
        self.assertIsNotNone(restore, err)
        self.assertEqual(self.ref("feature"), self.head)
        git(self.fx.work, "update-ref", "refs/heads/elsewhere", *restore.groups())
        self.assertEqual(self.ref("elsewhere"), self.head)

    def test_a_ledger_failure_reports_the_applied_state(self):
        def full(line):
            raise OSError("disk full")

        with mock.patch.object(gate, "append_ledger", full):
            err = self.assert_incomplete("ledger line written: no", "disk full")
        new = self.ref("HEAD")
        self.assertNotEqual(new, self.head)
        self.assertIn(f"HEAD is {new}", err)


if __name__ == "__main__":
    unittest.main()
