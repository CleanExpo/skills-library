"""Regression tests for the 2026-11-07 release-gate false-block repairs.

Each class is one reproduced defect: the fixture fails on the pre-repair
behaviour (asserted via the old helper, or by the status that used to fire)
and passes on the repaired code. Invariants kept here: a genuinely failing
applicable step still FAILs; a planted first-party secret still FAILs; SHA
and branch bases select the same applicable checks; zero selected steps is
not a PASS.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401


def tearDownModule():
    mirror.discard_scratch()


def _git(d, *a):
    subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", *a],
                   check=True, capture_output=True)


def _repo(workflows: dict, extra_files: dict | None = None, branch: str = "feat/x"):
    d = tempfile.mkdtemp()
    subprocess.run(["git", "init", "-q", "-b", "main", d], check=True)
    root = Path(d)
    (root / "tracked.txt").write_text("base\n")
    _git(d, "add", ".")
    _git(d, "commit", "-qm", "base")
    _git(d, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(d, "checkout", "-qb", branch)
    wf = root / ".github" / "workflows"
    wf.mkdir(parents=True)
    for name, body in workflows.items():
        (wf / name).write_text(body)
    for rel, text in (extra_files or {}).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(d, "add", ".")
    _git(d, "commit", "-qm", "change")
    head = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()
    base = subprocess.run(["git", "-C", d, "merge-base", "main", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()
    return root, head, base


def _run(root: Path, head: str, base: str = "main") -> dict:
    out = root / "report.json"
    code = mirror._mirror(SimpleNamespace(base=base, only=None), root, head, out)
    report = json.loads(out.read_text())
    report["exit"] = code
    return report


class NeedsConditionTests(unittest.TestCase):
    """B1: GitHub `needs.*` / job `if:` must be honoured, not fail-open to True.

    CARSI agent-pr-checks jobs are gated on
    `needs.detect-agent-pr.outputs.is_agent_pr == 'true'`. The old condition()
    left `needs.*` unresolved, eval failed, returned True, and the gated jobs
    ran (and failed) on every PR.
    """

    WF = """on:
  pull_request:
    branches: [main]
jobs:
  detect:
    runs-on: ubuntu-latest
    outputs:
      is_agent: ${{ steps.c.outputs.is_agent }}
    steps:
      - id: c
        name: Check if agent PR
        run: |
          if [[ "${{ github.head_ref }}" == feature/agent-* ]]; then
            echo "is_agent=true" >> "$GITHUB_OUTPUT"
          else
            echo "is_agent=false" >> "$GITHUB_OUTPUT"
          fi
  gated:
    needs: detect
    if: needs.detect.outputs.is_agent == 'true'
    runs-on: ubuntu-latest
    steps:
      - name: would fail if run
        run: exit 1
  also:
    needs: detect
    if: needs.detect.result == 'success' && needs.detect.outputs.is_agent != 'true'
    runs-on: ubuntu-latest
    steps:
      - name: ok
        run: "true"
