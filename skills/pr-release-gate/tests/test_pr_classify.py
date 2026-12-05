"""The class of one open pull request: spec table 9.2, ordered, first match wins (UNI-3748, AC-1).

classify() is given what was read and a clock. The captured payloads in fixtures/pr_owner carry
the class written for each before the classifier existed. Every ordering guard is watched failing
on a mutant of a copy, named in MutantsGoRed.
"""
from __future__ import annotations

import datetime
import json
import unittest

import pr_owner_harness as h
import strict_main

NOW = datetime.datetime(2026, 12, 4, tzinfo=datetime.timezone.utc).timestamp()
HEAD, OTHER = "a" * 40, "b" * 40
LINK = "https://example.invalid/review"
RULES = ("RULES = (ruling_needed, review_held, unknown, waiting, ready_do_first, ready,\n"
         "         founder_decision, machine_fault, out_of_date, needs_work, unclassified)")


def stamp(hours_ago):
    at = datetime.datetime.fromtimestamp(NOW - hours_ago * 3600, datetime.timezone.utc)
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def read(head=HEAD, signed=True, draft=False, merge="CLEAN", threads=0, runs=None, wf=(), signed_hours=2):
    """A pr_merge_ready.fetch answer."""
    receipts = [{"context": h.RECEIPT, "state": "success", "description": h.CODEX_PASS,
                 "created_at": stamp(signed_hours), "creator": {"id": h.PUBLISHER, "login": "gate"}}] if signed else []
    thread = {"isResolved": False, "path": "app/x.ts", "line": 7,
              "comments": {"nodes": [{"author": {"login": "someone"}, "body": "Potential issue"}]}}
    pull = {"state": "OPEN", "isDraft": draft, "mergeStateStatus": merge, "headRefOid": head,
            "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [thread] * threads},
            "receiptStatuses": receipts, "publisherId": h.PUBLISHER}
    statuses = [{k: r[k] for k in ("context", "state", "description")} for r in receipts]
    return (pull, [run()] if runs is None else list(runs), statuses, list(wf))


def run(conclusion="success", status="completed", name="build", app="github-actions"):
    return {"name": name, "status": status, "conclusion": conclusion if status == "completed" else None,
            "app": {"slug": app}}


def workflow(conclusion="failure", ident=900, attempt=1, actor="User", of=7, at="2026-12-01T00:00:00Z",
             status="completed"):
    return {"id": ident, "name": "CI", "status": status,
            "conclusion": conclusion if status == "completed" else None, "workflow_id": of,
            "created_at": at, "run_attempt": attempt, "triggering_actor": {"type": actor}}


def job(runner="r1", steps=5, conclusion="failure"):
    return {"name": "build", "conclusion": conclusion, "runner_name": runner, "steps": steps}


def red(**kw):
    """A failing, signed-or-not head with one failed workflow run."""
    kw.setdefault("signed", False)
    kw.setdefault("merge", "BLOCKED")
    kw.setdefault("runs", [run("failure")])
    kw.setdefault("wf", [workflow()])
    return read(**kw)


def broken(*_):
    raise RuntimeError("gh: HTTP 502")


def facts(**kw):
    base = {"repo": h.RA, "number": 1, "head": HEAD, "author": "CleanExpo", "main_green": True,
            "card": None, "board_error": None, "read": read(), "read_error": None,
            "association": lambda: "OWNER", "behind": lambda: 0, "jobs": lambda ident: [job()],
            "committed": lambda: stamp(30)}
    base.update(kw)
    return base


def hold(kind="review", head=HEAD, passed=None, ident="h1"):
    return {"hold_id": ident, "head": head, "kind": kind, "link": LINK, "recorded_by": "captain",
            "recorded_at": stamp(3), "passed_head": passed,
            "clear_link": None if passed is None else LINK, "cleared_at": None if passed is None else stamp(1)}


def card(*holds, step=None):
    founder = None if step is None else {"text": step, "recorded_by": "captain", "recorded_at": stamp(3),
                                         "cleared_at": None}
    return {"id": "PR-OWNER-CLEANEXPO-RESTOREASSIST-1", "schema": 1, "holds": list(holds), "founder_step": founder}


