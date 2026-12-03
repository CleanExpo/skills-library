"""Part of the open list is never read as all of it (UNI-3748, spec 9.3, AC-3).

The shepherd lists through receipt_autopublish.open_prs: 205 open pull requests are all
classified; an answer at its 500 limit, or a failed list, makes the repo UNKNOWN and closes
no card. The shepherd runs in this process against stand-in GitHub reads; a mutant that
lists with the old 100 limit is named below.

More pull requests than one cycle can read: the wrapper runs against a stand-in GitHub that is
slow for one repository. What was reached is classified, the rest is UNKNOWN and said, and the
view and the heartbeat are still written.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import time
import unittest
from unittest import mock

import pr_owner_harness as h
import strict_main
from test_pr_classify import read, run

MEMORY = "CleanExpo__RestoreAssist-merge-cards.json"
OTHER = "CleanExpo/Synthex"
OLD_LIST = ("listed = autopublish().open_prs(repo, FIELDS)",
            'listed = gh_json("pr", "list", "-R", repo, "--state", "open", "--limit", "100", "--json", FIELDS)')


def head_of(n):
    return "%040x" % n


class Case(unittest.TestCase):
    def shepherd(self, count, list_fails=False, edits=()):
        """One run over `count` open pull requests whose checks are still running, with a card
        remembered for #9999, which GitHub says is merged. Returns (exit, output, cards sent)."""
        sb = h.Sandbox(self)
        for old, new in edits:
            sb.edit("pr_shepherd.py", old, new)
        sh = sb.load(self, "pr_shepherd")
        sb.state.mkdir(parents=True)
        (sb.state / MEMORY).write_text(json.dumps({"9999": {"head": "a" * 40, "kind": "ready"}}))
        numbers = range(1, count + 1)

        def gh_json(*args):
            if args[:2] == ("pr", "list"):
                if list_fails:
                    raise RuntimeError("gh pr list failed: HTTP 502")
                limit = int(args[args.index("--limit") + 1])
                return [{"number": n, "title": "A change", "author": {"login": "CleanExpo"}, "headRefName": "x",
                         "headRefOid": head_of(n), "isDraft": False, "statusCheckRollup": []}
                        for n in numbers][:limit]
            if args[:2] == ("pr", "view"):
                return {"state": "MERGED"}
            if args[1].endswith("/commits/main"):
                return {"sha": "f" * 40}
            if "check-runs" in args[1]:
                return []
            raise AssertionError(args)

        def fetch(repo, n, publisher=None):
            return read(head=head_of(n), runs=[run(status="in_progress")], merge="BLOCKED")
        sent = []
        out = io.StringIO()
        with mock.patch.object(sh, "gh_json", side_effect=gh_json), \
                mock.patch.object(sh.pr_merge_ready, "fetch", side_effect=fetch), \
                mock.patch.object(sh, "publisher", return_value=h.PUBLISHER), \
                mock.patch.object(sh.board_outbox, "read",
                                  return_value={"schema": 1, "total": 1, "cards": {}, "watch": None}), \
                mock.patch.object(sh.board_outbox, "send_ok",
                                  side_effect=lambda card: (sent.append(card) or (True, "taken"))), \
                mock.patch.object(sys, "argv", ["pr_shepherd.py", "--repo", h.RA, "--local", "/nowhere"]), \
                contextlib.redirect_stdout(out):
            code = sh.main()
        return code, out.getvalue(), sent

    def all_classified(self, count, edits=()):
        code, out, _ = self.shepherd(count, edits=edits)
        listed = re.findall(r"^#(\d+) [0-9a-f]{8} ", out, re.M)
        self.assertEqual(len(listed), count, "not every open pull request was classified\n" + out[-600:])
        self.assertEqual(sorted(map(int, listed)), list(range(1, count + 1)))
        self.assertEqual(out.count("NOT READY for merge: WAITING"), count)
        self.assertEqual(code, 0, out[-600:])

    def repo_unknown(self, said, **kw):
        code, out, sent = self.shepherd(**kw)
        self.assertEqual(code, 2, out)
        self.assertIn("SHEPHERD_READ_FAILED", out)
        self.assertIn(said, out)
        self.assertEqual(re.findall(r"^#\d+ ", out, re.M), [], out)
        self.assertEqual(sent, [], "a card was changed from a list that was not read in full")


class OpenList(Case):
    def test_205_open_pull_requests_are_all_classified(self):
        self.all_classified(205)

    def test_a_remembered_card_is_closed_when_the_whole_list_was_read(self):
        # the positive control for the two cases below
        _, _, sent = self.shepherd(3)
        self.assertEqual([(c["id"], c["status"]) for c in sent],
                         [("MAC-MERGE-READY-RESTOREASSIST-9999", "done")])

    def test_500_returned_makes_the_repo_unknown_and_closes_no_card(self):
        self.repo_unknown("reaches the scan limit 500", count=500)

    def test_a_failed_list_makes_the_repo_unknown_and_closes_no_card(self):
        self.repo_unknown("HTTP 502", count=3, list_fails=True)


class MutantsGoRed(Case):
    def test_the_old_100_limit_leaves_pull_requests_out(self):
        with self.assertRaisesRegex(AssertionError, "not every open pull request was classified"):
            self.all_classified(205, edits=(OLD_LIST,))


class OverCapacity(unittest.TestCase):
    def cycle(self, edits=()):
        """RestoreAssist with one ready pull request, then eight whose merge reads take 6 s each,
        in a cycle of 25 s."""
        sb = h.Sandbox(self)
        for edit in edits:
            sb.edit(*edit)
        sb.prs(h.ready())
        sb.prs(*[h.ready(number=n, head=head_of(n)) for n in range(1, 9)], repo=OTHER)
        sb.world["slow"] = [["name=Synthex", 6]]
        sb.save_world()
        r = sb.wrapper(repos="%s:/nowhere %s:/nowhere" % (h.RA, OTHER), PR_OWNER_DEADLINE=str(time.time() + 25))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + sb.report())
        return sb

    def says_it_is_over_capacity(self, sb):
        view, beat, report = sb.view(), sb.heartbeat(), sb.report()
        self.assertRegex(view, r"- \d of 9 pull requests were not read before the deadline: this cycle is over capacity\.")
        self.assertIn("%s/pull/2715" % h.RA, view.split("## Ready")[1].split("##")[0], view)
        listed = re.findall(r"^#(\d+) [0-9a-f]{8} ", report, re.M)
        self.assertEqual(sorted(map(int, listed)), [1, 2, 3, 4, 5, 6, 7, 8, 2715], report[-1500:])
        self.assertIsNotNone(beat)
        self.assertEqual(beat["exit"], 1)
        self.assertIn([OTHER, 8], beat["unknown_prs"], beat)
        self.assertNotIn([h.RA, 2715], beat["unknown_prs"], beat)

    def test_what_was_not_reached_is_unknown_and_restoreassist_is_still_classified(self):
        self.says_it_is_over_capacity(self.cycle())

    def test_mutant_that_does_not_count_the_late_ones_says_nothing_of_capacity(self):
        sb = self.cycle([("pr_shepherd.py", 'late = sum(bool(e.get("late")) for e in entries)', "late = 0")])
        with self.assertRaisesRegex(AssertionError, "over capacity"):
            self.says_it_is_over_capacity(sb)


if __name__ == "__main__":
    strict_main.main()
