"""A read that failed is never an empty or a good one (UNI-3748, spec 9.3 and 9.10, AC-5).

Each needed read made unreadable gives UNKNOWN, changes no card and queues none. The board
script is the real one over a stand-in ssh (pr_owner_harness.py). The guards that keep a card
as it is are watched failing on a mutant of a copy of pr_shepherd.py.
"""
from __future__ import annotations

import json
import unittest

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
