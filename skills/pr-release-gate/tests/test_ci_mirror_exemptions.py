"""An exemption may not quietly skip a step that runs tests (review of 1d17806)."""
import json
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

# The step limit handed to run_step in these tests. None of them tests the limit: each
# step passes or fails on its own within seconds. A short limit only turned a loaded
# machine into a FAIL (UNI-3604: a pwsh "Write-Host" step failed under the full suite at
# load 5.8 and passed alone). Every run_step call here uses this one value.
STEP_LIMIT_S = 600


def tearDownModule():
    # every Ctx and job HOME made here is a registered scratch dir (12/10/2026)
    mirror.discard_scratch()


EXEMPT_DIR = SCRIPTS.parent / "ci-mirror-exempt"

# The `uses` of every shipped exemption that has no test_gap. The exempt JSON stores
# no `uses`, so this table is the bridge to the Kind C allowlist (NON_CHECK_USES);
# matching on step names let a scanner named "Upload ..." pass (P2-3, R5 review of
# ac7167fd). Each value was read from the consumer repo's default-branch workflow on
# 08/11/2026 (blob SHA in the comment). A new undeclared exemption needs a row here.
SHIPPED_STEP_USES = {
    ("CleanExpo__CCW-CRM.json", "security.yml", "trivy-scan",
     "Upload Trivy results to GitHub Security tab"):
        "github/codeql-action/upload-sarif@v3",  # CCW-CRM main, blob 04583b0d
    ("CleanExpo__DR-NRPG.json", "test-all.yml", "unit-tests", "Upload coverage"):
        "codecov/codecov-action@v4",  # DR-NRPG main, blob 279ac4c3
    ("CleanExpo__DR-NRPG.json", "test-all.yml", "integration-tests", "Upload coverage"):
        "codecov/codecov-action@v4",  # DR-NRPG main, blob 279ac4c3
    ("CleanExpo__Synthex.json", "ci.yml", "test", "Upload coverage to Codecov"):
        "codecov/codecov-action@v5",  # Synthex main, blob 7ff05e50
    ("CleanExpo__Synthex.json", "security.yml", "trivy",
     "Upload Trivy scan results to GitHub Security tab"):
        "github/codeql-action/upload-sarif@v3",  # Synthex main, blob a6fb4684
}


def undeclared_exemption_violations(paths, step_uses) -> list[str]:
    """Entries without test_gap whose recorded `uses` is missing or not allowlisted."""
    bad = []
    for path in paths:
        for e in json.loads(Path(path).read_text())["exempt"]:
            if e.get("test_gap") is True:
                continue
            key = (Path(path).name, e["workflow"], e.get("job"), e.get("step"))
            uses = step_uses.get(key)
            if uses is None or not mirror.is_non_check_action({"uses": uses}):
                bad.append(f"{key} uses={uses!r}")
    return bad


