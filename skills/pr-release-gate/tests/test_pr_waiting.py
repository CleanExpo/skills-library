"""WAITING means GitHub is still working on the head, by the shared rule's own answer
(UNI-3748, spec 9.3, AC-2).

The shepherd keeps no list of its own: what pr_merge_ready ignores is ignored here, and a
changed shared rule changes the class. The unsigned receipt is the one thing taken out of
"pending", and only when nobody has started on it; a mutant that keeps it is named below.
"""
from __future__ import annotations

import unittest

import pr_owner_harness as h
import strict_main
from test_pr_classify import NOW, facts, read, run, workflow


class Case(unittest.TestCase):
    def load(self, *edits):
        sb = h.Sandbox(self)
        for script, old, new in edits:
            sb.edit(script, old, new)
        self.sh = sb.load(self, "pr_shepherd")

    def check(self, cls, next_has="", **kw):
        got = self.sh.classify(facts(**kw), NOW)
        self.assertEqual(got["class"], cls, got)
        self.assertIn(next_has, got["next"])
        return got

    def ignored_check(self):
        return read(runs=[run(), run(status="in_progress", name="Security Reviewer", app="cursor")],
                    merge="UNSTABLE")

    def ignored_status(self, merge="CLEAN"):
        answer = read(merge=merge)
        answer[2].append({"context": "CodeRabbit", "state": "pending", "description": "reviewing"})
        return answer

    def unsigned_is_sign(self):
        self.check("NEEDS WORK", "sign:", read=read(signed=False, merge="BLOCKED"))


class Waiting(Case):
    def setUp(self):
        self.load()

    def test_a_running_ignored_app_check_on_a_ready_pr_is_ready(self):
        self.check("READY", read=self.ignored_check())

    def test_a_pending_ignored_status_on_a_ready_pr_is_ready(self):
        self.check("READY", read=self.ignored_status())

    def test_an_unstable_merge_state_with_only_an_ignored_status_is_the_rules_word_and_is_shown(self):
        # a limit of the shared rule, kept: it excuses UNSTABLE for ignored check apps only
        got = self.check("UNCLASSIFIED", read=self.ignored_status("UNSTABLE"))
        self.assertIn("mergeStateStatus UNSTABLE", got["why"])

    def test_a_missing_receipt_alone_is_sign_not_waiting(self):
        self.unsigned_is_sign()

    def test_a_receipt_somebody_started_and_has_not_finished_waits(self):
        answer = read(merge="BLOCKED")
        answer[0]["receiptStatuses"][0]["state"] = "pending"
        answer[2][0]["state"] = "pending"
        self.check("WAITING", "pending", read=answer)

    def test_a_running_check_waits(self):
        self.check("WAITING", "check running: build", read=read(runs=[run(status="in_progress")], merge="BLOCKED"))

    def test_a_queued_workflow_waits(self):
        self.check("WAITING", "workflow run queued", read=read(wf=[workflow(status="queued")], merge="BLOCKED"))

    def test_a_merge_state_github_is_still_computing_waits(self):
        self.check("WAITING", "mergeStateStatus UNKNOWN", read=read(merge="UNKNOWN"))

    def test_a_running_check_on_an_unsigned_head_waits(self):
        self.check("WAITING", "check running", read=read(signed=False, runs=[run(status="in_progress")],
                                                         merge="BLOCKED"))


class TheSharedRuleDecides(Case):
    def test_a_rule_that_stops_ignoring_the_app_changes_the_class(self):
        self.load(("pr_merge_ready.py", 'IGNORED_CHECK_APPS = {"cursor"}', "IGNORED_CHECK_APPS = set()"))
        self.check("WAITING", "Security Reviewer", read=self.ignored_check())

    def test_a_rule_that_stops_ignoring_the_status_changes_the_class(self):
        self.load(("pr_merge_ready.py", 'IGNORED_STATUSES = {"CodeRabbit"}', "IGNORED_STATUSES = set()"))
        self.check("WAITING", "CodeRabbit", read=self.ignored_status())


class MutantsGoRed(Case):
    def test_counting_the_unstarted_receipt_as_github_working_never_asks_for_a_sign_off(self):
        self.load(("pr_shepherd.py", 'if not p["receiptStatuses"]:', "if False:"))
        with self.assertRaisesRegex(AssertionError, "WAITING"):
            self.unsigned_is_sign()


if __name__ == "__main__":
    strict_main.main()
