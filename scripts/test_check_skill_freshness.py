"""check-skill-freshness.py reads only what a clone would ship. Run: python3 scripts/test_check_skill_freshness.py

Why (repeated-finding rule, 28/11/2026, UNI-3609): this checker walked the disk itself and went
red on a MacBook over 16 files git ignores there (skills/synced/*, skills/.trash/*, a .bak), the
third estate check to fail that way. It now asks scripts/repo_ignored.py, the one rule.
"""
import datetime as dt
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_skill_freshness", ROOT / "scripts" / "check-skill-freshness.py")
csf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(csf)

TODAY = dt.date(2026, 11, 28)
RETIRED = "old-1  # retired 01/01/2025 source=https://example.com/d\n"


class IgnoredFilesAreNotScanned(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="freshness-"))
        (self.root / "scripts").mkdir()
        (self.root / "scripts" / "retired-models.txt").write_text(RETIRED, encoding="utf-8")
        (self.root / "skills" / "a").mkdir(parents=True)
        (self.root / "skills" / "a" / "SKILL.md").write_text("fine\n", encoding="utf-8")
        (self.root / "skills" / "synced" / "b").mkdir(parents=True)
        (self.root / "skills" / "synced" / "b" / "SKILL.md").write_text("Call old-1.\n", encoding="utf-8")

    def git_init(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)
        (self.root / ".gitignore").write_text("skills/synced/\n", encoding="utf-8")

    def test_a_file_git_ignores_here_is_skipped_and_counted(self):
        self.git_init()
        summary = {}
        errors, warnings = csf.check(self.root, TODAY, summary)
        self.assertEqual(errors, [], errors)
        self.assertTrue(any("ignores" in w and "1 file" in w for w in warnings), warnings)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["checked"], 1)

    def test_outside_a_git_checkout_every_file_is_scanned(self):
        errors, _ = csf.check(self.root, TODAY)
        self.assertTrue(any("skills/synced/b/SKILL.md: names old-1" in e for e in errors), errors)

    def test_a_top_level_link_git_ignores_is_not_an_undeclared_link(self):
        self.git_init()
        (self.root / ".gitignore").write_text("skills/synced/\nskills/zz-link\n", encoding="utf-8")
        (self.root / "skills" / "zz-link").symlink_to(self.root / "skills" / "a")
        errors, warnings = csf.check(self.root, TODAY)
        self.assertEqual(errors, [], errors)
        self.assertTrue(any(w.startswith("SKIPPED zz-link") and "git ignores" in w for w in warnings), warnings)

    def test_a_tracked_file_is_scanned_even_if_an_ignore_pattern_matches_it(self):
        self.git_init()
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git + ["add", "-f", "skills/synced/b/SKILL.md"], check=True, capture_output=True)
        subprocess.run(git + ["commit", "-q", "-m", "track it"], check=True, capture_output=True)
        errors, _ = csf.check(self.root, TODAY)
        self.assertTrue(any("skills/synced/b/SKILL.md: names old-1" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
