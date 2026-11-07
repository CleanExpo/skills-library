"""An upload whose only input comes from a declared test-gap step inherits that gap (07/11/2026).

UNI-3289 `issue` on c8ef4715 from the PC WSL host: CI_MIRROR_FAIL, one failure,
`ci.yml :: web :: Upload coverage summary` - "no files found for
['apps/web/coverage/coverage-summary.json']". The step that writes that file,
`web :: Test with coverage`, is a declared test gap on that host, so the file can never exist
there. The exemption file already carried a hand entry for the identical case
(`spine :: Upload test-evidence report`). A second hand entry would patch an instance of a
repeated kind, so the rule lives here instead: the upload inherits its parent's test-gap mark,
with a reason naming the parent. An upload with missing files and no such parent still fails.
"""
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

    def run_job(self, job, gap_steps):
        exempts = [{"workflow": "ci.yml", "job": "j", "step": s, "reason": GAP_REASON,
                    "test_gap": True} for s in gap_steps]
        results = []
        record = lambda name, status, detail="", secs=0.0: results.append((name, status, detail))
        mirror.run_steps("ci.yml", {}, "j", job, self.root, self.ctx, exempts, {}, {}, 60, record)
        return results

    def test_coverage_upload_after_a_test_gap_coverage_step_is_a_test_gap(self):
        """The UNI-3289 shape: job working directory apps/web, coverage written under it."""
        (self.root / "apps/web").mkdir(parents=True)
        job = {"defaults": {"run": {"working-directory": "apps/web"}},
               "steps": [{"name": "Test with coverage", "run": "pnpm run test --coverage"},
                         upload("Upload coverage summary", "apps/web/coverage/coverage-summary.json")]}
        results = self.run_job(job, ["Test with coverage"])
        self.assertEqual([s for _, s, _ in results], ["SKIP-test-gap", "SKIP-test-gap"], results)
        self.assertIn("Test with coverage", results[1][2])

    def test_report_named_by_a_test_gap_step_is_a_test_gap(self):
        """The spine shape the hand entry covered: the gap step's run line names the file."""
        (self.root / "packages/spine/packages/spine").mkdir(parents=True)
        job = {"steps": [{"name": "Test", "working-directory": "packages/spine/packages/spine",
                          "run": "npm test -- --reporter=json --outputFile=vitest-report.json"},
                         upload("Upload test-evidence report",
                                "packages/spine/packages/spine/vitest-report.json")]}
        results = self.run_job(job, ["Test"])
        self.assertEqual([s for _, s, _ in results], ["SKIP-test-gap", "SKIP-test-gap"], results)
        self.assertIn("'Test'", results[1][2])

    def test_missing_upload_with_no_earlier_test_gap_still_fails(self):
        (self.root / "apps/web").mkdir(parents=True)
        job = {"defaults": {"run": {"working-directory": "apps/web"}},
               "steps": [upload("Upload coverage summary", "apps/web/coverage/coverage-summary.json")]}
        results = self.run_job(job, [])
        self.assertEqual([s for _, s, _ in results], ["FAIL"], results)
        self.assertIn("no files found", results[0][2])

    def test_an_unrelated_test_gap_does_not_excuse_a_missing_upload(self):
        """A gap step at the workspace root that does not name the file is no parent."""
        job = {"steps": [{"name": "Lint", "run": "pnpm lint"},
                         upload("Upload coverage summary", "apps/web/coverage/coverage-summary.json")]}
        results = self.run_job(job, ["Lint"])
        self.assertEqual([s for _, s, _ in results], ["SKIP-test-gap", "FAIL"], results)

    def test_review_shapes_a_gap_must_not_excuse(self):
        """Review of cd4450a2: each was excused when one condition alone was enough."""
        (self.root / "packages/a").mkdir(parents=True)
        (self.root / "apps/web").mkdir(parents=True)
        cases = {
            "basename named by a step in another package": {
                "steps": [{"name": "Test A", "working-directory": "packages/a",
                           "run": "vitest --outputFile=vitest-report.json"},
                          upload("Upload B", "packages/b/vitest-report.json")]},
            "any file in a shared directory": {
                "defaults": {"run": {"working-directory": "apps/web"}},
                "steps": [{"name": "Test A", "run": "pnpm run test --coverage"},
                          upload("Upload B", "apps/web/dist/app.js")]},
            "wildcard in a shared directory": {
                "defaults": {"run": {"working-directory": "apps/web"}},
                "steps": [{"name": "Test A", "run": "pnpm run build && pnpm test dist"},
                          upload("Upload B", "apps/web/dist/*")]},
        }
        for label, job in cases.items():
            with self.subTest(label):
                results = self.run_job(job, ["Test A"])
                self.assertEqual([s for _, s, _ in results], ["SKIP-test-gap", "FAIL"], results)

    def test_round3_shapes_a_mention_must_not_excuse(self):
        """Review of 7f1da655: a file named in a comment, an echo, or by an incidental word was
        excused. Only a test runner's declared output flag makes a parent now."""
        (self.root / "apps/web").mkdir(parents=True)
        web = {"run": {"working-directory": "apps/web"}}
        cov = "apps/web/coverage/coverage-summary.json"
        cases = {
            "comment names coverage": (web, "pnpm lint # coverage report is produced by the build step", cov),
            "echo names coverage": (web, "echo coverage", cov),
            "echo of the flag": (web, "echo --coverage", cov),
            "quoted words": (web, 'echo "skipping coverage locally"', cov),
            "top folder named by a filter": ({"run": {"working-directory": "apps"}},
                                             "pnpm --filter web test", "apps/web/dist/app.js"),
            "top folder named by the word test": (web, "pnpm test", "apps/web/test/results.xml"),
            "outputFile on a non-runner": (web, "cat --outputFile=r.json", "apps/web/r.json"),
        }
        for label, (defaults, run, path) in cases.items():
            with self.subTest(label):
                job = {"defaults": defaults,
                       "steps": [{"name": "Test A", "run": run}, upload("Upload B", path)]}
                results = self.run_job(job, ["Test A"])
                self.assertEqual([s for _, s, _ in results], ["SKIP-test-gap", "FAIL"], results)

    def test_round4_an_unknowable_folder_gives_no_parent(self):
        """Review of a7ea0f3b: a cd joined the coverage folder to every folder the step passed
        through, and a coverage symlink made the folder reach the whole package."""
        import os
        (self.root / "apps/web/pkg").mkdir(parents=True)
        web = {"run": {"working-directory": "apps/web"}}
        cases = {
            "cd before the runner": ("cd pkg && pnpm test --coverage", "apps/web/coverage/coverage-summary.json"),
            "cd after the runner": ("pnpm test --coverage\ncd pkg", "apps/web/pkg/coverage/coverage-summary.json"),
            "pushd": ("pushd pkg; pnpm test --coverage", "apps/web/coverage/coverage-summary.json"),
        }
        for label, (run, path) in cases.items():
            with self.subTest(label):
                job = {"defaults": web, "steps": [{"name": "Test A", "run": run}, upload("Upload B", path)]}
                results = self.run_job(job, ["Test A"])
                self.assertEqual([s for _, s, _ in results], ["SKIP-test-gap", "FAIL"], results)
        try:
            os.symlink(self.root / "apps/web", self.root / "apps/web/coverage", target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks unavailable on this host: {exc}")
        job = {"defaults": web, "steps": [{"name": "Test A", "run": "pnpm test --coverage"},
                                          upload("Upload B", "apps/web/dist/app.js")]}
        results = self.run_job(job, ["Test A"])
        self.assertEqual([s for _, s, _ in results], ["SKIP-test-gap", "FAIL"], results)

    def test_declared_outputs_reads_only_runner_flags(self):
        self.assertEqual(mirror.declared_outputs("pnpm run test --coverage"), [("coverage", True)])
        self.assertEqual(mirror.declared_outputs("CI=1 npx vitest --outputFile r.json"), [("r.json", False)])
        self.assertEqual(mirror.declared_outputs(
            "npm test -- --reporter=default --reporter=json --outputFile=vitest-report.json"),
            [("vitest-report.json", False)])
        self.assertEqual(mirror.declared_outputs("pnpm lint # --coverage"), [])
        # review of db611864: anything outside the runner-shape allow-list declares nothing
        for run in ("npm --prefix pkg test -- --outputFile=r.json", "pnpm --dir pkg test --coverage",
                    "pnpm --filter web test --coverage", "npx vitest --outputFile r.json && echo done",
                    "cd pkg && pnpm test --coverage", "pnpm test --coverage\ncd pkg"):
            with self.subTest(run=run):
                self.assertEqual(mirror.declared_outputs(run), [])

    def test_a_present_file_is_still_uploaded(self):
        (self.root / "apps/web/coverage").mkdir(parents=True)
        (self.root / "apps/web/coverage/coverage-summary.json").write_text("{}")
        job = {"defaults": {"run": {"working-directory": "apps/web"}},
               "steps": [{"name": "Test with coverage", "run": "pnpm run test --coverage"},
                         upload("Upload coverage summary", "apps/web/coverage/coverage-summary.json")]}
        results = self.run_job(job, ["Test with coverage"])
        self.assertEqual([s for _, s, _ in results], ["SKIP-test-gap", "PASS"], results)


class SpineHandEntryRetiredTests(unittest.TestCase):
    def test_no_exemption_file_names_an_upload_step_the_rule_covers(self):
        """The rule replaces the hand entry; a second copy of the rule must not come back."""
        root = Path(__file__).resolve().parents[1] / "ci-mirror-exempt"
        import json
        for f in sorted(root.glob("*.json")):
            for e in json.loads(f.read_text(encoding="utf-8"))["exempt"]:
                self.assertNotEqual(e.get("step"), "Upload test-evidence report", f.name)


if __name__ == "__main__":
    unittest.main()