"""

    def test_a_false_needs_output_skips_the_gated_job(self):
        root, head, _ = _repo({"agent.yml": self.WF})
        r = _run(root, head)
        gated = [x for x in r["results"] if x["job"] == "gated"]
        ok = [x for x in r["results"] if x["step"] == "ok"]
        self.assertEqual(gated[0]["status"], "SKIP-filter", gated)
        self.assertEqual(ok[0]["status"], "PASS", ok)
        self.assertEqual((r["verdict"], r["exit"]), ("PASS", 0))
        self.assertNotIn("FAIL", {x["status"] for x in r["results"]})

    def test_a_true_needs_output_still_runs_the_gated_job_and_can_fail(self):
        root, head, _ = _repo({"agent.yml": self.WF}, branch="feature/agent-1")
        r = _run(root, head)
        gated = [x for x in r["results"] if x["job"] == "gated"]
        self.assertIn("FAIL", {x["status"] for x in gated})
        self.assertEqual(r["verdict"], "FAIL")


class SecretScanScopeTests(unittest.TestCase):
    """B1 scan: grep -r must not search node_modules; a first-party hit still FAILs."""

    SCAN = r'''on: pull_request
jobs:
  security-scan:
    runs-on: ubuntu-latest
    steps:
      - name: Scan for Secrets
        run: |
          if grep -r "password\s*=\s*['\"]" --include="*.ts" .; then
            echo "Hardcoded password detected"
            exit 1
          fi
          echo "No secrets detected"
'''

    def test_node_modules_sample_password_does_not_fail_the_scan(self):
        root, head, _ = _repo(
            {"agent-pr-checks.yml": self.SCAN},
            extra_files={"src/ok.ts": "export const n = 1;\n"},
        )
        (root / ".gitignore").write_text("node_modules/\n")
        _git(str(root), "add", ".gitignore")
        _git(str(root), "commit", "-qm", "ignore")
        (root / "node_modules/@types/node").mkdir(parents=True)
        (root / "node_modules/@types/node/crypto.d.ts").write_text(
            "declare const password = 'not-from-this-repo';\n")
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()
        r = _run(root, head)
        scan = [x for x in r["results"] if x["step"] == "Scan for Secrets"]
        self.assertEqual(scan[0]["status"], "PASS", scan)
        self.assertEqual(r["verdict"], "PASS")

    def test_a_first_party_password_assignment_still_fails(self):
        root, head, _ = _repo(
            {"agent-pr-checks.yml": self.SCAN},
            extra_files={"src/leak.ts": 'export const password = "fixture-not-a-real-secret";\n'},
        )
        r = _run(root, head)
        scan = [x for x in r["results"] if x["step"] == "Scan for Secrets"]
        self.assertEqual(scan[0]["status"], "FAIL", scan)
        self.assertEqual(r["verdict"], "FAIL")

    def test_a_tracked_vendor_password_still_fails_the_scan(self):
        """P1: committed vendor/ must be scanned; --exclude-dir=vendor hid it."""
        root, head, _ = _repo(
            {"agent-pr-checks.yml": self.SCAN},
            extra_files={"vendor/secret.ts":
                         'export const password = "fixture-not-a-real-secret";\n'},
        )
        r = _run(root, head)
        scan = [x for x in r["results"] if x["step"] == "Scan for Secrets"]
        self.assertEqual(scan[0]["status"], "FAIL", scan)
        self.assertEqual(r["verdict"], "FAIL")

    def test_untracked_vendor_sample_password_does_not_fail_the_scan(self):
        """Untracked vendor/ is an installed tree; excluding it is still correct."""
        root, head, _ = _repo(
            {"agent-pr-checks.yml": self.SCAN},
            extra_files={"src/ok.ts": "export const n = 1;\n"},
        )
        (root / ".gitignore").write_text("vendor/\n")
        _git(str(root), "add", ".gitignore")
        _git(str(root), "commit", "-qm", "ignore")
        (root / "vendor").mkdir()
        (root / "vendor/secret.ts").write_text(
            "export const password = 'not-from-this-repo';\n")
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()
        r = _run(root, head)
        scan = [x for x in r["results"] if x["step"] == "Scan for Secrets"]
        self.assertEqual(scan[0]["status"], "PASS", scan)
        self.assertEqual(r["verdict"], "PASS")

    def test_wrapper_grep_still_detects_tracked_vendor_password(self):
        """Codex reproduction: unwrapped grep finds it; the wrapper must too."""
        root, _, _ = _repo(
            {"noop.yml": "on: pull_request\njobs:\n  j:\n    runs-on: ubuntu-latest\n"
                         "    steps:\n      - name: ok\n        run: 'true'\n"},
            extra_files={"vendor/secret.ts":
                         'export const password = "fixture-not-a-real-secret";\n'},
        )
        script = r'''grep -r "password\s*=\s*['\"]" --include="*.ts" .'''
        # mirror.host_bash(), never a bare "bash": on Windows a bare name can resolve to the
        # System32 WSL launcher (it does under donectl's system PATH), which is not the bash
        # the mirror runs steps with. UNI-3470.
        unwrapped = subprocess.run([mirror.host_bash(), "-c", script], cwd=root,
                                   capture_output=True, text=True)
        self.assertEqual(unwrapped.returncode, 0, unwrapped.stderr)
        wrapped_script = mirror.with_first_party_grep_scope(script, root)
        self.assertNotIn("--exclude-dir=vendor", wrapped_script)
        self.assertIn("--exclude-dir=node_modules", wrapped_script)
        wrapped = subprocess.run([mirror.host_bash(), "-c", wrapped_script], cwd=root,
                                 capture_output=True, text=True)
        self.assertEqual(wrapped.returncode, 0, wrapped.stderr)

    def test_scan_exclude_dirs_keeps_tracked_vendor_in_scope(self):
        root, _, _ = _repo(
            {"noop.yml": "on: pull_request\njobs:\n  j:\n    runs-on: ubuntu-latest\n"
                         "    steps:\n      - name: ok\n        run: 'true'\n"},
            extra_files={"vendor/secret.ts": "export const n = 1;\n"},
        )
        dirs = mirror.scan_exclude_dirs(root)
        self.assertNotIn("vendor", dirs)
        self.assertIn("node_modules", dirs)
        self.assertIn(".git", dirs)


class CoverageUploadDependencyTests(unittest.TestCase):
    """B2 / R2: an empty error-upload FAILs unless THAT upload step is exempted by name."""

    WF = """on: pull_request
jobs:
  web:
    runs-on: ubuntu-latest
    steps:
      - name: Test with coverage
        run: "true"
      - name: Upload coverage summary
        uses: actions/upload-artifact@v4
        with:
          name: web-coverage-summary
          path: apps/web/coverage/coverage-summary.json
          if-no-files-found: error
"""

    def test_exempted_producer_does_not_excuse_an_empty_upload(self):
        """R2 / kind P1-b: a local exemption is not GitHub skipping the producer.

        GitHub still runs Test with coverage (and the upload after it). An empty
        error-upload is FAIL unless the upload step itself is exempted by exact
        name. Skipping the producer must not SKIP-filter the upload.
        """
        root, head, _ = _repo({"ci.yml": self.WF})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "web",
                        "step": "Test with coverage",
                        "reason": "environment coverage gap", "test_gap": True}]}))
        r = _run(root, head)
        upload = [x for x in r["results"] if x["step"] == "Upload coverage summary"][0]
        self.assertEqual(upload["status"], "FAIL", upload)
        self.assertNotEqual(upload["status"], "SKIP-filter", upload)
        self.assertEqual(r["verdict"], "FAIL")

    def test_exact_name_exemption_of_the_upload_itself_skips_the_empty_upload(self):
        """Unite-Group already names Upload coverage summary. That is the only excuse."""
        root, head, _ = _repo({"ci.yml": self.WF})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "web",
                        "step": "Upload coverage summary",
                        "reason": "GitHub uploads the file the coverage step writes",
                        "test_gap": True}]}))
        r = _run(root, head)
        upload = [x for x in r["results"] if x["step"] == "Upload coverage summary"][0]
        self.assertEqual(upload["status"], "SKIP-test-gap", upload)
        self.assertEqual(r["verdict"], "PASS")

    def test_upload_still_fails_when_coverage_ran_and_wrote_nothing(self):
        root, head, _ = _repo({"ci.yml": self.WF})
        r = _run(root, head)
        upload = [x for x in r["results"] if x["step"] == "Upload coverage summary"][0]
        self.assertEqual(upload["status"], "FAIL", upload)
        self.assertEqual(r["verdict"], "FAIL")

    def test_unrelated_exemption_does_not_skip_empty_coverage_upload(self):
        """P1: any skipped step used to SKIP every empty error-upload in the job."""
        wf = """on: pull_request
