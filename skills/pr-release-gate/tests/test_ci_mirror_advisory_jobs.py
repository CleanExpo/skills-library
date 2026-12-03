"""A failing mirror job warns, not blocks, only when GitHub treats its check as advisory.

Founder ruling 02/12/2026 ("Follow GitHub's rule", narrowed by the lead): a failing mirror
job is WARN only when BOTH hold:
  1. its check name is absent from publication_policy (the one owner of the required set;
     a failed policy read blocks);
  2. its workflow carries `# pr-release-gate: advisory` in the BASE branch (origin/main)
     copy, never the PR head's copy, so a PR cannot exempt itself. The marker counts only in
     the block of comment and blank lines at the top of that file (UNI-3750).
Everything else that fails still blocks. A job whose name cannot be mapped blocks. So does a
report holding any row that is not on the allow-list of proven or deliberately skipped
work, and a job that needs the failing one and was not run. `verify` re-judges the report.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import pr_release_gate as gate  # noqa: E402

MARK = "# pr-release-gate: advisory\n"
SKETCH = ("name: Sketch E2E\non: pull_request\njobs:\n  sketch-e2e:\n"
          "    name: Sketch E2E (chromium)\n    runs-on: ubuntu-latest\n    steps:\n"
          "      - run: echo hi\n")
MATRIX = ("name: Sketch E2E\non: pull_request\njobs:\n  sketch-e2e:\n"
          "    name: Sketch E2E (${{ matrix.browser }})\n    runs-on: ubuntu-latest\n"
          "    strategy:\n      matrix:\n        browser: [chromium, webkit]\n    steps:\n"
          "      - run: echo hi\n")
QUALITY = ("name: PR Checks\non: pull_request\njobs:\n  quality:\n    name: Quality Checks\n"
           "    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n")
RECEIPT_ONLY = ([("nexus/release-receipt", None)], "fingerprint")
SKETCH_FAIL = [("sketch-e2e.yml", "sketch-e2e")]
_STEPS = "    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"
DEPENDENTS = (SKETCH + "  publish:\n    needs: sketch-e2e\n    if: failure()\n" + _STEPS
              + "  announce:\n    needs: [publish]\n" + _STEPS + "  docs:\n" + _STEPS)
# Row statuses that mean something was not proven, an unknown and a missing one included.
UNPROVEN = ("UNAVAILABLE-host", "CRASH", "REFUSED-DISK", "SKIP-trigger", "SOMETHING-NEW", "", None)
# What a plain mirror PASS may hold besides PASS itself.
TOLERATED = ("SKIP-filter", "SKIP-setup", "SKIP-exempt", "SKIP-test-gap", "WARN-runtime")


def _row(status, workflow: str = "pr-checks.yml", job: str = "quality") -> dict:
    return {"workflow": workflow, "job": job, "step": "Run", "status": status,
            "detail": "", "seconds": 0.0}


def _git(d, *a):
    subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                   check=True, capture_output=True)


def _report(head, failing: list[tuple[str, str]], extra: tuple | list = ()) -> dict:
    results = [{"workflow": "pr-checks.yml", "job": "lint", "step": "Lint", "status": "PASS",
                "detail": "", "seconds": 1.0}]
    for wf, job in failing:
        results.append({"workflow": wf, "job": job, "step": "Run",
                        "status": "FAIL", "detail": "exit 1 (full output: /tmp/x.log)", "seconds": 2.0})
    return {"head_sha": head, "verdict": "FAIL", "results": results + list(extra)}


class AdvisoryMirrorJobTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._state = gate.STATE_DIR
        gate.STATE_DIR = Path(self._tmp.name) / "state"
        self.addCleanup(setattr, gate, "STATE_DIR", self._state)
        self._saved = (gate.publication_policy, gate.fetch_origin_main, gate.CI_MIRROR)
        self.addCleanup(lambda: setattr(gate, "publication_policy", self._saved[0]))
        self.addCleanup(lambda: setattr(gate, "fetch_origin_main", self._saved[1]))
        self.addCleanup(lambda: setattr(gate, "CI_MIRROR", self._saved[2]))
        gate.publication_policy = lambda root, repo: RECEIPT_ONLY
        gate.fetch_origin_main = lambda root: gate.run_git("rev-parse", "refs/remotes/origin/main", cwd=root)

    def repo(self, base_sketch: str, head_sketch: str, base_quality: str = QUALITY) -> tuple[Path, str]:
        d = Path(tempfile.mkdtemp(prefix="repo-", dir=self._tmp.name))
        subprocess.run(["git", "init", "-q", "-b", "main", str(d)], check=True)
        (d / ".github" / "workflows").mkdir(parents=True)
        (d / ".github" / "workflows" / "sketch-e2e.yml").write_text(base_sketch, encoding="utf-8")
        (d / ".github" / "workflows" / "pr-checks.yml").write_text(base_quality)
        _git(d, "remote", "add", "origin", "https://github.com/CleanExpo/RestoreAssist.git")
        _git(d, "add", ".")
        _git(d, "commit", "-qm", "base")
        _git(d, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(d, "checkout", "-qb", "feat/x")
        (d / ".github" / "workflows" / "sketch-e2e.yml").write_text(head_sketch, encoding="utf-8")
        (d / "a.txt").write_text("1")
        _git(d, "add", ".")
        _git(d, "commit", "-qm", "change")
        head = gate.run_git("rev-parse", "HEAD", cwd=d)
        return d, head

    def run_mirror(self, d: Path, head: str, failing: list[tuple[str, str]], extra: tuple | list = ()):
        fake = Path(self._tmp.name) / "fake_mirror.py"
        fake.write_text("import json, sys\n"
                        "out = sys.argv[sys.argv.index('--json') + 1]\n"
                        f"json.dump({_report(head, failing, extra)!r}, open(out, 'w'))\n"
                        "sys.exit(1)\n")
        gate.CI_MIRROR = fake
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            result = gate.run_ci_mirror(d, head)
        return result, err.getvalue()

    def test_a_marked_advisory_job_warns_and_does_not_block(self):
        d, head = self.repo(MARK + SKETCH, MARK + SKETCH)
        result, err = self.run_mirror(d, head, [("sketch-e2e.yml", "sketch-e2e")])
        self.assertEqual(result["verdict"], "PASS-ADVISORY-WARN")
        self.assertEqual(result["advisory_failures"], [["sketch-e2e.yml", "sketch-e2e"]])
        self.assertIn("WARN", err)
        self.assertIn("/tmp/x.log", err)

    def test_an_unmarked_non_required_job_still_blocks(self):
        d, head = self.repo(MARK + SKETCH, MARK + SKETCH)
        with self.assertRaises(ValueError) as caught:
            self.run_mirror(d, head, [("pr-checks.yml", "quality")])
        self.assertIn("FAILED", str(caught.exception))

    def test_a_marker_present_only_on_the_pr_head_does_not_count(self):
        d, head = self.repo(SKETCH, MARK + SKETCH)
        with self.assertRaises(ValueError) as caught:
            self.run_mirror(d, head, [("sketch-e2e.yml", "sketch-e2e")])
        self.assertIn("FAILED", str(caught.exception))

    def test_a_policy_read_failure_blocks(self):
        d, head = self.repo(MARK + SKETCH, MARK + SKETCH)

        def broken(root, repo):
            raise ValueError("could not read GitHub")
        gate.publication_policy = broken
        with self.assertRaises(ValueError) as caught:
            self.run_mirror(d, head, [("sketch-e2e.yml", "sketch-e2e")])
        self.assertIn("FAILED", str(caught.exception))

    def test_a_marked_job_that_is_required_by_policy_blocks(self):
        d, head = self.repo(MARK + SKETCH, MARK + SKETCH)
        gate.publication_policy = lambda root, repo: ([("Sketch E2E (chromium)", None)], "f")
        with self.assertRaises(ValueError):
            self.run_mirror(d, head, [("sketch-e2e.yml", "sketch-e2e")])

    def test_a_job_relocated_into_the_marked_workflow_on_the_head_only_blocks(self):
        moved = MARK + SKETCH + ("  quality:\n    name: Quality Checks\n    runs-on: ubuntu-latest\n"
                                 "    steps:\n      - run: echo hi\n")
        d, head = self.repo(MARK + SKETCH, moved)
        with self.assertRaises(ValueError) as caught:
            self.run_mirror(d, head, [("sketch-e2e.yml", "quality")])
        self.assertIn("FAILED", str(caught.exception))

    def test_a_job_renamed_on_the_head_to_dodge_the_policy_blocks(self):
        renamed = MARK + SKETCH.replace("Sketch E2E (chromium)", "Quality Checks")
        d, head = self.repo(MARK + SKETCH, renamed)
        gate.publication_policy = lambda root, repo: ([("Quality Checks", None)], "f")
        with self.assertRaises(ValueError):
            self.run_mirror(d, head, [("sketch-e2e.yml", "sketch-e2e")])

    def test_a_failure_in_a_marked_and_an_unmarked_job_blocks(self):
        d, head = self.repo(MARK + SKETCH, MARK + SKETCH)
        with self.assertRaises(ValueError):
            self.run_mirror(d, head, [("sketch-e2e.yml", "sketch-e2e"), ("pr-checks.yml", "quality")])

    def test_matrix_names_are_expanded_and_any_required_expansion_blocks(self):
        d, head = self.repo(MARK + MATRIX, MARK + MATRIX)
        result, _ = self.run_mirror(d, head, [("sketch-e2e.yml", "sketch-e2e")])
        self.assertEqual(result["verdict"], "PASS-ADVISORY-WARN")

    def test_one_required_matrix_expansion_blocks(self):
        d, head = self.repo(MARK + MATRIX, MARK + MATRIX)
        gate.publication_policy = lambda root, repo: ([("Sketch E2E (webkit)", None)], "f")
        with self.assertRaises(ValueError):
            self.run_mirror(d, head, [("sketch-e2e.yml", "sketch-e2e")])

    def test_a_name_that_cannot_be_mapped_blocks(self):
        odd = SKETCH.replace("Sketch E2E (chromium)", "Sketch ${{ inputs.x }}")
        d, head = self.repo(MARK + odd, MARK + odd)
        with self.assertRaises(ValueError):
            self.run_mirror(d, head, [("sketch-e2e.yml", "sketch-e2e")])

    def test_verify_accepts_an_advisory_report_only_when_the_receipt_lists_exactly_its_failures(self):
        head = "1" * 40
        report = Path(self._tmp.name) / "r.json"
        report.write_text(json.dumps(_report(head, [("sketch-e2e.yml", "sketch-e2e")])))
        sha = hashlib.sha256(report.read_bytes()).hexdigest()
        ok = {"ci_mirror": {"report_path": str(report), "report_sha256": sha,
                            "verdict": "PASS-ADVISORY-WARN", "advisory_rule": 2,
                            "advisory_failures": [["sketch-e2e.yml", "sketch-e2e"]]}}
        gate.check_ci_mirror(ok, head)
        for bad in ({"report_path": str(report), "report_sha256": sha, "verdict": "PASS"},
                    {"report_path": str(report), "report_sha256": sha, "verdict": "PASS-ADVISORY-WARN",
                     "advisory_rule": 2, "advisory_failures": []},
                    {"report_path": str(report), "report_sha256": sha, "verdict": "PASS-ADVISORY-WARN",
                     "advisory_rule": 2, "advisory_failures": [["pr-checks.yml", "quality"]]}):
            with self.assertRaises(ValueError):
                gate.check_ci_mirror({"ci_mirror": bad}, head)

    def stored(self, report: dict, **fields) -> dict:
        """A receipt's mirror entry for `report`, listing the sketch job as the advisory failure."""
        fd, name = tempfile.mkstemp(suffix=".json", dir=self._tmp.name)
        os.close(fd)
        path = Path(name)
        path.write_text(json.dumps(report))
        return {"report_path": name, "report_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "verdict": "PASS-ADVISORY-WARN", "advisory_rule": 2,
                "advisory_failures": [list(f) for f in SKETCH_FAIL], **fields}

    def assert_blocks(self, d: Path, head: str, extra: tuple | list = ()):
        with self.assertRaises(ValueError) as caught:
            self.run_mirror(d, head, SKETCH_FAIL, extra)
        self.assertIn("FAILED", str(caught.exception))

    def test_a_row_that_proves_nothing_blocks_the_advisory_pass_at_issue(self):
        d, head = self.repo(MARK + SKETCH, MARK + SKETCH)
        for status in UNPROVEN:
            with self.subTest(status=status):
                self.assert_blocks(d, head, [_row(status)])

    def test_rows_a_plain_pass_tolerates_still_warn_and_verify(self):
        d, head = self.repo(MARK + SKETCH, MARK + SKETCH)
        for status in TOLERATED:
            with self.subTest(status=status):
                result, _ = self.run_mirror(d, head, SKETCH_FAIL, [_row(status)])
                self.assertEqual(result["verdict"], "PASS-ADVISORY-WARN")
                gate.check_ci_mirror({"ci_mirror": result}, head)
                # The mirror itself calls a run of these a PASS.
                self.assertEqual(mirror.mirror_verdict([_row("PASS"), _row(status)]), "PASS")

    def test_verify_refuses_a_stored_advisory_report_with_a_row_that_proves_nothing(self):
        head = "1" * 40
        for status in UNPROVEN:
            entry = self.stored(_report(head, SKETCH_FAIL, [_row(status)]))
            with self.subTest(status=status), self.assertRaises(ValueError):
                gate.check_ci_mirror({"ci_mirror": entry}, head)

    def test_verify_refuses_a_stored_advisory_report_where_nothing_else_passed(self):
        head = "1" * 40
        report = _report(head, SKETCH_FAIL)
        report["results"] = [r for r in report["results"] if r["status"] == "FAIL"]
        with self.assertRaises(ValueError):
            gate.check_ci_mirror({"ci_mirror": self.stored(report)}, head)

    def test_verify_re_judges_an_advisory_result_on_the_run_merged_with_main(self):
        head, merged = "1" * 40, "2" * 40
        branch = self.stored(_report(head, SKETCH_FAIL))
        good = self.stored(_report(merged, SKETCH_FAIL), merged_commit=merged)
        gate.check_ci_mirror({"ci_mirror": branch, "merged_with_main": good}, head)
        bad = self.stored(_report(merged, SKETCH_FAIL, [_row("UNAVAILABLE-host")]), merged_commit=merged)
        with self.assertRaises(ValueError):
            gate.check_ci_mirror({"ci_mirror": branch, "merged_with_main": bad}, head)

    def test_verify_refuses_an_advisory_result_judged_under_an_older_rule(self):
        head = "1" * 40
        entry = self.stored(_report(head, SKETCH_FAIL))
        gate.check_ci_mirror({"ci_mirror": entry}, head)
        del entry["advisory_rule"]
        with self.assertRaises(ValueError):
            gate.check_ci_mirror({"ci_mirror": entry}, head)

    def test_a_marker_outside_the_top_comment_block_does_not_count(self):
        in_script = SKETCH.replace("      - run: echo hi\n",
                                   "      - run: |\n          " + MARK + "          echo hi\n")
        cases = {
            "a shell comment in a run block": in_script,
            "a comment after the first content line": SKETCH + MARK,
            "text of a quoted value": 'description: "a\n' + MARK + 'b"\n' + SKETCH,
            "behind a line break only YAML sees": "# x description: |\n  " + MARK + SKETCH,
            # U+00A0 is white space to Python and content to YAML: on the first line, and later.
            "under a key that starts with a no-break space": " #k: |\n  " + MARK + SKETCH,
            "the same below a comment": "# top\n #k: |\n  " + MARK + SKETCH,
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.assertIn("sketch-e2e", yaml.safe_load(text)["jobs"])  # a readable workflow
                self.assert_blocks(*self.repo(text, text))

    def test_a_marker_anywhere_in_the_top_comment_block_counts(self):
        for text in (MARK + SKETCH, "# Sketch harness.\n\n" + MARK + "# more\n\n" + SKETCH):
            with self.subTest(text=text[:20]):
                d, head = self.repo(text, text)
                result, _ = self.run_mirror(d, head, SKETCH_FAIL)
                self.assertEqual(result["verdict"], "PASS-ADVISORY-WARN")

    def test_a_job_that_needs_the_failing_job_and_was_not_run_blocks(self):
        d, head = self.repo(MARK + DEPENDENTS, MARK + DEPENDENTS)
        for job in ("publish", "announce"):  # directly, and through another job
            with self.subTest(job=job):
                self.assert_blocks(d, head, [_row("SKIP-filter", "sketch-e2e.yml", job)])

    def test_a_dependent_that_ran_and_an_unrelated_skip_still_warn(self):
        d, head = self.repo(MARK + DEPENDENTS, MARK + DEPENDENTS)
        result, _ = self.run_mirror(d, head, SKETCH_FAIL,
                                    [_row("PASS", "sketch-e2e.yml", "publish"),
                                     _row("SKIP-filter", "sketch-e2e.yml", "docs")])
        self.assertEqual(result["verdict"], "PASS-ADVISORY-WARN")


if __name__ == "__main__":
    unittest.main()
