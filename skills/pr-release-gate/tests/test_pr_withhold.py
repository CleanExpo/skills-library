"""A class only narrows what the shepherd does (UNI-3748, spec 9.5, AC-8, engineering concurrency).

RULING NEEDED, REVIEW HELD, UNKNOWN and READY, DO FIRST: no attest, no bot lane, no rebase
request. Every class but READY withdraws a plain ready card, except UNKNOWN, which touches no
card. The board is read again just before each action. The shepherd runs against stand-ins
(pr_owner_harness.py); each guard is watched failing on a mutant of a copy, named in this file.
"""
from __future__ import annotations

import unittest

import pr_owner_harness as h
import strict_main

LATE = "board_outbox.hold(%s, %s, %s, 'review', 'https://example.test/late', 'captain')\n"
SNAPSHOT_ONLY = ('    cards, _, error = read_board(replay=False)\n    if error:\n        return f"not started',
                 '    return None\n    cards, _, error = read_board(replay=False)\n    if error:\n'
                 '        return f"not started')


def dependabot(**kw):
    return h.pr(author="app/dependabot", branch="dependabot/npm_and_yarn/left-pad-1.2.4", **kw)


def red_bot(**kw):
    return h.red(author="app/dependabot", behind=3, **kw)


class Case(unittest.TestCase):
    def sandbox(self, *rows, edits=()):
        sb = h.Sandbox(self)
        sb.seed(*rows)
        for old, new in edits:
            sb.edit("pr_shepherd.py", old, new)
        return sb

    def comments(self, sb):
        return [line for line in sb.log("gh.log") if line.startswith("pr comment")]

    def lanes(self, sb):
        path = sb.state / "bot-lanes.json"
        return path.read_text() if path.is_file() else ""

    def withdrawn(self, sb):
        row = sb.rows()[h.MERGE_ID]
        self.assertEqual((row["status"], row["needs_phill"]), ("superseded", False),
                         "the plain ready card is still standing")

    # ---- a signed PR under a hold --------------------------------------------------------

    def held_signed(self, kind, cls, edits=()):
        sb = self.sandbox(h.pr_card(h.hold(kind)), h.merge_row(), edits=edits)
        sb.prs(h.ready())
        r = sb.shepherd()
        self.assertNotIn("READY FOR PHILL", r.stdout, "a held pull request was called ready")
        self.assertIn(cls, r.stdout, r.stderr)
        self.withdrawn(sb)

    # ---- green and unsigned, with a receipt here ------------------------------------------

    def attest_run(self, *rows, edits=()):
        sb = self.sandbox(*rows, edits=edits)
        local, head, log = sb.local_receipt()
        card = [dict(r, holds=[dict(x, head=head) for x in r["holds"]]) if "holds" in r else r for r in rows]
        sb.seed(*card)
        sb.prs(h.pr(head=head))
        r = sb.shepherd(local)
        return sb, r, log.read_text() if log.is_file() else ""

    def not_attested(self, *rows, edits=()):
        sb, r, attested = self.attest_run(*rows, edits=edits)
        self.assertEqual(attested, "", "attest was called\n" + r.stdout)
        return sb, r

    # ---- a bot PR -------------------------------------------------------------------------

    def no_lane(self, *rows, edits=()):
        sb = self.sandbox(*rows, edits=edits)
        sb.prs(dependabot())
        r = sb.shepherd()
        self.assertEqual(self.lanes(sb), "", "a bot lane was started\n" + r.stdout)
        return sb, r

    def no_rebase(self, *rows, edits=()):
        sb = self.sandbox(*rows, edits=edits)
        sb.prs(red_bot())
        r = sb.shepherd()
        self.assertEqual(self.comments(sb), [], "Dependabot was asked to rebase\n" + r.stdout)
        return sb, r

    # ---- a founder step -------------------------------------------------------------------

    def step_goes_first(self, edits=()):
        sb = self.sandbox(h.pr_card(step="apply the production migration"), h.merge_row(), edits=edits)
        sb.prs(h.ready())
        r = sb.shepherd()
        self.assertIn("DO FIRST", r.stdout, r.stderr)
        self.assertNotIn("READY FOR PHILL", r.stdout)
        row = sb.rows()[h.MERGE_ID]
        self.assertIn("Do this first: apply the production migration", row["note"],
                      "the merge card does not put the step first\n" + r.stdout)
        self.assertEqual((row["status"], row["needs_phill"], row["do_first"]), ("todo", True, True))

    # ---- unknown --------------------------------------------------------------------------

    def unknown_touches_nothing(self, edits=()):
        sb = self.sandbox(h.merge_row(), edits=edits)
        local, head, log = sb.local_receipt()
        sb.prs(h.pr(head=head))
        sb.world["fail"] = ["api graphql"]
        sb.save_world()
        before = sb.rows()
        r = sb.shepherd(local)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("UNKNOWN", r.stdout)
        self.assertEqual(sb.rows(), before, "an unknown pull request had a card changed")
        self.assertFalse(log.is_file(), "attest was called for an unknown pull request")


class Controls(Case):
    """Without a hold each action does happen: the cases below can fail."""

    def test_an_unheld_signed_pr_is_called_ready(self):
        sb = self.sandbox()
        sb.prs(h.ready())
        r = sb.shepherd()
        self.assertIn("READY FOR PHILL", r.stdout, r.stderr)
        self.assertEqual(sb.rows()[h.MERGE_ID]["status"], "todo")

    def test_an_unheld_pr_with_a_local_receipt_is_attested(self):
        _, r, attested = self.attest_run()
        self.assertIn("attest --repo-path", attested, r.stdout + r.stderr)

    def test_an_unheld_bot_pr_starts_the_lane(self):
        sb = self.sandbox()
        sb.prs(dependabot())
        r = sb.shepherd()
        self.assertIn("bot lane started", r.stdout, r.stderr)

    def test_an_unheld_red_bot_pr_is_asked_to_rebase(self):
        sb = self.sandbox()
        sb.prs(red_bot())
        r = sb.shepherd()
        self.assertEqual(len(self.comments(sb)), 1, r.stdout + r.stderr)