jobs:
  web:
    runs-on: ubuntu-latest
    steps:
      - name: Print versions
        run: "true"
      - name: Test with coverage
        run: "true"
      - name: Upload coverage summary
        uses: actions/upload-artifact@v4
        with:
          name: web-coverage-summary
          path: apps/web/coverage/coverage-summary.json
          if-no-files-found: error
"""
        root, head, _ = _repo({"ci.yml": wf})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "web",
                        "step": "Print versions",
                        "reason": "host probe, not the coverage producer",
                        "test_gap": True}]}))
        r = _run(root, head)
        upload = [x for x in r["results"] if x["step"] == "Upload coverage summary"][0]
        self.assertEqual(upload["status"], "FAIL", upload)
        self.assertNotEqual(upload["status"], "SKIP-filter", upload)
        self.assertEqual(r["verdict"], "FAIL")
        coverage = [x for x in r["results"] if x["step"] == "Test with coverage"][0]
        self.assertEqual(coverage["status"], "PASS", coverage)

    def test_skipped_producer_helpers_are_gone(self):
        """The producer-mapping excuse was the same kind as R1 P1-b; it is deleted."""
        for name in ("producers_for_upload", "skipped_producers_for_upload",
                     "upload_path_identity", "_upload_words", "step_writes_upload",
                     "prior_run_steps"):
            self.assertFalse(hasattr(mirror, name), name)


class ReviewBoardEventTests(unittest.TestCase):
    """B4: a push-only review-board job must run, not SKIP-filter, during local CI."""

    WF = """on:
  push:
jobs:
  review-board:
    if: github.event_name == 'push'
    runs-on: ubuntu-latest
    steps:
      - name: Test the board release verifier
        run: "true"
"""

    def test_review_board_runs_when_mirroring_a_push_workflow(self):
        root, head, _ = _repo({"ci.yml": self.WF})
        r = _run(root, head)
        rows = [x for x in r["results"] if x["job"] == "review-board"]
        self.assertTrue(rows, r["results"])
        self.assertEqual(rows[-1]["status"], "PASS", rows)
        self.assertEqual(r["verdict"], "PASS")

    def test_a_failing_review_board_step_still_fails(self):
        wf = self.WF.replace('run: "true"', "run: exit 1")
        root, head, _ = _repo({"ci.yml": wf})
        r = _run(root, head)
        self.assertEqual(r["verdict"], "FAIL")
        self.assertIn("FAIL", {x["status"] for x in r["results"]})


class ShaBaseEquivalenceTests(unittest.TestCase):
    """B5: a commit-SHA --base must not silently SKIP-filter branches: [main] workflows."""

    WF = """on:
  pull_request:
    branches: [main]
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - name: ok
        run: "true"