class Case(unittest.TestCase):
    def load(self, *edits):
        sb = h.Sandbox(self)
        for old, new in edits:
            sb.edit("pr_shepherd.py", old, new)
        self.sh = sb.load(self, "pr_shepherd")
        return self.sh

    def setUp(self):
        self.load()

    def got(self, **kw):
        return self.sh.classify(facts(**kw), NOW)

    def check(self, cls, next_has="", **kw):
        got = self.got(**kw)
        self.assertIsNotNone(got, "the pull request was dropped")
        self.assertEqual(got["class"], cls, got)
        self.assertIn(next_has, got["next"])
        return got

    # the checks the mutants must turn red
    def held_beats_a_failed_read(self):
        self.check("REVIEW HELD", card=card(hold()), read=None, read_error="HTTP 502")

    def held_is_never_ready(self):
        self.check("REVIEW HELD", card=card(hold()))

    def step_never_yields_a_plain_merge_line(self):
        got = self.check("READY, DO FIRST", card=card(step="set the secret"))
        self.assertNotIn("READY FOR PHILL'S MERGE", self.sh.need_line(got))
        self.assertIn("set the secret", self.sh.need_line(got))

    def running_check_waits(self):
        self.check("WAITING", read=read(runs=[run(status="in_progress")], merge="BLOCKED"))

    def failed_read_is_unknown(self):
        got = self.check("UNKNOWN", read=None, read_error="HTTP 502")
        self.assertTrue(self.sh.need_line(got).startswith("UNKNOWN: "))
        self.assertTrue(got["read_failed"])

    def the_last_row_keeps_the_pull_request(self):
        self.check("UNCLASSIFIED", read=read(draft=True, merge="BEHIND"))


class CapturedPayloads(Case):
    def payload(self, number, **kw):
        p = json.loads((h.FIXTURES / ("payload-pr%d.json" % number)).read_text())
        f = p["fetch"]
        jobs = p["failed_run_jobs"]
        at = datetime.datetime.fromisoformat(p["captured_at"]).timestamp()
        return self.sh.classify(facts(
            repo=p["repo"], number=number, head=f["pull"]["headRefOid"],
            author="app/dependabot" if p["author"]["is_dependabot"] else "a-person",
            read=(f["pull"], f["check_runs"], f["statuses"], f["workflow_runs"]),
            association=lambda: p["author_association"], behind=lambda: p["behind_main"],
            jobs=lambda ident: jobs[str(ident)]["jobs"], committed=lambda: p["head_committed_at"], **kw), at)

    def test_each_captured_payload_gives_exactly_its_written_class(self):
        written = json.loads((h.FIXTURES / "expected-classes.json").read_text())["classes"]
        self.assertEqual(len(written), 6)
        got = {n: self.payload(int(n)) for n in written}
        self.assertEqual({n: g["class"] for n, g in got.items()}, {n: w["class"] for n, w in written.items()},
                         {n: g["next"] for n, g in got.items()})
        self.assertTrue(got["2758"]["next"].startswith("sign"), got["2758"])

    def test_2758_with_its_review_hold_recorded_is_held(self):
        head = json.loads((h.FIXTURES / "payload-pr2758.json").read_text())["fetch"]["pull"]["headRefOid"]
        self.assertEqual(self.payload(2758, card=card(hold(head=head)))["class"], "REVIEW HELD")


class Holds(Case):
    def test_a_ruling_hold_on_a_green_signed_pr(self):
        self.check("RULING NEEDED", LINK, card=card(hold("ruling")))

    def test_a_ruling_hold_comes_before_a_review_hold(self):
        self.check("RULING NEEDED", card=card(hold(ident="h2"), hold("ruling")))

    def test_a_published_receipt_with_a_hold_is_never_ready(self):
        self.held_is_never_ready()

    def test_a_hold_beats_a_failed_github_read_and_the_read_is_still_reported(self):
        self.held_beats_a_failed_read()
        self.assertTrue(self.got(card=card(hold()), read=None, read_error="x")["read_failed"])

    def test_a_hold_beats_an_unreadable_board(self):
        self.check("REVIEW HELD", card=card(hold()), board_error="ssh: timed out")

    def test_a_hold_in_any_other_shape_is_held(self):
        for bad in ({"schema": 2}, dict(card(), holds="none"), dict(card(), holds=[{"kind": "review"}])):
            self.check("REVIEW HELD", "hold record unreadable", card=bad)

    def test_a_hold_cleared_on_this_head_no_longer_holds(self):
        self.check("READY", card=card(hold(head=OTHER, passed=HEAD)))

    def test_a_cleared_hold_reopens_on_a_new_head_and_says_what_to_do(self):
        old = "c" * 40
        self.check("REVIEW HELD", "re-confirm cleared hold on " + HEAD[:12], card=card(hold(head=old, passed=OTHER)))

    def test_holds_are_judged_on_the_head_github_has_now(self):
        self.check("REVIEW HELD", card=card(hold(head=OTHER, passed=HEAD)), read=read(head=OTHER))

    def test_a_card_with_no_hold_allows_ready(self):
        self.check("READY", card=card())


