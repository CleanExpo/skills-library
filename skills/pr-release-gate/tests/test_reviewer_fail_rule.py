"""The reviewer is told the same FAIL rule the recorder enforces (20/10/2026, weakness #4).

independent_review.validate_report refuses `verdict: FAIL` with zero blocking_findings, and
accepts a PASS whose unrunnable items are N/A with a reason. The brief template said
"Default FAIL when uncertain" and "say N/A with a reason, or return FAIL", and the shell
lanes' report shape said "If you are uncertain, return FAIL." So a reviewer whose sandbox
could not finish the suite returned FAIL with nothing in blocking_findings, the recorder
rejected it unread, and the round was lost - twice in one session.

These tests pin the instruction to the behaviour: the brief and the report shape must state
the rule, must not tell the reviewer to FAIL without a finding, and the recorder must still
refuse FAIL-with-no-blocker (the rule is not loosened) and accept the N/A-with-reason PASS
the brief now describes.
"""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRIEF = ROOT / "references" / "reviewer-brief.md"
BASE = "4" * 40
HEAD = "7" * 40
RULE = "A FAIL must name at least one P0/P1 in `blocking_findings`"
IDS = ("coverage-ledger", "plan-conformance", "weakened-checks", "mutation-control",
       "guard-falsification", "clean-environment-suite", "blast-radius", "outbound-actions")


def load():
    spec = importlib.util.spec_from_file_location(
        "independent_review_fail_rule", ROOT / "scripts" / "independent_review.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


review = load()


def report(verdict, blocking, na=("clean-environment-suite", "mutation-control")):
    return {
        "schema": 2, "implementation_agent": "claude", "reviewer_agent": "codex",
        "reviewer_session_id": "t", "base_sha": BASE, "head_sha": HEAD,
        "verdict": verdict, "blocking_findings": blocking,
        "checklist": [
            {"id": i, "verdict": "N/A" if i in na else "PASS", "evidence": "checked",
             **({"reason": "sandbox could not finish the suite; dispatcher counts used"}
                if i in na else {})}
            for i in IDS],
        "coverage": {"reviewed": ["a.py"], "not_reviewed": []},
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
    }


class BriefStatesTheRecorderRule(unittest.TestCase):
    def setUp(self):
        self.brief = BRIEF.read_text()

    def test_template_states_fail_needs_a_blocker(self):
        self.assertIn(RULE, self.brief)

    def test_template_no_longer_offers_fail_for_an_undone_item(self):
        self.assertNotIn("say N/A with a reason, or return FAIL", self.brief)
        self.assertNotIn("Default FAIL when uncertain.", self.brief)

    def test_template_has_a_slot_for_dispatcher_suite_counts(self):
        self.assertIn("{dispatcher clean-env suite", self.brief)

    def test_dispatcher_rules_require_provisioning_the_review_copy(self):
        self.assertIn("pr_release_gate.py provision --repo-path", self.brief)

    def test_shell_lane_report_shape_states_the_same_rule(self):
        shape = review._report_shape(BASE, HEAD, "codex")
        self.assertIn(RULE, shape)
        self.assertNotIn("If you are uncertain, return FAIL.", shape)


class RecorderIsUnchanged(unittest.TestCase):
    def _validate(self, d):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "r.json"
            p.write_text(json.dumps(d))
            return review.validate_report(p, BASE, HEAD, "codex")

    def test_fail_with_no_blocker_is_still_refused(self):
        ok, why = self._validate(report("FAIL", []))
        self.assertFalse(ok, why)

    def test_pass_with_na_items_carrying_reasons_is_accepted(self):
        ok, why = self._validate(report("PASS", []))
        self.assertTrue(ok, why)

    def test_na_without_reason_is_still_refused(self):
        d = report("PASS", [])
        for item in d["checklist"]:
            item.pop("reason", None)
        ok, why = self._validate(d)
        self.assertFalse(ok, why)


if __name__ == "__main__":
    unittest.main()