"""

    FAILING = WF.replace('run: "true"', "run: exit 1")

    def test_sha_base_and_branch_base_select_the_same_steps(self):
        root, head, merge_base = _repo({"pr.yml": self.WF})
        branch_run = _run(root, head, base="main")
        sha_run = _run(root, head, base=merge_base)
        def key(r):
            return (r["workflow"], r["job"], r["step"], r["status"])
        self.assertEqual(sorted(map(key, branch_run["results"])),
                         sorted(map(key, sha_run["results"])))
        self.assertEqual(branch_run["verdict"], "PASS")
        self.assertEqual(sha_run["verdict"], "PASS")
        self.assertEqual(mirror.github_base_branch(root, merge_base), "main")

    def test_a_failing_step_still_fails_under_a_sha_base(self):
        root, head, merge_base = _repo({"pr.yml": self.FAILING})
        r = _run(root, head, base=merge_base)
        self.assertEqual(r["verdict"], "FAIL")
        self.assertIn("FAIL", {x["status"] for x in r["results"]})

    def test_zero_selected_workflows_is_not_a_pass(self):
        wf = self.WF.replace("branches: [main]", "branches: [no-such-branch]")
        root, head, _ = _repo({"pr.yml": wf})
        r = _run(root, head)
        self.assertEqual(r["verdict"], "FAIL")
        self.assertEqual(r["exit"], 1)
        self.assertTrue(all(x["status"] == "SKIP-filter" for x in r["results"]) or
                        not [x for x in r["results"] if x["status"] in mirror.EXECUTED_STATUSES])


class HostPathAndGitleaksTests(unittest.TestCase):
    """B3: Windows PATH joins and native gitleaks selection."""

    def test_venv_bindir_is_scripts_on_windows(self):
        root = Path("r")
        with mock.patch.object(mirror.os, "name", "nt"):
            self.assertEqual(mirror.venv_bindir(root), root / ".venv" / "Scripts")
            self.assertEqual(mirror.venv_scripts_dir(root / ".venv"),
                             root / ".venv" / "Scripts")
        with mock.patch.object(mirror.os, "name", "posix"):
            self.assertEqual(mirror.venv_bindir(root), root / ".venv" / "bin")
            self.assertEqual(mirror.venv_scripts_dir(root / ".venv"),
                             root / ".venv" / "bin")

    def test_base_env_joins_path_with_os_pathsep(self):
        root = Path(tempfile.mkdtemp())
        bindir = mirror.venv_bindir(root)
        bindir.mkdir(parents=True)
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        files = {k: root / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        env = mirror.base_env(root, ctx, files)
        self.assertEqual(env["PATH"].split(os.pathsep)[0], str(bindir))

    def test_host_bash_on_posix_is_bash(self):
        if os.name == "nt":
            self.skipTest("posix host_bash")
        self.assertEqual(mirror.host_bash(), "bash")

    def test_linux_x64_gitleaks_fetch_is_kept_on_linux_x64(self):
        script = (
            'curl -sSfL -o "$RUNNER_TEMP/gitleaks_8.24.3_linux_x64.tar.gz" '
            "https://example.invalid/gitleaks_8.24.3_linux_x64.tar.gz\n"
            'tar -xzf "$RUNNER_TEMP/gitleaks_8.24.3_linux_x64.tar.gz" -C "$RUNNER_TEMP" gitleaks\n'
            '"$RUNNER_TEMP/gitleaks" git --no-banner .\n'
        )
        with mock.patch.object(mirror.sys, "platform", "linux"), \
             mock.patch.object(mirror.platform, "machine", return_value="x86_64"):
            self.assertEqual(mirror.adapt_gitleaks_fetch(script), script)

    def test_foreign_gitleaks_fetch_uses_native_binary_when_present(self):
        script = (
            'curl -sSfL -o "$RUNNER_TEMP/tarball" https://example.invalid/gitleaks_1_linux_x64.tar.gz\n'
            'tar -xzf "$RUNNER_TEMP/tarball" -C "$RUNNER_TEMP" gitleaks\n'
            '"$RUNNER_TEMP/gitleaks" git --no-banner .\n'
        )
        with mock.patch.object(mirror, "_host_is_linux_x64", return_value=False), \
             mock.patch.object(mirror, "usable_native_gitleaks", return_value="/opt/gitleaks"):
            out = mirror.adapt_gitleaks_fetch(script)
        self.assertIn("/opt/gitleaks", out)
        self.assertIn("$RUNNER_TEMP/gitleaks", out)
        self.assertNotIn("curl", out)
        self.assertIn("git --no-banner", out)

    def test_repo_variables_without_gh_installed_is_unlisted_not_a_crash(self):
        # A missing gh raised FileNotFoundError out of the whole mirror run, where a failing
        # gh already returned {} (variables unlisted). Found 19/11/2026 under donectl's
        # system PATH, which has no GitHub CLI (UNI-3470).
        with mock.patch.object(mirror.subprocess, "run", side_effect=FileNotFoundError(2, "gh")):
            self.assertEqual(mirror.repo_variables(Path(".")), {})

    def test_foreign_gitleaks_fetch_accepts_a_windows_native_path(self):
        # A Windows path holds backslashes ("\U" in C:\Users). Used as an re replacement string it
        # raised "bad escape \U" and crashed the whole mirror run (19/11/2026, UNI-3467).
        native = r"C:\Users\Example User\AppData\Local\Microsoft\WinGet\Links\gitleaks.exe"
        script = (
            'curl -sSfL -o "$RUNNER_TEMP/tarball" https://example.invalid/gitleaks_1_linux_x64.tar.gz\n'
            'tar -xzf "$RUNNER_TEMP/tarball" -C "$RUNNER_TEMP" gitleaks\n'
            '"$RUNNER_TEMP/gitleaks" git --no-banner .\n'
        )
        with mock.patch.object(mirror, "_host_is_linux_x64", return_value=False), \
             mock.patch.object(mirror, "usable_native_gitleaks", return_value=native):
            out = mirror.adapt_gitleaks_fetch(script)
        self.assertIn(native, out)
        self.assertNotIn("curl", out)
        self.assertIn("git --no-banner", out)

    def test_foreign_gitleaks_fetch_without_native_binary_fails_closed(self):
        script = (
            "curl -sSfL -o t gitleaks_1_linux_x64.tar.gz\n"
            "tar -xzf t -C /tmp gitleaks\n"
        )
        with mock.patch.object(mirror, "_host_is_linux_x64", return_value=False), \
             mock.patch.object(mirror, "usable_native_gitleaks", return_value=None):
            with self.assertRaises(mirror.Unrunnable) as caught:
                mirror.adapt_gitleaks_fetch(script)
        self.assertIn("native gitleaks", str(caught.exception))

    def test_wrong_arch_gitleaks_on_path_is_not_usable(self):
        with tempfile.NamedTemporaryFile("wb", delete=False) as fh:
            fh.write(b"not-a-binary")
            path = fh.name
        try:
            with mock.patch.object(mirror.shutil, "which", return_value=path), \
                 mock.patch.object(mirror, "gitleaks_arch_ok", return_value=False):
                self.assertIsNone(mirror.usable_native_gitleaks())
        finally:
            os.unlink(path)


class ExemptionExactnessTests(unittest.TestCase):
    def test_carsi_exemption_names_exact_steps_and_not_the_secret_scan(self):
        path = SCRIPTS.parent / "ci-mirror-exempt" / "CleanExpo__CARSI.json"
        data = json.loads(path.read_text())
        steps = {(e["workflow"], e["job"], e["step"]) for e in data["exempt"]}
        self.assertIn(("security.yml", "dependency-review", "Dependency Review"), steps)
        self.assertIn(("security.yml", "trivy-scan", "Run Trivy vulnerability scanner"), steps)
        self.assertNotIn(("agent-pr-checks.yml", "security-scan", "Scan for Secrets"), steps)
        for e in data["exempt"]:
            self.assertTrue(str(e.get("reason", "")).strip())
        # A missing job or step matches everything, the same as "*". One whole-job entry is
        # allowed: the GitHub-only receipt job (UNI-3654). Any other one fails here.
        wide = [(e["workflow"], e.get("job", "*"), e.get("step", "*")) for e in data["exempt"]
                if "*" in (e.get("job", "*"), e.get("step", "*"))]
        self.assertEqual([("nexus-release-receipt.yml", "receipt", "*")], wide)

    def test_carsi_security_scans_declare_the_counted_gap(self):
        """Kind C: Snyk / Dependency Review / Trivy are checks; exempting them is a gap."""
        path = SCRIPTS.parent / "ci-mirror-exempt" / "CleanExpo__CARSI.json"
        by_step = {e["step"]: e for e in json.loads(path.read_text())["exempt"]}
        for name in ("Run Snyk to check for vulnerabilities",
                     "Dependency Review",
                     "Run Trivy vulnerability scanner"):
            self.assertIs(by_step[name].get("test_gap"), True, name)

    def test_unite_group_names_the_coverage_upload_exactly(self):
        path = SCRIPTS.parent / "ci-mirror-exempt" / "CleanExpo__Unite-Group.json"
        data = json.loads(path.read_text())
        steps = {(e["job"], e["step"]) for e in data["exempt"]}
        self.assertIn(("web", "Upload coverage summary"), steps)
        self.assertIn(("web", "Test with coverage"), steps)


class IfBeforeExemptionTests(unittest.TestCase):
    """R2 P1: evaluate `if:` before any exemption. GitHub-skipped is SKIP-filter."""

    def test_a_false_step_if_is_skip_filter_even_when_the_step_is_exempted(self):
        wf = """on: pull_request
