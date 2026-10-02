"""The shell lanes are told the run's real base, head and report path (25/09/2026).

Two review rounds were lost to the brief: one named an --out path it never gave, and one
still carried round 1's base at the top, which both reviewers copied, so the runner rejected
both reports. The runner now appends the facts last, where they override the brief.
"""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402

BASE, HEAD = "a" * 40, "b" * 40
STALE_BRIEF = "Review this.\nbase_sha: " + "f" * 40 + "\nWRITE THE REPORT ONLY TO THE --out PATH.\n"


class RunFactsTests(unittest.TestCase):
    def _capture(self, lane: str) -> str:
        """Run the lane against a fake CLI that records what it was given, then exits."""
        root = Path(tempfile.mkdtemp())
        seen = root / "seen.txt"
        fake = root / "fake-cli"
        fake.write_text(f'#!/bin/sh\nprintf "%s" "$*" > "{seen}"\ncat >> "{seen}"\nexit 0\n')
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        work = root / "work"
        work.mkdir()
        old = runner.which
        runner.which = lambda name: str(fake)
        try:
            getattr(runner, f"lane_{lane}")(STALE_BRIEF, work, root / "out.json", BASE, HEAD)
        finally:
            runner.which = old
        return seen.read_text()

    def test_a_written_but_rejected_codex_report_is_not_called_quota(self):
        """28/09/2026: a FAIL-with-no-blockers report was logged as "quota exhausted", because
        the quota guess matches the word anywhere in the output, brief echo included."""
        root = Path(tempfile.mkdtemp())
        work = root / "work"
        work.mkdir()
        fake = root / "fake-codex"
        fake.write_text('#!/bin/sh\ncat > /dev/null\necho "{}" > reviewer-report.json\n'
                        'echo "brief echo: quota"\nexit 0\n')
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        old = runner.which
        runner.which = lambda name: str(fake)
        try:
            ok, why = runner.lane_codex("review", work, root / "out.json", BASE, HEAD)
        finally:
            runner.which = old
        self.assertFalse(ok)
        self.assertTrue(why.startswith("report written but rejected:"), why)

    def test_each_shell_lane_ends_with_the_runs_own_facts(self):
        for lane in ("cursor", "codex"):
            given = self._capture(lane)
            facts = given[given.rindex("RUN FACTS"):]
            self.assertIn(f"base_sha: {BASE}", facts, lane)
            self.assertIn(f"head_sha: {HEAD}", facts, lane)
            self.assertIn(f"reviewer_agent: {lane}", facts, lane)
            self.assertIn("reviewer-report.json", facts, lane)


class MutantRecordTests(unittest.TestCase):
    """RA-7876: the runner refuses what the gate will refuse, from the SAME case table, so a
    lane round is never spent producing a report the receipt then rejects."""

    def test_runner_mutant_case_table_matches_the_gate(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "mutant_cases", Path(__file__).resolve().parent / "mutant_cases.py")
        cases = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cases)
        for label, entry, reviewer, expected in cases.cases():
            with self.subTest(label):
                review = cases.review_with(entry, reviewer, runner.CHECKLIST_IDS)
                ok, why = runner._check_schema2_pass(review)
                if expected is None:
                    self.assertTrue(ok, why)
                else:
                    self.assertFalse(ok)
                    self.assertIn(expected, why)

    def test_a_refused_mutant_record_stops_the_chain_instead_of_fall_through(self):
        """A malformed record is a reviewer defect, not an outage. Falling through would land
        on the next lane and, at the end of the chain, on metered OpenRouter."""
        calls = []

        def bad_lane(brief, workdir, out, base, head):
            calls.append("cursor")
            return False, runner.MUTANT_REFUSAL + " mutants[0].exit_restored must be 0"

        def next_lane(brief, workdir, out, base, head):
            calls.append("gemini")
            return True, "verdict=PASS blocking=0"

        root = Path(tempfile.mkdtemp())
        brief = root / "brief.md"
        brief.write_text("review")
        old_lanes, old_argv = runner.LANES, sys.argv
        runner.LANES = [("cursor", bad_lane), ("gemini", next_lane)]
        sys.argv = ["independent_review.py", "--brief", str(brief), "--base", BASE,
                    "--head", HEAD, "--repo", str(root), "--out", str(root / "r.json")]
        try:
            rc = runner.main()
        finally:
            runner.LANES, sys.argv = old_lanes, old_argv
        self.assertEqual(calls, ["cursor"], "the chain fell through after a mutant refusal")
        self.assertEqual(rc, 3)

    def test_api_lanes_stamp_their_own_identity(self):
        """The lane check reads reviewer_agent, so a reasoning-only lane must not be able to
        name itself `cursor` (setdefault kept whatever the model wrote)."""
        source = (SCRIPTS / "independent_review.py").read_text()
        self.assertNotIn('setdefault("reviewer_agent"', source)


if __name__ == "__main__":
    unittest.main()
