"""An upload whose only input comes from a declared test-gap step inherits that gap (07/11/2026).

UNI-3289 `issue` on c8ef4715 from the PC WSL host: CI_MIRROR_FAIL, one failure,
`ci.yml :: web :: Upload coverage summary` - "no files found for
['apps/web/coverage/coverage-summary.json']". The step that writes that file,
`web :: Test with coverage`, is a declared test gap on that host, so the file can never exist
there. The exemption file already carried a hand entry for the identical case
(`spine :: Upload test-evidence report`). A second hand entry would patch an instance of a
repeated kind, so the rule lives here instead: the upload inherits its parent's test-gap mark,
with a reason naming the parent. An upload with missing files and no such parent still fails.

Grill 18 round 6 (08/11/2026): the parent is no longer worked out from the gap step's run line.
Five review rounds found a new run-line spelling each time (a comment, an echo, a cd, a symlink,
npm --prefix). Each test-gap entry now DECLARES what the skipped step writes, in an `outputs` list
of workspace-relative paths, and only those paths excuse an upload.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

GAP_REASON = "declared gap on this host (test fixture)"
EXEMPT_DIR = Path(__file__).resolve().parents[1] / "ci-mirror-exempt"
COV = "apps/web/coverage/coverage-summary.json"


def upload(name, path):
    return {"name": name, "uses": "actions/upload-artifact@v4",
            "with": {"name": "evidence", "path": path, "if-no-files-found": "error"}}


class UploadInheritsTestGapTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="upload-gap-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        store = Path(tempfile.mkdtemp(prefix="upload-gap-store-"))
        self.addCleanup(shutil.rmtree, store, True)
        self.ctx = SimpleNamespace(artifact_store=store, sub=lambda v: v,
                                   condition=lambda c: True, job_failed=False)

    def run_job(self, job, gaps):
        """gaps: {step name: outputs list, or None for an entry with no `outputs` key}."""
        exempts = []
        for step, outputs in gaps.items():
            e = {"workflow": "ci.yml", "job": "j", "step": step, "reason": GAP_REASON,
                 "test_gap": True}
            if outputs is not None:
                e["outputs"] = outputs
            exempts.append(e)
        results = []
        record = lambda name, status, detail="", secs=0.0: results.append((name, status, detail))
        mirror.run_steps("ci.yml", {}, "j", job, self.root, self.ctx, exempts, {}, {}, 60, record)
        return results

    def statuses(self, results):
        return [s for _, s, _ in results]

    def web_job(self, path=COV, run="pnpm run test --coverage"):
        (self.root / "apps/web").mkdir(parents=True, exist_ok=True)
        return {"defaults": {"run": {"working-directory": "apps/web"}},
                "steps": [{"name": "Test with coverage", "run": run},
                          upload("Upload coverage summary", path)]}

    def test_coverage_upload_under_a_declared_output_folder_is_a_test_gap(self):
        """The UNI-3289 shape: the entry declares apps/web/coverage, the upload is inside it."""
        results = self.run_job(self.web_job(), {"Test with coverage": ["apps/web/coverage"]})
        self.assertEqual(self.statuses(results), ["SKIP-test-gap", "SKIP-test-gap"], results)
        self.assertIn("Test with coverage", results[1][2])

    def test_report_equal_to_a_declared_output_file_is_a_test_gap(self):
        """The spine shape the hand entry covered."""
        (self.root / "packages/spine/packages/spine").mkdir(parents=True)
        report = "packages/spine/packages/spine/vitest-report.json"
        job = {"steps": [{"name": "Test", "working-directory": "packages/spine/packages/spine",
                          "run": "npm test -- --reporter=json --outputFile=vitest-report.json"},
                         upload("Upload test-evidence report", report)]}
        results = self.run_job(job, {"Test": [report]})
        self.assertEqual(self.statuses(results), ["SKIP-test-gap", "SKIP-test-gap"], results)
        self.assertIn("'Test'", results[1][2])

    def test_a_gap_entry_without_outputs_excuses_nothing(self):
        """Round 6 design: the run line is never read. A runner flag declares nothing."""
        for run in ("pnpm run test --coverage", "npx vitest --outputFile=coverage/coverage-summary.json"):
            with self.subTest(run=run):
                results = self.run_job(self.web_job(run=run), {"Test with coverage": None})
                self.assertEqual(self.statuses(results), ["SKIP-test-gap", "FAIL"], results)

    def test_the_run_line_does_not_matter_once_outputs_are_declared(self):
        """Any spelling, a cd included: the declared path decides, not the command text."""
        results = self.run_job(self.web_job(run="cd pkg && npm --prefix x echo anything"),
                               {"Test with coverage": ["apps/web/coverage"]})
        self.assertEqual(self.statuses(results), ["SKIP-test-gap", "SKIP-test-gap"], results)

    def test_missing_upload_with_no_earlier_test_gap_still_fails(self):
        (self.root / "apps/web").mkdir(parents=True)
        job = {"defaults": {"run": {"working-directory": "apps/web"}},
               "steps": [upload("Upload coverage summary", COV)]}
        results = self.run_job(job, {})
        self.assertEqual(self.statuses(results), ["FAIL"], results)
        self.assertIn("no files found", results[0][2])

    def test_paths_a_declared_output_does_not_cover_still_fail(self):
        cases = {
            "sibling folder": (["apps/web/coverage"], "apps/web/dist/app.js"),
            "name prefix, not a folder": (["apps/web/cov"], COV),
            "the folder above a declared file": (["apps/web/coverage/coverage-summary.json"],
                                                 "apps/web/coverage"),
            "a different file in the same folder": (["apps/web/coverage/a.json"], COV),
            "case differs": (["apps/web/Coverage"], COV),
            "wildcard upload": (["apps/web/coverage"], "apps/web/coverage/*.json"),
            "upload outside the workspace": (["apps/web/coverage"], "../apps/web/coverage/x.json"),
            "dot-dot back out of the folder": (["apps/web/coverage"], "apps/web/coverage/../dist/app.js"),
            # Review round 6 of 2c9e9f3a: the upload path was folded before the compare, so a
            # spelling that is not the declared path as written still inherited. Paths are now
            # compared as written: any `.`, `..`, empty or `\` segment gives no parent.
            "dot-dot into the declared folder": (["apps/web/coverage"],
                                                 "apps/web/dist/../coverage/coverage-summary.json"),
            "dot segment": (["apps/web/coverage"], "apps/web/./coverage/coverage-summary.json"),
            "leading dot segment": (["apps/web/coverage"], "./apps/web/coverage/coverage-summary.json"),
            "empty segment": (["apps/web/coverage"], "apps/web//coverage/coverage-summary.json"),
            "backslash separator": (["apps/web/coverage"], "apps\\web\\coverage\\coverage-summary.json"),
            "absolute path": (["apps/web/coverage"], "/apps/web/coverage/coverage-summary.json"),
        }
        for label, (outputs, path) in cases.items():
            with self.subTest(label):
                results = self.run_job(self.web_job(path=path), {"Test with coverage": outputs})
                self.assertEqual(self.statuses(results), ["SKIP-test-gap", "FAIL"], results)

    def test_the_upload_path_is_expanded_once(self):
        """Review of 5b79b600: the gap check expanded the upload path a second time, so
        env.A=${{ env.B }} found nothing on upload but matched the declared folder. GitHub
        expands once; the gap check must compare the path the upload searched for."""
        once = {"${{ env.A }}": "${{ env.B }}", "${{ env.B }}": COV}
        self.ctx.sub = lambda v: once.get(v, v)
        results = self.run_job(self.web_job(path="${{ env.A }}"),
                               {"Test with coverage": ["apps/web/coverage"]})
        self.assertEqual(self.statuses(results), ["SKIP-test-gap", "FAIL"], results)

    def test_every_path_of_an_upload_must_be_covered(self):
        job = self.web_job(path=f"{COV}\napps/web/dist/app.js")
        results = self.run_job(job, {"Test with coverage": ["apps/web/coverage"]})
        self.assertEqual(self.statuses(results), ["SKIP-test-gap", "FAIL"], results)

    def test_a_later_gap_step_is_no_parent(self):
        (self.root / "apps/web").mkdir(parents=True)
        job = {"steps": [upload("Upload coverage summary", COV),
                         {"name": "Test with coverage", "run": "pnpm run test --coverage"}]}
        results = self.run_job(job, {"Test with coverage": ["apps/web/coverage"]})
        self.assertEqual(self.statuses(results), ["FAIL", "SKIP-test-gap"], results)

    def test_a_symlink_on_the_upload_path_gives_no_parent(self):
        (self.root / "apps/web").mkdir(parents=True)
        try:
            os.symlink(self.root / "apps/web", self.root / "apps/web/coverage", target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks unavailable on this host: {exc}")
        results = self.run_job(self.web_job(path="apps/web/coverage/dist/app.js"),
                               {"Test with coverage": ["apps/web/coverage"]})
        self.assertEqual(self.statuses(results), ["SKIP-test-gap", "FAIL"], results)

    def test_a_malformed_outputs_field_fails_the_gap_step(self):
        """A declaration the mirror cannot read exactly is refused, never read loosely."""
        bad = {
            "not a list": "apps/web/coverage",
            "empty list": [],
            "empty path": [""],
            "absolute": ["/apps/web/coverage"],
            "drive letter": ["C:/apps/web/coverage"],
            "dot-dot": ["apps/web/../web/coverage"],
            "dot segment": ["./apps/web/coverage"],
            "backslash": ["apps\\web\\coverage"],
            "wildcard": ["apps/web/coverage/*"],
            "expression": ["${{ env.OUT }}/coverage"],
            "trailing slash": ["apps/web/coverage/"],
            "not a string": [7],
            "workspace root": ["."],
        }
        for label, outputs in bad.items():
            with self.subTest(label):
                results = self.run_job(self.web_job(), {"Test with coverage": outputs})
                self.assertEqual(results[0][1], "FAIL", results)
                self.assertIn("outputs", results[0][2])

    def test_outputs_only_on_a_test_gap_entry(self):
        (self.root / "apps/web").mkdir(parents=True)
        job = {"steps": [{"name": "Build", "run": "pnpm build"}, upload("Upload", "apps/web/dist/a.js")]}
        exempts = [{"workflow": "ci.yml", "job": "j", "step": "Build", "reason": GAP_REASON,
                    "outputs": ["apps/web/dist"]}]
        results = []
        mirror.run_steps("ci.yml", {}, "j", job, self.root, self.ctx, exempts, {}, {}, 60,
                         lambda n, s, d="", t=0.0: results.append((n, s, d)))
        self.assertEqual(results[0][1], "FAIL", results)
        self.assertIn("outputs", results[0][2])

    def test_a_present_file_is_still_uploaded(self):
        (self.root / "apps/web/coverage").mkdir(parents=True)
        (self.root / COV).write_text("{}")
        results = self.run_job(self.web_job(), {"Test with coverage": ["apps/web/coverage"]})
        self.assertEqual(self.statuses(results), ["SKIP-test-gap", "PASS"], results)


class ExemptFilesDeclareOutputsTests(unittest.TestCase):
    def entries(self):
        for f in sorted(EXEMPT_DIR.glob("*.json")):
            for e in json.loads(f.read_text(encoding="utf-8"))["exempt"]:
                yield f.name, e

    def test_no_exemption_file_names_an_upload_step_the_rule_covers(self):
        """The rule replaces the hand entry; a second copy of the rule must not come back."""
        for name, e in self.entries():
            self.assertNotEqual(e.get("step"), "Upload test-evidence report", name)

    def test_every_outputs_field_in_the_shipped_files_is_valid(self):
        for name, e in self.entries():
            if "outputs" in e:
                with self.subTest(file=name, step=e.get("step")):
                    self.assertIsNone(mirror.outputs_problem(e))

    def test_unite_group_gap_steps_declare_what_their_uploads_need(self):
        """The two real uploads in CleanExpo/Unite-Group ci.yml (web line 172, spine line 681)."""
        got = {(e.get("job"), e.get("step")): e.get("outputs")
               for name, e in self.entries() if name == "CleanExpo__Unite-Group.json"}
        self.assertEqual(got[("web", "Test with coverage")], ["apps/web/coverage"])
        self.assertEqual(got[("spine", "Test")], ["packages/spine/packages/spine/vitest-report.json"])


if __name__ == "__main__":
    unittest.main()