class ExemptionProblemTests(unittest.TestCase):
    def test_skipping_a_test_step_without_a_declared_gap_is_refused(self):
        entry = {"reason": "needs a database", "source": "x.json"}
        self.assertIn("test_gap", mirror.exemption_problem(entry, [({"run": "npm test"}, "Test")]))

    def test_a_test_step_found_by_its_command_not_its_name(self):
        entry = {"reason": "r"}
        self.assertIsNotNone(mirror.exemption_problem(entry, [({"run": "pnpm vitest run"}, "Spine")]))

    def test_a_declared_gap_is_allowed(self):
        entry = {"reason": "r", "test_gap": True}
        self.assertIsNone(mirror.exemption_problem(entry, [({"run": "npm test"}, "Test")]))

    def test_a_provisioning_step_without_a_declared_gap_is_refused(self):
        """Kind C allowlist is uses-based; a run: install is not a non-check action."""
        entry = {"reason": "r"}
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"run": "sudo apt-get install jq"}, "Install jq")]))

    def test_a_declared_gap_is_counted_even_when_the_detector_misses_it(self):
        entry = {"reason": "r", "test_gap": True}
        step = {"run": "& python skills/estate-sync/scripts/test_estate_sync.py", "shell": "pwsh"}
        self.assertTrue(mirror.skipped_is_gap(entry, [(step, "RED — archived path")]))

    def test_a_provisioning_skip_is_a_counted_gap_once_declared(self):
        self.assertTrue(mirror.skipped_is_gap(
            {"reason": "r", "test_gap": True},
            [({"run": "sudo apt-get install zsh"}, "Install zsh")]))

    def test_exempting_a_security_scan_without_a_declared_gap_is_refused(self):
        entry = {"reason": "r", "source": "x.json"}
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"uses": "snyk/actions/node@master"}, "Run Snyk")]))
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"uses": "actions/dependency-review-action@v4"}, "Dependency Review")]))
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"uses": "aquasecurity/trivy-action@0.35.0"},
                     "Run Trivy vulnerability scanner")]))
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"uses": "gitleaks/gitleaks-action@v2"}, "gitleaks")]))
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"run": r'grep -r "password\s*=\s*[\'\"]" --include="*.ts" .'},
                     "Scan for Secrets")]))
        # R4-1: "upload" in the step name must not hide a scan (uses or grep).
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"uses": "gitleaks/gitleaks-action@v2"},
                     "Scan secrets and upload SARIF")]))
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"run": r'grep -r "password\s*=\s*[\'\"]" --include="*.ts" .'},
                     "Scan secrets and upload SARIF")]))
        # R4-2: rg / git grep secret scans are checks; SECRET_GREP required \bgrep\b -r.
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"run": r'rg -n "password\s*=\s*[\'\"]" -g "*.ts" .'},
                     "Check working tree")]))
        self.assertIn("test_gap", mirror.exemption_problem(
            entry, [({"run": r'git grep -nE "password\s*=\s*[\'\"]" -- "*.ts"'},
                     "Check working tree")]))

    def test_every_undeclared_shipped_exemption_is_an_allowlisted_uses(self):
        """P2-3: entries without test_gap resolve, via their recorded `uses`, to
        NON_CHECK_USES. The step name is never evidence (R4-1)."""
        self.assertEqual(undeclared_exemption_violations(
            sorted(EXEMPT_DIR.glob("*.json")), SHIPPED_STEP_USES), [])

    def test_every_recorded_uses_row_names_a_shipped_undeclared_exemption(self):
        """A stale row would let a later entry with the same key pass unseen."""
        live = set()
        for path in sorted(EXEMPT_DIR.glob("*.json")):
            for e in json.loads(path.read_text())["exempt"]:
                if e.get("test_gap") is not True:
                    live.add((path.name, e["workflow"], e.get("job"), e.get("step")))
        self.assertEqual(sorted(set(SHIPPED_STEP_USES) - live), [])

    def _one_entry_file(self, step):
        import tempfile
        path = Path(tempfile.mkdtemp()) / "CleanExpo__Example.json"
        path.write_text(json.dumps({"exempt": [
            {"workflow": "ci.yml", "job": "test", "step": step, "reason": "r"}]}))
        return path

    def test_an_upload_named_scanner_without_test_gap_is_a_violation(self):
        """Negative control for P2-3: the old step-name check passed this entry."""
        path = self._one_entry_file("Upload coverage")
        key = (path.name, "ci.yml", "test", "Upload coverage")
        self.assertEqual(len(undeclared_exemption_violations(
            [path], {key: "gitleaks/gitleaks-action@v2"})), 1)
        self.assertEqual(len(undeclared_exemption_violations(
            [path], {key: "github/codeql-action/init@v3"})), 1)

    def test_an_undeclared_exemption_with_no_recorded_uses_is_a_violation(self):
        path = self._one_entry_file("Upload coverage to Codecov")
        self.assertEqual(len(undeclared_exemption_violations([path], {})), 1)

    def test_an_allowlisted_recorded_uses_is_not_a_violation(self):
        """Positive control: the helper does not reject everything."""
        path = self._one_entry_file("Publish the report")
        key = (path.name, "ci.yml", "test", "Publish the report")
        self.assertEqual(undeclared_exemption_violations(
            [path], {key: "codecov/codecov-action@v5"}), [])

    def test_every_shipped_exemption_file_parses_and_has_reasons(self):
        for path in sorted(EXEMPT_DIR.glob("*.json")):
            for e in json.loads(path.read_text())["exempt"]:
                self.assertTrue(str(e.get("reason", "")).strip(), f"{path.name}: {e}")

    def test_every_skipped_check_in_these_lists_is_a_counted_gap(self):
        """Matched on the recorded `uses`, never the step name (P2-3)."""
        for name in ("CleanExpo__Synthex.json", "CleanExpo__DR-NRPG.json"):
            for e in json.loads((EXEMPT_DIR / name).read_text())["exempt"]:
                uses = SHIPPED_STEP_USES.get((name, e["workflow"], e.get("job"), e["step"]))
                if uses is None or not mirror.is_non_check_action({"uses": uses}):
                    self.assertIs(e.get("test_gap"), True, f"{name}: {e['workflow']} :: {e['step']}")


