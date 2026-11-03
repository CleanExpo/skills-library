"""A review report with a UTF-8 BOM is still the review (LIB-REVIEW-BOM-REGRESSED, 03/11/2026).

Codex on Windows writes reviewer-report.json with a byte-order mark. json.loads refuses a BOM,
so a real PASS was thrown away as "Unexpected UTF-8 BOM" (Pi-Dev-Ops 49d130f6, 27/10/2026).
The 31/08 fix 3981ed6 never reached a branch. Three readers must agree: the runner's
validate_report, the minimax collector, and the gate's load_review, which reads the very bytes
the runner moved into place. utf-8-sig reads a BOM-less file unchanged, so nothing the gate
CHECKS is relaxed; these tests also hold that a BOM never excuses a bad report.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402
import pr_release_gate as gate  # noqa: E402

from test_independent_review_reviewed_at import BASE, HEAD, _pass_report  # noqa: E402

BOM = b"\xef\xbb\xbf"


def _write(path: Path, report: dict, bom: bool) -> Path:
    path.write_bytes((BOM if bom else b"") + json.dumps(report).encode("utf-8"))
    return path


class RunnerReadsABomReportTests(unittest.TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def _validate(self, report: dict, bom: bool):
        path = _write(self.dir / "report.json", report, bom)
        return runner.validate_report(path, BASE, HEAD, report["reviewer_agent"])

    # The control: the same report without a BOM passes, so a BOM failure below is the BOM.
    def test_the_report_without_a_bom_is_accepted(self):
        ok, why = self._validate(_pass_report(), bom=False)
        self.assertTrue(ok, why)

    def test_the_same_report_with_a_bom_is_accepted(self):
        ok, why = self._validate(_pass_report(), bom=True)
        self.assertTrue(ok, why)

    def test_a_bom_does_not_excuse_a_report_bound_to_another_diff(self):
        ok, why = self._validate(_pass_report(head_sha="c" * 40), bom=True)
        self.assertFalse(ok)
        self.assertIn("not bound to this diff", why)

    def test_a_bom_in_front_of_broken_json_is_still_unreadable(self):
        path = self.dir / "report.json"
        path.write_bytes(BOM + b'{"verdict": "PASS",')
        ok, why = runner.validate_report(path, BASE, HEAD, "codex")
        self.assertFalse(ok)
        self.assertIn("not readable JSON", why)

    def test_invalid_utf8_is_refused_not_raised(self):
        path = self.dir / "report.json"
        path.write_bytes(BOM + b'{"verdict": "\xff"}')
        ok, why = runner.validate_report(path, BASE, HEAD, "codex")
        self.assertFalse(ok)
        self.assertIn("not readable JSON", why)

    def test_the_minimax_collector_accepts_a_bom_report(self):
        workdir = self.dir / "work"
        workdir.mkdir()
        _write(workdir / "reviewer-report.json", _pass_report(), bom=True)
        out = self.dir / "out.json"
        proc = SimpleNamespace(stdout="{}", stderr="", returncode=0)
        ok, why = runner._collect_minimax_report(proc, workdir, out, BASE, HEAD,
                                                 "gemini/test-model", "s-1")
        self.assertTrue(ok, why)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["verdict"], "PASS")


class ReportNamesTheLaneThatRanTests(unittest.TestCase):
    """Codex review of 9b0a7ec9 (P1): validate_report never compared reviewer_agent with the
    lane that ran, so the codex lane accepted a report claiming to be cursor, and the receipt
    recorded the wrong independent reviewer. The runner names the lane; the report must agree."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def _validate(self, report: dict, lane: str, bom: bool):
        path = _write(self.dir / "report.json", report, bom)
        return runner.validate_report(path, BASE, HEAD, lane)

    def test_a_report_naming_another_lane_is_refused_with_or_without_a_bom(self):
        for bom in (False, True):
            with self.subTest(bom=bom):
                ok, why = self._validate(_pass_report(reviewer_agent="cursor"), "codex", bom)
                self.assertFalse(ok)
                self.assertIn("lane that ran", why)

    def test_the_lane_name_alone_or_with_its_model_is_accepted(self):
        for agent in ("codex", "Codex", "codex/gpt-5.5"):
            with self.subTest(agent=agent):
                ok, why = self._validate(_pass_report(reviewer_agent=agent), "codex", bom=True)
                self.assertTrue(ok, why)

    def test_a_lane_name_used_as_a_prefix_of_another_name_is_refused(self):
        ok, why = self._validate(_pass_report(reviewer_agent="codexish"), "codex", bom=False)
        self.assertFalse(ok)
        self.assertIn("lane that ran", why)


class GateLoadsABomReportTests(unittest.TestCase):
    """load_review reads the runner's output byte for byte, BOM included."""

    def _repo(self):
        repo = Path(tempfile.mkdtemp())
        run = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True,  # noqa: E731
                                        capture_output=True, text=True).stdout.strip()
        run("init", "-q")
        run("config", "user.email", "t@example.invalid")
        run("config", "user.name", "t")
        (repo / "one.py").write_text("x = 1\n")
        run("add", "one.py")
        run("commit", "-qm", "base")
        base = run("rev-parse", "HEAD")
        (repo / "one.py").write_text("x = 2\n")
        run("commit", "-qam", "head")
        return repo, base, run("rev-parse", "HEAD")

    def _report(self, base: str, head: str) -> dict:
        report = _pass_report(base_sha=base, head_sha=head, reviewer_agent="codex",
                              coverage={"reviewed": ["one.py"], "not_reviewed": []})
        report["schema"] = gate.REVIEW_SCHEMA
        return report

    def _load(self, bom: bool, **overrides):
        repo, base, head = self._repo()
        report = self._report(base, head)
        report.update(overrides)
        path = _write(repo / "reviewer-report.json", report, bom)
        return gate.load_review(path, "claude", base, head, repo)

    def test_the_report_without_a_bom_is_accepted(self):
        self.assertEqual(self._load(bom=False)["verdict"], "PASS")

    def test_the_same_report_with_a_bom_is_accepted(self):
        self.assertEqual(self._load(bom=True)["verdict"], "PASS")

    def test_a_bom_does_not_excuse_a_stale_report(self):
        with self.assertRaises(ValueError) as caught:
            self._load(bom=True, base_sha="0" * 40)
        self.assertIn("stale", str(caught.exception).lower())


if __name__ == "__main__":
    unittest.main()
