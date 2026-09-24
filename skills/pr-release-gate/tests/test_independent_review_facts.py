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

    def test_each_shell_lane_ends_with_the_runs_own_facts(self):
        for lane in ("cursor", "codex"):
            given = self._capture(lane)
            facts = given[given.rindex("RUN FACTS"):]
            self.assertIn(f"base_sha: {BASE}", facts, lane)
            self.assertIn(f"head_sha: {HEAD}", facts, lane)
            self.assertIn(f"reviewer_agent: {lane}", facts, lane)
            self.assertIn("reviewer-report.json", facts, lane)


if __name__ == "__main__":
    unittest.main()