class PwshStepTests(unittest.TestCase):
    """`shell: pwsh` steps run under pwsh, not bash (24/09/2026: bash died on `$x = ...`)."""

    def _run(self, script):
        import os, shutil, tempfile
        if not shutil.which("pwsh"):
            self.skipTest("pwsh is not installed here")
        root = Path(tempfile.mkdtemp())
        files = {k: root / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        for f in files.values():
            f.write_text("")
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        return mirror.run_step({"run": script, "shell": "pwsh"}, {}, {}, root, ctx,
                               dict(os.environ), files, STEP_LIMIT_S)[0]

    def test_a_powershell_assignment_runs(self):
        self.assertEqual(self._run("$x = 'ok'\nWrite-Host $x"), "PASS")

    def test_a_throw_fails_the_step(self):
        self.assertEqual(self._run("throw 'red'"), "FAIL")

    def test_a_failing_native_exit_code_fails_the_step(self):
        self.assertEqual(self._run("& pwsh -NoProfile -Command 'exit 3'"), "FAIL")


class StepLimitTests(unittest.TestCase):
    def test_every_run_step_call_here_uses_the_one_step_limit(self):
        import ast
        tree = ast.parse(Path(__file__).read_text())
        calls = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "run_step"]
        self.assertGreaterEqual(len(calls), 4)
        other = [n.lineno for n in calls
                 if not (len(n.args) >= 8 and isinstance(n.args[7], ast.Name)
                         and n.args[7].id == "STEP_LIMIT_S")]
        self.assertEqual(other, [], "run_step calls with their own limit, at these lines")


