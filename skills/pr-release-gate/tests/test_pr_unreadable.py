"""A read that failed is never an empty or a good one (UNI-3748, spec 9.3 and 9.10, AC-5).

Each needed read made unreadable gives UNKNOWN, changes no card and queues none. The board
script is the real one over a stand-in ssh (pr_owner_harness.py). The guards that keep a card
as it is are watched failing on a mutant of a copy of pr_shepherd.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import pr_owner_harness as h
import strict_main

MEMORY = "CleanExpo__RestoreAssist-merge-cards.json"
GONE_ID = "MAC-MERGE-READY-RESTOREASSIST-9"
NO_GUARDS = (('        if plan["unreadable"] or shared["board_error"]:\n', '        if plan["unreadable"]:\n'),
             ('    if entry["class"] == "UNKNOWN":\n        return ""\n', ""),
             ('            if cls == "UNKNOWN":\n                continue\n', ""))


class Case(unittest.TestCase):
    def sandbox(self, *rows, edits=()):
        """A signed PR #2715 and a merged #9, each with a merge card on the board and in this
        machine's memory: both are things a run could wrongly change."""
        sb = h.Sandbox(self)
        for old, new in edits:
            sb.edit("pr_shepherd.py", old, new)
        sb.seed(h.merge_row(), h.merge_row(GONE_ID, 9), *rows)
        sb.prs(h.ready(), h.pr(9, "9" * 40, state="MERGED", unlisted=True))
        sb.state.mkdir(parents=True)
        (sb.state / MEMORY).write_text(json.dumps(
            {"2715": {"head": "a" * 40, "kind": "ready"}, "9": {"head": "9" * 40, "kind": "ready"}}))
        return sb

    def unchanged(self, sb, r, before):
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("READY FOR PHILL", r.stdout)
        self.assertIn("UNKNOWN", r.stdout, r.stderr)
        self.assertEqual(sb.board.read_bytes(), before, "the board was changed after a failed read\n" + r.stdout)
        self.assertFalse((sb.state / "board-outbox.json").exists(), "a card was queued after a failed read")

    def board_unreadable(self, how, edits=()):
        sb = self.sandbox(edits=edits)
        if how == "unreachable":
            sb.flag("ssh.down")
        elif how == "empty":
            sb.flag("ssh.empty")
        elif how == "cut off":
            sb.board.write_bytes(sb.board.read_bytes()[:40])
        else:
            sb.board.write_text('{"jobs": []}')
        before = sb.board.read_bytes()
        r = sb.shepherd()
        self.assertIn("the board could not be read", r.stdout, r.stderr)
        self.unchanged(sb, r, before)
        return r


