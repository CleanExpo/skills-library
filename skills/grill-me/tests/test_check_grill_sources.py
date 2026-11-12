import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "check_grill_sources.py"
FIX = HERE / "fixtures"


def run(path):
    r = subprocess.run([sys.executable, "-I", str(SCRIPT), str(path)], capture_output=True, text=True)
    return r.returncode, r.stdout


class GrillSources(unittest.TestCase):
    def test_planted_unsourced_recommendation_fails(self):
        code, out = run(FIX / "planted-no-source.md")
        self.assertEqual(code, 1)
        self.assertIn("Q1", out)
        self.assertNotIn("Q2", out)  # the WITHDRAWN block is not a failure

    def test_sourced_and_withdrawn_pass(self):
        self.assertEqual(run(FIX / "good-sourced.md")[0], 0)

    def test_source_without_date_fails(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.md"
            p.write_text("## Q1: x\n**My recommendation:** do it\nSource: https://example.com/a\n")
            self.assertEqual(run(p)[0], 1)

    def test_commit_source_with_date_passes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.md"
            p.write_text("## Q1: x\n**My recommendation:** do it\nSource: RestoreAssist commit ed199c294 (read 2026-11-12)\n")
            self.assertEqual(run(p)[0], 0)

    def test_bare_word_commit_without_id_fails(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.md"
            p.write_text("## Q1: x\n**My recommendation:** do it\nSource: an old commit (read 2026-11-12)\n")
            self.assertEqual(run(p)[0], 1)

    def test_no_recommendation_block_is_unknown_not_pass(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.md"
            p.write_text("# nothing here\n")
            self.assertEqual(run(p)[0], 2)


if __name__ == "__main__":
    unittest.main()
