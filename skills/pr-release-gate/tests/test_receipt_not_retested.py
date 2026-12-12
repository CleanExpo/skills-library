"""UNI-3566: a receipt for the exact commit is checked at push, not retested.

`issue` runs every recorded command on the clean HEAD it signs. The push hook, git's pre-push
and `gh pr create` then each ran all of them again. On 29/11/2026 that kept commit 4959ccef off
GitHub for about two hours after a five minute review, and two copies of the hook raced each
other. What these tests hold, each through the real verify_receipt:

1. A work-branch push of this exact HEAD, in a repository whose full suite GitHub runs, passes
   without running any recorded command: in verify_receipt, in `verify --pre-push-refs` (git's
   pre-push), in the push hook, and for a PR action. Every other push still runs them: main, a
   tag, an unrecognised, mixed or unreadable destination, `push.default=upstream`, a repository
   with no declaration, and `verify` alone.
2. A receipt carried to another commit (resign-after-update) still runs them: `issue` never
   ran them on that commit. A command that fails there still refuses.
3. The recorded results are always read, also where nothing is run: a missing, empty,
   malformed or failed list refuses, on every caller.
4. Nothing else got weaker: a moved HEAD, an edited receipt, an edited review report, an edited
   mirror report, a dirty tree and an old receipt are each still refused.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_update_branch as shared  # noqa: E402

gate, git = shared.gate, shared.git
# Python runs only this module's own pair, and the fixture needs it: see shared.Fixture.
setUpModule, tearDownModule = shared.setUpModule, shared.tearDownModule


WORK = "refs/heads/uni-3566-slug"


class DeclaringFixture(shared.Fixture):
    """The shared fixture, in a repository that declares its full-suite check on main."""

    def _clone(self, path: Path) -> Path:
        clone = super()._clone(path)
        if path.name == "work":
            declaration = clone / ".github" / "pr-release-gate-full-suite"
            declaration.parent.mkdir()
            declaration.write_text("ci\n")  # the check shared.GREEN reports
        return clone


class ReceiptFixture(unittest.TestCase):
    FIXTURE = DeclaringFixture

    def setUp(self):
        self.fx = self.FIXTURE(self)
        self.work = self.fx.work
        self.marker = self.fx.state / "test-command-ran"
        self.runs = f"echo run >> {shlex.quote(str(self.marker))}"
        # No GitHub, and no network, in this fixture: the first-push waiver asks the push address
        # whether it is an empty repository, and these tests use addresses that do not exist.
        saved, cwd = gate.ensure_branch_not_reused, os.getcwd()
        saved_empty = gate.remote_is_empty_private_github_repo
        gate.ensure_branch_not_reused = lambda *a, **k: None
        gate.remote_is_empty_private_github_repo = lambda *a, **k: False

        def restore():
            gate.ensure_branch_not_reused = saved
            gate.remote_is_empty_private_github_repo = saved_empty
            os.chdir(cwd)
        self.addCleanup(restore)

    def rewrite(self, **changes) -> None:
        """Re-sign the receipt with `changes`, as a real writer would (None removes a key)."""
        path = gate.receipt_path(self.work)
        receipt = json.loads(path.read_text())
        receipt.pop("signature")
        receipt.update(changes)
        receipt = {k: v for k, v in receipt.items() if v is not None}
        receipt["signature"] = gate.sign(receipt)
        path.write_text(json.dumps(receipt))

    def quietly(self, fn, *args, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fn(*args, **kwargs)
        return rc, out.getvalue() + err.getvalue()

    def verify(self, **kwargs):
        return self.quietly(gate.verify_receipt, self.work, **kwargs)

    def ran(self) -> int:
        return len(self.marker.read_text().split()) if self.marker.exists() else 0


class PushFixture(ReceiptFixture):
    def setUp(self):
        super().setUp()
        self.rewrite(tests=[{"command": self.runs, "exit_code": 0}])
        # The shared fixture reaches its bare repository by rewriting the GitHub address
        # (insteadOf). A push address that is really GitHub's is what these tests need.
        git(self.work, "config", f"url.{self.fx.URL}.pushInsteadOf", self.fx.URL)

    def branch(self, name: str) -> None:
        git(self.work, "branch", "-m", name)

    def pre_push(self, *refs: str, remote: str = "origin"):
        payload = self.fx.state / "pre-push-refs"
        payload.write_text("".join(
            f"refs/heads/x {self.fx.old_head} {ref} {'0' * 40}\n" for ref in refs))
        os.chdir(self.work)
        argv = sys.argv
        sys.argv = ["pr_release_gate.py", "verify", "--pre-push-refs", str(payload),
                    "--pre-push-remote", remote]
        try:
            return self.quietly(gate.main)
        finally:
            sys.argv = argv

    def hook(self, tail: str):
        payload = {"tool_name": "Bash", "tool_input": {
            "command": f'git -C "{self.work}" push {tail}'.strip(), "cwd": str(self.work)}}
        stdin, sys.stdin = sys.stdin, io.StringIO(json.dumps(payload))
        try:
            return self.quietly(gate.hook)
        finally:
            sys.stdin = stdin

    def expect(self, result, runs: int) -> None:
        rc, out = result
        self.assertEqual(rc, 0, out)
        self.assertIn("PR_RELEASE_GATE_PASS", out)
        ran = self.ran()
        self.marker.unlink(missing_ok=True)
        self.assertEqual(ran, runs, out)


class WorkBranchIsNotRetested(PushFixture):
    def test_verify(self):
        self.expect(self.verify(published=[WORK]), 0)

    def test_pr_action_publishes_no_commit(self):
        self.expect(self.verify(published=[]), 0)

    def test_git_pre_push(self):
        self.expect(self.pre_push(WORK), 0)

    def test_push_hook(self):
        self.branch("uni-3566-slug")
        for default in ("", "simple", "current"):
            if default:
                git(self.work, "config", "push.default", default)
            for tail in ("origin uni-3566-slug", "-u origin HEAD", "origin"):
                with self.subTest(tail, push_default=default):
                    self.expect(self.hook(tail), 0)

    def test_the_same_repository_by_another_spelling(self):
        """Fetch over HTTPS and push over SSH is still the repository GitHub tests."""
        self.branch("uni-3566-slug")
        for url in ("git@github.com:example/widget.git", "ssh://git@github.com/example/widget"):
            with self.subTest(url):
                git(self.work, "config", "remote.origin.pushurl", url)
                self.expect(self.hook("origin uni-3566-slug"), 0)
                self.expect(self.pre_push(WORK), 0)

    def test_ordinary_settings_on_origin(self):
        self.branch("uni-3566-slug")
        for key, value in (("fetch", "+refs/heads/*:refs/remotes/origin/*"), ("prune", "true"),
                           ("tagOpt", "--no-tags"), ("gh-resolved", "base")):
            git(self.work, "config", f"remote.origin.{key}", value)
        self.expect(self.hook("origin uni-3566-slug"), 0)

    def test_recognised_names(self):
        for name in ("uni-1", "uni-3566-slug", "ra-8698-x.y", "phillmcgurk/gp-7-x", "syn-1-a",
                     "fix/one", "feat/a/b", "docs/x", "chore/x", "test/x", "claude/x", "codex/x"):
            with self.subTest(name):
                self.assertTrue(gate.is_work_branch(f"refs/heads/{name}"))

    def test_the_fixture_command_does_run_when_something_runs_it(self):
        """Positive control: an empty marker above means 'not run', not 'cannot run'."""
        self.quietly(gate.run_tests, self.work, [{"command": self.runs, "exit_code": 0}])
        self.assertEqual(self.ran(), 1)


class EveryOtherPushIsRetested(PushFixture):
    def test_git_pre_push_to_anything_but_a_work_branch(self):
        for refs in (["refs/heads/main"], ["refs/tags/uni-3566-slug"], ["refs/heads/feature"],
                     ["refs/heads/production"], ["refs/heads/fix/main"],
                     [WORK, "refs/heads/main"], [WORK, "refs/tags/v1"],
                     ["refs/notes/uni-3566-slug"]):
            with self.subTest(refs):
                self.expect(self.pre_push(*refs), 1)

    def test_push_hook_from_a_branch_that_is_not_a_work_branch(self):
        self.expect(self.hook("origin feature"), 1)

    def test_push_hook_to_another_destination(self):
        self.branch("uni-3566-slug")
        for tail in ("origin uni-3566-slug:main", "origin HEAD:refs/heads/main",
                     "origin HEAD:refs/heads/uni-3566-slug", "origin HEAD uni-3566-slug:main",
                     "origin refs/heads/uni-3566-slug"):
            with self.subTest(tail):
                self.expect(self.hook(tail), 1)

    def test_push_hook_under_a_tracking_push_default(self):
        """`git push origin X` then goes to whatever X tracks, which can be main."""
        self.branch("uni-3566-slug")
        for default in ("upstream", "tracking"):
            git(self.work, "config", "push.default", default)
            for tail in ("origin uni-3566-slug", "origin HEAD", ""):
                with self.subTest(tail, push_default=default):
                    self.expect(self.hook(tail), 1)

    def test_another_remote(self):
        self.branch("uni-3566-slug")
        git(self.work, "remote", "add", "deploy", self.fx.URL)
        self.expect(self.hook("deploy uni-3566-slug"), 1)
        self.expect(self.hook(""), 1)
        for remote in ("deploy", "", self.fx.URL):
            with self.subTest(remote):
                self.expect(self.pre_push(WORK, remote=remote), 1)

    def both_paths(self, runs: int) -> None:
        self.expect(self.hook("origin uni-3566-slug"), runs)
        self.expect(self.pre_push(WORK), runs)

    def test_origin_with_more_than_one_address_or_another_one(self):
        self.branch("uni-3566-slug")
        elsewhere = "https://github.com/example/elsewhere.git"
        for key, values in (("remote.origin.pushurl", [elsewhere]),
                            # SSH, because the fixture rewrites the HTTPS spelling
                            ("remote.origin.pushurl", ["git@github.com:example/widget.git", elsewhere]),
                            ("remote.origin.url", [elsewhere]),
                            ("remote.origin.pushurl", [str(self.fx.bare)]),
                            ("remote.origin.pushurl", ["ssh://git@deploy.example/widget.git"])):
            with self.subTest(key, values=values):
                for value in values:
                    git(self.work, "config", "--add", key, value)
                self.both_paths(1)
                for value in values:
                    git(self.work, "config", "--fixed-value", "--unset", key, value)

    def test_origin_that_is_not_on_github(self):
        self.branch("uni-3566-slug")
        for url in (str(self.fx.bare), f"file://{self.fx.bare}", "git@github.com.deploy.example:x/y.git"):
            with self.subTest(url):
                git(self.work, "config", "remote.origin.url", url)
                self.both_paths(1)

    def test_a_rewrite_that_sends_origin_elsewhere(self):
        """`url.*.insteadOf` and `pushInsteadOf` change the address, not remote.origin.url."""
        self.branch("uni-3566-slug")
        git(self.work, "config", "--unset", f"url.{self.fx.URL}.pushInsteadOf")
        with self.subTest("insteadOf, a local repository"):
            self.both_paths(1)
        git(self.work, "config", "url.https://github.com/example/elsewhere.git.pushInsteadOf",
            self.fx.URL)
        with self.subTest("pushInsteadOf, another GitHub repository"):
            self.both_paths(1)

    def test_a_rewrite_in_the_environment(self):
        self.branch("uni-3566-slug")
        git(self.work, "config", "--unset", f"url.{self.fx.URL}.pushInsteadOf")
        with mock.patch.dict(os.environ, {
                "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_VALUE_0": self.fx.URL,
                "GIT_CONFIG_KEY_0": "url.https://github.com/example/elsewhere.git.pushInsteadOf"}):
            self.both_paths(1)

    def test_a_setting_on_origin_that_is_not_recognised(self):
        self.branch("uni-3566-slug")
        for key in ("receivepack", "proxy", "vcs", "something-new"):
            with self.subTest(key):
                git(self.work, "config", f"remote.origin.{key}", "x")
                self.assertFalse(gate.pushes_to_origin(self.work, ["origin"]))
                git(self.work, "config", "--unset", f"remote.origin.{key}")
        git(self.work, "config", "remote.origin.receivepack", "/usr/local/bin/deploy")
        self.both_paths(1)

    def test_a_declaration_that_main_does_not_hold(self):
        """A branch cannot add or rename its own proof and then skip the re-run on it."""
        declared = {self.fx.old_head: ["anything"], self.fx.old_base: ["ci"]}
        module = type("M", (), {"declared_full_suite_checks":
                                staticmethod(lambda root, rev: declared[rev])})
        saved = gate._affected_module
        self.addCleanup(setattr, gate, "_affected_module", saved)
        gate._affected_module = lambda: module
        self.expect(self.verify(published=[WORK]), 1)
        declared[self.fx.old_base] = []
        self.expect(self.verify(published=[WORK]), 1)
        declared[self.fx.old_base] = ["anything"]
        self.expect(self.verify(published=[WORK]), 0)

    def test_verify_on_its_own(self):
        self.expect(self.verify(), 1)

    def test_unrecognised_names(self):
        for ref in ("refs/heads/main", "refs/heads/release", "refs/heads/staging", "refs/heads/",
                    "refs/heads/uni-", "refs/heads/uni-x", "refs/heads/prod-1-x", "uni-3566-slug",
                    "refs/heads/a/b/uni-1", "refs/heads/fix/", "refs/heads/fix/a/main",
                    "refs/heads/uni-1-a\n", "refs/tags/fix/x", "refs/heads/xuni-1"):
            with self.subTest(ref):
                self.assertFalse(gate.is_work_branch(ref))


class UndeclaredRepositoryIsRetested(PushFixture):
    FIXTURE = shared.Fixture  # no .github/pr-release-gate-full-suite

    def test_a_work_branch_push_runs_them(self):
        self.expect(self.verify(published=[WORK]), 1)
        self.expect(self.pre_push(WORK), 1)
        self.expect(self.verify(published=[]), 1)


class CarriedReceiptIsRetested(ReceiptFixture):
    def carry(self, command: str) -> None:
        self.rewrite(tests=[{"command": command, "exit_code": 0}])
        self.fx.advance_main()
        self.fx.github_update_branch()
        with shared.github(self.fx, shared.GREEN, []):
            rc, err = shared.resign(self.fx)
        self.assertEqual(rc, 0, err)

    def test_the_commands_run_on_the_commit_the_receipt_was_carried_to(self):
        self.carry(self.runs)
        rc, out = self.verify(published=[WORK])
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.ran(), 1)

    def test_a_command_that_fails_there_refuses(self):
        self.carry("false")
        with self.assertRaisesRegex(ValueError, "verification failed"):
            self.verify(published=[WORK])

    def test_a_command_that_dirties_the_tree_there_refuses(self):
        self.carry("echo x > stray.txt")
        with self.assertRaisesRegex(ValueError, "repo changed while verification reran"):
            self.verify(published=[WORK])


class RecordedResultsAreAlwaysRead(ReceiptFixture):
    BAD = {
        "missing": None,
        "empty": [],
        "not a list": {"command": "test -d .", "exit_code": 0},
        "not objects": ["true"],
        "no command": [{"exit_code": 0}],
        "blank command": [{"command": "  ", "exit_code": 0}],
        "command is not text": [{"command": 7, "exit_code": 0}],
        "no exit code": [{"command": "test -d ."}],
        "failed": [{"command": "test -d .", "exit_code": 1}],
        "exit code is text": [{"command": "test -d .", "exit_code": "0"}],
        "exit code is false": [{"command": "test -d .", "exit_code": False}],
        "exit code is a float": [{"command": "test -d .", "exit_code": 0.0}],
        "second one failed": [{"command": "test -d .", "exit_code": 0},
                              {"command": "test -d .", "exit_code": 1}],
    }

    def test_bad_results_refuse_on_every_caller(self):
        for label, tests in self.BAD.items():
            for rerun in (True, False):
                with self.subTest(label, rerun_tests=rerun):
                    self.rewrite(tests=tests)
                    with self.assertRaisesRegex(ValueError, "missing or failed tests"):
                        self.verify(rerun_tests=rerun, published=[WORK])

    def test_a_recorded_no_op_refuses_on_every_caller(self):
        # A receipt issued before RA-7255 may carry `true`; verify reads it and refuses.
        for command in ("true", ":", "exit 0"):
            for rerun in (True, False):
                with self.subTest(command, rerun_tests=rerun):
                    self.rewrite(tests=[{"command": command, "exit_code": 0}])
                    with self.assertRaisesRegex(ValueError, "cannot fail"):
                        self.verify(rerun_tests=rerun, published=[WORK])

    def test_a_good_list_passes_on_every_caller(self):
        for rerun in (True, False):
            with self.subTest(rerun_tests=rerun):
                self.rewrite(tests=[{"command": "test -d .", "exit_code": 0}] * 2)
                rc, out = self.verify(rerun_tests=rerun, published=[WORK])
                self.assertEqual(rc, 0, out)


class NothingElseGotWeaker(ReceiptFixture):
    def setUp(self):
        super().setUp()
        self.rewrite(tests=[{"command": self.runs, "exit_code": 0}])

    def refused(self, words: str) -> None:
        with self.assertRaisesRegex(ValueError, words):
            self.verify(published=[WORK])
        self.assertEqual(self.ran(), 0)

    def test_a_commit_after_the_receipt(self):
        (self.work / "app.py").write_text("later = 1\n")
        shared.commit(self.work, "later")
        self.refused("stale for current HEAD")

    def test_an_edited_receipt(self):
        path = gate.receipt_path(self.work)
        path.write_text(path.read_text().replace('"codex"', '"other"'))
        self.refused("signature")

    def test_an_edited_review_report(self):
        path = self.fx.state / f"review-{self.fx.old_head}.json"
        path.write_text(path.read_text() + "\n")
        self.refused("review report changed")

    def test_an_edited_mirror_report(self):
        path = self.fx.state / f"mirror-{self.fx.old_head}.json"
        path.write_text(path.read_text() + "\n")
        self.refused("ci-mirror report changed")

    def test_a_dirty_tree(self):
        (self.work / "app.py").write_text("dirty = 1\n")
        self.refused("dirty worktree")

    def test_an_old_receipt(self):
        old = datetime.now(timezone.utc) - gate.MAX_AGE - timedelta(minutes=1)
        self.rewrite(issued_at=old.isoformat())
        self.refused("receipt evidence is stale")

    def test_a_push_of_another_commit(self):
        with self.assertRaises(ValueError):
            self.verify(pushed_commits=[self.fx.old_base], published=[WORK])
        self.assertEqual(self.ran(), 0)


if __name__ == "__main__":
    unittest.main()
