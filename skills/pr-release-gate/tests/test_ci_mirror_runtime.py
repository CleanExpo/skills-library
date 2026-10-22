"""A provisioned `.venv-py<version>` wins over a bare interpreter (UNI-2796, 28/09/2026).

The replay SKIPs setup steps, so a bare pinned interpreter has none of the job's
packages. Pi-Dev-Ops pins 3.12 in ci.yml and 3.11 in smoke_test.yml.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402


def tearDownModule():
    # every Ctx and job HOME made here is a registered scratch dir (12/10/2026)
    mirror.discard_scratch()


CTX = SimpleNamespace(sub=lambda text: text)


def _step(pin: str) -> dict:
    return {"uses": "actions/setup-python@v5", "with": {"python-version": pin}}


def _fake_bin(bin_dir: Path, reports: str, names=("python", "python3")) -> Path:
    """Interpreters in `bin_dir` whose `--version` prints `Python <reports>`."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        exe = bin_dir / name
        exe.write_text(f"#!/bin/sh\necho 'Python {reports}'\n")
        exe.chmod(0o755)
    return bin_dir


def _venv(ws: str, pin: str, reports: str, names=("python", "python3")) -> Path:
    return _fake_bin(Path(ws) / f".venv-py{pin}" / "bin", reports, names)


class PinnedVenvTests(unittest.TestCase):
    def _check(self, ws: str, pin: str, path: str = "/usr/bin:/bin"):
        env = {"PATH": path, "GITHUB_WORKSPACE": ws}
        return mirror.check_runtime(_step(pin), CTX, env), env

    def test_pinned_venv_in_the_workspace_goes_first_on_path(self):
        with tempfile.TemporaryDirectory() as ws:
            bin_dir = _venv(ws, "3.99", "3.99.1")
            note, env = self._check(ws, "3.99")
            self.assertIsNone(note)
            self.assertEqual(env["PATH"].split(":")[0], str(bin_dir))

    def test_a_pin_matches_whole_version_parts_not_a_text_prefix(self):
        with tempfile.TemporaryDirectory() as ws:
            _venv(ws, "3.99.1", "3.99.10")
            note, env = self._check(ws, "3.99.1")
            self.assertIn("none installed", note)
            self.assertEqual(env["PATH"], "/usr/bin:/bin")

    def test_a_default_python_sharing_only_a_text_prefix_does_not_block_the_venv(self):
        with tempfile.TemporaryDirectory() as ws:
            default = _fake_bin(Path(ws) / "default", "3.99.10")
            bin_dir = _venv(ws, "3.99.1", "3.99.1")
            note, env = self._check(ws, "3.99.1", f"{default}:/usr/bin:/bin")
            self.assertIsNone(note)
            self.assertEqual(env["PATH"].split(":")[0], str(bin_dir))

    def test_a_venv_without_python3_is_not_used(self):
        with tempfile.TemporaryDirectory() as ws:
            _venv(ws, "3.99", "3.99.1", names=("python",))
            note, env = self._check(ws, "3.99")
            self.assertIn("pins Python 3.99; none installed", note)
            self.assertEqual(env["PATH"], "/usr/bin:/bin")

    def test_a_venv_reporting_another_version_is_not_used(self):
        with tempfile.TemporaryDirectory() as ws:
            _venv(ws, "3.99", "3.11.4")
            note, env = self._check(ws, "3.99")
            self.assertIn("pins Python 3.99; none installed", note)
            self.assertEqual(env["PATH"], "/usr/bin:/bin")

    def test_without_the_venv_a_missing_interpreter_still_warns(self):
        with tempfile.TemporaryDirectory() as ws:
            note, env = self._check(ws, "3.99")
            self.assertIn("pins Python 3.99; none installed", note)
            self.assertEqual(env["PATH"], "/usr/bin:/bin")