class MissingInterpreterTests(unittest.TestCase):
    """An absent `shell:` interpreter is a step FAIL with a reason, never a mirror crash."""

    def test_a_missing_pwsh_is_a_fail_not_a_crash(self):
        import tempfile
        root = Path(tempfile.mkdtemp())
        files = {k: root / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        for f in files.values():
            f.write_text("")
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        status, detail = mirror.run_step({"run": "Write-Host hi", "shell": "pwsh"}, {}, {}, root,
                                         ctx, {"PATH": "/nonexistent"}, files, STEP_LIMIT_S)
        self.assertEqual(status, "FAIL")
        self.assertIn("is not installed", detail)


class GithubPathTests(unittest.TestCase):
    """A $GITHUB_PATH entry is one LINE, as on GitHub. 16/10/2026: the Mini's scratch is
    "/Volumes/Mini Mini 2T Storage/...", .split() cut the venv dir at each space, and the
    next step ran Homebrew's python3, whose pip refuses installs (externally-managed)."""

    def test_a_path_entry_with_spaces_reaches_the_next_step(self):
        import os, tempfile
        root = Path(tempfile.mkdtemp(prefix="gh path "))
        tool = root / "dir with spaces"
        tool.mkdir()
        files = {k: root / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        for f in files.values():
            f.write_text("")
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        env = {"PATH": os.environ["PATH"], "GITHUB_PATH": str(files["GITHUB_PATH"])}
        status, _ = mirror.run_step({"run": f'echo "{tool}" >> "$GITHUB_PATH"'}, {}, {}, root,
                                    ctx, env, files, STEP_LIMIT_S)
        self.assertEqual(status, "PASS")
        self.assertEqual(env["PATH"].split(os.pathsep)[0], str(tool))


class DefaultShellTests(unittest.TestCase):
    """GitHub: no `shell:` means `bash -e {0}`; `shell: bash` adds -o pipefail (17/10/2026)."""

    SCRIPT = 'found=$(echo "a" | grep b | head -1)\necho "reached [$found]"'

    def _run(self, step, job=None, wf=None):
        import os, tempfile
        root = Path(tempfile.mkdtemp())
        files = {k: root / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        for f in files.values():
            f.write_text("")
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        env = {"PATH": os.environ["PATH"]}
        return mirror.run_step(step, job or {}, wf or {}, root, ctx, env, files, STEP_LIMIT_S)[0]

    def test_a_step_with_no_shell_runs_without_pipefail(self):
        self.assertEqual(self._run({"run": self.SCRIPT}), "PASS")

    def test_an_explicit_bash_shell_keeps_pipefail(self):
        self.assertEqual(self._run({"run": self.SCRIPT, "shell": "bash"}), "FAIL")

    def test_job_and_workflow_defaults_count_as_explicit(self):
        defaults = {"defaults": {"run": {"shell": "bash"}}}
        self.assertEqual(self._run({"run": self.SCRIPT}, job=defaults), "FAIL")
        self.assertEqual(self._run({"run": self.SCRIPT}, wf=defaults), "FAIL")

    def test_a_failing_command_still_fails_a_step_with_no_shell(self):
        self.assertEqual(self._run({"run": "false\necho never"}), "FAIL")


class RunnerEnvironmentTests(unittest.TestCase):
    """This Mac mirrors a self-hosted runner: github-hosted-only steps skip (25/09/2026)."""

    def test_runner_os_matches_the_execution_host_in_context_and_environment(self):
        import tempfile
        from unittest.mock import patch
        root = Path(tempfile.mkdtemp())
        for platform, expected in (("linux", "Linux"), ("darwin", "macOS"), ("win32", "Windows")):
            with patch.object(mirror.sys, "platform", platform):
                ctx = mirror.Ctx(root, "b", "h", "br", "main")
                self.assertEqual(ctx.values["runner.os"], expected)
                self.assertEqual(mirror.base_env(root, ctx, {})["RUNNER_OS"], expected)

    def test_platform_scoped_exemptions_do_not_hide_linux_steps(self):
        import tempfile
        from unittest.mock import patch
        root = Path(tempfile.mkdtemp())
        config = root / mirror.EXEMPT_FILE
        config.parent.mkdir()
        config.write_text(json.dumps({"exempt": [
            {"reason": "macOS provisioning", "runner_os": "macOS", "step": "mac"},
            {"reason": "declared cross-platform gap", "test_gap": True, "step": "gap"}]}))
        with patch.object(mirror, "GLOBAL_EXEMPT_DIR", root / "absent"):
            for platform, names in (("linux", ["gap"]), ("darwin", ["mac", "gap"])):
                with patch.object(mirror.sys, "platform", platform):
                    self.assertEqual([e["step"] for e in mirror.load_exemptions(root)], names)

    def test_hosted_only_steps_skip_and_self_hosted_steps_run(self):
        import tempfile
        ctx = mirror.Ctx(Path(tempfile.mkdtemp()), "b", "h", "br", "main")
        self.assertFalse(ctx.condition("runner.environment == 'github-hosted'"))
        self.assertTrue(ctx.condition("runner.environment == 'self-hosted'"))

    def test_each_job_gets_an_empty_home_like_a_runner(self):
        # 25/09/2026: with the real HOME, tests reading ~/.claude passed here and failed on the Mini
        import os, tempfile
        root = Path(tempfile.mkdtemp())
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        env = mirror.base_env(root, ctx, {})
        self.assertNotEqual(Path(env["HOME"]).resolve(), Path.home().resolve())
        self.assertEqual(os.listdir(env["HOME"]), [])

    def test_each_job_gets_a_temp_dir_with_no_symlink_in_its_path(self):
        # 17/10/2026: macOS /tmp and /var are symlinks; a runner's temp dir is not
        import os, tempfile
        root = Path(tempfile.mkdtemp())
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        env = mirror.base_env(root, ctx, {})
        self.assertTrue(os.path.isdir(env["TMPDIR"]))
        self.assertEqual(os.path.realpath(env["TMPDIR"]), env["TMPDIR"])
        # a runner's /tmp has no spaces; the Mini's SSD scratch path does
        self.assertNotIn(" ", env["TMPDIR"])

    def test_the_context_keeps_every_value_workflows_can_read(self):
        # round 28: a comment placed mid-line silently dropped github.repository_owner
        import tempfile
        ctx = mirror.Ctx(Path(tempfile.mkdtemp()), "b", "h", "br", "main")
        for key in ("github.event_name", "github.sha", "github.head_ref", "github.base_ref",
                    "github.ref", "github.workspace", "github.event.pull_request.base.sha",
                    "github.event.pull_request.head.sha", "github.event.pull_request.head.ref",
                    "github.event.pull_request.base.ref", "runner.os", "runner.environment",
                    "runner.temp", "github.repository_owner"):
            self.assertIn(key, ctx.values)
        self.assertEqual(ctx.values["github.repository_owner"], "CleanExpo")


class SelfHostedPythonStepTests(unittest.TestCase):
    """The workflows' own Python steps, read from the YAML and run (round 27, P1)."""

    WORKFLOWS = [SCRIPTS.parents[2] / ".github" / "workflows" / n
                 for n in ("estate-checks.yml", "enforcement-loop.yml")]

    def _steps(self, path):
        import yaml
        jobs = yaml.safe_load(path.read_text())["jobs"]
        job = jobs.get("checks") or jobs["installer"]
        return job["steps"]

    def test_setup_python_is_hosted_only(self):
        for wf in self.WORKFLOWS:
            setup = [s for s in self._steps(wf) if "setup-python" in str(s.get("uses", ""))]
            self.assertEqual([s.get("if") for s in setup], ["runner.environment == 'github-hosted'"], wf.name)

    @staticmethod
    def _other_python():
        import os, shutil, subprocess
        return next((p for p in ("/usr/bin/python3", shutil.which("python3.9"), shutil.which("python3.12"))
                     if p and os.path.exists(p)
                     and subprocess.run([p, "-c", "import sys; exit(sys.version_info[:2] == (3, 11))"]).returncode == 0),
                    None)

    def test_a_python311_that_is_really_another_version_stops_the_job(self):
        # round 28: with --clear alone, deleting the version assertion left every test green
        import os, subprocess, tempfile
        other = self._other_python()
        if not other:
            self.skipTest("needs a python that is not 3.11")
        for wf in self.WORKFLOWS:
            step = next(s for s in self._steps(wf) if s.get("name") == "Python 3.11 without sudo (self-hosted)")
            temp = Path(tempfile.mkdtemp())
            shim = temp / "shim"
            shim.mkdir()
            # A python3.11 on PATH that is not 3.11. A wrapper, not a symlink: macOS's
            # /usr/bin/python3 picks its tool by the name it is called with, so a link named
            # python3.11 finds a real 3.11 and the control could not go red.
            real = subprocess.run([other, "-c", "import sys; print(sys.executable)"],
                                  capture_output=True, text=True).stdout.strip()
            (shim / "python3.11").write_text(f'#!/bin/sh\nexec "{real}" "$@"\n')
            (shim / "python3.11").chmod(0o755)
            gh_path = temp / "GITHUB_PATH"
            gh_path.write_text("")
            r = subprocess.run(["bash", "-e", "-c", step["run"]], capture_output=True, text=True,
                               env=dict(os.environ, PATH=f"{shim}:{os.environ['PATH']}",
                                        RUNNER_TEMP=str(temp), GITHUB_PATH=str(gh_path)))
            self.assertNotEqual(r.returncode, 0, f"{wf.name} accepted a non-3.11 python")
            self.assertEqual(gh_path.read_text(), "", f"{wf.name} put a non-3.11 python on PATH")

    def test_a_leftover_venv_of_another_python_is_replaced_or_refused(self):
        import os, shutil, subprocess, tempfile
        py311 = shutil.which("python3.11")
        other = self._other_python()
        if not (py311 and other):
            self.skipTest("needs python3.11 and one other python")
        for wf in self.WORKFLOWS:
            step = next(s for s in self._steps(wf) if s.get("name") == "Python 3.11 without sudo (self-hosted)")
            temp = Path(tempfile.mkdtemp())
            subprocess.run([other, "-m", "venv", str(temp / "py311")], check=True)  # the leftover
            gh_path = temp / "GITHUB_PATH"
            gh_path.write_text("")
            r = subprocess.run(["bash", "-e", "-c", step["run"]], capture_output=True, text=True,
                               env=dict(os.environ, RUNNER_TEMP=str(temp), GITHUB_PATH=str(gh_path)))
            if r.returncode == 0:
                v = subprocess.run([str(temp / "py311" / "bin" / "python"), "-c",
                                    "import sys; print(sys.version_info[:2])"], capture_output=True, text=True)
                self.assertEqual(v.stdout.strip(), "(3, 11)", f"{wf.name} kept the leftover interpreter")


class NestedLockTests(unittest.TestCase):
    """A mirror run by a step of a running mirror must not wait for its parent's lock."""

    def _run_returns(self, nested):
        # A real run, not `--help`: since 22/10/2026 `--help` answers before the lock is
        # touched, so it can no longer tell a run that waits from one that does not.
        import fcntl, os, subprocess, tempfile
        home = Path(tempfile.mkdtemp())
        state = home / ".local" / "state" / "pr-release-gate" / "ci-mirror"
        state.mkdir(parents=True)
        (state / ".last-sweep").touch()  # a run that just swept: this one must not touch real temp dirs
        repo = home / "repo"
        (repo / ".github" / "workflows").mkdir(parents=True)
        (repo / ".github" / "workflows" / "ci.yml").write_text(
            "on: pull_request\njobs:\n  j:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - run: \"true\"\n")
        for cmd in (["init", "-q", "-b", "main"], ["add", "."],
                    ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"],
                    ["update-ref", "refs/remotes/origin/main", "HEAD"]):
            subprocess.run(["git", "-C", str(repo), *cmd], check=True, capture_output=True)
        report = home / "report.json"
        held = open(state / ".mirror.lock", "w")
        fcntl.flock(held, fcntl.LOCK_EX)  # the parent run
        import yaml  # a fake HOME hides user site-packages, so hand the child yaml's path
        env = dict(os.environ, HOME=str(home),
                   PYTHONPATH=str(Path(yaml.__file__).resolve().parent.parent))
        env.pop("CI_MIRROR_NESTED", None)
        env["PR_RELEASE_GATE_MIN_FREE_GB"] = "0"  # this probes the lock, not the disk (RA-7876)
        env["CI_MIRROR_SLOTS"] = "1"  # one slot, so the parent's lock is the whole machine's
        if nested:
            env["CI_MIRROR_NESTED"] = "1"
        # Decided by what the run does, never by a stopwatch (UNI-3598: the old 15 s limit
        # called a slow, loaded runner "waited"). A run that does not wait finishes while the
        # parent's lock is still held. A run that waits says it is queued, is still running
        # with no report through a hold window, and finishes only after the lock is released.
        import threading, time
        out_file = home / "child.out"
        lines, queued = [], threading.Event()
        with open(out_file, "w") as out_fh:
            proc = subprocess.Popen([sys.executable, str(SCRIPTS / "ci_mirror.py"), "--repo",
                                     str(repo), "--json", str(report)],
                                    env=env, stdout=out_fh, stderr=subprocess.PIPE, text=True)

        def read_stderr():
            for line in proc.stderr:
                lines.append(line)
                if "queued for the machine-wide mirror lock" in line:
                    queued.set()

        reader = threading.Thread(target=read_stderr, daemon=True)
        reader.start()
        said = lambda: out_file.read_text()[-500:] + "".join(lines)[-500:]
        try:
            if nested:
                try:
                    proc.wait(timeout=120)
                except subprocess.TimeoutExpired:
                    self.fail("a run that should not wait for the lock was still running after 120 s")
                waited = False
            else:
                deadline = time.monotonic() + 120
                while not queued.is_set() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(queued.is_set(), "the run never queued for the held lock: " + said())
                hold_until = time.monotonic() + 5
                while time.monotonic() < hold_until:
                    self.assertIsNone(proc.poll(), "the run ended while the lock was held: " + said())
                    self.assertFalse(report.exists(), "the run ran while the lock was held")
                    time.sleep(0.1)
                held.close()  # the parent finishes; only now may the waiting run go
                try:
                    proc.wait(timeout=120)
                except subprocess.TimeoutExpired:
                    self.fail("the run did not take the lock after it was released: " + said())
                waited = True
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            held.close()
            reader.join(timeout=10)
        # a crash before the lock would also "return"; only a run that reached a verdict counts
        self.assertEqual(json.loads(report.read_text())["verdict"], "PASS", said())
        return not waited

    def test_a_nested_run_does_not_wait_for_the_parent_lock(self):
        self.assertTrue(self._run_returns(nested=True))

    def test_an_unrelated_run_still_waits_for_the_lock(self):
        self.assertFalse(self._run_returns(nested=False))


class OrExpressionTests(unittest.TestCase):
    """`a || b` between two context names is evaluated, not exempted (review of 1039c340:
    Synthex receipt-verify.yml was skipped although the mirror held both SHAs)."""

    def ctx(self):
        import tempfile
        return mirror.Ctx(Path(tempfile.mkdtemp()), "base1", "head1", "br", "main")

    def test_left_value_wins_when_set(self):
        c = self.ctx()
        c.values["github.sha"] = "merge1"
        self.assertEqual(c.sub("${{ github.event.pull_request.head.sha || github.sha }}"), "head1")

    def test_right_value_used_when_left_is_empty(self):
        c = self.ctx()
        c.values["github.event.pull_request.head.sha"] = ""
        self.assertEqual(c.sub("${{ github.event.pull_request.head.sha || github.sha }}"), "head1")

    def test_unresolvable_right_is_not_needed_when_left_is_set(self):
        self.assertEqual(self.ctx().sub("${{ github.event.pull_request.base.sha || github.event.before }}"),
                         "base1")

    def test_unresolvable_right_still_refuses_when_left_is_empty(self):
        c = self.ctx()
        c.values["github.event.pull_request.base.sha"] = ""
        with self.assertRaises(mirror.Unrunnable):
            c.sub("${{ github.event.pull_request.base.sha || github.event.before }}")

    def test_a_secret_on_either_side_is_still_refused(self):
        for expr in ("secrets.X || github.sha", "github.sha || secrets.X"):
            with self.assertRaises(mirror.Unrunnable):
                self.ctx().sub("${{ %s }}" % expr)


PINNED = "9418214df1f2c4b8128c770156c409013b07d6b9"


class PinnedActionExemptionTests(unittest.TestCase):
    """RA-8310: a dependency bot re-pins an action; its exemption must keep matching."""

    def entries(self, *steps):
        return [{"workflow": "security.yml", "job": "code-scan", "step": s,
                 "reason": "r", "kind": "exempt"} for s in steps]

    def lookup(self, exempts, step, name=None):
        """What run_steps does: the step's own name, else its `uses` text."""
        return mirror.exemption_entry(exempts, "security.yml", "code-scan",
                                      mirror.step_name(step, 0), step)

    def test_a_pinned_unnamed_uses_step_matches_the_version_in_the_entry(self):
        ex = self.entries("github/codeql-action/init@v3")
        step = {"uses": f"github/codeql-action/init@{PINNED}"}
        self.assertIs(self.lookup(ex, step), ex[0])

    def test_a_different_action_does_not_match(self):
        ex = self.entries("github/codeql-action/init@v3")
        step = {"uses": f"github/codeql-action/analyze@{PINNED}"}
        self.assertIsNone(self.lookup(ex, step))

    def test_a_longer_action_path_with_the_same_prefix_does_not_match(self):
        ex = self.entries("github/codeql-action@v3")
        step = {"uses": f"github/codeql-action/init@{PINNED}"}
        self.assertIsNone(self.lookup(ex, step))

    def test_a_named_step_stays_an_exact_name_match(self):
        ex = self.entries("github/codeql-action/init@v3")
        step = {"name": "Start CodeQL", "uses": f"github/codeql-action/init@{PINNED}"}
        self.assertIsNone(self.lookup(ex, step))
        ex = self.entries("Start CodeQL")
        self.assertIs(self.lookup(ex, step), ex[0])

    def test_workflow_and_job_still_have_to_match(self):
        ex = self.entries("github/codeql-action/init@v3")
        step = {"uses": f"github/codeql-action/init@{PINNED}"}
        self.assertIsNone(mirror.exemption_entry(ex, "other.yml", "code-scan",
                                                 mirror.step_name(step, 0), step))
        self.assertIsNone(mirror.exemption_entry(ex, "security.yml", "other",
                                                 mirror.step_name(step, 0), step))

    def test_star_and_exact_name_behave_as_before(self):
        ex = self.entries("*")
        self.assertIs(mirror.exemption_entry(ex, "security.yml", "code-scan", "x"), ex[0])
        ex = self.entries("Upload coverage")
        self.assertIs(mirror.exemption_entry(ex, "security.yml", "code-scan", "Upload coverage"), ex[0])
        self.assertIsNone(mirror.exemption_entry(ex, "security.yml", "code-scan", "Other"))

    def test_an_unavailable_pin_is_still_found_as_unavailable(self):
        ex = [{"workflow": "security.yml", "job": "code-scan", "step": "acme/tool@v1",
               "reason": "r", "kind": "unavailable", "host": "x"}]
        job = {"steps": [{"uses": f"acme/tool@{PINNED}"}]}
        hits = mirror.unavailable_steps(ex, "security.yml", "code-scan", job)
        self.assertEqual([n for n, _ in hits], [f"acme/tool@{PINNED}"])

    def test_remote_action_path_accepts_only_strict_remote_references(self):
        good = {
            "github/codeql-action/init@v3": "github/codeql-action/init",
            f"github/codeql-action/init@{PINNED}": "github/codeql-action/init",
            "org/repo/.github/workflows/x.yml@v1": "org/repo/.github/workflows/x.yml",
            "actions/checkout@refs/tags/v4": "actions/checkout",
            "Org/Repo@v1.2-rc_1": "Org/Repo",
        }
        for text, path in good.items():
            with self.subTest(text=text):
                self.assertEqual(mirror.remote_action_path(text), path)
        bad = ["./.github/actions/@upload", "./local/action", "./local/action@v1",
               "docker://alpine@sha256:abc", "org/action", "org/action@v1@v2", "org@v1",
               "", None, "org/ac tion@v1", "org/action@v 1", "org/../x@v1", "org/./x@v1",
               "/org/x@v1", "org//x@v1", "org/x@", "org/x@v1:y", "org/x@v1\n"]
        for text in bad:
            with self.subTest(text=text):
                self.assertIsNone(mirror.remote_action_path(text))

    def test_a_different_local_action_with_an_at_in_the_path_does_not_match(self):
        """Review of 3e9a008f: both sides split to './.github/actions/' at the first @."""
        ex = self.entries("./.github/actions/@upload")
        step = {"uses": "./.github/actions/@scan"}
        self.assertIsNone(self.lookup(ex, step))
        step = {"uses": "./.github/actions/@upload"}
        self.assertIs(self.lookup(ex, step), ex[0])  # identical text still matches exactly

    def test_a_local_action_is_exact_only_even_at_another_version(self):
        ex = self.entries("./.github/actions/up@v1")
        self.assertIsNone(self.lookup(ex, {"uses": "./.github/actions/up@v2"}))

    def test_docker_and_unversioned_and_double_at_references_are_exact_only(self):
        ex = self.entries("docker://alpine@sha256:abc")
        self.assertIsNone(self.lookup(ex, {"uses": "docker://alpine@sha256:def"}))
        ex = self.entries("org/action@v1@v2")
        self.assertIsNone(self.lookup(ex, {"uses": "org/action@v1@v3"}))
        ex = self.entries("org/action@v1")
        self.assertIsNone(self.lookup(ex, {"uses": "org/action"}))

    def test_reusable_workflow_pin_matches_but_a_different_path_or_case_does_not(self):
        ex = self.entries("org/repo/.github/workflows/x.yml@v1")
        self.assertIs(self.lookup(ex, {"uses": f"org/repo/.github/workflows/x.yml@{PINNED}"}), ex[0])
        ex = self.entries("org/repo@v1")
        self.assertIsNone(self.lookup(ex, {"uses": f"org/repo/sub@{PINNED}"}))
        ex = self.entries("Org/Repo@v1")
        self.assertIsNone(self.lookup(ex, {"uses": f"org/repo@{PINNED}"}))

    def test_the_shipped_dr_nrpg_entries_resolve_for_the_pinned_steps(self):
        """Real file, no edits: the @v3 / @main entries must still cover the pinned steps."""
        data = json.loads((EXEMPT_DIR / "CleanExpo__DR-NRPG.json").read_text())
        ex = [{**e, "kind": "exempt"} for e in data["exempt"]]
        cases = [
            ("code-scan", f"github/codeql-action/init@{PINNED}"),
            ("code-scan", f"github/codeql-action/autobuild@{PINNED}"),
            ("code-scan", f"github/codeql-action/analyze@{PINNED}"),
            ("secrets-scan", "trufflesecurity/trufflehog@" + "a" * 40),
        ]
        for job, uses in cases:
            step = {"uses": uses}
            with self.subTest(uses=uses):
                got = mirror.exemption_entry(ex, "security.yml", job, mirror.step_name(step, 0), step)
                self.assertIsNotNone(got)
                self.assertEqual(mirror.action_id(got["step"]), mirror.action_id(uses))

    def test_an_in_repo_exemption_file_goes_through_the_same_matcher(self):
        """Disaster-Recovery keeps .github/ci-mirror.exempt.json in the repo itself."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / mirror.EXEMPT_FILE
            f.parent.mkdir(parents=True)
            f.write_text(json.dumps({"exempt": [{
                "workflow": "gitleaks.yml", "job": "gitleaks",
                "step": "gitleaks/gitleaks-action@v2", "reason": "r", "test_gap": True}]}))
            ex = mirror.load_exemptions(Path(d))
        step = {"uses": "gitleaks/gitleaks-action@ff98106e4c7b2bc287b24eaf42907196329070c7"}
        got = mirror.exemption_entry(ex, "gitleaks.yml", "gitleaks", mirror.step_name(step, 0), step)
        self.assertIsNotNone(got)
        self.assertIs(got.get("test_gap"), True)  # the whole entry, so the flag still applies
        self.assertIsNone(mirror.exemption_problem(got, [(step, mirror.step_name(step, 0))]))


if __name__ == "__main__":
    unittest.main()
