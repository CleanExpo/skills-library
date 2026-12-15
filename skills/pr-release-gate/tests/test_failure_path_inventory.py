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

    def test_heading_match_ignores_case(self):
        # 20/11/2026: "## Failure-path inventory" over a full inventory was refused by
        # every lane at once, a whole round lost to capitalisation.
        self.assertIsNone(runner._inventory_problem(GOOD.replace("FAILURE-PATH INVENTORY", "## Failure-path inventory")))
        self.assertIsNone(runner._inventory_problem("x\nFailure-path inventory: not applicable - docs only\n"))

    def test_markdown_heading_ends_the_section_without_a_blank_line(self):
        # Otherwise the next section's body is counted as the inventory.
        brief = "FAILURE-PATH INVENTORY\n- one\n## Report contract\nx\ny\nz\n"
        self.assertIn("1 non-empty", runner._inventory_problem(brief))

    def test_refusal_names_the_exact_fix(self):
        self.assertIn("Fix: add a heading line", runner._inventory_problem("Review this.\n"))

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


class SweepChecksBriefFirstTests(unittest.TestCase):
    """discovery_sweep validates the brief ONCE, through independent_review's own check,
    before any lane starts (20/11/2026: four lanes each refused at start; zero reviews)."""

    def setUp(self):
        import contextlib
        import io
        import discovery_sweep as ds
        self.ds, self.io, self.ctx = ds, io, contextlib
        self.d = Path(tempfile.mkdtemp())
        repo = self.d / "repo"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
               "-c", "commit.gpgsign=false"]
        subprocess.run(git[:3] + ["init", "-q"], check=True)
        for n in ("a", "b"):
            (repo / n).write_text(n)
            subprocess.run(git + ["add", n], check=True)
            subprocess.run(git + ["commit", "-qm", n], check=True)
        self.repo = repo
        self.started = []
        self._orig = (ds.run_job, ds.ir.write_discovery_record)
        ds.run_job = lambda job, *a, **k: self.started.append(job["id"]) or {
            "job": job["id"], "lane": job["lane"], "status": "unavailable", "reason": "test"}
        ds.ir.write_discovery_record = lambda *a, **k: self.d / "record.json"

    def tearDown(self):
        self.ds.run_job, self.ds.ir.write_discovery_record = self._orig

    def _sweep(self, text):
        brief = self.d / "brief.md"
        brief.write_text(text)
        buf = self.io.StringIO()
        with self.ctx.redirect_stdout(buf):
            code = self.ds.main(["--brief", str(brief), "--base", "HEAD~1", "--head", "HEAD",
                                 "--repo", str(self.repo), "--out-dir", str(self.d / "out"),
                                 "--lane", self.ds.ir.LANES[0][0],
                                 "--skip-tests", "test fixture: the test step has its own suite (test_review_tests_first)"])
        return code, buf.getvalue()

    def test_bad_brief_exits_3_with_the_fix_and_starts_no_lane(self):
        code, out = self._sweep("Review this.\n## Failure paths\n- a\n- b\n- c\n")
        self.assertEqual(code, 3, out)
        self.assertEqual(self.started, [], "a lane was started on a brief every lane refuses")
        self.assertIn("Fix: add a heading line", out)
        self.assertFalse((self.d / "out").exists(), "the refused sweep created its out dir")

    def test_good_brief_reaches_the_lanes(self):
        self._sweep(GOOD)
        self.assertEqual(self.started, [self.ds.ir.LANES[0][0]])


if __name__ == "__main__":
    unittest.main()