class DiskFloorTests(unittest.TestCase):
    """RA-7876: the mirror refuses below PR_RELEASE_GATE_MIN_FREE_GB, writes a report saying
    so, and does it BEFORE taking the mirror lock, so a refusal never waits out another run.

    Driven as a subprocess through the environment: that is how the gate runs the mirror,
    and a patch in this process would never reach it."""

    def test_disk_floor_refusal_writes_a_report_and_does_not_wait_for_the_lock(self):
        import fcntl
        import json
        import os
        import subprocess
        mirror.STATE.mkdir(parents=True, exist_ok=True)
        holder = open(mirror.STATE / ".mirror.lock", "w")
        try:
            try:
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass  # a real mirror holds it: the lock is busy either way, which is the point
            with tempfile.TemporaryDirectory() as raw:
                out = Path(raw) / "report.json"
                # real HOME: no stale sweep of this machine's temp dirs inside a 60 s test
                env = {**os.environ, "PR_RELEASE_GATE_MIN_FREE_GB": "1e12",
                       "CI_MIRROR_STALE_HOURS": "0"}
                env.pop("CI_MIRROR_NESTED", None)
                proc = subprocess.run(
                    [sys.executable, str(SCRIPTS / "ci_mirror.py"), "--repo", raw,
                     "--json", str(out)],
                    env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("PR_RELEASE_GATE_MIN_FREE_GB", proc.stdout + proc.stderr)
                report = json.loads(out.read_text())
                self.assertEqual(report["verdict"], "REFUSED-DISK")
                self.assertIn("GB free", report["results"][0]["detail"])
        finally:
            holder.close()


class PlaywrightBrowserTests(unittest.TestCase):
    """The replay skips `npx playwright install` and empties HOME, so it must point a
    job at the browsers already on this machine (Pi-Dev-Ops placecards-e2e, 04/10/2026)."""

    def test_finds_the_macos_cache_under_the_real_home(self):
        with tempfile.TemporaryDirectory() as home:
            cache = Path(home) / "Library/Caches/ms-playwright"
            cache.mkdir(parents=True)
            self.assertEqual(mirror.playwright_browsers({}, Path(home), "darwin"), str(cache))

    def test_finds_the_linux_cache(self):
        with tempfile.TemporaryDirectory() as home:
            cache = Path(home) / ".cache/ms-playwright"
            cache.mkdir(parents=True)
            self.assertEqual(mirror.playwright_browsers({}, Path(home), "linux"), str(cache))

    def test_an_explicit_path_wins(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(mirror.playwright_browsers({"PLAYWRIGHT_BROWSERS_PATH": "/b"}, Path(home), "darwin"), "/b")

    def test_no_cache_sets_nothing(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertIsNone(mirror.playwright_browsers({}, Path(home), "darwin"))


class BrowserCloneTests(unittest.TestCase):
    """The job gets a COPY inside its own empty HOME, never a path into the real home
    (review of fdef1e3: the real cache path let a job walk up to the real ~/.claude)."""

    def test_the_copy_lives_in_the_job_home_and_names_no_real_path(self):
        with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as job_home:
            src = Path(real) / "Library/Caches/ms-playwright"
            (src / "chromium-1").mkdir(parents=True)
            (src / "chromium-1" / "chrome").write_text("bin")
            copy = mirror.clone_browsers(str(src), job_home, sys.platform)
            self.assertIsNotNone(copy)
            self.assertTrue(Path(copy).resolve().is_relative_to(Path(job_home).resolve()))
            self.assertNotIn(real, copy)
            self.assertFalse(Path(copy).is_symlink())
            self.assertEqual((Path(copy) / "chromium-1" / "chrome").read_text(), "bin")

    def test_a_failed_copy_gives_no_browser(self):
        with tempfile.TemporaryDirectory() as job_home:
            self.assertIsNone(mirror.clone_browsers("/does/not/exist", job_home, sys.platform))
            self.assertFalse((Path(job_home) / "ms-playwright").exists())

    def test_only_playwright_jobs_get_browsers(self):
        self.assertTrue(mirror.job_uses_playwright({"steps": [{"run": "npx playwright test"}]}))
        self.assertFalse(mirror.job_uses_playwright({"steps": [{"run": "npm test"}, {"uses": "actions/checkout@v4"}]}))


def _git_repo(d: str) -> Path:
    import subprocess
    subprocess.run(["git", "init", "-q", d], check=True)
    (Path(d) / "f").write_text("x")
    subprocess.run(["git", "-C", d, "add", "."], check=True)
    subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"], check=True)
    return Path(d)


class BrowserCopyJobTests(unittest.TestCase):
    """Whole-job regressions for the review of 4915d44."""

    def _run(self, root: Path, src: Path, wf: dict, step: str) -> list:
        from unittest import mock
        results: list = []
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        job = {"runs-on": "self-hosted", "steps": [{"name": "s", "run": step}]}
        with mock.patch.object(mirror, "playwright_browsers", return_value=str(src)):
            mirror.run_job("w.yml", wf, "j", job, root, ctx, [], results)
        return results

    def test_a_link_out_of_the_cache_means_no_browser(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as real:
            root = _git_repo(d)
            secret = Path(real) / ".claude" / "private"
            secret.parent.mkdir()
            secret.write_text("REAL_HOME_READ")
            src = Path(real) / "ms-playwright" / "chromium-1"
            src.mkdir(parents=True)
            (src / "escape").symlink_to(secret)
            res = self._run(root, src.parent, {}, 'test -z "$PLAYWRIGHT_BROWSERS_PATH"  # playwright')
            self.assertEqual([r["status"] for r in res if r["step"] == "s"], ["PASS"])

    def test_cleanup_ignores_a_home_the_workflow_sets(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as real, \
                tempfile.TemporaryDirectory() as external:
            root = _git_repo(d)
            src = Path(real) / "ms-playwright"
            (src / "chromium-1").mkdir(parents=True)
            keep = Path(external) / "ms-playwright" / "keep"
            keep.parent.mkdir()
            keep.write_text("theirs")
            res = self._run(root, src, {"env": {"HOME": external}}, 'test -d "$PLAYWRIGHT_BROWSERS_PATH"  # playwright')
            self.assertEqual([r["status"] for r in res if r["step"] == "s"], ["PASS"])
            self.assertTrue(keep.exists())

    def test_a_passing_step_keeps_its_whole_output(self):
        # round 23: a 25-line tail named 12 of 13 passing tests; the full log must exist on PASS
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as real:
            root = _git_repo(d)
            src = Path(real) / "ms-playwright"
            src.mkdir()
            res = self._run(root, src, {}, "for i in $(seq 1 40); do echo line-$i; done  # playwright")
            step = [r for r in res if r["step"] == "s"][0]
            self.assertEqual(step["status"], "PASS")
            log = Path(step["detail"].split("(full output: ")[1].split(")")[0])
            self.assertIn("line-1\n", log.read_text())
            log.unlink()


class PinnedBrowserBuildTests(unittest.TestCase):
    """The candidate's pinned Playwright needs a browser build the host cache may lack
    (Pi-Dev-Ops placecards-e2e: 1.63.0 needs chromium-1243, the host had 1223/1228/1234;
    04/10 and 22/10/2026). The mirror must install that build with the candidate's own
    CLI into the shared cache, or FAIL naming the environment, never the tests."""

    INSTALL = {"name": "Install Playwright Chromium", "run": "npx playwright install --with-deps chromium"}
    E2E = {"name": "e2e", "run": 'test -f "$PLAYWRIGHT_BROWSERS_PATH/chromium-1243/chrome"'}
    GOOD = ('echo "$@" > "$PLAYWRIGHT_BROWSERS_PATH/../args"\n'
            'echo "HOME=$HOME CANARY=${CI_MIRROR_TEST_CANARY:-unset}" > "$PLAYWRIGHT_BROWSERS_PATH/../seen"\n'
            'mkdir -p "$PLAYWRIGHT_BROWSERS_PATH/chromium-1243"\n'
            'echo bin > "$PLAYWRIGHT_BROWSERS_PATH/chromium-1243/chrome"\n')

    def setUp(self):
        self.stub = Path(tempfile.mkdtemp()) / "playwright"

    def _run(self, cli_body, steps=None, install_cli=True):
        import os
        from unittest import mock
        d = tempfile.mkdtemp()
        cache = Path(tempfile.mkdtemp()) / "ms-playwright"
        (cache / "chromium-1223").mkdir(parents=True)  # the host has an older build only
        root = _git_repo(d)
        if cli_body is not None:
            self.stub.write_text("#!/bin/sh\n" + cli_body)
            self.stub.chmod(0o755)
            if install_cli:
                cli = root / "dashboard" / "node_modules" / ".bin" / "playwright"
                cli.parent.mkdir(parents=True)
                cli.write_bytes(self.stub.read_bytes())
                cli.chmod(0o755)
        job = {"runs-on": "ubuntu-latest", "defaults": {"run": {"working-directory": "dashboard"}},
               "steps": steps or [self.INSTALL, self.E2E]}
        (root / "dashboard").mkdir(exist_ok=True)
        results: list = []
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": str(cache),
                                          "CI_MIRROR_TEST_CANARY": "planted-not-a-secret"}):
            mirror.run_job("w.yml", {}, "e2e", job, root, ctx, [], results)
        return results, cache, root

    def _statuses(self, res):
        return [(r["step"], r["status"]) for r in res]

    def test_the_missing_build_is_installed_by_the_candidates_own_cli(self):
        res, cache, _ = self._run(self.GOOD)
        self.assertEqual(self._statuses(res), [("Install Playwright Chromium", "SKIP-setup"),
                                               ("e2e", "PASS")], res)
        self.assertTrue((cache / "chromium-1243" / "chrome").is_file())  # shared, persists
        self.assertEqual((cache.parent / "args").read_text().split(), ["install", "chromium"])

    def test_the_cli_gets_the_jobs_isolation_not_the_gates_env(self):
        # review of b8c1cf40, P1: the CLI saw the real HOME and every gate variable
        res, cache, _ = self._run(self.GOOD)
        seen = (cache.parent / "seen").read_text()
        self.assertIn("CANARY=unset", seen)
        self.assertNotIn(f"HOME={Path.home()} ", seen)

    def test_a_cli_the_jobs_own_npm_ci_creates_is_used(self):
        # review of b8c1cf40, P1: a fresh checkout gets node_modules from the job's npm ci
        res, cache, _ = self._run(self.GOOD, install_cli=False, steps=[
            {"name": "npm ci (stand-in)",
             "run": f"mkdir -p node_modules/.bin && cp {self.stub} node_modules/.bin/playwright"},
            self.INSTALL, self.E2E])
        self.assertEqual([s for _, s in self._statuses(res)], ["PASS", "SKIP-setup", "PASS"], res)

    def test_install_deps_is_not_a_browser_install(self):
        # review of b8c1cf40, P1: `install\b` read install-deps as `install -deps`
        res, cache, _ = self._run('echo "$@" > "$PLAYWRIGHT_BROWSERS_PATH/../args"\nexit 1\n', steps=[
            {"name": "deps", "run": "npx playwright install-deps chromium"},
            {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("deps", "SKIP-setup"), ("e2e", "PASS")], res)
        self.assertFalse((cache.parent / "args").exists())

    def test_an_unparseable_install_line_fails_that_job_only(self):
        # review of b8c1cf40, P1: shlex ValueError crashed the whole mirror
        res, _, _ = self._run(self.GOOD, steps=[
            {"name": "pw", "run": 'npx playwright install "chromium'}, self.E2E])
        self.assertEqual(self._statuses(res), [("pw", "FAIL"), ("e2e", "SKIP-filter")], res)
        self.assertIn("environment: missing Playwright browser build", res[0]["detail"])

    def test_a_continued_install_line_is_joined_and_installed(self):
        # review of e8808db1, P0: the old form never reached the install and asserted nothing.
        # A trailing backslash before the block's newline: without the join, shlex raises
        # "No escaped character" and the step FAILs.
        res, cache, _ = self._run(self.GOOD, steps=[
            {"name": "pw", "run": "npx playwright install chromium \\\n"}, self.E2E])
        self.assertEqual(self._statuses(res), [("pw", "SKIP-setup"), ("e2e", "PASS")], res)
        self.assertEqual((cache.parent / "args").read_text().split(), ["install", "chromium"])

    def test_a_cli_outside_the_workspace_is_never_run(self):
        # review of b8c1cf40, warning: the confinement check was lexical, so ../ escaped it
        outside = Path(tempfile.mkdtemp())
        marker = outside / "ran"
        cli = outside / "node_modules" / ".bin" / "playwright"
        cli.parent.mkdir(parents=True)
        cli.write_text(f"#!/bin/sh\ntouch {marker}\n")
        cli.chmod(0o755)
        rel = os.path.relpath(outside, tempfile.gettempdir())
        res, _, _ = self._run(None, steps=[
            {"name": "pw", "working-directory": f"../{rel}", "run": "npx playwright install chromium"}])
        self.assertFalse(marker.exists())
        self.assertEqual(self._statuses(res), [("pw", "FAIL")], res)

    def test_a_failed_install_fails_as_the_environment_not_the_tests(self):
        res, _, _ = self._run('echo "download failed: offline" >&2\nexit 1\n')
        self.assertEqual(self._statuses(res), [("Install Playwright Chromium", "FAIL"),
                                               ("e2e", "SKIP-filter")], res)
        self.assertIn("environment: missing Playwright browser build", res[0]["detail"])
        self.assertIn("offline", res[0]["detail"])

    def test_no_repo_local_cli_fails_as_the_environment(self):
        res, _, _ = self._run(None)
        self.assertEqual(self._statuses(res)[0], ("Install Playwright Chromium", "FAIL"), res)
        self.assertIn("environment: missing Playwright browser build", res[0]["detail"])


if __name__ == "__main__":
    unittest.main()