jobs:
  web:
    runs-on: ubuntu-latest
    steps:
      - name: Only on main
        if: github.ref == 'refs/heads/main'
        run: "true"
      - name: ok
        run: "true"
"""
        root, head, _ = _repo({"ci.yml": wf})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "web",
                        "step": "Only on main",
                        "reason": "would be GitHub-only if it ran"}]}))
        r = _run(root, head)
        only = [x for x in r["results"] if x["step"] == "Only on main"][0]
        self.assertEqual(only["status"], "SKIP-filter", only)
        self.assertNotIn(only["status"], {"SKIP-exempt", "SKIP-test-gap"}, only)
        self.assertEqual(r["verdict"], "PASS")

    def test_a_false_job_if_is_skip_filter_even_when_the_job_is_exempted(self):
        wf = """on: pull_request
jobs:
  snyk:
    if: github.event_name == 'push'
    runs-on: ubuntu-latest
    steps:
      - name: Run Snyk to check for vulnerabilities
        run: "true"
  ok:
    runs-on: ubuntu-latest
    steps:
      - name: ok
        run: "true"
"""
        root, head, _ = _repo({"ci.yml": wf})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "snyk", "step": "*",
                        "reason": "third-party; GitHub still runs it when the if: is true",
                        "test_gap": True}]}))
        r = _run(root, head)
        snyk = [x for x in r["results"] if x["job"] == "snyk"]
        self.assertTrue(snyk, r["results"])
        self.assertEqual(snyk[0]["status"], "SKIP-filter", snyk)
        self.assertNotIn(snyk[0]["status"], {"SKIP-exempt", "SKIP-test-gap"}, snyk)
        self.assertEqual(r["verdict"], "PASS")

    def test_a_true_if_still_applies_the_exemption(self):
        wf = """on: pull_request
jobs:
  web:
    runs-on: ubuntu-latest
    steps:
      - name: Always named
        if: github.event_name == 'pull_request'
        run: "true"
      - name: ok
        run: "true"
"""
        root, head, _ = _repo({"ci.yml": wf})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "web",
                        "step": "Always named",
                        "reason": "GitHub runs it; we assume success",
                        "test_gap": True}]}))
        r = _run(root, head)
        named = [x for x in r["results"] if x["step"] == "Always named"][0]
        self.assertEqual(named["status"], "SKIP-test-gap", named)
        self.assertEqual(r["verdict"], "PASS")


class ExemptJobNeedResultTests(unittest.TestCase):
    """R2 P1: an exempt-only job is needs.*.result success, never skipped."""

    WF = """on: pull_request
jobs:
  scan:
    runs-on: ubuntu-latest
    outputs:
      report: ${{ steps.s.outputs.report }}
    steps:
      - id: s
        name: Run Snyk to check for vulnerabilities
        uses: snyk/actions/node@master
  after:
    needs: scan
    if: needs.scan.result == 'success'
    runs-on: ubuntu-latest
    steps:
      - name: after-ok
        run: "true"
