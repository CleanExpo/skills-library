"""Codex reviews first and Cursor is its backup, with no end date (founder, 26/12/2026).

Phill was asked "Keep Cursor as the backup reviewer once Codex is back tomorrow?" and chose
"Yes, Codex first, Cursor backup". This replaces the 28/11/2026 removal of Cursor (UNI-3617)
and the later rulings that put Cursor first. The order test fails on main a68d8478, where Cursor
was off, and on b46dc58b, where Cursor came first.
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
import independent_review  # noqa: E402
import lane_registry  # noqa: E402


def _run_review(lane, tmp):
    brief = Path(tmp) / "brief.md"
    brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief")
    env = {"HOME": os.environ.get("HOME", "/tmp"), "PATH": os.environ.get("PATH", ""), "TERM": "dumb"}
    return subprocess.run([sys.executable, str(SCRIPTS / "independent_review.py"), "--lane", lane,
                           "--brief", str(brief), "--base", "a" * 40, "--head", "b" * 40,
                           "--repo", tmp, "--out", str(Path(tmp) / "r.json")],
                          capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL,
                          timeout=60)


class CursorBackupLaneTests(unittest.TestCase):
    def test_the_review_chain_tries_codex_then_cursor(self):
        self.assertEqual([name for name, _ in independent_review.LANES][:2], ["codex", "cursor"])

    def test_cursor_is_on_in_its_own_row_with_the_ruling_and_no_removal_text(self):
        row = lane_registry.lane("cursor")
        self.assertIs(row["enabled"], True)
        self.assertNotIn("removed", row)
        self.assertIn("26/12/2026", row["note"])
        self.assertNotIn("claude", lane_registry.CURSOR_MODEL.lower())
        self.assertNotIn(lane_registry.CURSOR_MODEL, ("", "auto"))

    def test_the_command_line_knows_cursor_and_still_refuses_a_disabled_lane(self):
        # The fixture commits do not exist, so neither call can reach a reviewer.
        with tempfile.TemporaryDirectory() as tmp:
            cursor, gemini = _run_review("cursor", tmp), _run_review("gemini", tmp)
        self.assertNotIn("unknown lane", cursor.stderr)
        self.assertNotEqual(cursor.returncode, 0)
        self.assertEqual(gemini.returncode, 2, gemini.stderr)
        self.assertIn("unknown lane(s): gemini", gemini.stderr)

    def test_skill_lists_codex_then_cursor_then_claude(self):
        text = (GATE / "SKILL.md").read_text(encoding="utf-8")
        lanes = text[text.index("Pick in this order:"):
                     text.index("Never reach for or probe an API-key lane")]
        self.assertEqual(re.findall(r"^\s*\d\. \*\*(Codex|Cursor|A fresh Claude)", lanes, re.M),
                         ["Codex", "Cursor", "A fresh Claude"])
        self.assertIn("--lane cursor", lanes)

    def test_shared_rules_carry_the_dated_ruling_in_the_founders_words(self):
        text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn('Review order (founder, 26/12/2026): "Yes, Codex first, Cursor backup"', text)
        self.assertIn("Cursor receipts count, with no end date", text)

    def test_no_guide_still_says_cursor_is_off_or_first(self):
        stale = re.compile(r"Cursor is not a (?:review )?lane|Disabled Cursor|"
                           r"Cursor is (?:lane 1|the current reviewer)", re.I)
        self.assertRegex("- Cursor is not a review lane (UNI-3617).", stale)  # positive control
        guides = [ROOT / "CLAUDE.md", *(ROOT / "skills").rglob("*.md")]
        self.assertGreater(len(guides), 100)
        hits = [str(p.relative_to(ROOT)) for p in guides
                if stale.search(p.read_text(encoding="utf-8", errors="replace"))]
        self.assertEqual(hits, [])

    def test_cursor_only_helper_scripts_stay_gone(self):
        self.assertFalse((SCRIPTS / "cursor-review.sh").exists())
        self.assertFalse((SCRIPTS / "rereview.sh").exists())


if __name__ == "__main__":
    unittest.main()
