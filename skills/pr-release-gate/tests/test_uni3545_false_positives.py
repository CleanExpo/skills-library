"""UNI-3545: three hook refusals that were false positives, and the real refusals beside them.

1. `gh pr create --body-file <path containing -Recovery->` was refused as `--repo`: the hook
   searched raw text for `-R`. Only a real `-R` / `--repo` flag token may refuse.
2. `git push origin <sha>:refs/backup/<name>` was refused as a release push. NOT waived here:
   two review rounds showed the hook cannot see a remote symbolic ref (live or dangling) that
   turns such a push into a branch update, so it still needs a receipt (a named limit, pinned
   by BackupRefPushStillNeedsAReceipt below).
3. `gh pr create --head <branch>` was checked against the receipt and HEAD of the shell's
   current worktree, not the worktree that has <branch> checked out.

The receipt fixtures are genuinely signed but name an absent review report, so a command that
gets past the receipt binding fails with "independent review report is missing"; a command
bound to the wrong worktree fails earlier with another message. The two messages tell the
binding apart from a broken fixture (positive control), as in test_push_binds_pushed_ref.py.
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
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gate_uni3545", ROOT / "scripts/pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

LATER_CHECK = "independent review report is missing"
NO_RECEIPT = "missing exact-SHA PR release receipt"
REPO_FLAG = "not --repo"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True,
                          check=True).stdout.strip()


class Fixture(unittest.TestCase):
    """A repository on branch `a`, a second worktree on branch `b`, a local-only branch `c`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.base = base
        self.repo = base / "repo-Recovery-20261114"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "base.txt").write_text("base\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "remote", "add", "origin", str(base / "remote.git"))
        git(self.repo, "switch", "-qc", "b")
        (self.repo / "b.txt").write_text("b\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "b change")
        git(self.repo, "switch", "-qc", "a", "main")
        (self.repo / "a.txt").write_text("a\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "a change")
        git(self.repo, "branch", "c", "main")
        self.wt_b = base / "wt-b"
        git(self.repo, "worktree", "add", "-q", str(self.wt_b), "b")
        self.old = (gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused, os.getcwd())
        gate.STATE_DIR = base / "state"
        gate.KEY_PATH = base / "state" / "key"
        gate.STATE_DIR.mkdir(parents=True)
        gate.KEY_PATH.write_bytes(b"unit-test-placeholder")
        gate.ensure_branch_not_reused = lambda *a, **k: None  # no gh in this test

    def tearDown(self):
        gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused, cwd = self.old
        os.chdir(cwd)
        self.tmp.cleanup()

    def receipt(self, worktree: Path) -> None:
        root, head, base = gate.repo_state(worktree)
        receipt = {"schema": gate.SCHEMA, "root": str(root), "head_sha": head, "base_sha": base,
                   "primary_agent": "claude", "reviewer_agent": "codex",
                   "issued_at": datetime.now(timezone.utc).isoformat(),
                   "review_report_path": str(self.base / "absent.json"),
                   "review_report_sha256": "0" * 64, "tests": []}
        receipt["signature"] = gate.sign(receipt)
        path = gate.receipt_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(receipt))

    def hook(self, command: str, cwd: Path | None = None) -> tuple[int, str]:
        payload = {"tool_name": "Bash",
                   "tool_input": {"command": command, "cwd": str(cwd or self.repo)}}
        err, out = io.StringIO(), io.StringIO()
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(json.dumps(payload))
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                code = gate._hook()
        finally:
            sys.stdin = old_stdin
            os.chdir(self.old[3])
        return code, err.getvalue()


class RepoFlagIsAToken(Fixture):
    """Case 1: only a real -R / --repo flag refuses."""

    BODY = "/Volumes/X/Mission-Control-Recovery-20261114/scratchpad/pr-body.md"

    def test_r_inside_a_path_is_not_a_repo_flag(self):
        for command in (
            f"gh pr create --draft --title t --body-file '{self.BODY}'",
            f'gh pr create --draft --title t --body-file "{self.BODY}"',
            f"gh pr create --draft --title t --body-file {self.BODY}",
            "gh pr create --draft --title 'fix -Rx parsing' --body-file b.md",
        ):
            self.assertFalse(gate.gh_names_repo(command), command)
            code, err = self.hook(command)
            self.assertEqual(code, 2, command)  # no receipt here: still refused, but not as --repo
            self.assertNotIn(REPO_FLAG, err, command)
            self.assertIn(NO_RECEIPT, err, command)

    def test_real_repo_flags_still_refused(self):
        for command in (
            "gh pr create -R CleanExpo/X --draft",
            "gh pr create --repo CleanExpo/X --draft",
            "gh pr create --repo=CleanExpo/X --draft",
            "gh pr create -RCleanExpo/X --draft",
            "gh pr create -R=CleanExpo/X --draft",
            "gh -R CleanExpo/X pr create --draft",
            "gh --repo CleanExpo/X pr ready 12",
            "gh pr create -dR CleanExpo/X",
            "gh pr create --draft '-R' CleanExpo/X",
            f"gh pr create --body-file '{self.BODY}' -R CleanExpo/X",
            "gh pr merge 12 -R CleanExpo/X",
        ):
            self.assertTrue(gate.gh_names_repo(command), command)
            code, err = self.hook(command)
            self.assertEqual(code, 2, command)
            self.assertIn(REPO_FLAG, err, command)

    def test_repo_flag_hidden_in_a_shell_string_still_refused(self):
        for command in ('bash -c "gh -R CleanExpo/X pr create"',
                        "sh -c 'gh pr create --repo CleanExpo/X'"):
            code, _err = self.hook(command)
            self.assertEqual(code, 2, command)

    def test_update_branch_uses_the_same_rule(self):
        code, err = self.hook("gh pr update-branch 12 -R CleanExpo/X")
        self.assertEqual(code, 2)
        self.assertIn(REPO_FLAG, err)

    def test_unparseable_command_keeps_the_raw_verdict(self):
        self.assertTrue(gate.gh_names_repo("gh pr create -R CleanExpo/X 'unterminated"))


class BackupRefPushStillNeedsAReceipt(Fixture):
    """Case 2 is a named limit: a refs/backup/* push is decided like every other push."""

    def test_backup_push_still_needs_a_receipt(self):
        sha = git(self.repo, "rev-parse", "main")
        code, err = self.hook(f"git push origin {sha}:refs/backup/main-before-rewrite")
        self.assertEqual(code, 2)
        self.assertIn(NO_RECEIPT, err)


class ReceiptFollowsHeadBranch(Fixture):
    """Case 3: `gh pr create --head <branch>` is bound to the worktree that has <branch>."""

    def test_head_resolves_to_its_worktree(self):
        self.receipt(self.wt_b)  # receipt only where `b` is checked out
        for command in ("gh pr create --draft --head b", "gh pr create --draft --head=b",
                        "gh pr create --draft -H b", "gh pr create --draft -Hb",
                        "gh pr create -dH b", "gh pr create --head b --title t -B main -d"):
            self.assertEqual(gate.release_targets(command, str(self.repo)),
                             [str(self.wt_b.resolve())], command)
            code, err = self.hook(command, cwd=self.repo)
            self.assertEqual(code, 2, command)
            self.assertIn(LATER_CHECK, err, command)  # the binding passed in wt-b

    def test_receipt_of_the_shell_worktree_never_releases_another_branch(self):
        self.receipt(self.repo)  # valid receipt for `a`, the shell's worktree
        control_code, control_err = self.hook("gh pr create --draft", cwd=self.repo)
        self.assertEqual(control_code, 2)
        self.assertIn(LATER_CHECK, control_err)  # positive control: `a`'s receipt binds `a`
        code, err = self.hook("gh pr create --draft --head b", cwd=self.repo)
        self.assertEqual(code, 2)
        self.assertNotIn(LATER_CHECK, err)
        self.assertIn(NO_RECEIPT, err)

    def test_branch_without_a_worktree_is_refused_by_name(self):
        self.receipt(self.repo)
        for command in ("gh pr create --draft --head c",
                        "gh pr create --draft --head no-such-branch"):
            code, err = self.hook(command, cwd=self.repo)
            self.assertEqual(code, 2, command)
            self.assertNotIn(LATER_CHECK, err, command)
            self.assertIn("not checked out in any worktree", err, command)

    def test_unreadable_head_is_refused(self):
        self.receipt(self.repo)
        for command in ("gh pr create -d --head owner:b", "gh pr create -d --head b --head a",
                        "gh pr create -d --head", "gh pr create -d -H ''"):
            code, err = self.hook(command, cwd=self.repo)
            self.assertEqual(code, 2, command)
            self.assertNotIn(LATER_CHECK, err, command)
            if command != "gh pr create -d --head":  # no value: the shared reader refuses first
                self.assertNotIn("only as a draft", err, command)  # refused by the head reader

    def test_no_head_keeps_the_shell_worktree(self):
        self.assertEqual(gate.release_targets("gh pr create --draft", str(self.repo)),
                         [str(self.repo.resolve())])
        self.assertEqual(gate.release_targets("gh pr create --draft --head a", str(self.repo)),
                         [str(self.repo.resolve())])
        # A value that only looks like --head belongs to another flag.
        self.assertEqual(gate.release_targets("gh pr create --title '--head b'", str(self.repo)),
                         [str(self.repo.resolve())])
        self.assertEqual(gate.release_targets("gh pr create -t -H", str(self.repo)),
                         [str(self.repo.resolve())])
        # gh's --attach takes a value, so `--attach --head b` attaches a file named --head.
        self.assertEqual(gate.release_targets("gh pr create --attach --head b", str(self.repo)),
                         [str(self.repo.resolve())])
        self.assertEqual(gate.release_targets("gh pr create --future-flag x", str(self.repo)),
                         [str(self.repo.resolve())])

    def test_head_flag_before_create_is_refused(self):
        self.receipt(self.repo)
        for command in ("gh pr --head=b create", "gh --head=b pr create", "gh -Hb pr create",
                        "gh pr -H b create --draft"):
            # `gh pr -H b create` reads `b` as the subcommand, which the literal-subcommand
            # rule refuses before any target is resolved; the others reach this reader.
            if command != "gh pr -H b create --draft":
                with self.assertRaises(ValueError, msg=command):
                    gate.release_targets(command, str(self.repo))
            code, err = self.hook(command, cwd=self.repo)
            self.assertEqual(code, 2, command)
            self.assertNotIn(LATER_CHECK, err, command)  # never bound to the shell's receipt

    def test_value_flags_and_unknown_flags_beside_head(self):
        self.assertEqual(
            gate.release_targets("gh pr create --attach f.png --head b", str(self.repo)),
            [str(self.wt_b.resolve())])
        # A flag this gate does not know may swallow the next word, so the branch is unreadable.
        for command in ("gh pr create --future-flag --head b", "gh pr create -X --head b",
                        "gh pr create --head b --future-flag"):
            with self.assertRaises(ValueError, msg=command):
                gate.release_targets(command, str(self.repo))
            self.receipt(self.wt_b)
            code, err = self.hook(command, cwd=self.repo)
            self.assertEqual(code, 2, command)
            self.assertNotIn(LATER_CHECK, err, command)


# --- UNI-3547: an agent opens a PR only as a draft -------------------------------------------
# skills-library #286 added a Tier 2 auto-merge lane. Once repository auto-merge is on, a Tier 2
# PR an agent opened READY could merge without Phill clicking Ready (#285, #287 and #290 were
# all opened ready on 24/11/2026). The hook now refuses `gh pr create` unless gh itself would
# read --draft as true, and the gate's own `pr-create` subcommand always passes --draft.
DRAFT_REFUSAL = "only as a draft"


class NonDraftCreateRefused(Fixture):
    """Every spelling gh reads as NOT a draft is refused with the draft message, even with a
    valid receipt in place (so the receipt cannot be what refuses it)."""

    def test_non_draft_create_is_refused(self):
        self.receipt(self.repo)
        for command in (
            "gh pr create --title t --body b",
            "gh pr create --fill",
            "gh pr create -f",
            "gh pr create --draft=false --title t",         # gh: --draft=false is not a draft
            "gh pr create --draft --draft=false --title t",  # the last value wins
            "gh pr create -d=false --title t",
            "gh pr create -d -d=0",
            "gh pr create --draft=yes",                       # not a value gh reads as true
            "gh pr create --title --draft --body b",          # --draft is the title's value
            "gh pr create -t --draft",
            "gh pr create -t d -b b",                         # `d` here is the title
            "gh pr create --fill -- --draft",                 # after --, not a flag
            "gh pr --draft create --title t",                 # before `create`: not read
            "gh pr create --no-such-flag --draft",            # an unknown flag may take --draft
            "gh pr create -X --draft",
        ):
            code, err = self.hook(command)
            self.assertEqual(code, 2, command)
            self.assertIn(DRAFT_REFUSAL, err, command)
            self.assertNotIn(LATER_CHECK, err, command)

    def test_non_draft_create_inside_wsl_is_refused_here(self):
        """The rule is decided on this side, whatever gate version WSL has installed."""
        asked = []
        with mock.patch.object(gate, "wsl_delegated_hook", lambda *a, **k: asked.append(a) or 0):
            code, err = self.hook("wsl.exe -d Ubuntu -- gh pr create --title t --body b")
            self.assertEqual(code, 2)
            self.assertIn(DRAFT_REFUSAL, err)
            self.assertEqual(asked, [])
            # positive control: the same call as a draft is handed to the WSL gate
            code, err = self.hook("wsl.exe -d Ubuntu -- gh pr create --draft --title t --body b")
            self.assertEqual(code, 0, err)
            self.assertEqual(len(asked), 1)


class DraftCreateReachesTheReceipt(Fixture):
    """Positive control: a real draft passes the draft rule and goes on to the receipt check
    (the fixture's receipt names an absent report, so it stops at LATER_CHECK)."""

    def test_draft_create_is_not_refused_as_non_draft(self):
        self.receipt(self.repo)
        for command in (
            "gh pr create --draft --title t --body b",
            "gh pr create --title t --body b --draft",
            "gh pr create -d --title t",
            "gh pr create -df",
            "gh pr create -fd",
            "gh pr create -dt title",
            "gh pr create --draft=true",
            "gh pr create -d=true",
            "gh pr create --draft=false --draft",            # the last value wins
        ):
            code, err = self.hook(command)
            self.assertEqual(code, 2, command)
            self.assertNotIn(DRAFT_REFUSAL, err, command)
            self.assertIn(LATER_CHECK, err, command)


class PrCreateSubcommandIsDraft(unittest.TestCase):
    """Pin, not red-first: `pr_release_gate.py pr-create` already passes --draft (RA-7106). This
    keeps it that way."""

    def test_pr_create_subcommand_passes_draft(self):
        commands = []

        def run(command, **kwargs):
            commands.append(command)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(gate, "verify_receipt", lambda *a, **k: 0), \
                mock.patch.object(gate, "ensure_branch_not_reused", lambda *a, **k: None), \
                mock.patch.object(gate, "publish_if_required", lambda *a, **k: 0), \
                mock.patch.object(gate, "head_github_problems", lambda *a, **k: []), \
                mock.patch.object(gate, "run_git", lambda *a, **k: "feature"), \
                mock.patch.object(gate, "subprocess", SimpleNamespace(run=run)), \
                contextlib.redirect_stdout(io.StringIO()):
            old = os.getcwd()
            try:
                args = argparse.Namespace(repo_path=tmp, base="main", title="--title-like",
                                          body_file="body.md")
                self.assertEqual(gate.pr_create(args), 0)
            finally:
                os.chdir(old)
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0][:4], ["gh", "pr", "create", "--draft"])


if __name__ == "__main__":
    unittest.main()
