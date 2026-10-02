"""Coverage for the recorder that decides whether a report may be ACTED ON.

This file exists because there was none. `REQUIRED_FINDING_FIELDS` demanded
`demonstration` and `required_fix`; no brief and no schema doc mentioned either
name, and all ten reviewer reports in the estate used `reproduction` and
`suggested_fix`. Review 14 (2026-08-13) was rejected on all 16 of its findings
for it, with every citation anchored and the substance intact. An unread
requirement in an untested script is how that happens.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACCEPT = ROOT / "scripts" / "accept_verdict.py"
# ORDER MATTERS for schema 1: the legacy check compares the list, not the set.
# sorted(REQUIRED_DIMENSIONS) is alphabetical and is rejected — which is the old
# check doing its job, and worth stating so nobody "fixes" it back.
LEGACY_DIMENSIONS = ["architecture", "correctness", "security", "tests",
                     "error-handling", "duplication", "conventions"]

spec = importlib.util.spec_from_file_location("pr_release_gate", ROOT / "scripts" / "pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, text=True,
                          capture_output=True, check=True).stdout.strip()


class AcceptVerdictTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        git(self.repo, "init", "-q", "-b", "main", ".")
        git(self.repo, "config", "user.email", "t@e.com")
        git(self.repo, "config", "user.name", "T")
        (self.repo / "base.txt").write_text("base\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "switch", "-qc", "f")
        (self.repo / "one.py").write_text("one\n")
        (self.repo / "two.py").write_text("two\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "change")
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.log = self.repo / "run.log"
        self.log.write_text("reviewer ran\n")

    def tearDown(self):
        self._tmp.cleanup()

    def _report(self, **overrides) -> dict:
        report = {
            "schema": gate.REVIEW_SCHEMA, "implementation_agent": "claude",
            "reviewer_agent": "codex", "reviewer_session_id": "x",
            "base_sha": self.base, "head_sha": self.head,
            "verdict": "PASS", "blocking_findings": [],
            "checklist": [
                {"id": i, "verdict": "PASS", "evidence": "e",
                 # RA-7876: a mutation-control PASS carries a record, not prose.
                 **({"mutants": [{"file": "one.py", "planted": "p", "test_command": "t",
                                  "exit_under_mutant": 1, "exit_restored": 0}]}
                    if i == "mutation-control" else {})}
                for i in sorted(gate.REVIEW_CHECKLIST)],
            "coverage": {"reviewed": ["one.py", "two.py"], "not_reviewed": []},
            "reviewed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        report.update(overrides)
        return report

    def _run(self, report: dict):
        path = self.repo / "r.json"
        path.write_text(json.dumps(report))
        return subprocess.run(
            [sys.executable, str(ACCEPT), str(path), str(self.log), self.head,
             str(self.repo)], text=True, capture_output=True)

    def _fail_with(self, **finding):
        base = {"title": "t", "severity": "P0", "file": "one.py"}
        return self._report(verdict="FAIL", blocking_findings=[{**base, **finding}])

    def test_both_spellings_of_the_finding_fields_are_accepted(self):
        for label, finding in {
            "estate spelling": {"reproduction": "ran X, got Y",
                                "suggested_fix": "do Z"},
            "recorder spelling": {"demonstration": "ran X, got Y",
                                  "required_fix": "do Z"},
        }.items():
            with self.subTest(label):
                result = self._run(self._fail_with(**finding))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("ACTIONABLE VERDICT: FAIL", result.stdout)

    def test_a_finding_with_neither_spelling_is_still_refused(self):
        """The requirement is unweakened: SOMETHING must say how it was shown."""
        for missing, finding in {
            "no reproduction": {"suggested_fix": "do Z"},
            "no fix": {"reproduction": "ran X"},
        }.items():
            with self.subTest(missing):
                result = self._run(self._fail_with(**finding))
                self.assertEqual(result.returncode, 1)
                self.assertIn("carries none of", result.stdout)

    def test_a_pass_must_be_schema_2(self):
        report = self._report(schema=1,
                              reviewed_dimensions=LEGACY_DIMENSIONS)
        del report["checklist"], report["coverage"]
        result = self._run(report)
        self.assertEqual(result.returncode, 1)
        self.assertIn("requires schema 2", result.stdout)

    def test_a_schema_1_fail_stays_actionable(self):
        """Drain loops already in flight keep working; findings are their payload."""
        report = self._fail_with(reproduction="ran X", suggested_fix="do Z")
        report["schema"] = 1
        report["reviewed_dimensions"] = LEGACY_DIMENSIONS
        del report["checklist"], report["coverage"]
        result = self._run(report)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_pass_whose_ledger_omits_a_changed_file_is_refused(self):
        result = self._run(self._report(
            coverage={"reviewed": ["one.py"], "not_reviewed": []}))
        self.assertEqual(result.returncode, 1)
        self.assertIn("omits 1 changed file", result.stdout)


if __name__ == "__main__":
    unittest.main()