class ReadsAndWaiting(Case):
    def test_an_unreadable_board_is_unknown(self):
        self.check("UNKNOWN", "board could not be read", board_error="ssh: timed out")

    def test_a_failed_pr_read_is_unknown(self):
        self.failed_read_is_unknown()

    def test_a_wrong_shape_read_is_unknown(self):
        self.check("UNKNOWN", read=({"headRefOid": HEAD}, [], [], []))

    def test_a_running_check_waits(self):
        self.running_check_waits()

    def test_a_moved_head_waits_and_says_both_heads(self):
        got = self.check("WAITING", read=read(head=OTHER))
        self.assertIn("head is bbbbbbbb, expected aaaaaaaa", self.sh.need_line(got))
        self.assertFalse(got["read_failed"])


class Ready(Case):
    def test_ready(self):
        got = self.check("READY")
        self.assertTrue(self.sh.need_line(got).startswith("READY FOR PHILL'S MERGE"))

    def test_a_draft_that_passes_everything_else_is_ready_with_its_own_line(self):
        got = self.check("READY", read=read(draft=True, merge="BLOCKED"))
        self.assertTrue(self.sh.need_line(got).startswith("DRAFT, everything else passed"))

    def test_a_founder_step_never_yields_a_plain_merge_line(self):
        self.step_never_yields_a_plain_merge_line()

    def test_a_ready_pr_needs_no_association_behind_jobs_or_commit_date(self):
        self.check("READY", association=broken, behind=broken, jobs=broken, committed=broken)


class FounderAndMachine(Case):
    def test_an_outside_author(self):
        self.check("FOUNDER DECISION", "outside author", read=read(signed=False, merge="BLOCKED"),
                   association=lambda: "CONTRIBUTOR")

    def test_dependabot_is_not_an_outside_author(self):
        self.check("NEEDS WORK", "sign", read=read(signed=False, merge="BLOCKED"), author="app/dependabot",
                   association=lambda: "NONE")

    def test_a_startup_failure_triggered_by_a_bot(self):
        self.check("FOUNDER DECISION", "triggered by a bot",
                   read=red(wf=[workflow("startup_failure", actor="Bot")], runs=[]))

    def test_a_startup_failure_or_no_runner_on_a_second_attempt(self):
        self.check("FOUNDER DECISION", "attempt 2", read=red(wf=[workflow("startup_failure", attempt=2)], runs=[]))
        self.check("FOUNDER DECISION", "no runner", read=red(wf=[workflow(attempt=2)]),
                   jobs=lambda ident: [job(runner="", steps=0)])

    def test_a_first_startup_failure_or_no_runner_is_a_machine_fault(self):
        self.check("MACHINE FAULT", "startup_failure", read=red(wf=[workflow("startup_failure")], runs=[]))
        self.check("MACHINE FAULT", "no runner", read=red(), jobs=lambda ident: [job(runner=None, steps=[])])

    def test_a_superseded_startup_failure_is_not_a_fault(self):
        later = workflow("success", ident=901, at="2026-12-02T00:00:00Z")
        self.check("READY", read=read(wf=[workflow("startup_failure", actor="Bot"), later]))

    def test_a_needed_read_that_fails_is_unknown(self):
        unsigned = read(signed=False, merge="BLOCKED")
        self.check("UNKNOWN", "association", read=unsigned, association=broken)
        self.check("UNKNOWN", "jobs", read=red(), jobs=broken)
        self.check("UNKNOWN", "committed", read=unsigned, committed=broken)
        self.check("UNKNOWN", "commit date", read=unsigned, committed=lambda: None)

    def test_positive_evidence_for_a_founder_decision_does_not_need_the_failed_read(self):
        self.check("FOUNDER DECISION", read=red(wf=[workflow("startup_failure", actor="Bot")], runs=[]),
                   association=broken)


