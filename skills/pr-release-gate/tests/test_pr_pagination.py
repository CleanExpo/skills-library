"""Part of a list is never read as all of it (UNI-3748, spec 9.3, AC-3; 1b review).

The shepherd lists through receipt_autopublish.open_prs: 205 open pull requests are all
classified; an answer at its 500 limit, or a failed list, makes the repo UNKNOWN and closes
no card. The shepherd runs in this process against stand-in GitHub reads; a mutant that
lists with the old 100 limit is named below.

More pull requests than one cycle can read: the wrapper runs against a stand-in GitHub that is
slow for one repository. What was reached is classified, the rest is UNKNOWN and said, and the
view and the heartbeat are still written.

The other lists. main's check runs and a commit's status history are read to the end, or the
answer is unknown: a failed check on the second page of main is never green. The open list's
own rollup stops at GitHub's first 100 checks a pull request (gh asks for contexts(first:100)
and its pr list reads no further), so a rollup that long is never read as green, and is said.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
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
                return {"total_count": 0, "check_runs": []}
            if "/statuses?" in args[1]:
                return []
            if "actions/runs?head_sha=" in args[1]:
                return {"total_count": 0, "workflow_runs": []}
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


# ---- main's checks and a commit's statuses are read to the end (UNI-3748 1b review) --------------

MAIN = "main ffffffff: "
FAILED_CHECK = {"status": "completed", "conclusion": "failure"}
RUNNING_CHECK = {"status": "in_progress", "conclusion": None}


def main_checks(green, last=None):
    runs = [{"id": i, "name": "c%03d" % i, "status": "completed", "conclusion": "success"} for i in range(green)]
    return runs + ([dict(last, id=green, name="late")] if last else [])


def shepherd_says(case, sb, said, **repo_fields):
    sb.prs(h.ready(), **repo_fields)
    r = sb.shepherd()
    case.assertIn(said, r.stdout, "not said: %s\n%s%s" % (said, r.stdout[:1500], r.stderr[-1500:]))
    return r


def a_failed_check_on_page_two_of_main(case, sb):
    shepherd_says(case, sb, MAIN + "RED on ['check failure: late']", main_runs=main_checks(100, FAILED_CHECK))


def a_main_list_that_ends_early(case, sb):
    r = shepherd_says(case, sb, "SHEPHERD_READ_FAILED", main_runs=main_checks(100), main_total=130)
    case.assertNotIn(MAIN + "green", r.stdout)


def a_receipt_under_100_newer_statuses(case, sb):
    sb.prs(h.ready(newer_statuses=100))
    r = sb.shepherd()
    case.assertIn("READY FOR PHILL", r.stdout, "the receipt on page two was not read\n" + r.stdout[:1500] + r.stderr)


def status(context, state):
    return {"context": context, "state": state, "description": "x"}


def not_green(case, said, **repo_fields):
    sb = h.Sandbox(case)
    r = shepherd_says(case, sb, MAIN if said is None else said, **repo_fields)
    case.assertNotIn(MAIN + "green", r.stdout, "main read as green\n" + r.stdout[:1500])


class MainIsGreenOnlyWhenAllOfItWasRead(unittest.TestCase):
    """UNI-3748 1b review: no check seen is not green; statuses and workflow runs are read too."""

    def test_a_main_with_no_check_at_all_is_not_green(self):
        not_green(self, MAIN + "no checks seen", main_runs=[])

    def test_a_failed_commit_status_on_main_is_red(self):
        not_green(self, MAIN + "RED on ['status failure: deploy']", main_statuses=[status("deploy", "failure")])

    def test_a_pending_commit_status_on_main_is_pending(self):
        not_green(self, MAIN + "pending", main_statuses=[status("deploy", "pending")])

    def test_a_failed_status_on_page_two_of_main_is_red(self):
        many = [status("ci/%d" % i, "success") for i in range(100)] + [status("deploy", "failure")]
        not_green(self, MAIN + "RED on ['status failure: deploy']", main_statuses=many)

    def test_only_the_newest_status_of_a_context_counts(self):
        # the control: an old failure under a newer success is not red
        newest_first = [status("deploy", "success"), status("deploy", "failure")]
        shepherd_says(self, h.Sandbox(self), MAIN + "green", main_statuses=newest_first)

    def test_a_main_with_only_a_successful_status_is_green(self):
        shepherd_says(self, h.Sandbox(self), MAIN + "green", main_runs=[],
                      main_statuses=[status("deploy", "success")])

    def test_a_workflow_that_failed_at_startup_on_main_is_red(self):
        broken = {"id": 5, "name": "Deploy", "status": "completed", "conclusion": "startup_failure",
                  "workflow_id": 3, "check_suite_id": 9, "created_at": h.OLD}
        not_green(self, MAIN + "RED on ['workflow run startup_failure: Deploy']", main_workflows=[broken])

    def statuses_unread(self, needle):
        sb = h.Sandbox(self)
        sb.world["fail"] = [needle]
        r = shepherd_says(self, sb, "SHEPHERD_READ_FAILED")
        self.assertNotIn(MAIN + "green", r.stdout)
        self.assertEqual(r.returncode, 2, r.stdout)

    def test_main_statuses_that_cannot_be_read_make_the_repo_unknown(self):
        self.statuses_unread("f" * 40 + "/statuses")

    def test_main_workflow_runs_that_cannot_be_read_make_the_repo_unknown(self):
        self.statuses_unread("head_sha=" + "f" * 40)


def history(*pages):
    """gh_json for a status history of these pages; the last one repeats for ever."""
    def gh_json(*args):
        n = int(args[1].split("&page=")[1]) if "&page=" in args[1] else 1
        return pages[min(n, len(pages)) - 1]
    return gh_json


def noise(count):
    return [{"context": "ci/other-%d" % i, "state": "success"} for i in range(count)]


def main_pages(case, sb, why, *answers):
    """pr_merge_ready.pages over these answers, the last one repeating, must refuse and say why."""
    rule = sb.load(case, "pr_merge_ready")
    left = list(answers)
    with case.assertRaisesRegex(rule.ReadError, why):
        rule.pages(lambda args: left.pop(0) if len(left) > 1 else left[0],
                   "repos/x/y/commits/s/check-runs?per_page=100", "check_runs", "f" * 40)


def a_main_count_that_moves(case, sb):
    main_pages(case, sb, "total_count", {"total_count": 101, "check_runs": main_checks(100)},
               {"total_count": 102, "check_runs": main_checks(101)[100:]})


def a_main_page_that_repeats(case, sb):
    main_pages(case, sb, "twice", {"total_count": 200, "check_runs": main_checks(100)})


class WholeLists(unittest.TestCase):
    def test_a_failed_check_on_page_two_of_main_is_red(self):
        a_failed_check_on_page_two_of_main(self, h.Sandbox(self))

    def test_a_running_check_on_page_two_of_main_is_pending(self):
        shepherd_says(self, h.Sandbox(self), MAIN + "pending", main_runs=main_checks(100, RUNNING_CHECK))

    def test_two_green_pages_of_main_are_green(self):
        # the control: more than one page is not itself a fault
        shepherd_says(self, h.Sandbox(self), MAIN + "green", main_runs=main_checks(200))

    def test_a_main_list_that_ends_before_its_count_makes_the_repo_unknown(self):
        a_main_list_that_ends_early(self, h.Sandbox(self))

    def test_a_main_count_that_moves_between_pages_is_unknown(self):
        a_main_count_that_moves(self, h.Sandbox(self))

    def test_a_main_page_that_repeats_is_unknown(self):
        a_main_page_that_repeats(self, h.Sandbox(self))

    def test_a_receipt_under_100_newer_statuses_is_read_by_the_merge_rule(self):
        a_receipt_under_100_newer_statuses(self, h.Sandbox(self))

    def has_receipt(self, *pages):
        ap = h.Sandbox(self).load(self, "receipt_autopublish")
        receipt = {"context": ap.CONTEXT, "state": "success", "creator": {"id": h.PUBLISHER},
                   "description": "PASS reviewer=codex review=0123456789ab"}
        pages = [[receipt if x == "receipt" else x for x in p] if isinstance(p, list) else p for p in pages]
        with mock.patch.object(ap, "gh_json", history(*pages)):
            return ap.has_receipt("a" * 40, h.PUBLISHER, h.RA)

    def test_the_publisher_finds_a_receipt_on_page_two(self):
        self.assertTrue(self.has_receipt(noise(100), ["receipt"]))

    def test_the_publisher_does_not_answer_from_a_history_with_no_end(self):
        with self.assertRaisesRegex(RuntimeError, "still full"):
            self.has_receipt(noise(100))

    def test_a_history_page_that_is_not_a_list_is_unknown(self):
        with self.assertRaisesRegex(RuntimeError, "not a list"):
            self.has_receipt(noise(100), {"message": "Server Error"})


class WholeListMutantsGoRed(unittest.TestCase):
    def red(self, scenario, script, old, new, why):
        sb = h.Sandbox(self)
        sb.edit(script, old, new)
        with self.assertRaisesRegex(AssertionError, why):
            scenario(self, sb)

    def test_only_the_first_page_of_main(self):
        self.red(a_failed_check_on_page_two_of_main, "pr_merge_ready.py",
                 "while len(found) < total:", "while False:", "not said")

    def test_a_short_main_list_taken_as_whole(self):
        self.red(a_main_list_that_ends_early, "pr_merge_ready.py",
                 'return page({"total_count": total, key: found}, key, sha)', "return found", "not said")

    def test_a_moved_count_not_noticed(self):
        self.red(a_main_count_that_moves, "pr_merge_ready.py", "if counted != total:", "if False:",
                 "ReadError not raised")

    def test_a_repeated_item_not_noticed(self):
        self.red(a_main_page_that_repeats, "pr_merge_ready.py", "if len(ids) != len(set(ids)):", "if False:",
                 "ReadError not raised")

    def test_only_the_first_page_of_the_statuses(self):
        self.red(a_receipt_under_100_newer_statuses, "receipt_autopublish.py",
                 "if len(part) < LIST_PAGE:", "if True:", "page two was not read")


# ---- the open list's rollup stops at 100 checks a pull request -----------------------------------

CUT_HEAD = "a" * 40


def publish_pass(case, sb, checks, required=()):
    """One publishing pass over a pull request whose head a worktree here holds a receipt for.
    Returns (publish calls, stall file)."""
    sb.prs(h.ready(checks=[{"name": "c%03d" % i} for i in range(checks)], receipt=None),
           required=["c000", h.RECEIPT, *required])
    ap = sb.load(case, "receipt_autopublish")
    ap.STALL_FILE = sb.root / "stalls.md"
    called, stalls = [], []

    def run(argv, cwd=None, timeout=120):
        if argv[0] == "gh":
            return subprocess.run(argv, text=True, capture_output=True, timeout=timeout)
        called.append(argv)
        return subprocess.CompletedProcess(argv, 0, "published", "")
    with mock.patch.object(ap, "run", run), mock.patch.object(ap, "is_listed", return_value=True), \
            mock.patch.object(ap, "worktrees", return_value={CUT_HEAD: ["/nowhere"]}), \
            contextlib.redirect_stdout(io.StringIO()):
        ap.publish_repo(h.RA, [], h.PUBLISHER, stalls)
        ap.write_stalls(stalls)
    return called, ap.STALL_FILE.read_text()


def a_full_rollup_is_not_published_from(case, sb):
    called, said = publish_pass(case, sb, 100)
    case.assertEqual(called, [], "published from a list of checks that was not read in full")
    case.assertIn("#2715", said)
    case.assertIn("first 100 checks", said)


def threads_pass(case, sb, published_too):
    """main() with a repository whose threads are watched; `published_too` also walks it for receipts."""
    sb.prs(h.ready(checks=[{"name": "c%03d" % i} for i in range(100)]))
    ap = sb.load(case, "receipt_autopublish")
    said = []
    walked = [(h.RA, [])] if published_too else []
    with mock.patch.object(ap, "repos", return_value=walked), mock.patch.object(ap, "THREAD_REPOS", [h.RA]), \
            mock.patch.object(ap, "unresolved_threads", return_value=0), \
            mock.patch.object(ap, "is_listed", return_value=True), \
            mock.patch.object(ap, "worktrees", return_value={}), \
            mock.patch.object(ap, "write_stalls", lambda stalls, *a: said.extend(stalls)), \
            contextlib.redirect_stdout(io.StringIO()):
        case.assertEqual(ap.main(), 0)
    return [(p["number"], p.get("cut")) for p, _ in said]


def said_once(case, sb):
    case.assertEqual(threads_pass(case, sb, published_too=True), [(2715, True)], "said more than once, or not at all")


class FullRollup(unittest.TestCase):
    def test_99_green_checks_are_published(self):
        called, said = publish_pass(self, h.Sandbox(self), 99)
        self.assertEqual(len(called), 1, said)

    def test_a_rollup_of_100_is_not_read_as_green_and_is_said(self):
        a_full_rollup_is_not_published_from(self, h.Sandbox(self))

    def test_a_required_check_beyond_a_full_rollup_is_not_said_never_to_have_run(self):
        called, said = publish_pass(self, h.Sandbox(self), 100, required=("beyond",))
        self.assertNotIn("never ran", said)
        self.assertIn("first 100 checks", said)
        self.assertEqual(called, [])

    def test_a_full_rollup_in_a_watched_threads_repo_is_said(self):
        self.assertEqual(threads_pass(self, h.Sandbox(self), published_too=False), [(2715, True)])

    def test_a_full_rollup_seen_by_both_walks_is_said_once(self):
        said_once(self, h.Sandbox(self))

    def test_mutant_that_says_it_once_a_walk(self):
        sb = h.Sandbox(self)
        sb.edit("receipt_autopublish.py", "and rollup_cut(pr) and not said:", "and rollup_cut(pr):")
        with self.assertRaisesRegex(AssertionError, "said more than once"):
            said_once(self, sb)

    def test_mutant_that_reads_a_full_rollup_as_whole(self):
        sb = h.Sandbox(self)
        sb.edit("receipt_autopublish.py", "return isinstance(rollup, list) and len(rollup) >= ROLLUP_CUT",
                "return False")
        with self.assertRaisesRegex(AssertionError, "not read in full"):
            a_full_rollup_is_not_published_from(self, sb)


# ---- the publisher says "None" and "never ran" only from what it read (UNI-3748 1b review) -------

NONE = "None. Every open PR that is green"


def no_rollup():
    return {"number": 2715, "title": "A change", "headRefOid": CUT_HEAD, "headRefName": "feat/x", "isDraft": False}


def publisher(case, required=("build",)):
    sb = h.Sandbox(case)
    sb.prs(h.ready(), required=list(required))
    ap = sb.load(case, "receipt_autopublish")
    ap.STALL_FILE, ap.STATE_DIR = sb.root / "stalls.md", sb.root / "publisher-state"
    return ap


def whole_pass(case, ap, walked, threads=()):
    with mock.patch.object(ap, "repos", return_value=walked), mock.patch.object(ap, "THREAD_REPOS", list(threads)), \
            mock.patch.object(ap, "publisher_id", return_value=h.PUBLISHER), \
            contextlib.redirect_stdout(io.StringIO()):
        code = ap.main()
    return code, ap.STALL_FILE.read_text()


class PublisherSaysOnlyWhatItRead(unittest.TestCase):
    def test_a_clean_pass_with_nothing_stalled_says_none(self):
        # the control
        ap = publisher(self)
        code, said = whole_pass(self, ap, [])
        self.assertEqual(code, 0)
        self.assertIn(NONE, said)

    def test_a_pass_in_which_a_repository_failed_does_not_say_none(self):
        ap = publisher(self)
        with mock.patch.object(ap, "publish_repo", side_effect=RuntimeError("HTTP 502")):
            code, said = whole_pass(self, ap, [(h.RA, [])])
        self.assertEqual(code, 1)
        self.assertNotIn(NONE, said)
        self.assertIn(h.RA, said)

    def test_a_required_check_answer_with_no_list_is_not_no_required_checks(self):
        ap = publisher(self)
        real = ap.gh_json

        def answer(*args):
            return {"checks": []} if "required_status_checks" in args[1] else real(*args)
        with mock.patch.object(ap, "gh_json", side_effect=answer), mock.patch.object(ap, "is_listed", return_value=True), \
                mock.patch.object(ap, "worktrees", return_value={}):
            code, said = whole_pass(self, ap, [(h.RA, [])])
        self.assertEqual(code, 1, said)
        self.assertNotIn(NONE, said)

    def test_a_pull_request_listed_without_its_checks_is_not_said_never_to_have_run(self):
        ap = publisher(self)
        with mock.patch.object(ap, "open_prs", return_value=[no_rollup()]), \
                mock.patch.object(ap, "is_listed", return_value=True), mock.patch.object(ap, "worktrees", return_value={}):
            _, said = whole_pass(self, ap, [(h.RA, [])])
        self.assertNotIn("never ran", said)
        self.assertNotIn(NONE, said)
        self.assertIn("#2715", said)

    def test_a_watched_threads_pull_request_listed_without_its_checks_is_said(self):
        ap = publisher(self)
        with mock.patch.object(ap, "open_prs", return_value=[no_rollup()]):
            _, said = whole_pass(self, ap, [], threads=[h.RA])
        self.assertNotIn(NONE, said)
        self.assertIn("#2715", said)

    def test_a_pass_that_dies_before_it_looks_does_not_leave_the_last_none_behind(self):
        ap = publisher(self)
        whole_pass(self, ap, [])  # an earlier clean pass wrote None
        with mock.patch.object(ap, "publisher_id", side_effect=RuntimeError("HTTP 502")), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                ap.main()
        self.assertNotIn(NONE, ap.STALL_FILE.read_text())

    def test_a_watched_repository_that_cannot_be_listed_does_not_leave_the_last_none_behind(self):
        ap = publisher(self)
        whole_pass(self, ap, [])  # an earlier clean pass wrote None
        with mock.patch.object(ap, "open_prs", side_effect=RuntimeError("HTTP 502")):
            try:
                whole_pass(self, ap, [], threads=[h.RA])
            except RuntimeError:
                pass  # a pass may die loudly, as long as it does not leave the old all-clear
        said = ap.STALL_FILE.read_text()
        self.assertNotIn(NONE, said)
        self.assertIn(h.RA, said)


if __name__ == "__main__":
    strict_main.main()
