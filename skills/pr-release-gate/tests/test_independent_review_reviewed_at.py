"""A report the runner accepts must be one the gate can issue on (17/10/2026).

The gemini lane accepted a PASS for Synthex head 6c19cfc2b that carried no `reviewed_at`
key: validate_report never looked for one, and the Mini's `pr_release_gate.py issue` then
refused the same report in one second with "invalid review timestamp". A whole review round
was spent on a report no host could ever issue on, over a field the runner could have stamped
itself. These tests hold the runner to the gate's own rule (pr_release_gate.parse_time) and
round-trip every timestamp shape through both, so the two cannot disagree again.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402
import pr_release_gate as gate  # noqa: E402

BASE, HEAD = "a" * 40, "b" * 40
ABSENT = object()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _pass_report(**overrides) -> dict:
    """A schema-2 PASS of the shape the runner accepted on 17/10: a reasoning-only lane, every
    item that needs a shell N/A with evidence and a reason. `reviewed_at=ABSENT` drops the key,
    as gemini's reply did. The items that need only the diff are PASS: since lessons K-E
    (17/11/2026) an all-N/A PASS reads as a review that did not finish."""
    checklist = [{"id": cid, "verdict": "N/A", "evidence": f"read the diff for {cid}",
                  "reason": "reasoning-only lane: no shell"}
                 if cid not in runner.DESK_CHECKLIST_ITEMS else
                 {"id": cid, "verdict": "PASS", "evidence": f"read the diff for {cid}"}
                 for cid in sorted(runner.CHECKLIST_IDS)]
    report = {"schema": 2, "implementation_agent": "claude",
              "reviewer_agent": "gemini/test-model", "reviewer_session_id": "s-1",
              "base_sha": BASE, "head_sha": HEAD, "verdict": "PASS", "blocking_findings": [],
              "checklist": checklist,
              "coverage": {"reviewed": ["one.py"], "not_reviewed": []},
              "reviewed_at": _now()}
    for key, value in overrides.items():
        if value is ABSENT:
            report.pop(key, None)
        else:
            report[key] = value
    return report


def _gate_accepts(value) -> bool:
    """What `issue` does with the report's timestamp, and nothing else."""
    try:
        gate.parse_time(value, "review")
    except ValueError:
        return False
    return True


def _validate(report: dict) -> tuple[bool, str]:
    path = Path(tempfile.mkdtemp()) / "report.json"
    path.write_text(json.dumps(report))
    return runner.validate_report(path, BASE, HEAD, report["reviewer_agent"])


class ValidatorRequiresReviewedAtTests(unittest.TestCase):

    def test_a_pass_with_no_reviewed_at_is_refused_in_the_gates_words(self):
        ok, why = _validate(_pass_report(reviewed_at=ABSENT))
        self.assertFalse(ok)
        self.assertIn("reviewed_at", why)
        self.assertIn("invalid review timestamp", why)  # the receipt's own refusal text

    def test_the_runner_accepts_exactly_what_the_gate_parses(self):
        now = datetime.now(timezone.utc)
        shapes = {
            "utc with Z": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "utc with offset": now.isoformat(),
            "non-utc offset": now.astimezone(timezone(timedelta(hours=10))).isoformat(),
            "just inside the gate's window": (now - gate.MAX_AGE + timedelta(minutes=1)).isoformat(),
            "no timezone": now.replace(tzinfo=None).isoformat(),
            "older than the gate's window": (now - gate.MAX_AGE - timedelta(minutes=1)).isoformat(),
            "schema-doc placeholder": "ISO-8601 timestamp",
            "epoch number": 1760000000,
            "missing": ABSENT,
        }
        for label, value in shapes.items():
            with self.subTest(label):
                report = _pass_report(reviewed_at=value)
                ok, why = _validate(report)
                self.assertEqual(ok, _gate_accepts(report.get("reviewed_at")),
                                 f"{label}: runner said {ok} ({why}); the gate disagrees")


