"""An unfinished review must never read as a PASS (lessons K-E, 17/11/2026).

Two ways a dead run's draft reached a validator: the checklist rule accepted an all-N/A
PASS, and the runner judged a reviewer-report.json that was already in the worktree before
the lane started. Both are tested here, against both validators from one case table.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = load("pr_release_gate", ROOT / "scripts" / "pr_release_gate.py")
runner = load("independent_review", ROOT / "scripts" / "independent_review.py")
cases = load("unfinished_cases", ROOT / "tests" / "unfinished_cases.py")


class UnfinishedChecklistTests(unittest.TestCase):
    def test_gate_case_table(self):
        for label, items, expected in cases.cases():
            with self.subTest(label):
                review = cases.review_with(items)
                if expected is None:
                    gate.check_review_checklist(review)
                    continue
                with self.assertRaises(ValueError) as caught:
                    gate.check_review_checklist(review)
                self.assertIn(expected, str(caught.exception))

    def test_runner_case_table(self):
        for label, items, expected in cases.cases():
            with self.subTest(label):
                ok, why = runner._check_schema2_pass(cases.review_with(items))
                if expected is None:
                    self.assertTrue(ok, why)
                else:
                    self.assertFalse(ok, f"{label} was accepted")
                    self.assertIn(expected, why)

    def test_both_validators_name_the_same_desk_items(self):
        self.assertEqual(set(gate.DESK_CHECKLIST_ITEMS), set(cases.DESK_ITEMS))
        self.assertEqual(set(runner.DESK_CHECKLIST_ITEMS), set(cases.DESK_ITEMS))


class WriteOnceInstructionTests(unittest.TestCase):
    """The template used to say "write reviewer-report.json EARLY, then revise", which is how
    a run that stops mid-review leaves a draft verdict behind."""

    def test_no_brief_asks_for_an_early_report(self):
        for rel in ("references/reviewer-brief.md", "scripts/bot_receipt.py",
                    "scripts/independent_review.py"):
            with self.subTest(rel):
                text = (ROOT / rel).read_text()
                self.assertNotIn("EARLY, then revise", text)
                self.assertIn("ONCE, when the review is finished", text)


class StaleReportTests(unittest.TestCase):
    """A report already on disk when the run starts belongs to an earlier run."""

    def _repo(self) -> tuple[Path, str]:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(root)])
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(root), "-c", "user.name=Review Test",
                        "-c", "user.email=review@example.invalid", "commit",
                        "--allow-empty", "-qm", "fixture"], check=True)
        sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"],
                                      text=True).strip()
        return root, sha

    def _run(self, root: Path, sha: str, out: Path) -> tuple[int, list[str]]:
        calls = []

        def lane(brief, workdir, out_path, base, head):
            calls.append("codex")
            return False, "lane did not write a report"

        brief = root.parent / f"{root.name}-brief.md"
        brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief")
        self.addCleanup(brief.unlink)
        old_lanes, old_argv = runner.LANES, sys.argv
        runner.LANES = [("codex", lane)]
        sys.argv = ["independent_review.py", "--brief", str(brief), "--base", sha,
                    "--head", sha, "--repo", str(root), "--out", str(out),
                    "--skip-discovery", "test fixture: leftover-report rule under test",
                    "--skip-tests", "test fixture: the test step has its own suite (test_review_tests_first)"]
        try:
            rc = runner.main()
        finally:
            runner.LANES, sys.argv = old_lanes, old_argv
        return rc, calls

    def _draft(self, path: Path, sha: str) -> None:
        review = cases.review_with(cases.checklist())  # a well-formed PASS, not a draft:
        review.update(base_sha=sha, head_sha=sha)       # staleness alone must refuse it
        path.write_text(json.dumps(review))

    def test_a_leftover_report_in_the_worktree_stops_the_run(self):
        root, sha = self._repo()
        self._draft(root / "reviewer-report.json", sha)
        out = root.parent / f"{root.name}-out.json"
        rc, calls = self._run(root, sha, out)
        self.assertEqual(calls, [], "a lane ran while an earlier report sat in the worktree")
        self.assertEqual(rc, 3)
        self.assertFalse(out.exists())

    def test_a_leftover_out_file_stops_the_run(self):
        root, sha = self._repo()
        out = root.parent / f"{root.name}-out.json"
        self._draft(out, sha)
        self.addCleanup(out.unlink)
        rc, calls = self._run(root, sha, out)
        self.assertEqual(calls, [])
        self.assertEqual(rc, 3)

    def test_no_leftover_lets_the_lane_run(self):
        root, sha = self._repo()
        rc, calls = self._run(root, sha, root.parent / f"{root.name}-out.json")
        self.assertEqual(calls, ["codex"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
