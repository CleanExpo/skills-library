"""RA-7253: the receipt binds a COMMIT, so a push must publish that commit.

verify_receipt compared the receipt to `rev-parse HEAD`, never to the ref being pushed, so a valid
receipt at reviewed head Y also released `git push origin HEAD~1:refs/heads/main`.

The fixture holds a genuinely signed receipt for head Y whose review report is deliberately
absent. A push that reaches the later checks therefore fails with "review report is missing";
a push refused by the ref binding fails with a message naming the commit it would publish. The
two messages tell a binding refusal from a fixture that is simply broken (the positive control).
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gate_ra7253", ROOT / "scripts/pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

BINDING = "publishes"
LATER_CHECK = "independent review report is missing"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True,
                          check=True).stdout.strip()


class PushBindsPushedRef(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "base.txt").write_text("base\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "switch", "-qc", "feature")
        (self.repo / "one.txt").write_text("one\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "reviewed change")
        git(self.repo, "branch", "otherbranch", "HEAD~1")  # an unreviewed commit
        self.old_state, self.old_key = gate.STATE_DIR, gate.KEY_PATH
        gate.STATE_DIR = base / "state"
        gate.KEY_PATH = base / "state" / "key"
        gate.STATE_DIR.mkdir(parents=True)
        gate.KEY_PATH.write_bytes(b"unit-test-placeholder")
        self.root, self.head, self.base = gate.repo_state(self.repo)
        receipt = {"schema": gate.SCHEMA, "root": str(self.root), "head_sha": self.head,
                   "base_sha": self.base, "primary_agent": "claude", "reviewer_agent": "codex",
                   "issued_at": datetime.now(timezone.utc).isoformat(),
                   "review_report_path": str(base / "absent.json"),
                   "review_report_sha256": "0" * 64, "tests": []}
        receipt["signature"] = gate.sign(receipt)
        gate.receipt_path(self.root).parent.mkdir(parents=True, exist_ok=True)
        gate.receipt_path(self.root).write_text(json.dumps(receipt))
        self.base_dir = base
        self._orig = gate.ensure_branch_not_reused
        gate.ensure_branch_not_reused = lambda *a, **k: None  # no gh in this test

    def tearDown(self):
        gate.ensure_branch_not_reused = self._orig
        gate.STATE_DIR, gate.KEY_PATH = self.old_state, self.old_key
        self.tmp.cleanup()

    def verify(self, command=None, pushed=()):
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                gate.verify_receipt(self.root, rerun_tests=False, push_command=command,
                                    pushed_commits=pushed)
            except Exception as exc:
                return str(exc)
        return ""

    def cmd(self, tail: str) -> str:
        return f'git -C "{self.root}" push {tail}'.rstrip()

    def test_control_reviewed_commit_reaches_later_checks(self):
        for tail in ("", "origin feature", "origin feature:refs/heads/main",
                     "origin HEAD:refs/heads/main", f"origin {self.head}:refs/heads/x"):
            with self.subTest(tail=tail):
                self.assertIn(LATER_CHECK, self.verify(self.cmd(tail)))

    def test_other_commits_and_refs_are_refused(self):
        for tail in ("origin HEAD~1:refs/heads/main", "origin otherbranch",
                     "origin otherbranch:refs/heads/main", "origin main",
                     f"origin {self.head}~1:refs/heads/x", "origin doesnotexist"):
            with self.subTest(tail=tail):
                message = self.verify(self.cmd(tail))
                self.assertNotIn(LATER_CHECK, message)
                self.assertTrue(message, "push was allowed through")

    def test_only_named_harmless_flags_are_read(self):
        # git accepts any unambiguous prefix of a long option (`--al` is `--all`), so a
        # deny-list of flag spellings can never be complete: unknown flags must refuse.
        for tail in ("--al origin", "--mir origin", "--tag origin", "--pru origin",
                     "--follow origin", "--del origin main", "--no-such-flag origin",
                     "-ux origin feature"):
            with self.subTest(tail=tail):
                message = self.verify(self.cmd(tail))
                self.assertNotIn(LATER_CHECK, message)
                self.assertTrue(message, "push was allowed through")
        for tail in ("-u origin feature", "--set-upstream origin feature", "-q origin",
                     "--dry-run origin feature", "-n origin feature"):
            with self.subTest(control=tail):
                self.assertIn(LATER_CHECK, self.verify(self.cmd(tail)))

    def test_unresolvable_forms_are_refused(self):
        for tail in ("--all origin", "--mirror origin", "origin +feature",
                     "origin +feature:refs/heads/main", "--tags origin",
                     "origin :refs/heads/feature", "origin --delete main"):
            with self.subTest(tail=tail):
                message = self.verify(self.cmd(tail))
                self.assertNotIn(LATER_CHECK, message)
                self.assertTrue(message, "push was allowed through")

    def test_bare_push_under_matching_default_is_refused(self):
        git(self.root, "config", "push.default", "matching")
        message = self.verify(self.cmd(""))
        self.assertNotIn(LATER_CHECK, message)
        self.assertIn("push.default", message)

    def test_config_that_widens_or_redirects_a_push_is_refused(self):
        # Class: git derives refs from configuration the typed command never shows.
        for key, value in (("remote.origin.push", "otherbranch:refs/heads/leak"),
                           ("remote.origin.mirror", "true"),
                           ("push.followTags", "true"),
                           ("push.default", "nothing")):
            for tail in ("", "origin", "origin feature"):
                if key == "push.default" and tail == "origin feature":
                    continue  # a named refspec does not consult push.default
                with self.subTest(key=key, tail=tail):
                    git(self.root, "config", key, value)
                    try:
                        message = self.verify(self.cmd(tail))
                    finally:
                        git(self.root, "config", "--unset-all", key)
                    self.assertNotIn(LATER_CHECK, message)
                    self.assertTrue(message, "push was allowed through")

    def test_remote_named_tag_with_a_bound_refspec_passes(self):
        self.assertIn(LATER_CHECK, self.verify(self.cmd("tag HEAD:refs/heads/main")))

    def test_pre_push_commits_are_bound(self):
        other = git(self.root, "rev-parse", "otherbranch")
        zero = "0" * 40
        self.assertIn(LATER_CHECK, self.verify(pushed=[self.head]))
        message = self.verify(pushed=[other])
        self.assertIn(BINDING, message)
        self.assertNotIn(LATER_CHECK, message)
        refs = self.base_dir / "refs.txt"
        refs.write_text(f"refs/heads/x {other} refs/heads/main {zero}\n"
                        f"refs/heads/gone {zero} refs/heads/old {other}\n")
        self.assertEqual(gate.pre_push_commits(refs), [other])
        refs.write_text("garbage\n")
        with self.assertRaises(ValueError):
            gate.pre_push_commits(refs)

    def test_hook_passes_the_typed_push_to_verify(self):
        seen = {}
        original = gate.verify_receipt
        gate.verify_receipt = lambda *a, **k: seen.update(k) or 0
        cwd = os.getcwd()
        try:
            payload = json.dumps({"tool_name": "Bash", "tool_input": {
                "command": self.cmd("origin HEAD~1:refs/heads/main"), "cwd": str(self.root)}})
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                import sys
                old_stdin, sys.stdin = sys.stdin, io.StringIO(payload)
                try:
                    gate._hook()
                finally:
                    sys.stdin = old_stdin
        finally:
            gate.verify_receipt = original
            os.chdir(cwd)
        self.assertIn("HEAD~1:refs/heads/main", seen.get("push_command") or "")


if __name__ == "__main__":
    unittest.main()
