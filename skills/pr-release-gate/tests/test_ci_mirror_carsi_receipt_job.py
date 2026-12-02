"""CARSI's `receipt` job runs on GitHub only; the mirror skips it whole (UNI-3654, 30/11/2026).

CARSI pull request 1386 added nexus-release-receipt.yml. Its `receipt` job holds an
environment secret and posts commit statuses and PR comments. The mirror failed on the
job's `github.server_url` env value, so no CARSI change could get a release receipt.
These tests read the SHIPPED exemption file for CleanExpo/CARSI through a whole mirror run.
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401

WORKFLOW = "nexus-release-receipt.yml"
RUN_URL = ("      RUN_URL: ${{ github.server_url }}/${{ github.repository }}"
           "/actions/runs/${{ github.run_id }}\n")
# The shape of CARSI's workflow: trigger, job ids, job `if:` and job env. Each step only
# appends to a marker file, so what ran is read from disk.
TEMPLATE = """\
on:
  pull_request_target:
    branches: [main]
jobs:
  verdict-tests:
    runs-on: ubuntu-latest
    steps:
      - run: printf ran >> '{verdict}'
  receipt:
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    environment: nexus-release-receipt
    env:
      HEAD_SHA: ${{{{ github.event.pull_request.head.sha }}}}
{run_url}    steps:
      - name: Mark receipt pending
        run: printf pending >> '{posted}'
      - name: Post receipt
        if: always()
        run: printf posted >> '{posted}'
"""


def tearDownModule():
    mirror.discard_scratch()


def _git(d, *a):
    return subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", *a],
                          check=True, capture_output=True, text=True).stdout.strip()


def _run(slug: str, run_url: str = RUN_URL) -> dict:
    with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as marks:
        verdict, posted = Path(marks) / "verdict", Path(marks) / "posted"
        subprocess.run(["git", "init", "-q", "-b", "main", d], check=True)
        _git(d, "remote", "add", "origin", f"https://github.com/{slug}.git")
        (Path(d) / "a.txt").write_text("1")
        _git(d, "add", ".")
        _git(d, "commit", "-qm", "base")
        _git(d, "checkout", "-qb", "feat/x")
        wf = Path(d) / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / WORKFLOW).write_text(
            TEMPLATE.format(verdict=verdict, posted=posted, run_url=run_url))
        _git(d, "add", ".")
        _git(d, "commit", "-qm", "change")
        out = Path(marks) / "report.json"
        with mock.patch.object(mirror, "repo_variables", return_value={}):
            code = mirror._mirror(SimpleNamespace(base="main", only=None), Path(d),
                                  _git(d, "rev-parse", "HEAD"), out)
        report = json.loads(out.read_text())
        report["exit"] = code
        report["verdict_ran"] = verdict.exists()
        report["posted"] = posted.exists()
        return report


def _rows(report: dict, job: str) -> list[dict]:
    return [r for r in report["results"] if r["job"] == job]


class CarsiReceiptJobTests(unittest.TestCase):
    def test_carsi_skips_the_receipt_job_whole_and_still_runs_verdict_tests(self):
        report = _run("CleanExpo/CARSI")
        self.assertEqual([("*", "SKIP-test-gap")],
                         [(r["step"], r["status"]) for r in _rows(report, "receipt")])
        self.assertFalse(report["posted"], "a posting step ran on this machine")
        self.assertTrue(report["verdict_ran"])
        self.assertEqual(["PASS"], [r["status"] for r in _rows(report, "verdict-tests")])
        self.assertEqual(("PASS", 0, 1),
                         (report["verdict"], report["exit"], report["test_gaps"]))

    def test_the_receipt_job_stays_skipped_when_its_env_would_resolve(self):
        """The skip is the exemption's doing, not a side effect of the unresolved value."""
        report = _run("CleanExpo/CARSI", run_url="")
        self.assertEqual(["SKIP-test-gap"], [r["status"] for r in _rows(report, "receipt")])
        self.assertFalse(report["posted"], "a posting step ran on this machine")

    def test_another_repository_still_fails_on_the_same_job(self):
        report = _run("CleanExpo/Elsewhere")
        (row,) = _rows(report, "receipt")
        self.assertEqual("FAIL", row["status"])
        self.assertIn("cannot resolve ${{ github.server_url }} locally", row["detail"])
        self.assertEqual("FAIL", report["verdict"])

    def test_the_posted_marker_does_detect_a_step_that_runs(self):
        report = _run("CleanExpo/Elsewhere", run_url="")
        self.assertTrue(report["posted"])

    def test_the_entry_matches_no_other_job_or_workflow(self):
        path = mirror.GLOBAL_EXEMPT_DIR / "CleanExpo__CARSI.json"
        entries = json.loads(path.read_text())["exempt"]
        self.assertIsNone(mirror.exemption_entry(entries, WORKFLOW, "verdict-tests", "step 1"))
        self.assertIsNone(mirror.exemption_entry(entries, "ci.yml", "receipt", "Post receipt"))


if __name__ == "__main__":
    unittest.main()