"""

    def test_exempt_only_job_is_success_so_dependents_run(self):
        root, head, _ = _repo({"ci.yml": self.WF})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "scan",
                        "step": "Run Snyk to check for vulnerabilities",
                        "reason": "third-party; GitHub still runs it",
                        "test_gap": True}]}))
        r = _run(root, head)
        after = [x for x in r["results"] if x["step"] == "after-ok"]
        self.assertTrue(after, r["results"])
        self.assertEqual(after[0]["status"], "PASS", after)
        scan = [x for x in r["results"] if x["job"] == "scan"]
        self.assertIn(scan[0]["status"], {"SKIP-exempt", "SKIP-test-gap"}, scan)
        self.assertEqual(r["verdict"], "PASS")

    def test_dependent_that_needs_exempt_outputs_is_a_false_block_not_a_pass(self):
        wf = """on: pull_request
jobs:
  scan:
    runs-on: ubuntu-latest
    outputs:
      report: ${{ steps.s.outputs.report }}
    steps:
      - id: s
        name: Run Snyk to check for vulnerabilities
        run: echo "report=ok" >> "$GITHUB_OUTPUT"
  after:
    needs: scan
    if: needs.scan.result == 'success'
    runs-on: ubuntu-latest
    steps:
      - name: use-output
        run: test -n "${{ needs.scan.outputs.report }}"
"""
        root, head, _ = _repo({"ci.yml": wf})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "scan",
                        "step": "Run Snyk to check for vulnerabilities",
                        "reason": "GitHub produces the output; locally it is missing",
                        "test_gap": True}]}))
        r = _run(root, head)
        use = [x for x in r["results"] if x["step"] == "use-output"]
        self.assertTrue(use, r["results"])
        self.assertEqual(use[0]["status"], "FAIL", use)
        self.assertEqual(r["verdict"], "FAIL")

    def test_job_need_result_treats_exempt_as_success(self):
        self.assertEqual(mirror.job_need_result([{"status": "SKIP-exempt"}]), "success")
        self.assertEqual(mirror.job_need_result([{"status": "SKIP-test-gap"}]), "success")
        self.assertEqual(mirror.job_need_result([{"status": "SKIP-filter"}]), "skipped")
        self.assertEqual(mirror.job_need_result([{"status": "FAIL"}]), "failure")
        self.assertEqual(mirror.job_need_result([{"status": "PASS"}]), "success")
        self.assertEqual(mirror.job_need_result(
            [{"status": "SKIP-exempt"}, {"status": "FAIL"}]), "failure")


class SecurityScanGapTests(unittest.TestCase):
    """Kind C: exempting a security/dependency scan requires test_gap and is counted."""

    def test_exempting_snyk_without_test_gap_is_refused(self):
        entry = {"reason": "third-party", "source": "x.json"}
        problem = mirror.exemption_problem(
            entry, [({"uses": "snyk/actions/node@master"},
                     "Run Snyk to check for vulnerabilities")])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)

    def test_exempting_dependency_review_without_test_gap_is_refused(self):
        entry = {"reason": "r"}
        problem = mirror.exemption_problem(
            entry, [({"uses": "actions/dependency-review-action@v4"},
                     "Dependency Review")])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)

    def test_exempting_trivy_without_test_gap_is_refused(self):
        entry = {"reason": "r"}
        problem = mirror.exemption_problem(
            entry, [({"uses": "aquasecurity/trivy-action@0.35.0"},
                     "Run Trivy vulnerability scanner")])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)

    def test_a_declared_security_gap_is_allowed_and_counted(self):
        entry = {"reason": "r", "test_gap": True}
        step = ({"uses": "snyk/actions/node@master"}, "Run Snyk")
        self.assertIsNone(mirror.exemption_problem(entry, [step]))
        self.assertTrue(mirror.skipped_is_gap(entry, [step]))

    def test_upload_of_trivy_results_is_not_the_scan(self):
        entry = {"reason": "r"}
        self.assertIsNone(mirror.exemption_problem(
            entry, [({"uses": "github/codeql-action/upload-sarif@v3"},
                     "Upload Trivy scan results to GitHub Security tab")]))

    def test_exempting_snyk_without_declaring_the_gap_fails_the_mirror(self):
        wf = """on: pull_request
jobs:
  snyk:
    runs-on: ubuntu-latest
    steps:
      - name: Run Snyk to check for vulnerabilities
        uses: snyk/actions/node@master
      - name: ok
        run: "true"
"""
        root, head, _ = _repo({"ci.yml": wf})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "snyk",
                        "step": "Run Snyk to check for vulnerabilities",
                        "reason": "third-party action"}]}))
        r = _run(root, head)
        snyk = [x for x in r["results"] if x["step"] == "Run Snyk to check for vulnerabilities"]
        self.assertEqual(snyk[0]["status"], "FAIL", snyk)
        self.assertIn("test_gap", snyk[0]["detail"])
        self.assertEqual(r["verdict"], "FAIL")

    def test_exempting_snyk_with_test_gap_is_counted_not_a_silent_skip(self):
        wf = """on: pull_request
jobs:
  snyk:
    runs-on: ubuntu-latest
    steps:
      - name: Run Snyk to check for vulnerabilities
        uses: snyk/actions/node@master
      - name: ok
        run: "true"