class ApiLanesStampReviewedAtTests(unittest.TestCase):
    """The runner received the reply, so it knows when the review happened; the model does not
    (it copies the template's value, omits it, or invents one). A good review is not refused
    over a field the runner can stamp itself."""

    def _run(self, lane: str, reply: dict) -> tuple[bool, str, dict]:
        root = Path(tempfile.mkdtemp())
        out = root / "out.json"
        text = json.dumps(reply)
        http = ({"candidates": [{"content": {"parts": [{"text": text}]}}]} if lane == "gemini"
                else {"choices": [{"message": {"content": text}}]})
        coverage = {"total_chars": 4, "shown_chars": 4, "truncated": False,
                    "excluded_files": [], "scope_paths": [], "unseen_files": []}
        with mock.patch.object(runner, "resolve_secret_source", return_value=("test-key", "test")), \
             mock.patch.object(runner, "_diff_block",
                               return_value=("DIFF", "diff 4 chars", coverage)), \
             mock.patch.object(runner, "_http_json", return_value=http), \
             mock.patch.object(runner, "_openrouter_scope_refusal", return_value=None), \
             mock.patch.object(runner, "_openrouter_cap_refusal", return_value=None), \
             mock.patch.dict(os.environ, {"PR_GATE_OPENROUTER_MODEL": "moonshotai/kimi-k3.1-pro"}):
            # The spend cap and the model allow-list have their own tests
            # (test_api_key_lanes_disabled.py); here they are held open so the
            # timestamp behaviour is tested without a network call.
            ok, why = getattr(runner, f"lane_{lane}")("brief", root, out, BASE, HEAD)
        written = json.loads(out.read_text()) if out.exists() else {}
        return ok, why, written

    def test_a_reply_without_reviewed_at_is_stamped_at_acceptance(self):
        for lane in ("gemini", "openrouter"):
            with self.subTest(lane):
                before = datetime.now(timezone.utc) - timedelta(seconds=1)
                ok, why, written = self._run(lane, _pass_report(reviewed_at=ABSENT))
                self.assertTrue(ok, why)
                value = written.get("reviewed_at")
                self.assertTrue(_gate_accepts(value),
                                f"{lane}: the gate refuses reviewed_at={value!r}")
                self.assertGreaterEqual(gate.parse_time(value, "review"), before)

    def test_a_timestamp_the_gate_would_refuse_is_restamped(self):
        stale = (datetime.now(timezone.utc) - gate.MAX_AGE - timedelta(hours=1)).isoformat()
        for lane in ("gemini", "openrouter"):
            with self.subTest(lane):
                ok, why, written = self._run(lane, _pass_report(reviewed_at=stale))
                self.assertTrue(ok, why)
                value = written.get("reviewed_at")
                self.assertNotEqual(value, stale)
                self.assertTrue(_gate_accepts(value),
                                f"{lane}: the gate refuses reviewed_at={value!r}")

    def test_a_timestamp_the_gate_accepts_is_kept_as_the_model_wrote_it(self):
        given = _now()
        for lane in ("gemini", "openrouter"):
            with self.subTest(lane):
                ok, why, written = self._run(lane, _pass_report(reviewed_at=given))
                self.assertTrue(ok, why)
                self.assertEqual(written.get("reviewed_at"), given)


class ShellLanesAreToldToWriteReviewedAtTests(unittest.TestCase):
    """The shell lanes write the report themselves, so the run facts must show the field with
    a value the gate parses, never the schema doc's placeholder, which the gate refuses."""

    def test_the_run_facts_carry_a_reviewed_at_the_gate_accepts(self):
        for lane in ("cursor", "codex", "minimax"):
            with self.subTest(lane):
                facts = runner._shell_run_facts(BASE, HEAD, lane)
                found = re.search(r'"reviewed_at": "([^"]+)"', facts)
                self.assertIsNotNone(found, f"{lane}: run facts name no reviewed_at")
                self.assertTrue(_gate_accepts(found.group(1)),
                                f"{lane}: the facts' example {found.group(1)!r} is not parseable")


if __name__ == "__main__":
    unittest.main()
