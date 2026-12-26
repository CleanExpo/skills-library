"""The publication, autopublish and final readiness readers must agree.

Synthetic GitHub responses exercise actual reader functions, never live release proof.
"""
import copy
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import receipt_autopublish as autopublish
import pr_merge_ready as ready
from test_pr_merge_ready import PR, RUNS, SHA, PUBLISHER, receipt, combined
spec = importlib.util.spec_from_file_location("gate_for_reader_policy", SCRIPTS / "pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class ReceiptReaderPolicy(unittest.TestCase):
    def readers(self, reviewer, *, state="success", creator=PUBLISHER, description=None):
        desc = description if description is not None else f"PASS reviewer={reviewer} review=0123456789ab"
        status = receipt(desc, state=state, creator=creator)
        with mock.patch.object(autopublish, "gh_json", return_value=[status]):
            found = autopublish.has_receipt(SHA, PUBLISHER)
        p = dict(copy.deepcopy(PR), receiptStatuses=[status])
        verdict = ready.evaluate(p, RUNS, [combined(status)], SHA, workflow_runs=[])
        return found, verdict

    def test_actual_publications_of_every_live_reviewer_reach_both_readers(self):
        # Cursor: founder ruling 21/12/2026, no end date (lane_registry.CURSOR_OVERRIDE_UNTIL).
        for reviewer in ("codex", "claude", "cursor"):
            with self.subTest(reviewer=reviewer):
                local = {"reviewer_agent": reviewer, "review_report_sha256": "0123456789ab" + "a" * 52}
                status = receipt(f"PASS reviewer={reviewer} review=0123456789ab")
                self.assertTrue(gate.published_status([status], local, PUBLISHER))
                self.assertEqual(self.readers(reviewer), (True, ([], [])))

    def test_disabled_unknown_and_non_subscription_reviewers_refuse_in_both(self):
        for reviewer in ("minimax", "deepseek", "gemini", "openrouter", "kimi", "codexish", "CodeRabbit"):
            with self.subTest(reviewer=reviewer):
                found, (hard, pending) = self.readers(reviewer)
                self.assertFalse(found, f"autopublish trusted unsupported reviewer {reviewer}")
                self.assertTrue(hard)
                self.assertEqual(pending, [])

    def test_claude_does_not_relax_publisher_state_or_full_description(self):
        cases = [{"creator": 999}, {"state": "failure"}, {"state": "pending"},
                 {"description": "PASS reviewer=claude review=0123456789a"},
                 {"description": "PASS reviewer=claude review=0123456789AB"},
                 {"description": "PASS reviewer=claude review=0123456789ab extra"},
                 {"description": " PASS reviewer=claude review=0123456789ab"},
                 {"description": "PASS reviewer=Claude review=0123456789ab"}]
        for case in cases:
            with self.subTest(case=case):
                found, (hard, pending) = self.readers("claude", **case)
                self.assertFalse(found)
                self.assertTrue(hard or pending)

    def test_claude_keeps_exact_head_threads_draft_ci_and_dual_read_gates(self):
        status = receipt("PASS reviewer=claude review=0123456789ab")
        cases = [dict(isDraft=True), dict(headRefOid="b" * 40),
                 dict(reviewThreads={"pageInfo": {"hasNextPage": True}, "nodes": []}),
                 dict(mergeStateStatus="DIRTY"),
                 dict(reviewThreads={"pageInfo": {"hasNextPage": False}, "nodes": [
                     {"isResolved": False, "path": "x", "line": 1, "comments": {"nodes": []}}]})]
        for case in cases:
            with self.subTest(case=case):
                p = dict(copy.deepcopy(PR), receiptStatuses=[status], **case)
                hard, pending = ready.evaluate(p, RUNS, [combined(status)], SHA, workflow_runs=[])
                self.assertTrue(hard or pending)
        p = dict(copy.deepcopy(PR), receiptStatuses=[status])
        for runs, statuses in [([dict(RUNS[0], conclusion="failure")], [combined(status)]),
                               (RUNS, [combined(receipt())]), (RUNS, [])]:
            hard, pending = ready.evaluate(p, runs, statuses, SHA, workflow_runs=[])
            self.assertTrue(hard or pending)

    def test_registry_is_inside_tier1_machinery_closure(self):
        import tier_classify
        self.assertIn("skills/pr-release-gate/scripts/lane_registry.py",
                      tier_classify.machinery_paths())

    def test_receipt_predicate_has_one_owner(self):
        self.assertIs(ready.RECEIPT_DESCRIPTION, autopublish.RECEIPT_DESCRIPTION)


if __name__ == "__main__":
    unittest.main()
