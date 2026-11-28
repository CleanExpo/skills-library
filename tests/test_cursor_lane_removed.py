"""Cursor is not a review lane (founder, 28/11/2026, UNI-3617).

Founder: "CURSOR is not working, never works, always breaks ... USE CODEX NOW AND GET THINGS
COMPLETED." The registry row stays (disabled) so older cursor-labelled reports still parse,
but nothing may route to it, offer it to an agent as a lane, or ship a helper that starts it.
Each test fails on origin/main d95c4d02, where the cursor row was enabled and the skill text
named it as lane 2.
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "skills" / "pr-release-gate"
SCRIPTS = GATE / "scripts"
sys.path.insert(0, str(SCRIPTS))
import lane_registry  # noqa: E402


def _run_review(*args):
    env = {"HOME": os.environ.get("HOME", "/tmp"), "PATH": os.environ.get("PATH", ""), "TERM": "dumb"}
    return subprocess.run([sys.executable, str(SCRIPTS / "independent_review.py"), *args],
                          capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL,
                          timeout=60)


class CursorLaneRemovedTests(unittest.TestCase):
    def test_cursor_is_not_routed_but_codex_is(self):
        routed = [l["id"] for l in lane_registry.ordered()]
        self.assertIn("codex", routed)  # positive control: the list is real
        self.assertNotIn("cursor", routed)

    def test_cursor_row_is_kept_disabled_so_old_reports_still_parse(self):
        row = lane_registry.lane("cursor")
        self.assertIsNotNone(row)
        self.assertFalse(row["enabled"])
        self.assertIn("28/11/2026", row["note"])

    def test_naming_cursor_with_lane_is_refused_with_a_plain_message(self):
        with tempfile.TemporaryDirectory() as d:
            brief = Path(d) / "brief.md"
            brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief")
            out = Path(d) / "report.json"
            r = _run_review("--lane", "cursor", "--brief", str(brief), "--base", "a" * 40,
                            "--head", "b" * 40, "--repo", d, "--out", str(out))
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("Cursor is removed by founder rule", r.stderr)
            self.assertIn("--lane codex", r.stderr)
            self.assertFalse(out.exists())

    def test_a_lane_that_is_not_removed_gets_no_removal_message(self):
        # Negative control: the removal text is tied to the cursor row, not printed for every lane.
        with tempfile.TemporaryDirectory() as d:
            brief = Path(d) / "brief.md"
            brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief")
            r = _run_review("--lane", "gemini", "--brief", str(brief), "--base", "a" * 40,
                            "--head", "b" * 40, "--repo", d, "--out", str(Path(d) / "r.json"))
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertNotIn("removed by founder rule", r.stderr)

    def test_skill_lane_list_no_longer_offers_cursor(self):
        text = (GATE / "SKILL.md").read_text()
        start = text.index("Pick in this order:")
        end = text.index("Never reach for or probe an API-key lane")
        lanes = text[start:end]
        self.assertIn("Codex on the ChatGPT Pro login", lanes)  # positive control: slice is the list
        self.assertNotRegex(lanes, re.compile(r"cursor|agent -p", re.I))

    def test_cursor_only_helper_scripts_are_gone(self):
        self.assertFalse((SCRIPTS / "cursor-review.sh").exists())
        self.assertFalse((SCRIPTS / "rereview.sh").exists())
        self.assertTrue((SCRIPTS / "independent_review.py").exists())  # positive control

    def test_shipyard_does_not_send_agents_to_cursor_or_the_removed_helper(self):
        text = (ROOT / "skills" / "shipyard" / "SKILL.md").read_text()
        self.assertNotIn("rereview.sh", text)
        self.assertNotIn("--lane cursor", text)
        self.assertNotRegex(text, r"Cursor is lane 1")

    def test_claude_md_does_not_list_the_cursor_plan_as_a_login(self):
        line = next(l for l in (ROOT / "CLAUDE.md").read_text().splitlines()
                    if l.startswith("**Subscription accounts only"))
        self.assertIn("ChatGPT Pro (`codex` CLI)", line)  # positive control: right line
        self.assertNotIn("Cursor plan", line)
        self.assertNotIn("`agent` CLI", line)
        self.assertIn("Cursor is not a lane", line)


if __name__ == "__main__":
    unittest.main()