"""
        root, head, _ = _repo({"ci.yml": wf})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "snyk",
                        "step": "Run Snyk to check for vulnerabilities",
                        "reason": "third-party action", "test_gap": True}]}))
        r = _run(root, head)
        snyk = [x for x in r["results"] if x["step"] == "Run Snyk to check for vulnerabilities"]
        self.assertEqual(snyk[0]["status"], "SKIP-test-gap", snyk)
        self.assertGreaterEqual(r["test_gaps"], 1)
        self.assertEqual(r["verdict"], "PASS")

    def test_gitleaks_and_scan_for_secrets_are_security_checks(self):
        """R3-1: Kind C is the class of scans, not a Snyk/Trivy/DR brand list."""
        self.assertTrue(mirror.runs_security_checks(
            {"uses": "gitleaks/gitleaks-action@v2"}, "gitleaks"))
        self.assertTrue(mirror.runs_security_checks({"run": ""}, "Scan for Secrets"))
        self.assertTrue(mirror.runs_security_checks({"run": ""}, "Run gitleaks"))
        self.assertTrue(mirror.runs_security_checks(
            {"run": "gitleaks detect --source ."}, "Scan git history for secrets"))
        self.assertTrue(mirror.runs_security_checks({"run": ""}, "Secrets scan (working tree)"))
        self.assertTrue(mirror.runs_security_checks(
            {"uses": "trufflesecurity/trufflehog@main"}, "trufflesecurity/trufflehog@main"))
        grep = {"run": r'''if grep -r "password\s*=\s*['\"]" --include="*.ts" .; then exit 1; fi'''}
        self.assertTrue(mirror.runs_security_checks(grep, "Check working tree"))
        # Kind C no longer classifies by command text. A TODO grep is still a
        # check: exempting it without test_gap is the same hole as rg/git grep.
        self.assertTrue(mirror.runs_security_checks(
            {"run": 'grep -r "TODO" --include="*.ts" .'}, "Find leftovers"))

    def test_exempting_gitleaks_without_test_gap_is_refused(self):
        problem = mirror.exemption_problem(
            {"reason": "third-party", "source": "x.json"},
            [({"uses": "gitleaks/gitleaks-action@v2"}, "gitleaks")])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)

    def test_exempting_recursive_secret_grep_without_test_gap_is_refused(self):
        step = {"run": r'''if grep -r "password\s*=\s*['\"]" --include="*.ts" .; then
            echo "Hardcoded password detected"
            exit 1
          fi'''}
        problem = mirror.exemption_problem({"reason": "r"}, [(step, "Scan for Secrets")])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)

    def test_exempting_scan_for_secrets_without_test_gap_cannot_hide_a_planted_secret(self):
        """R3-1: exact exemption of a secret scan without test_gap used to be CI_MIRROR_PASS."""
        root, head, _ = _repo(
            {"agent-pr-checks.yml": SecretScanScopeTests.SCAN},
            extra_files={"src/leak.ts":
                         'export const password = "fixture-not-a-real-secret";\n'},
        )
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "agent-pr-checks.yml", "job": "security-scan",
                        "step": "Scan for Secrets",
                        "reason": "local tree differs from GitHub checkout"}]}))
        r = _run(root, head)
        scan = [x for x in r["results"] if x["step"] == "Scan for Secrets"]
        self.assertEqual(scan[0]["status"], "FAIL", scan)
        self.assertIn("test_gap", scan[0]["detail"])
        self.assertEqual(r["verdict"], "FAIL")

    def test_exempting_scan_for_secrets_with_test_gap_is_counted_not_a_silent_skip(self):
        root, head, _ = _repo(
            {"agent-pr-checks.yml": SecretScanScopeTests.SCAN},
            extra_files={"src/leak.ts":
                         'export const password = "fixture-not-a-real-secret";\n'},
        )
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "agent-pr-checks.yml", "job": "security-scan",
                        "step": "Scan for Secrets",
                        "reason": "declared secret-scan gap", "test_gap": True}]}))
        r = _run(root, head)
        scan = [x for x in r["results"] if x["step"] == "Scan for Secrets"]
        self.assertEqual(scan[0]["status"], "SKIP-test-gap", scan)
        self.assertGreaterEqual(r["test_gaps"], 1)
        self.assertEqual(r["verdict"], "PASS")

    # R4-1 fixtures: step *name* contains "upload" plus a real scan (gitleaks / grep).
    # The denylist returned False on the name before it read uses/run, so an
    # exact exemption without test_gap was SKIP-exempt. Kind C is now a uses
    # allowlist; the name must not matter.
    R4_UPLOAD_NAME = "Scan secrets and upload SARIF"
    R4_GITLEAKS = {"uses": "gitleaks/gitleaks-action@v2"}
    R4_GREP = {"run": r'''if grep -r "password\s*=\s*['\"]" --include="*.ts" .; then
            echo "Hardcoded password detected"
            exit 1
          fi'''}

    def test_r4_1_upload_in_the_step_name_does_not_exempt_a_gitleaks_scan(self):
        """R4-1: name containing 'upload' used to return False before the uses check."""
        problem = mirror.exemption_problem(
            {"reason": "r"}, [(self.R4_GITLEAKS, self.R4_UPLOAD_NAME)])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)
        self.assertTrue(mirror.runs_security_checks(self.R4_GITLEAKS, self.R4_UPLOAD_NAME))
        self.assertTrue(mirror.skipped_is_gap({"reason": "r"},
                                              [(self.R4_GITLEAKS, self.R4_UPLOAD_NAME)]))

    def test_r4_1_upload_in_the_step_name_does_not_exempt_a_secret_grep(self):
        """R4-1: name containing 'upload' used to return False before the command check."""
        problem = mirror.exemption_problem(
            {"reason": "r"}, [(self.R4_GREP, self.R4_UPLOAD_NAME)])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)
        self.assertTrue(mirror.runs_security_checks(self.R4_GREP, self.R4_UPLOAD_NAME))

    def test_r4_1_named_upload_scan_without_test_gap_cannot_hide_a_planted_secret(self):
        wf = f'''on: pull_request
jobs:
  security-scan:
    runs-on: ubuntu-latest
    steps:
      - name: {self.R4_UPLOAD_NAME}
        uses: gitleaks/gitleaks-action@v2
      - name: ok
        run: "true"
'''
        root, head, _ = _repo({"ci.yml": wf})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "ci.yml", "job": "security-scan",
                        "step": self.R4_UPLOAD_NAME,
                        "reason": "name says upload so it looked like a non-scan"}]}))
        r = _run(root, head)
        scan = [x for x in r["results"] if x["step"] == self.R4_UPLOAD_NAME]
        self.assertEqual(scan[0]["status"], "FAIL", scan)
        self.assertIn("test_gap", scan[0]["detail"])
        self.assertEqual(r["verdict"], "FAIL")

    # R4-2 fixtures: SECRET_GREP required \\bgrep\\b plus -r, so rg / git grep
    # secret scans were not classified. An arbitrary new scan shape must FAIL
    # without test_gap; do not grow the denylist.
    R4_RG = {"run": r'''if rg -n "password\s*=\s*['\"]" -g "*.ts" .; then
            echo "Hardcoded password detected"
            exit 1
          fi'''}
    R4_GIT_GREP = {"run": r'''if git grep -nE "password\s*=\s*['\"]" -- "*.ts"; then
            echo "Hardcoded password detected"
            exit 1
          fi'''}

    def test_r4_2_rg_secret_scan_without_test_gap_is_refused(self):
        problem = mirror.exemption_problem({"reason": "r"}, [(self.R4_RG, "Check working tree")])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)
        self.assertTrue(mirror.runs_security_checks(self.R4_RG, "Check working tree"))

    def test_r4_2_git_grep_secret_scan_without_test_gap_is_refused(self):
        problem = mirror.exemption_problem(
            {"reason": "r"}, [(self.R4_GIT_GREP, "Check working tree")])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)
        self.assertTrue(mirror.runs_security_checks(self.R4_GIT_GREP, "Check working tree"))

    def test_r4_2_rg_secret_scan_without_test_gap_fails_the_mirror(self):
        wf = r'''on: pull_request
jobs:
  security-scan:
    runs-on: ubuntu-latest
    steps:
      - name: Check working tree
        run: |
          if rg -n "password\s*=\s*['\"]" -g "*.ts" .; then
            echo "Hardcoded password detected"
            exit 1
          fi
      - name: ok
        run: "true"
'''
        root, head, _ = _repo({"agent-pr-checks.yml": wf})
        (root / ".github" / "ci-mirror.exempt.json").write_text(json.dumps({
            "exempt": [{"workflow": "agent-pr-checks.yml", "job": "security-scan",
                        "step": "Check working tree",
                        "reason": "rg was not in SECRET_GREP"}]}))
        r = _run(root, head)
        scan = [x for x in r["results"] if x["step"] == "Check working tree"]
        self.assertEqual(scan[0]["status"], "FAIL", scan)
        self.assertIn("test_gap", scan[0]["detail"])
        self.assertEqual(r["verdict"], "FAIL")

    def test_an_arbitrary_new_scanner_shape_without_test_gap_is_refused(self):
        """The Kind C allowlist is uses-based; an unknown scanner is a gap."""
        step = {"uses": "acme/corp-inspector@v1"}
        problem = mirror.exemption_problem(
            {"reason": "third-party"}, [(step, "Inspect the tree")])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)
        self.assertTrue(mirror.runs_security_checks(step, "Inspect the tree"))

    def test_allowlisted_upload_uses_are_not_gaps_even_when_the_name_says_scan(self):
        """Non-check actions are matched on uses, never the step name."""
        entry = {"reason": "r"}
        for uses, name in (
            ("actions/upload-artifact@v4", "Scan secrets and upload SARIF"),
            ("codecov/codecov-action@v4", "Upload coverage to Codecov"),
            ("github/codeql-action/upload-sarif@v3",
             "Upload Trivy scan results to GitHub Security tab"),
            ("actions/download-artifact@v4", "Download coverage"),
        ):
            step = {"uses": uses}
            self.assertIsNone(mirror.exemption_problem(entry, [(step, name)]), uses)
            self.assertFalse(mirror.runs_security_checks(step, name), uses)
            self.assertFalse(mirror.skipped_is_gap(entry, [(step, name)]), uses)

    def test_codeql_init_is_not_the_upload_sarif_allowlist_entry(self):
        problem = mirror.exemption_problem(
            {"reason": "r"},
            [({"uses": "github/codeql-action/init@v3"}, "Initialize CodeQL")])
        self.assertIsNotNone(problem)
        self.assertIn("test_gap", problem)


class InvariantFailingStepTests(unittest.TestCase):
    """A real failing applicable CI step still FAILs after the repairs."""

    def test_an_unconditional_exit_1_fails_the_mirror(self):
        root, head, _ = _repo({
            "pr.yml": "on: pull_request\njobs:\n  j:\n    runs-on: ubuntu-latest\n"
                      "    steps:\n      - name: red\n        run: exit 1\n",
        })
        r = _run(root, head)
        self.assertEqual(r["verdict"], "FAIL")
        self.assertEqual([x["status"] for x in r["results"] if x["step"] == "red"], ["FAIL"])


if __name__ == "__main__":
    unittest.main()