class Withheld(Case):
    def test_a_signed_pr_under_a_review_hold_is_not_ready_and_loses_its_ready_card(self):
        self.held_signed("review", "REVIEW HELD")

    def test_a_signed_pr_under_a_ruling_hold_is_not_ready_and_loses_its_ready_card(self):
        self.held_signed("ruling", "RULING NEEDED")

    def test_a_held_pr_with_a_local_receipt_is_not_attested(self):
        for kind in ("review", "ruling"):
            self.not_attested(h.pr_card(h.hold(kind)))

    def test_a_held_bot_pr_starts_no_lane(self):
        self.no_lane(h.pr_card(h.hold()))

    def test_a_held_red_bot_pr_is_not_asked_to_rebase(self):
        self.no_rebase(h.pr_card(h.hold()))

    def test_an_open_founder_step_stops_the_attest_the_lane_and_nothing_else_is_started(self):
        self.not_attested(h.pr_card(step="rotate the setting"))
        _, r = self.no_lane(h.pr_card(step="rotate the setting"))
        self.assertIn("a hold or founder step was recorded", r.stdout)
        self.no_rebase(h.pr_card(step="rotate the setting"))

    def test_a_founder_step_is_put_first_on_the_merge_card(self):
        self.step_goes_first()

    def test_unknown_changes_no_card_and_starts_nothing(self):
        self.unknown_touches_nothing()

    def test_a_waiting_pr_loses_its_plain_ready_card(self):
        sb = self.sandbox(h.merge_row())
        sb.prs(h.ready(checks=[{"name": "build", "status": "in_progress"}]))
        r = sb.shepherd()
        self.assertIn("WAITING", r.stdout, r.stderr)
        self.withdrawn(sb)


class LateHold(Case):
    """A hold that lands after the cycle's first board read still stops the action."""

    def late_attest(self, *more):
        planted = ("            skip = still_clear(entry[\"repo\"], number, entry[\"head\"])\n",
                   "            " + LATE % ("entry['repo']", "number", "entry['head']") +
                   "            skip = still_clear(entry[\"repo\"], number, entry[\"head\"])\n")
        sb, r = self.not_attested(edits=(planted, *more))
        self.assertIn("a hold or founder step was recorded", r.stdout, r.stderr)

    def late_lane(self, *more):
        planted = ("        skip = None if dry_run else still_clear(repo, number, head)\n",
                   "        " + LATE % ("repo", "number", "head") +
                   "        skip = None if dry_run else still_clear(repo, number, head)\n")
        self.no_lane(edits=(planted, *more))

    def late_rebase(self, *more):
        planted = ("    skip = still_clear(repo, number, head)\n    if skip:\n        return skip\n    try:\n",
                   "    " + LATE % ("repo", "number", "head") +
                   "    skip = still_clear(repo, number, head)\n    if skip:\n        return skip\n    try:\n")
        self.no_rebase(edits=(planted, *more))

    def test_before_the_attest(self):
        self.late_attest()

    def test_before_the_bot_lane(self):
        self.late_lane()

    def test_before_the_rebase_request(self):
        self.late_rebase()


class MutantsGoRed(LateHold):
    test_before_the_attest = test_before_the_bot_lane = test_before_the_rebase_request = None

    def test_a_snapshot_of_the_first_read_attests_over_a_late_hold(self):
        with self.assertRaisesRegex(AssertionError, "attest was called"):
            self.late_attest(SNAPSHOT_ONLY)

    def test_a_snapshot_of_the_first_read_starts_a_lane_over_a_late_hold(self):
        with self.assertRaisesRegex(AssertionError, "a bot lane was started"):
            self.late_lane(SNAPSHOT_ONLY)

    def test_a_snapshot_of_the_first_read_asks_for_a_rebase_over_a_late_hold(self):
        with self.assertRaisesRegex(AssertionError, "asked to rebase"):
            self.late_rebase(SNAPSHOT_ONLY)

    def test_without_the_hold_rows_a_held_pr_is_called_ready(self):
        with self.assertRaisesRegex(AssertionError, "called ready"):
            self.held_signed("review", "REVIEW HELD",
                             edits=(("RULES = (ruling_needed, review_held, ", "RULES = ("),))

    def test_without_the_withdrawal_a_standing_ready_card_stays(self):
        with self.assertRaisesRegex(AssertionError, "still standing"):
            self.held_signed("review", "REVIEW HELD", edits=(
                ('standing = bool(row and row.get("needs_phill") and row.get("status") not in CLOSED)',
                 "standing = False"),))

    def test_without_the_step_on_the_card_the_step_is_lost(self):
        with self.assertRaisesRegex(AssertionError, "does not put the step first"):
            self.step_goes_first(edits=(
                ('step = entry["step"] if entry["class"] == "READY, DO FIRST" else None', "step = None"),))

    def test_without_the_unknown_guards_an_unknown_pr_loses_its_card(self):
        with self.assertRaisesRegex(AssertionError, "had a card changed"):
            self.unknown_touches_nothing(edits=(
                ('    if entry["class"] == "UNKNOWN":\n        return ""\n', ""),
                ('            if cls == "UNKNOWN":\n                continue\n', "")))


if __name__ == "__main__":
    strict_main.main()
