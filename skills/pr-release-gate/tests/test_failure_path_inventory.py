"""A review brief must carry a FAILURE-PATH INVENTORY before any lane runs (12/11/2026).

Review rounds kept finding new variants of an already-fixed defect: another exit path, timing
race, or reader/writer of the same data. The builder now lists them all up front and the
reviewer checks the list is complete. This is enforced here, not in a written note.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402

SCRIPT = SCRIPTS / "independent_review.py"
GOOD = """Review this.

FAILURE-PATH INVENTORY
- exit: timeout kill leaves file half written -> test_timeout
- race: two writers to ledger -> test_two_writers
- reader: status page reads ledger -> test_status_reader

REPORT CONTRACT
Write the report.
"""


class InventoryProblemTests(unittest.TestCase):
    def test_missing_section_is_a_problem(self):
        self.assertIsNotNone(runner._inventory_problem("Review this.\nbase_sha: x\n"))

    def test_section_with_too_few_lines_is_a_problem(self):
        brief = "FAILURE-PATH INVENTORY\n- one\n- two\n\nREPORT CONTRACT\nmore\nmore\nmore\n"
        self.assertIn("2 non-empty", runner._inventory_problem(brief))

    def test_valid_section_passes(self):
        self.assertIsNone(runner._inventory_problem(GOOD))
        self.assertIsNone(runner._inventory_problem(GOOD.replace("FAILURE-PATH", "## FAILURE-PATH")))

    def test_heading_with_a_note_in_brackets_passes(self):
        # The 12/11 RA-8330 round-4 brief, the one that found four gaps in one round,
        # used this heading form; the first version of the check refused it.
        brief = GOOD.replace("FAILURE-PATH INVENTORY\n", "FAILURE-PATH INVENTORY (builder, head a7d2a445e)\n")
        self.assertIsNone(runner._inventory_problem(brief))
        self.assertIsNone(runner._inventory_problem(GOOD.replace("INVENTORY\n", "INVENTORY:\n")))

    def test_not_applicable_heading_without_reason_does_not_count_as_a_section(self):
        brief = "FAILURE-PATH INVENTORY: not applicable - \n- a\n- b\n- c\n"
        self.assertIsNotNone(runner._inventory_problem(brief))

    def test_heading_match_is_case_sensitive(self):
        self.assertIsNotNone(runner._inventory_problem(GOOD.replace("FAILURE-PATH INVENTORY", "Failure-path inventory")))

    def test_not_applicable_with_reason_passes(self):
        self.assertIsNone(runner._inventory_problem("x\nFAILURE-PATH INVENTORY: not applicable - docs only\n"))

    def test_not_applicable_with_empty_reason_is_a_problem(self):
        self.assertIsNotNone(runner._inventory_problem("x\nFAILURE-PATH INVENTORY: not applicable - \n"))
        self.assertIsNotNone(runner._inventory_problem("x\nFAILURE-PATH INVENTORY: not applicable -\n"))

    def test_section_runs_to_end_of_file(self):
        self.assertIsNone(runner._inventory_problem("FAILURE-PATH INVENTORY\na\nb\nc\n"))


class EndToEndTests(unittest.TestCase):
    def _run(self, brief_text: str):
        d = Path(tempfile.mkdtemp())
        brief, out = d / "brief.md", d / "report.json"
        brief.write_text(brief_text)
        r = subprocess.run([sys.executable, str(SCRIPT), "--brief", str(brief), "--base", "a" * 40,
                            "--head", "b" * 40, "--out", str(out), "--repo", str(d),
                            "--lane", "nonexistent-lane"], capture_output=True, text=True, timeout=60)
        return r, out

    def test_brief_without_inventory_exits_3_and_writes_nothing(self):
        r, out = self._run("Review this.\nbase_sha: x\n")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("FAILURE-PATH INVENTORY", r.stdout)
        self.assertFalse(out.exists())

    def test_brief_with_inventory_gets_past_the_check(self):
        r, _ = self._run(GOOD)
        self.assertNotIn("FAILURE-PATH INVENTORY", r.stdout)


if __name__ == "__main__":
    unittest.main()