class LocalReads(unittest.TestCase):
    """UNI-3748 1b review: a read of this machine that failed is not "there is none"."""

    def test_worktrees_that_cannot_be_listed_raise_no_receipt_card(self):
        sb = h.Sandbox(self)
        sb.prs(h.pr())
        not_a_clone = sb.root / "not-a-clone"
        not_a_clone.mkdir()
        r = sb.shepherd(local=str(not_a_clone))
        self.assertNotIn("MAC-RECEIPT-RESTOREASSIST-2715", sb.rows(), "a receipt card was raised\n" + r.stdout)
        self.assertIn("UNKNOWN: the local worktrees could not be read", r.stdout, r.stderr)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_no_checkout_on_this_machine_raises_the_receipt_card(self):
        # the control: no folder at all is a fact, not a failed read
        sb = h.Sandbox(self)
        sb.prs(h.pr())
        r = sb.shepherd()
        self.assertIn("MAC-RECEIPT-RESTOREASSIST-2715", sb.rows(), r.stdout + r.stderr)

    def unreadable_checkout(self):
        sb = h.Sandbox(self)
        broken = sb.checkout("Synthex", "CleanExpo/Synthex")
        (broken / ".git" / "config").write_text("[core\n")
        return sb.load(self, "pr_shepherd")

    def test_a_checkout_git_cannot_read_is_not_no_checkout(self):
        sh = self.unreadable_checkout()
        with self.assertRaises(RuntimeError):
            sh.checkout("CleanExpo/Synthex", [])

    def test_a_repository_whose_checkout_cannot_be_read_is_unknown(self):
        sh = self.unreadable_checkout()
        with mock.patch.object(sh.receipt_autopublish, "repos", return_value=[("CleanExpo/Synthex", [])]):
            errors = sh.served("", {})[1]
        self.assertIn("CleanExpo/Synthex", errors)

    def refused(self, folder, mode=0):
        """Take the permissions of `folder` away until the case ends."""
        os.chmod(folder, mode)
        self.addCleanup(os.chmod, folder, 0o755)

    def checkout_refused(self, patterns=(), prepare=None):
        sb = h.Sandbox(self)
        sh = sb.load(self, "pr_shepherd")
        self.refused(prepare(sb))
        with self.assertRaises(RuntimeError):
            sh.checkout("CleanExpo/Synthex", [p % sb.root for p in patterns])

    def test_a_checkout_folder_that_refuses_a_look_is_not_no_checkout(self):
        self.checkout_refused(prepare=lambda sb: sb.checkout("Synthex", "CleanExpo/Synthex"))

    def test_a_git_pointer_to_a_folder_that_refuses_a_look_is_not_no_checkout(self):
        def prepare(sb):
            broken = sb.checkout("Synthex", "CleanExpo/Synthex")
            (sb.root / "shelf").mkdir()
            (broken / ".git").rename(sb.root / "shelf" / "git")
            (broken / ".git").write_text("gitdir: %s\n" % (sb.root / "shelf" / "git"))
            return sb.root / "shelf"
        self.checkout_refused(prepare=prepare)

    def test_a_pattern_folder_that_refuses_its_listing_is_not_no_checkout(self):
        def prepare(sb):
            (sb.root / "shelf").mkdir()
            return sb.root / "shelf"
        self.checkout_refused(["%s/shelf/*"], prepare)

    def worktree_under_a_shelf(self):
        sb = h.Sandbox(self)
        local = sb.checkout("Synthex", "CleanExpo/Synthex")
        shelf = sb.root / "shelf"
        shelf.mkdir()

        def git(folder, *args):
            r = sb.run(["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args])
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.strip()
        git(local, "commit", "-q", "--allow-empty", "-m", "x")
        git(local, "worktree", "add", "-q", "-b", "feat", shelf / "wt")
        head = git(shelf / "wt", "rev-parse", "HEAD")
        receipt = Path(git(shelf / "wt", "rev-parse", "--git-path", "pr-release-gate.json"))
        receipt.write_text("{}")
        return sb, sb.load(self, "pr_shepherd"), local, shelf, head, receipt

    def test_a_worktree_that_can_be_looked_at_holds_the_receipt(self):
        # the control for the two cases below
        _, sh, local, shelf, head, _ = self.worktree_under_a_shelf()
        self.assertEqual(sh.worktree_with_receipt(str(local), head), str(shelf / "wt"))

    def test_a_listed_worktree_that_refuses_a_look_is_not_no_receipt(self):
        _, sh, local, shelf, head, _ = self.worktree_under_a_shelf()
        self.refused(shelf)
        with self.assertRaises(RuntimeError):
            sh.worktree_with_receipt(str(local), head)

    def test_a_receipt_that_refuses_a_look_is_not_no_receipt(self):
        sb, sh, local, _, head, receipt = self.worktree_under_a_shelf()
        vault = sb.root / "vault"
        vault.mkdir()
        receipt.rename(vault / "receipt.json")
        receipt.symlink_to(vault / "receipt.json")
        self.refused(vault)
        with self.assertRaises(RuntimeError):
            sh.worktree_with_receipt(str(local), head)

    def alive(self, code, out, err):
        sh = h.Sandbox(self).load(self, "pr_shepherd")
        with mock.patch.object(sh, "run", return_value=subprocess.CompletedProcess([], code, out, err)):
            return sh.lane_alive(4242)

    def test_a_process_list_that_is_refused_does_not_say_the_lane_ended(self):
        self.assertTrue(self.alive(1, "", "ps: operation not permitted"))
        self.assertTrue(self.alive(2, "", ""))

    def test_no_such_process_says_the_lane_ended(self):
        # the control
        self.assertFalse(self.alive(1, "", ""))
        self.assertFalse(self.alive(0, "/usr/bin/other\n", ""))


class Board(Case):
    def test_a_readable_board_with_no_pr_card_allows_ready_and_closes_the_merged_card(self):
        # the positive control: with every read good, this same run changes the board
        sb = self.sandbox()
        r = sb.shepherd()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("READY FOR PHILL", r.stdout)
        self.assertEqual(sb.rows()[GONE_ID]["status"], "superseded")
        self.assertEqual(sb.rows()[h.MERGE_ID]["status"], "todo")

    def test_an_unreachable_board(self):
        self.board_unreadable("unreachable")

    def test_an_empty_answer_with_exit_0(self):
        self.board_unreadable("empty")

    def test_a_cut_off_board_file(self):
        self.board_unreadable("cut off")

    def test_a_board_with_zero_rows(self):
        self.board_unreadable("zero rows")

    def test_a_malformed_hold_record_is_held_and_withdraws_the_card(self):
        broken = dict(h.pr_card(), holds=[{"kind": "review"}])
        sb = self.sandbox(broken)
        r = sb.shepherd()
        self.assertIn("REVIEW HELD", r.stdout, r.stderr)
        self.assertIn("hold record unreadable", r.stdout)
        self.assertEqual(sb.rows()[h.MERGE_ID]["status"], "superseded")

    def test_a_queue_of_unsent_holds_that_cannot_be_read_makes_the_board_unknown(self):
        sb = self.sandbox()
        (sb.state / "board-holds-outbox.json").write_text("[{")
        before = sb.board.read_bytes()
        r = sb.shepherd()
        self.assertIn("UNKNOWN", r.stdout, r.stderr)
        self.unchanged(sb, r, before)


class GitHub(Case):
    def failing(self, needle, pr):
        sb = h.Sandbox(self)
        sb.seed(h.merge_row())
        sb.prs(pr)
        sb.world["fail"] = [needle]
        sb.save_world()
        before = sb.todo_ids()
        r = sb.shepherd()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("-> UNKNOWN", r.stdout, r.stderr)
        self.assertEqual(sb.todo_ids(), before, r.stdout)
        return sb, r

    def test_a_failed_pr_read(self):
        self.failing("api graphql", h.ready())

    def test_a_failed_publisher_read(self):
        _, r = self.failing("api user", h.ready())
        self.assertIn("publisher account could not be read", r.stdout)

    def test_a_held_pr_whose_read_fails_still_fails_the_run(self):
        # a recorded hold applies without the read, so it is not UNKNOWN: the run is still not clean
        sb = h.Sandbox(self)
        sb.seed(h.pr_card(h.hold()))
        sb.prs(h.ready())
        sb.world["fail"] = ["api graphql"]
        sb.save_world()
        r = sb.shepherd()
        self.assertIn("REVIEW HELD", r.stdout, r.stderr)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_a_failed_behind_main_read(self):
        sb, r = self.failing("/compare/", h.red(author="app/dependabot", behind=3))
        self.assertNotIn("0 behind", r.stdout)
        self.assertEqual([x for x in sb.log("gh.log") if x.startswith("pr comment")], [])

    def test_a_failed_author_read_on_a_green_unsigned_pr(self):
        sb, _ = self.failing("/pulls/", h.pr())
        self.assertNotIn(h.RECEIPT_ID, sb.rows())

    def test_a_failed_jobs_read(self):
        self.failing("/jobs", h.red())

    def test_a_failed_commit_date_read(self):
        self.failing("commits/%s --jq" % ("a" * 40), h.pr())


class MutantsGoRed(Case):
    def test_acting_without_the_guards_changes_cards_after_an_unreadable_board(self):
        with self.assertRaisesRegex(AssertionError, "after a failed read"):
            self.board_unreadable("unreachable", edits=NO_GUARDS)


if __name__ == "__main__":
    strict_main.main()