class OutOfDateAndNeedsWork(Case):
    def test_red_and_behind_with_a_fresh_sign_off(self):
        self.check("OUT OF DATE", "update-branch, then resign-after-update", read=red(signed=True), behind=lambda: 3)

    def test_red_and_behind_without_a_usable_sign_off_has_no_allowed_route(self):
        for answer in (red(), red(signed=True, signed_hours=25)):
            self.check("OUT OF DATE", "no allowed route seen until Phase 2", read=answer, behind=lambda: 3)

    def test_a_dependabot_pr_that_is_red_and_behind(self):
        self.check("OUT OF DATE", "Dependabot rebase", read=red(), behind=lambda: 3, author="app/dependabot")
        self.check("OUT OF DATE", "main is not green", read=red(), behind=lambda: 3, author="app/dependabot",
                   main_green=False)

    def test_how_far_behind_unreadable_is_unknown_and_never_zero(self):
        got = self.check("UNKNOWN", "UNKNOWN how far behind main", read=red(), behind=broken)
        self.assertIn("RED on ['CI', 'build']", got["next"])
        self.assertNotIn("0 behind", self.sh.need_line(got))

    def test_red_and_not_behind_needs_a_fix(self):
        self.check("NEEDS WORK", "fix: RED on", read=red())

    def test_a_conflict_open_threads_and_a_missing_sign_off(self):
        self.check("NEEDS WORK", "fix: it conflicts", read=read(merge="DIRTY"))
        self.check("NEEDS WORK", "threads", read=read(threads=2, merge="BLOCKED"))
        self.check("NEEDS WORK", "sign", read=read(signed=False, merge="BLOCKED"))

    def test_a_head_under_four_hours_old_waits(self):
        got = self.check("NEEDS WORK", "wait: recently pushed", read=red(), committed=lambda: stamp(3))
        self.assertIn("fix", got["next"])
        self.assertNotIn("recently pushed", self.check("NEEDS WORK", read=red(), committed=lambda: stamp(5))["next"])

    def test_anything_else_is_kept_and_shown(self):
        self.the_last_row_keeps_the_pull_request()


class MutantsGoRed(Case):
    def goes_red(self, check, old, new):
        self.load((old, new))
        with self.assertRaises(AssertionError):
            check()

    def order(self, check, new):
        self.goes_red(check, RULES, "RULES = (%s)" % new)

    def test_review_held_swapped_with_unknown(self):
        self.order(self.held_beats_a_failed_read,
                   "ruling_needed, unknown, review_held, waiting, ready_do_first, ready, founder_decision, "
                   "machine_fault, out_of_date, needs_work, unclassified")

    def test_review_held_swapped_with_ready(self):
        self.order(self.held_is_never_ready,
                   "ruling_needed, ready, unknown, waiting, ready_do_first, review_held, founder_decision, "
                   "machine_fault, out_of_date, needs_work, unclassified")

    def test_ready_do_first_swapped_with_ready(self):
        self.order(self.step_never_yields_a_plain_merge_line,
                   "ruling_needed, review_held, unknown, waiting, ready, ready_do_first, founder_decision, "
                   "machine_fault, out_of_date, needs_work, unclassified")

    def test_waiting_swapped_with_ready(self):
        # the two rules can never both match (the shared rule is never ready with something
        # pending), so the swap is of what they answer, not of their order
        self.goes_red(self.running_check_waits,
                      'return ("WAITING", f"on GitHub checks: {c.pending}") if c.pending else None',
                      'return ("READY", "merge") if c.pending else None')

    def test_unknown_deleted(self):
        self.order(self.failed_read_is_unknown,
                   "ruling_needed, review_held, waiting, ready_do_first, ready, founder_decision, "
                   "machine_fault, out_of_date, needs_work, unclassified")

    def test_the_last_row_dropping_a_pull_request(self):
        self.goes_red(self.the_last_row_keeps_the_pull_request,
                      'return "UNCLASSIFIED", "no rule fits this state; shown to Phill"', "return None")


if __name__ == "__main__":
    strict_main.main()
