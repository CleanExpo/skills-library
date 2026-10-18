"""A report the runner refuses is kept, and the [lane] line says where (18/10/2026).

CCW-CRM #326 (ccw-erp-1018b) and #325 (ccw-1018f): codex wrote verdict=FAIL with zero
blocking_findings, the runner refused it and fell through to minimax, and minimax's report
overwrote codex's in the worktree. Nobody could read why codex wrote FAIL.
"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402

BASE, HEAD = "a" * 40, "b" * 40


class RejectedReportIsKeptTests(unittest.TestCase):
    def test_a_refused_report_survives_the_next_lane_and_its_path_is_printed(self):
        root = Path(tempfile.mkdtemp()).resolve()
        work = root / "work"
        work.mkdir()
        brief = root / "brief.md"
        brief.write_text("review")
        out = root / "ccw-1018f-review.json"
        rejected = json.dumps({"schema": 2, "base_sha": BASE, "head_sha": HEAD,
                               "reviewer_agent": "codex", "verdict": "FAIL",
                               "blocking_findings": [], "why": "the cause we need to read"})

        def codex(brief, workdir, out, base, head):
            (workdir / "reviewer-report.json").write_text(rejected)
            return runner.validate_report(workdir / "reviewer-report.json", base, head, "codex")

        def minimax(brief, workdir, out, base, head):
            (workdir / "reviewer-report.json").write_text('{"verdict": "something else"}')
            return False, "no valid report"

        old_lanes, old_argv = runner.LANES, sys.argv
        runner.LANES = [("codex", codex), ("minimax", minimax)]
        sys.argv = ["independent_review.py", "--brief", str(brief), "--base", BASE,
                    "--head", HEAD, "--repo", str(work), "--out", str(out)]
        printed = io.StringIO()
        try:
            with redirect_stdout(printed):
                rc = runner.main()
        finally:
            runner.LANES, sys.argv = old_lanes, old_argv
        self.assertEqual(rc, 2)
        kept = root / "ccw-1018f-review-rejected-codex.json"
        self.assertTrue(kept.is_file(), f"codex's refused report was not kept:\n{printed.getvalue()}")
        self.assertEqual(kept.read_text(), rejected, "the kept report is not byte-identical")
        codex_line = next(l for l in printed.getvalue().splitlines()
                          if l.startswith("[lane] codex unavailable"))
        self.assertIn(str(kept), codex_line)

    def test_a_kept_report_is_not_kept_again_under_a_lane_that_wrote_nothing(self):
        root = Path(tempfile.mkdtemp()).resolve()
        work = root / "work"
        work.mkdir()
        brief = root / "brief.md"
        brief.write_text("review")
        out = root / "review.json"
        report = work / "reviewer-report.json"

        def codex(brief, workdir, out, base, head):
            report.write_text(json.dumps({"reviewer_agent": "codex", "verdict": "FAIL"}))
            return False, "report written but rejected"

        def minimax(brief, workdir, out, base, head):
            # What _collect_minimax_report does to any report it finds; minimax wrote none.
            if report.is_file():
                d = json.loads(report.read_text())
                d["reviewer_agent"] = "minimax"
                report.write_text(json.dumps(d))
            return False, "no valid report"

        old_lanes, old_argv = runner.LANES, sys.argv
        runner.LANES = [("codex", codex), ("minimax", minimax)]
        sys.argv = ["independent_review.py", "--brief", str(brief), "--base", BASE,
                    "--head", HEAD, "--repo", str(work), "--out", str(out)]
        try:
            with redirect_stdout(io.StringIO()):
                runner.main()
        finally:
            runner.LANES, sys.argv = old_lanes, old_argv
        self.assertTrue((root / "review-rejected-codex.json").is_file())
        self.assertFalse((root / "review-rejected-minimax.json").exists(),
                         "codex's leftover was kept again as minimax's report")

    def test_a_report_identical_to_one_present_before_the_run_is_kept_for_its_lane(self):
        root = Path(tempfile.mkdtemp()).resolve()
        work = root / "work"
        work.mkdir()
        brief = root / "brief.md"
        brief.write_text("review")
        out = root / "review.json"
        report = work / "reviewer-report.json"
        same = json.dumps({"verdict": "FAIL", "blocking_findings": []})
        report.write_text(same)  # left over from an earlier run

        def codex(brief, workdir, out, base, head):
            report.write_text(same)
            return False, "report written but rejected"

        def minimax(brief, workdir, out, base, head):
            if report.is_file():
                d = json.loads(report.read_text())
                d["reviewer_agent"] = "minimax"
                report.write_text(json.dumps(d))
            return False, "no valid report"

        old_lanes, old_argv = runner.LANES, sys.argv
        runner.LANES = [("codex", codex), ("minimax", minimax)]
        sys.argv = ["independent_review.py", "--brief", str(brief), "--base", BASE,
                    "--head", HEAD, "--repo", str(work), "--out", str(out)]
        try:
            with redirect_stdout(io.StringIO()):
                runner.main()
        finally:
            runner.LANES, sys.argv = old_lanes, old_argv
        self.assertEqual((root / "review-rejected-codex.json").read_text(), same)
        self.assertEqual((root / "review-preexisting.json").read_text(), same)
        self.assertFalse((root / "review-rejected-minimax.json").exists())

    def test_a_dangling_symlink_at_the_kept_name_is_not_written_through(self):
        root = Path(tempfile.mkdtemp()).resolve()
        work = root / "work"
        work.mkdir()
        out = root / "review.json"
        (work / "reviewer-report.json").write_text("REJECTED")
        try:
            (root / "review-rejected-codex.json").symlink_to(root / "unrelated.json")
        except OSError:
            self.skipTest("this platform cannot create symlinks")
        kept = runner._keep_rejected("codex", work, out)
        self.assertFalse((root / "unrelated.json").exists())
        self.assertEqual(kept, [root / "review-rejected-codex-2.json"])
        self.assertEqual(kept[0].read_text(), "REJECTED")


if __name__ == "__main__":
    unittest.main()
