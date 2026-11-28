"""UNI-3613: the first push to a new, empty, private GitHub repository.

Backing up a local project means creating a private repository and pushing to it. The new
repository has no refs, so it has no `origin/main`, and `repo_state` raised
"ambiguous argument 'origin/main'" before any other check ran. No agent could make the push,
and the handover checker has no push template, so it could not be handed over either.

The waiver is narrow. All of these must hold, checked live:
  * the push names a configured remote (not a URL), and that remote lists no refs at all;
  * GitHub reports the repository at that remote's push URL as PRIVATE and empty;
  * every commit the push publishes is the checked-out HEAD.
Anything else falls through to the normal receipt check, which fails closed.

The remote here is a real empty bare repository, so `git ls-remote` is real. Only the GitHub
lookup is replaced, because the test cannot create repositories on GitHub.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gate_uni3613", ROOT / "scripts/pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

WAIVED = "first push to an empty private repository"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True,
                          check=True).stdout.strip()


class FirstPushToEmptyPrivateRemote(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.remote = base / "remote.git"
        git(base, "init", "-q", "--bare", str(self.remote))
        self.repo = base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "one.txt").write_text("one\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "one")
        (self.repo / "two.txt").write_text("two\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "two")
        git(self.repo, "remote", "add", "origin", str(self.remote))
        self.root = Path(git(self.repo, "rev-parse", "--show-toplevel")).resolve()
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.facts = {"visibility": "PRIVATE", "isEmpty": True}
        self.looked_up = []
        self._orig_facts = gate.github_repo_facts
        self._orig_reuse = gate.ensure_branch_not_reused

        def fake_facts(url):
            self.looked_up.append(url)
            if isinstance(self.facts, Exception):
                raise self.facts
            return dict(self.facts)

        gate.github_repo_facts = fake_facts
        gate.ensure_branch_not_reused = lambda *a, **k: None  # no gh in this test

    def tearDown(self):
        gate.github_repo_facts = self._orig_facts
        gate.ensure_branch_not_reused = self._orig_reuse
        self.tmp.cleanup()

    def verify(self, command=None, remote=None, pushed=()):
        """(return code or exception text, stderr)."""
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                kwargs = {"rerun_tests": False, "pushed_commits": pushed}
                if command is not None:
                    kwargs["push_command"] = command
                if remote is not None:
                    kwargs["pre_push_remote"] = remote
                result = gate.verify_receipt(self.root, **kwargs)
            except Exception as exc:
                result = str(exc)
        return result, err.getvalue()

    def cmd(self, tail: str) -> str:
        return f'git -C "{self.root}" push {tail}'.rstrip()

    def assert_waived(self, result, err):
        self.assertEqual(result, 0, f"expected the waiver, got {result!r}")
        self.assertIn(WAIVED, err)

    def assert_gated(self, result, err):
        self.assertNotEqual(result, 0, "push was allowed through")
        self.assertNotIn(WAIVED, err)

    # --- the case the ticket is about -------------------------------------------------------
    def test_typed_first_push_to_empty_private_remote_is_waived(self):
        for tail in ("-u origin main", "origin main", "--set-upstream origin HEAD:refs/heads/main"):
            with self.subTest(tail=tail):
                self.assert_waived(*self.verify(self.cmd(tail)))
        self.assertEqual(self.looked_up[0], str(self.remote))

    def test_pre_push_first_push_to_empty_private_remote_is_waived(self):
        self.assert_waived(*self.verify(remote="origin", pushed=[self.head]))

    # --- everything else is gated as before -------------------------------------------------
    def test_public_or_non_empty_github_repo_is_gated(self):
        for facts in ({"visibility": "PUBLIC", "isEmpty": True},
                      {"visibility": "INTERNAL", "isEmpty": True},
                      {"visibility": "PRIVATE", "isEmpty": False},
                      {"visibility": "PRIVATE"}, {},
                      RuntimeError("gh: could not resolve repository")):
            with self.subTest(facts=facts):
                self.facts = facts
                self.assert_gated(*self.verify(self.cmd("-u origin main")))
                self.assert_gated(*self.verify(remote="origin", pushed=[self.head]))

    def test_remote_that_already_has_refs_is_gated(self):
        git(self.repo, "push", "-q", str(self.remote), "HEAD~1:refs/heads/seed")
        self.assert_gated(*self.verify(self.cmd("-u origin main")))
        self.assert_gated(*self.verify(remote="origin", pushed=[self.head]))

    def test_a_tag_alone_on_the_remote_still_counts_as_not_empty(self):
        git(self.repo, "tag", "v0", "HEAD~1")
        git(self.repo, "push", "-q", str(self.remote), "refs/tags/v0")
        self.assert_gated(*self.verify(self.cmd("-u origin main")))

    def test_push_of_anything_but_head_is_refused(self):
        for tail in ("origin HEAD~1:refs/heads/main", "--all origin", "--mirror origin",
                     "origin +main", "--tags origin"):
            with self.subTest(tail=tail):
                self.assert_gated(*self.verify(self.cmd(tail)))
        self.assert_gated(*self.verify(remote="origin",
                                       pushed=[git(self.repo, "rev-parse", "HEAD~1")]))
        self.assert_gated(*self.verify(remote="origin", pushed=[]))

    def test_url_or_unknown_remote_is_gated(self):
        for tail in (f"{self.remote} main", "nosuchremote main", "", "-u"):
            with self.subTest(tail=tail):
                self.assert_gated(*self.verify(self.cmd(tail)))
        for remote in (str(self.remote), "nosuchremote", "", "-u", "origin;x"):
            with self.subTest(remote=remote):
                self.assert_gated(*self.verify(remote=remote, pushed=[self.head]))

    def test_push_url_is_the_one_checked(self):
        # A separate pushurl means the push goes somewhere other than the fetch URL. The
        # emptiness and GitHub checks must read the place the push actually goes.
        other = Path(self.tmp.name) / "other.git"
        git(Path(self.tmp.name), "init", "-q", "--bare", str(other))
        git(self.repo, "push", "-q", str(other), "HEAD~1:refs/heads/seed")
        git(self.repo, "config", "remote.origin.pushurl", str(other))
        self.assert_gated(*self.verify(self.cmd("-u origin main")))

    def test_remote_with_several_push_urls_is_gated(self):
        # git pushes to EVERY pushurl a remote has. Checking only the first let a push reach
        # an unchecked second destination (Codex review of e4e90f1d, P1).
        second = Path(self.tmp.name) / "second.git"
        git(Path(self.tmp.name), "init", "-q", "--bare", str(second))
        git(self.repo, "config", "--add", "remote.origin.pushurl", str(self.remote))
        git(self.repo, "config", "--add", "remote.origin.pushurl", str(second))
        self.assert_gated(*self.verify(self.cmd("-u origin main")))
        self.assert_gated(*self.verify(remote="origin", pushed=[self.head]))
        # Control: one pushurl alone, empty and private, is still waived.
        git(self.repo, "config", "--unset-all", "remote.origin.pushurl")
        git(self.repo, "config", "remote.origin.pushurl", str(self.remote))
        self.assert_waived(*self.verify(self.cmd("-u origin main")))

    def test_chained_command_is_gated(self):
        self.assert_gated(*self.verify(self.cmd("-u origin main") + " && echo hi"))

    def test_config_that_widens_the_push_is_refused(self):
        git(self.repo, "config", "remote.origin.mirror", "true")
        self.assert_gated(*self.verify(self.cmd("-u origin main")))


if __name__ == "__main__":
    unittest.main()
