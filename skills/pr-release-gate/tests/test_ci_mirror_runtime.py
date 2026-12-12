"""A provisioned `.venv-py<version>` wins over a bare interpreter (UNI-2796, 28/09/2026).

The replay SKIPs setup steps, so a bare pinned interpreter has none of the job's
packages. Pi-Dev-Ops pins 3.12 in ci.yml and 3.11 in smoke_test.yml.
"""
import os
import shlex
import shutil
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


# tempfile follows TMPDIR, which on the estate Macs is often on an external SSD under
# /Volumes. clone_browsers refuses an exec root there by design, so a test exec root
# must come from the boot volume or the suite fails on the machines it protects.
INTERNAL_TMP = "/private/tmp" if mirror.under_volumes(tempfile.gettempdir()) else None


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
                       "CI_MIRROR_STALE_HOURS": "0",
                       "CI_MIRROR_SLOTS": "1"}  # one slot: the held lock is the whole machine's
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
    """The job gets a COPY inside an isolated dir, never a path into the real home
    (review of fdef1e3: the real cache path let a job walk up to the real ~/.claude).
    Non-macOS without CI_MIRROR_EXEC_ROOT still places that copy in the job HOME;
    macOS uses the internal exec root (InternalExecRootTests)."""

    def test_the_copy_lives_in_the_job_home_and_names_no_real_path(self):
        with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as job_home, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as exec_root:
            src = Path(real) / "Library/Caches/ms-playwright"
            (src / "chromium-1").mkdir(parents=True)
            (src / "chromium-1" / "chrome").write_text("bin")
            env = {mirror.EXEC_MIN_FREE_ENV: "0"}
            if sys.platform == "darwin":
                env[mirror.EXEC_ROOT_ENV] = exec_root
            copy = mirror.clone_browsers(str(src), job_home, sys.platform, environ=env)
            self.assertIsNotNone(copy)
            self.addCleanup(mirror.drop_copy, copy)
            if mirror.executables_root(env, sys.platform) is None:
                self.assertTrue(Path(copy).resolve().is_relative_to(Path(job_home).resolve()))
            else:
                self.assertTrue(Path(copy).resolve().is_relative_to(Path(exec_root).resolve()))
            self.assertNotIn(real, copy)
            self.assertFalse(Path(copy).is_symlink())
            self.assertFalse(mirror.under_volumes(copy))
            self.assertEqual((Path(copy) / "chromium-1" / "chrome").read_text(), "bin")

    def test_a_failed_copy_gives_no_browser(self):
        with tempfile.TemporaryDirectory() as job_home, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as exec_root:
            env = {mirror.EXEC_MIN_FREE_ENV: "0"}
            if sys.platform == "darwin":
                env[mirror.EXEC_ROOT_ENV] = exec_root
            self.assertIsNone(mirror.clone_browsers("/does/not/exist", job_home, sys.platform,
                                                    environ=env))
            self.assertFalse((Path(job_home) / "ms-playwright").exists())

    def test_only_playwright_jobs_get_browsers(self):
        self.assertTrue(mirror.job_uses_playwright({"steps": [{"run": "npx playwright test"}]}))
        self.assertFalse(mirror.job_uses_playwright({"steps": [{"run": "npm test"}, {"uses": "actions/checkout@v4"}]}))


class InternalExecRootTests(unittest.TestCase):
    """macOS launches Playwright from the internal disk, never from /Volumes (TCC /
    sandboxd saturation on the Mini, week of 03/11/2026). Scratch stays on the SSD."""

    def _src(self, root: Path) -> Path:
        src = root / "ms-playwright"
        (src / "chromium-1").mkdir(parents=True)
        (src / "chromium-1" / "chrome").write_text("bin")
        return src

    def _env(self, exec_root: str, **extra) -> dict:
        env = {mirror.EXEC_ROOT_ENV: exec_root, mirror.EXEC_MIN_FREE_ENV: "0"}
        env.update(extra)
        return env

    def test_darwin_default_exec_root_is_the_internal_cache(self):
        with tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as home:
            got = mirror.executables_root({}, "darwin", Path(home))
            self.assertEqual(got, Path(home) / "Library/Caches/ci-mirror-executables")
            self.assertFalse(mirror.under_volumes(got))

    def test_non_macos_keeps_the_job_home_copy(self):
        self.assertIsNone(mirror.executables_root({}, "linux"))
        self.assertIsNone(mirror.executables_root({}, "win32"))

    def test_volumes_is_matched_by_path_components_not_a_prefix(self):
        self.assertTrue(mirror.under_volumes("/Volumes/Mini Mini 2T Storage/hot"))
        self.assertTrue(mirror.under_volumes("/volumes/Storage Unit"))
        self.assertTrue(mirror.under_volumes("/Volumes"))
        self.assertFalse(mirror.under_volumes("/VolumesFoo"))
        self.assertFalse(mirror.under_volumes("/tmp/ci-mirror-home-x"))

    def test_initial_clone_goes_to_the_internal_root(self):
        with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as job_home, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as exec_root:
            src = self._src(Path(real))
            copy = mirror.clone_browsers(str(src), job_home, sys.platform,
                                         environ=self._env(exec_root))
            self.assertIsNotNone(copy)
            self.addCleanup(mirror.drop_copy, copy)
            resolved = Path(copy).resolve()
            self.assertTrue(resolved.is_relative_to(Path(exec_root).resolve()))
            self.assertFalse(resolved.is_relative_to(Path(job_home).resolve()))
            self.assertFalse(mirror.under_volumes(resolved))
            self.assertEqual((resolved / "chromium-1" / "chrome").read_text(), "bin")

    def test_refresh_goes_to_the_internal_root(self):
        with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as job_home, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as exec_root:
            src = self._src(Path(real))
            env = self._env(exec_root, PLAYWRIGHT_BROWSERS_PATH=str(src))
            with mock.patch.dict(os.environ, env, clear=False):
                first = mirror.clone_browsers(str(src), job_home, sys.platform)
                self.assertIsNotNone(first)
                ctx = SimpleNamespace(browser_copy=first, job_home=job_home)
                job_env = {"PLAYWRIGHT_BROWSERS_PATH": first}
                (src / "chromium-2").mkdir()
                problem = mirror.refresh_browser_copy(ctx, job_env)
            self.assertIsNone(problem)
            self.addCleanup(mirror.drop_copy, ctx.browser_copy)
            resolved = Path(ctx.browser_copy).resolve()
            self.assertTrue(resolved.is_relative_to(Path(exec_root).resolve()))
            self.assertFalse(resolved.is_relative_to(Path(job_home).resolve()))
            self.assertFalse(Path(first).exists())
            self.assertTrue((resolved / "chromium-2").is_dir())
            self.assertEqual(job_env["PLAYWRIGHT_BROWSERS_PATH"], ctx.browser_copy)

    def test_a_refused_refresh_leaves_no_path_to_the_deleted_copy(self):
        # The old copy is dropped before the re-copy; when the re-copy is refused the
        # job must not keep naming the deleted dir for its later steps.
        with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as job_home, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as exec_root:
            src = self._src(Path(real))
            first = mirror.clone_browsers(str(src), job_home, sys.platform,
                                          environ=self._env(exec_root))
            self.assertIsNotNone(first)
            self.addCleanup(mirror.drop_copy, first)
            ctx = SimpleNamespace(browser_copy=first, job_home=job_home)
            job_env = {"PLAYWRIGHT_BROWSERS_PATH": first}
            refused = {mirror.EXEC_ROOT_ENV: "/Volumes/Storage Unit/exec",
                       mirror.EXEC_MIN_FREE_ENV: "0", "PLAYWRIGHT_BROWSERS_PATH": str(src)}
            with mock.patch.dict(os.environ, refused, clear=False):
                with self.assertRaises(mirror.Unrunnable):
                    mirror.refresh_browser_copy(ctx, job_env)
            self.assertFalse(Path(first).exists())
            self.assertIsNone(ctx.browser_copy)
            self.assertNotIn("PLAYWRIGHT_BROWSERS_PATH", job_env)

    def test_cleanup_removes_the_exec_copy(self):
        with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as job_home, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as exec_root:
            src = self._src(Path(real))
            copy = mirror.clone_browsers(str(src), job_home, sys.platform,
                                         environ=self._env(exec_root))
            self.assertIsNotNone(copy)
            self.assertTrue(Path(copy).exists())
            unique = Path(copy).parent
            self.assertTrue(unique.name.startswith("ci-mirror-exec-"))
            mirror.drop_copy(copy)
            self.assertFalse(Path(copy).exists())
            self.assertFalse(unique.exists())
            self.assertEqual(list(Path(exec_root).glob("ci-mirror-exec-*")), [])

    def test_insufficient_space_is_rejected(self):
        with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as job_home, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as exec_root:
            src = self._src(Path(real))
            fake = mock.Mock(total=100 * mirror.GIB, used=90 * mirror.GIB, free=10 * mirror.GIB)
            with mock.patch.object(mirror.shutil, "disk_usage", return_value=fake):
                with self.assertRaises(mirror.Unrunnable) as cm:
                    mirror.clone_browsers(str(src), job_home, sys.platform, environ={
                        mirror.EXEC_ROOT_ENV: exec_root,
                        mirror.EXEC_MIN_FREE_ENV: "50",
                    })
            self.assertIn("GiB", str(cm.exception))
            self.assertIn(mirror.EXEC_MIN_FREE_ENV, str(cm.exception))
            self.assertFalse((Path(job_home) / "ms-playwright").exists())
            self.assertEqual(list(Path(exec_root).glob("ci-mirror-exec-*")), [])

    def test_a_volumes_exec_root_is_rejected(self):
        with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as job_home:
            src = self._src(Path(real))
            with self.assertRaises(mirror.Unrunnable) as cm:
                mirror.clone_browsers(str(src), job_home, sys.platform, environ={
                    mirror.EXEC_ROOT_ENV: "/Volumes/Mini Mini 2T Storage/hot/exec",
                    mirror.EXEC_MIN_FREE_ENV: "0",
                })
            self.assertIn("/Volumes", str(cm.exception))
            self.assertIn(mirror.EXEC_ROOT_ENV, str(cm.exception))
            self.assertFalse((Path(job_home) / "ms-playwright").exists())

    def test_a_volumes_job_home_is_rejected_when_it_would_hold_executables(self):
        with tempfile.TemporaryDirectory() as real:
            src = self._src(Path(real))
            with self.assertRaises(mirror.Unrunnable) as cm:
                mirror.clone_browsers(str(src), "/Volumes/Storage Unit/ci-mirror-home-x",
                                      "linux", environ={mirror.EXEC_MIN_FREE_ENV: "0"})
            self.assertIn("/Volumes", str(cm.exception))


def _stand_in_compiler():
    """The command that builds the seal tests' stand-in program, or None when there is none.

    Through `xcrun --sdk macosx` where xcrun exists, so the SDK and the linker come from one
    toolchain. A bare `cc` takes the selected Xcode's linker and the host's default SDK, and
    those can disagree: on the Mac mini (12/12/2026, UNI-3927) Xcode 26.4.1's ld met the
    Command Line Tools MacOSX27.2 SDK ("tapi error ... unknown architecture arm64e.x1-macos"),
    so all three linked-tool tests errored and every receipt there failed the mirror. Calling
    the cc that `xcrun --sdk macosx --find cc` names does not help: run directly it gets no
    SDK at all ("library 'System' not found"). The xcrun wrapper is what passes the SDK on.
    """
    xcrun = shutil.which("xcrun")
    if xcrun:
        return [xcrun, "--sdk", "macosx", "cc"]
    cc = shutil.which("cc")
    return [cc] if cc else None


class StandInCompilerTests(unittest.TestCase):
    def _which(self, present):
        return lambda name: f"/usr/bin/{name}" if name in present else None

    def test_xcrun_names_the_sdk_so_sdk_and_linker_agree(self):
        with mock.patch.object(shutil, "which", self._which({"xcrun", "cc"})):
            self.assertEqual(_stand_in_compiler(), ["/usr/bin/xcrun", "--sdk", "macosx", "cc"])

    def test_without_xcrun_the_path_cc_is_used(self):
        with mock.patch.object(shutil, "which", self._which({"cc"})):
            self.assertEqual(_stand_in_compiler(), ["/usr/bin/cc"])

    def test_without_any_compiler_there_is_none(self):
        with mock.patch.object(shutil, "which", self._which(set())):
            self.assertIsNone(_stand_in_compiler())


def _repo_with_workflow(d: Path, run: str) -> Path:
    """A repository on a `feature` branch whose one pull_request step runs `run`."""
    import subprocess

    def git(*args):
        subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                       check=True, capture_output=True)

    (d / ".github" / "workflows").mkdir(parents=True)
    (d / ".github" / "workflows" / "ci.yml").write_text(
        "name: planted\non: pull_request\njobs:\n  planted:\n    runs-on: self-hosted\n"
        "    steps:\n      - name: s\n        run: " + run + "\n")
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-qm", "base")
    git("checkout", "-qb", "feature")
    (d / "f").write_text("x")
    git("add", ".")
    git("commit", "-qm", "change")
    return d


class HiddenPathToolTests(unittest.TestCase):
    """UNI-3886. The seal drops a PATH tool whose real target is in a hidden home folder (a
    `~/.local/bin/pwsh` linking into `~/.local/share/powershell`). Four times a step then failed
    with a misleading message. The seal must name what it hides. These call the opener
    directly, so they need no sandbox and run on every host that can make a link."""

    def setUp(self):
        base = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, base, True)
        self.home = base / "home"
        self.bin = self.home / ".local" / "bin"
        self.bin.mkdir(parents=True)

    def _link(self, name: str, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text("#!/bin/sh\necho installed\n")
        link = self.bin / name
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"this host cannot make links: {exc}")
        return link

    def _open(self, *open_first: Path) -> "mirror._Opened":
        opened = mirror._Opened(str(self.home))
        for folder in open_first:
            opened.add(folder)
            opened.toolchains.add(os.path.realpath(folder))
        mirror._open_path_folder(opened, str(self.bin))
        return opened

    def test_a_link_into_a_hidden_home_folder_is_named(self):
        target = self.home / ".local" / "share" / "powershell" / "7.6.6" / "pwsh"
        link = self._link("pwsh", target)
        opened = self._open()
        self.assertEqual(opened.hidden, [(str(link), os.path.realpath(target))])
        self.assertNotIn(str(link), opened.files)

    def test_a_link_into_an_open_toolchain_folder_is_not_named(self):
        # the control: the same link, once its target is under an open folder, is open
        opt = self.home / ".local" / "opt"
        link = self._link("pwsh", opt / "powershell" / "pwsh")
        opened = self._open(opt)
        self.assertEqual(opened.hidden, [])
        self.assertIn(str(link), opened.files)

    def test_a_compiled_program_beside_the_entry_is_not_named(self):
        program = self.bin / "installed-tool"
        program.write_bytes(mirror.MACH_O[0] + b"\0" * 16)
        opened = self._open()
        self.assertEqual(opened.hidden, [])
        self.assertIn(str(program), opened.files)


@unittest.skipUnless(sys.platform == "darwin", "the seal is macOS sandbox-exec; elsewhere the "
                                               "mirror says not-sealed and only GitHub proves it")
class AccountFileSealTests(unittest.TestCase):
    """UNI-3794. GitHub runs the checks as another account, on a machine with none of this
    account's files. A job's empty HOME does not hide them: `pwd.getpwuid` and an absolute
    path still reach the real home. On 05/12/2026 a test read this account's installed job
    file, passed both local mirrors and failed on GitHub (pull request 364, head 07fe3998).

    The "account home" here is a planted folder, so nothing real is read or written."""

    # The incident's shape: the home is found without HOME, and an installed file is read.
    PLANTED = ("import sys\nfrom pathlib import Path\n"
               "Path(sys.argv[1]).read_bytes()\nprint('read the installed file')\n")

    def setUp(self):
        base = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, base, True)
        self.base = base
        self.home = base / "account-home"
        self.job = self.home / "Library" / "LaunchAgents" / "planted.plist"
        self.job.parent.mkdir(parents=True)
        self.job.write_text("installed")
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "rules.md").write_text("installed")
        self.reader = base / "reader.py"
        self.reader.write_text(self.PLANTED)
        patch = mock.patch.object(mirror, "account_home", return_value=self.home)
        patch.start()
        self.addCleanup(patch.stop)

    def _mirror(self, root: Path, path_prefix: str = ""):
        """The whole mirror, as the gate runs it, in this process so the home is the planted one."""
        import contextlib
        import io
        import json
        out = self.base / "report.json"
        args = mirror._parser().parse_args(["--repo", str(root), "--base", "main",
                                            "--json", str(out)])
        env = {"PATH": f"{path_prefix}{os.pathsep}{os.environ['PATH']}"} if path_prefix else {}
        printed = io.StringIO()
        with mock.patch.object(mirror, "STATE", self.base / "state"), \
                mock.patch.dict(os.environ, env), contextlib.redirect_stdout(printed):
            code = mirror._mirror(args, root, mirror.git(root, "rev-parse", "HEAD"), out)
        return code, json.loads(out.read_text()), printed.getvalue()

    def _root(self, run: str, at=None) -> Path:
        root = at or self.base / "repo"
        root.mkdir(parents=True)
        return _repo_with_workflow(root, run)

    def _read(self, target: Path) -> str:
        return f"python3 {shlex.quote(str(self.reader))} {shlex.quote(str(target))}"

    def _step(self, report) -> dict:
        return [r for r in report["results"] if r["step"] == "s"][0]

    def test_a_step_that_reads_an_installed_account_file_fails_as_on_github(self):
        code, report, printed = self._mirror(self._root(self._read(self.job)))
        step = self._step(report)
        self.assertEqual(step["status"], "FAIL", printed)
        self.assertIn("FileNotFoundError", step["detail"])  # the runner's own words for it
        self.assertEqual((code, report["verdict"]), (1, "FAIL"))
        self.assertEqual(report["account_files"]["status"], "sealed")
        self.assertIn("account_files=sealed", printed)

    def test_the_same_run_passes_when_the_step_reads_only_the_checkout(self):
        # the control: the planted read is what turns the run red, not the seal itself
        code, report, printed = self._mirror(self._root(self._read(Path("f"))))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), printed)

    def test_the_same_step_passes_when_the_seal_is_off(self):
        # the old mirror: with nothing sealed, the planted read passes
        off = mirror.AccountSeal([], "not-sealed", "test", [])
        with mock.patch.object(mirror, "account_seal", return_value=off):
            code, report, printed = self._mirror(self._root(self._read(self.job)))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), printed)

    def test_a_checkout_and_tools_under_the_account_home_still_run(self):
        # the MacBook and the GitHub runner keep their checkout under the account home
        tools = self.home / ".local" / "bin"
        tools.mkdir(parents=True)
        shim = tools / "estate-note"
        shim.write_text("#!/bin/sh\necho installed\n")
        shim.chmod(0o755)
        linked = self.home / ".local" / "opt" / "tool"
        linked.mkdir(parents=True)
        (linked / "run").write_text("#!/bin/sh\necho toolchain\n")
        (linked / "run").chmod(0o755)
        (tools / "tool").symlink_to(linked / "run")
        root = self._root("cat f && git rev-parse HEAD && tool", at=self.home / "code" / "repo")
        code, report, printed = self._mirror(root, path_prefix=str(tools))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), self._step(report)["detail"])

    def test_the_whole_mirror_names_a_path_tool_the_seal_hides(self):
        # UNI-3886 end to end on macOS: a tool linked into a hidden home folder is printed and
        # recorded, and the run still passes (naming it changes no exit code)
        tools = self.home / ".local" / "bin"
        tools.mkdir(parents=True)
        hidden = self.home / ".local" / "share" / "vendor" / "run"
        hidden.parent.mkdir(parents=True)
        hidden.write_text("#!/bin/sh\necho hidden\n")
        hidden.chmod(0o755)
        (tools / "vendor-tool").symlink_to(hidden)
        root = self._root("cat f", at=self.home / "code" / "repo")
        code, report, printed = self._mirror(root, path_prefix=str(tools))
        target = os.path.realpath(hidden)
        self.assertEqual((code, report["verdict"]), (0, "PASS"), printed)
        self.assertIn([str(tools / "vendor-tool"), target],
                      report["account_files"]["path_tools_hidden"])
        self.assertIn(f"seal: PATH tool hidden from steps: vendor-tool -> {target}", printed)

    def test_the_whole_mirror_names_nothing_when_no_path_tool_is_hidden(self):
        # the control: the same run with no hidden tool records an empty list and prints no line
        code, report, printed = self._mirror(self._root("cat f"))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), printed)
        self.assertEqual(report["account_files"]["path_tools_hidden"], [])
        self.assertNotIn("seal: PATH tool hidden", printed)

    def test_a_python_venv_on_path_under_the_home_stays_that_venv(self):
        # hide its pyvenv.cfg and the same python3 silently becomes the system one
        import subprocess
        venv = self.home / "work" / "tools"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
        script = venv / "bin" / "venv-tool"
        script.write_text("#!/bin/sh\necho from-the-venv\n")
        script.chmod(0o755)
        check = "import sys; sys.exit(0 if sys.prefix.endswith('tools') else sys.prefix)"
        root = self._root(f"venv-tool && python3 -c {shlex.quote(check)}")
        code, report, printed = self._mirror(root, path_prefix=str(venv / "bin"))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), self._step(report)["detail"])

    def test_a_script_installed_in_a_path_folder_is_hidden(self):
        # a runner has none of this account's own scripts, though the folder is on PATH
        tools = self.home / ".local" / "bin"
        tools.mkdir(parents=True)
        shim = tools / "estate-note"
        shim.write_text("#!/bin/sh\necho installed\n")
        shim.chmod(0o755)
        code, report, printed = self._mirror(self._root("estate-note"), path_prefix=str(tools))
        self.assertEqual(self._step(report)["status"], "FAIL", printed)

    def test_a_shortcut_in_the_home_that_leads_out_of_it_is_hidden(self):
        outside = self.base / "elsewhere"
        outside.mkdir()
        (outside / "note").write_text("installed")
        (self.home / "storage").symlink_to(outside)
        code, report, printed = self._mirror(self._root(self._read(self.home / "storage" / "note")))
        self.assertEqual(self._step(report)["status"], "FAIL", printed)

    def _script(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\necho installed\n")
        path.chmod(0o755)
        return path

    def test_a_path_shortcut_to_a_script_outside_the_home_is_hidden(self):
        # the link is this account's own install, wherever the script it names lives
        script = self._script(self.base / "elsewhere" / "account-tool")
        tools = self.home / ".local" / "bin"
        tools.mkdir(parents=True)
        (tools / "account-tool").symlink_to(script)
        code, report, printed = self._mirror(self._root("account-tool"), path_prefix=str(tools))
        self.assertEqual(self._step(report)["status"], "FAIL", printed)

    def test_a_path_folder_that_is_a_shortcut_out_of_the_home_is_hidden(self):
        self._script(self.base / "elsewhere" / "account-tool")
        (self.home / "tools").symlink_to(self.base / "elsewhere")
        code, report, printed = self._mirror(self._root("account-tool"),
                                             path_prefix=str(self.home / "tools"))
        self.assertEqual(self._step(report)["status"], "FAIL", printed)

    def test_a_compiled_program_linked_into_a_path_folder_still_runs(self):
        tools = self.home / ".local" / "bin"
        tools.mkdir(parents=True)
        (tools / "installed-echo").symlink_to("/bin/echo")
        code, report, printed = self._mirror(self._root("installed-echo ok"),
                                             path_prefix=str(tools))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), self._step(report)["detail"])

    # A compiled program installed under the home loads its libraries from beside it, as a
    # database client in ~/.local/bin loads ~/.local/lib through @loader_path/../lib. On
    # 12/12/2026 the seal opened the program and not its library, so dyld said "no such file"
    # and every RestoreAssist run that needed the client failed the mirror, not GitHub.

    def _linked_tool(self, install_name: str, rpath: str = "") -> Path:
        """A stand-in for such a client: bin/probe-tool loading lib/libprobe.1.dylib, which is
        a link to the versioned file, as installed libraries are."""
        cc = _stand_in_compiler()
        if not cc:
            self.skipTest("no C compiler to build the stand-in program")
        lib = self.home / ".local" / "lib"
        tools = self.home / ".local" / "bin"
        lib.mkdir(parents=True, exist_ok=True)
        tools.mkdir(parents=True, exist_ok=True)
        (self.base / "probe.c").write_text("int probe(void) { return 7; }\n")
        (self.base / "main.c").write_text('#include <stdio.h>\nint probe(void);\n'
                                          'int main(void) { printf("probe %d\\n", probe()); '
                                          'return 0; }\n')
        real = lib / "libprobe.1.0.dylib"
        subprocess.run([*cc, "-dynamiclib", "-o", str(real), "-install_name", install_name,
                        str(self.base / "probe.c")], check=True)
        (lib / "libprobe.1.dylib").symlink_to(real.name)
        (lib / "secret.txt").write_text("installed")  # a sibling that must stay hidden
        extra = ["-Wl,-rpath," + rpath] if rpath else []
        subprocess.run([*cc, "-o", str(tools / "probe-tool"), str(self.base / "main.c"),
                        str(lib / "libprobe.1.dylib"), *extra], check=True)
        return tools

    def test_a_compiled_program_loads_its_library_from_a_sibling_lib_folder(self):
        tools = self._linked_tool("@loader_path/../lib/libprobe.1.dylib")
        code, report, printed = self._mirror(self._root("probe-tool"), path_prefix=str(tools))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), self._step(report)["detail"])
        self.assertEqual(report["account_files"]["status"], "sealed")

    def test_a_compiled_program_finds_its_library_through_its_rpath(self):
        tools = self._linked_tool("@rpath/libprobe.1.dylib", rpath="@loader_path/../lib")
        code, report, printed = self._mirror(self._root("probe-tool"), path_prefix=str(tools))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), self._step(report)["detail"])

    def test_opening_a_program_s_library_leaves_the_rest_of_its_folder_hidden(self):
        tools = self._linked_tool("@loader_path/../lib/libprobe.1.dylib")
        secret = self.home / ".local" / "lib" / "secret.txt"
        status, detail = self._ran(self._root(f"probe-tool && {self._read(secret)}"),
                                   path_prefix=str(tools))
        self.assertEqual(status, "FAIL", detail)
        self.assertIn("probe 7", detail)  # the program ran; only the sibling was refused
        self.assertIn("FileNotFoundError", detail)

    def test_a_toolchain_that_is_itself_a_shortcut_still_runs(self):
        # the Mini keeps whole toolchains on another volume behind a link in the home
        self._script(self.base / "store" / "bin" / "toolchain-tool")
        (self.home / ".bun").symlink_to(self.base / "store")
        code, report, printed = self._mirror(self._root("toolchain-tool"),
                                             path_prefix=str(self.home / ".bun" / "bin"))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), self._step(report)["detail"])

    def test_a_command_linked_into_a_toolchain_kept_outside_the_home_still_runs(self):
        self._script(self.base / "store" / "tool" / "run")
        (self.home / ".local" / "bin").mkdir(parents=True)
        (self.home / ".local" / "opt").symlink_to(self.base / "store")
        (self.home / ".local" / "bin" / "moved-tool").symlink_to("../opt/tool/run")
        code, report, printed = self._mirror(self._root("moved-tool"),
                                             path_prefix=str(self.home / ".local" / "bin"))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), self._step(report)["detail"])

    # A name this account controls never opens a folder by pointing at it: what it resolves
    # to has to be the thing the name claims, or it stays hidden.

    def _private(self) -> Path:
        folder = self.home / ".config" / "account-only"
        folder.mkdir(parents=True)
        (folder / "secret.txt").write_text("installed")
        self._script(folder / "account-tool")
        return folder

    def _ran(self, root: Path, path_prefix: str = "") -> tuple:
        code, report, printed = self._mirror(root, path_prefix=path_prefix)
        return self._step(report)["status"], self._step(report)["detail"]

    def test_a_modules_link_in_the_checkout_opens_only_an_install(self):
        root = self._root("cat node_modules/secret.txt")
        (root / "node_modules").symlink_to(self._private())
        status, detail = self._ran(root)
        self.assertEqual(status, "FAIL", detail)

    def test_a_venv_link_in_the_checkout_opens_only_a_venv(self):
        root = self._root("cat .venv/secret.txt")
        (root / ".venv").symlink_to(self._private())
        status, detail = self._ran(root)
        self.assertEqual(status, "FAIL", detail)

    def test_an_install_and_a_venv_borrowed_from_the_home_still_read(self):
        other = self.home / "code" / "other"
        (other / "node_modules" / "pkg").mkdir(parents=True)
        (other / "package.json").write_text("{}")
        (other / "node_modules" / "pkg" / "index.js").write_text("1")
        (other / "env").mkdir()
        (other / "env" / "pyvenv.cfg").write_text("home = /usr/bin\n")
        root = self._root("cat node_modules/pkg/index.js .venv/pyvenv.cfg")
        (root / "node_modules").symlink_to(other / "node_modules")
        (root / ".venv").symlink_to(other / "env")
        status, detail = self._ran(root)
        self.assertEqual(status, "PASS", detail)

    def test_a_venv_whose_commands_are_a_link_elsewhere_is_not_opened_whole(self):
        venv = self.home / "work" / "tools"
        venv.mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (venv / "bin").symlink_to(self._private())
        status, detail = self._ran(self._root("account-tool"), path_prefix=str(venv / "bin"))
        self.assertEqual(status, "FAIL", detail)

    def test_a_borrowed_object_list_opens_only_object_stores(self):
        private = self._private()
        root = self._root(self._read(private / "secret.txt"))
        (root / ".git" / "objects" / "info" / "alternates").write_text(f"{private}\n")
        status, detail = self._ran(root)
        self.assertEqual(status, "FAIL", detail)

    def test_a_clone_that_borrows_objects_kept_in_the_home_still_works(self):
        import subprocess
        source = self._root("git cat-file -p HEAD", at=self.home / "code" / "source")
        clone = self.base / "clone"
        subprocess.run(["git", "clone", "-q", "--shared", str(source), str(clone)], check=True)
        subprocess.run(["git", "-C", str(clone), "branch", "-q", "main", "origin/main"], check=True)
        status, detail = self._ran(clone)
        self.assertEqual(status, "PASS", detail)

    def test_only_the_folders_this_run_is_configured_with_stay_readable(self):
        import subprocess
        root = self._root("true")

        def readable(name: str, environ=None, patch=None, ctx=None) -> bool:
            folder = self.home / "configured" / name
            folder.mkdir(parents=True)
            (folder / "kept").write_text("x")
            env = {"PATH": "/usr/bin:/bin", **({k: str(folder) for k in environ or ()})}
            run = ctx(str(folder)) if ctx else SimpleNamespace(values={}, artifact_store=None)
            with (patch(folder) if patch else mock.patch.dict({}, {})):
                seal = mirror.account_seal(root, run, environ=env)
            self.assertEqual(seal.status, "sealed", seal.detail)
            return subprocess.run([*seal.prefix, "/bin/cat", str(folder / "kept")],
                                  capture_output=True, timeout=60).returncode == 0

        for key in ("ESTATE_TEST_LOG_DIR", "CI_MIRROR_EXEC_ROOT", "PLAYWRIGHT_BROWSERS_PATH"):
            with self.subTest(key):
                self.assertTrue(readable(key, environ=(key,)))
        made = {
            "scratch": lambda f: mock.patch.object(mirror, "scratch_root", lambda: str(f)),
            "temp": lambda f: mock.patch.object(mirror.tempfile, "gettempdir", lambda: str(f)),
        }
        for attribute in ("prefix", "exec_prefix", "base_prefix", "base_exec_prefix"):
            made[attribute] = lambda f, a=attribute: mock.patch.object(mirror.sys, a, str(f))
        for name, patch in made.items():
            with self.subTest(name):
                self.assertTrue(readable(name, patch=patch))
        of_the_run = {
            "runner temp": lambda f: SimpleNamespace(values={"runner.temp": f}, artifact_store=None),
            "artifacts": lambda f: SimpleNamespace(values={}, artifact_store=f),
        }
        for name, ctx in of_the_run.items():
            with self.subTest(name):
                self.assertTrue(readable(name, ctx=ctx))
        # no step is handed these, so a folder they name stays this account's own
        for key in ("RUNNER_TEMP", "RUNNER_TOOL_CACHE"):
            with self.subTest(key):
                self.assertFalse(readable(key, environ=(key,)))

    def test_ps_and_a_steps_own_sandbox_still_work(self):
        own = '/usr/bin/sandbox-exec -p "(version 1)(allow default)" /usr/bin/true'
        code, report, printed = self._mirror(self._root(f"/bin/ps -o pid= -p $$ && {own}"))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), self._step(report)["detail"])

    def test_a_missing_shell_is_still_reported_as_missing(self):
        root = self._root("exit 0\n        shell: pwsh")
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            code, report, printed = self._mirror(root)
        self.assertIn("is not installed here", self._step(report)["detail"], printed)

    def test_a_seal_that_cannot_be_applied_is_never_a_pass(self):
        with mock.patch.object(mirror, "SANDBOX_EXEC", "/nonexistent/sandbox-exec"):
            code, report, printed = self._mirror(self._root(self._read(self.job)))
        self.assertEqual((code, report["verdict"]), (1, "UNPROVEN-HOST"), printed)
        self.assertEqual(report["account_files"]["status"], "failed")
        self.assertIn("account_files=failed", printed)

    def test_a_seal_that_leaves_the_installed_files_readable_is_never_a_pass(self):
        # positive control: an allow rule wide enough to open the home's own folders
        with mock.patch.object(mirror, "TOOLCHAIN_HOME", ("Library",)):
            code, report, printed = self._mirror(self._root("true"))
        self.assertEqual(report["verdict"], "UNPROVEN-HOST", printed)
        self.assertIn("LaunchAgents", report["account_files"]["detail"])

    def test_a_mirror_started_inside_a_sealed_step_proves_its_own_seal(self):
        # the gate's own tests run mirrors inside the gate's mirror
        import subprocess
        root = self._root("true")
        outer = mirror.account_seal(root, SimpleNamespace(values={}, artifact_store=None))
        self.assertEqual(outer.status, "sealed", outer.detail)
        read = [str(self.reader), str(self.job)]
        inner = ("import subprocess, sys; from pathlib import Path; from types import SimpleNamespace\n"
                 f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
                 "import ci_mirror as m\n"
                 f"m.account_home = lambda: Path({str(self.home)!r})\n"
                 f"s = m.account_seal(Path({str(root)!r}),"
                 " SimpleNamespace(values={}, artifact_store=None))\n"
                 f"r = subprocess.run([*s.prefix, sys.executable, *{read!r}],"
                 " capture_output=True, text=True)\n"
                 "print(s.status, bool(s.prefix), 'FileNotFoundError' in r.stderr, s.detail)\n")
        done = subprocess.run([*outer.prefix, sys.executable, "-c", inner],
                              capture_output=True, text=True, timeout=120)
        self.assertTrue(done.stdout.startswith("sealed True True"), done.stdout + done.stderr)

    def test_a_home_folder_that_cannot_be_listed_holds_nothing_to_open(self):
        # Python before 3.13 raises from a wildcard in a folder it may not list; the seal
        # builder met that inside an outer seal and took the whole mirror down with it
        real = Path.glob

        def glob(path, pattern, *args, **kwargs):
            if path != self.home:
                return real(path, pattern, *args, **kwargs)

            def refused():
                raise FileNotFoundError(str(path))
                yield

            return refused()

        root = self._root("true")
        with mock.patch.object(Path, "glob", glob):
            seal = mirror.account_seal(root, SimpleNamespace(values={}, artifact_store=None))
        self.assertEqual(seal.status, "sealed", seal.detail)

    def test_a_seal_built_inside_a_sealed_step_never_opens_more_than_the_outer_one(self):
        import json
        import subprocess
        listed = self.home / ".local" / "opt"
        by_wildcard = self.home / ".local" / "node-v1"
        install = self.home / "project"
        for folder in (listed / "tool", by_wildcard / "bin", install / "node_modules"):
            folder.mkdir(parents=True)
        (install / "package.json").write_text("{}")
        root = self._root("true")
        (root / "node_modules").symlink_to(install / "node_modules")
        outer = mirror.account_seal(root, SimpleNamespace(values={}, artifact_store=None))
        self.assertEqual(outer.status, "sealed", outer.detail)
        inner = ("import json, sys; from pathlib import Path; from types import SimpleNamespace\n"
                 f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
                 "import ci_mirror as m\n"
                 f"m.account_home = lambda: Path({str(self.home)!r})\n"
                 f"s = m.account_seal(Path({str(root)!r}),"
                 " SimpleNamespace(values={}, artifact_store=None))\n"
                 "print(json.dumps([s.status, s.detail, s.allowed]))\n")
        done = subprocess.run([*outer.prefix, sys.executable, "-c", inner],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        status, detail, allowed = json.loads(done.stdout)
        self.assertEqual(status, "sealed", detail)

        def under_home(paths):
            return {p for p in paths if p.startswith(str(self.home) + os.sep)}

        wide, narrow = under_home(outer.allowed), under_home(allowed)
        self.assertEqual(narrow - wide, set())
        # the stated limit: it cannot list the folder a wildcard names, nor re-read the
        # manifest beside a borrowed install, so it hides both
        self.assertEqual(wide - narrow, {str(by_wildcard), str(install / "node_modules")})

    def test_a_home_that_only_refuses_to_be_listed_is_not_taken_as_hidden(self):
        # a listing that says "no such file" proves nothing about the files under it
        import subprocess
        real = os.listdir

        def listdir(path="."):
            if os.fspath(path) == str(self.home):
                raise FileNotFoundError(path)
            return real(path)

        root = self._root("true")
        with mock.patch.object(os, "listdir", listdir):
            seal = mirror.account_seal(root, SimpleNamespace(values={}, artifact_store=None))
        done = subprocess.run([*seal.prefix, sys.executable, str(self.reader), str(self.job)],
                              capture_output=True, text=True, timeout=120)
        self.assertIn("FileNotFoundError", done.stderr, f"{seal.status}: {seal.detail}")

    def test_the_checkout_that_is_the_account_home_cannot_be_sealed(self):
        import subprocess
        subprocess.run(["git", "init", "-q", str(self.home)], check=True)
        seal = mirror.account_seal(self.home, SimpleNamespace(values={}, artifact_store=None))
        self.assertEqual((seal.status, seal.prefix), ("failed", []), seal.detail)

    def test_off_macos_the_report_says_the_files_are_not_hidden(self):
        seal = mirror.account_seal(self.base, SimpleNamespace(values={}, artifact_store=None),
                                   platform="linux")
        self.assertEqual((seal.status, seal.prefix), ("not-sealed", []))
        self.assertIn("GitHub", seal.detail)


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
        results: list = []
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        job = {"runs-on": "self-hosted", "steps": [{"name": "s", "run": step}]}
        exec_root = tempfile.mkdtemp(dir=INTERNAL_TMP)
        self.addCleanup(shutil.rmtree, exec_root, True)
        with mock.patch.object(mirror, "playwright_browsers", return_value=str(src)), \
                mock.patch.dict(os.environ, {mirror.EXEC_ROOT_ENV: exec_root,
                                             mirror.EXEC_MIN_FREE_ENV: "0"}, clear=False):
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
    04/10 and 22/10/2026). The mirror runs the workflow's install step as written, through
    the step shell, aimed at the shared cache, then re-copies the cache into the job HOME.
    A failed re-copy FAILs naming the environment, never the tests.

    `npx` here is a stand-in that runs the nearest node_modules/.bin tool, as npx does for
    a local package, so no test reaches the network."""

    INSTALL = {"name": "Install Playwright Chromium", "run": "npx playwright install --with-deps chromium"}
    E2E = {"name": "e2e", "run": 'test -f "$PLAYWRIGHT_BROWSERS_PATH/chromium-1243/chrome"'}
    GOOD = ('echo "$@" > "$PLAYWRIGHT_BROWSERS_PATH/../args"\n'
            'echo "HOME=$HOME CANARY=${CI_MIRROR_TEST_CANARY:-unset}" > "$PLAYWRIGHT_BROWSERS_PATH/../seen"\n'
            'mkdir -p "$PLAYWRIGHT_BROWSERS_PATH/chromium-1243"\n'
            'echo bin > "$PLAYWRIGHT_BROWSERS_PATH/chromium-1243/chrome"\n')
    NPX = ('#!/bin/sh\ntool=$1; shift; d=$PWD\n'
           'while [ "$d" != / ]; do\n'
           '  [ -x "$d/node_modules/.bin/$tool" ] && exec "$d/node_modules/.bin/$tool" "$@"\n'
           '  d=$(dirname "$d")\ndone\necho "npx: $tool not found" >&2; exit 127\n')

    def setUp(self):
        self.stub = Path(tempfile.mkdtemp()) / "playwright"
        self.bin = Path(tempfile.mkdtemp())
        self.exec_root = Path(tempfile.mkdtemp(dir=INTERNAL_TMP))
        self.addCleanup(shutil.rmtree, self.exec_root, True)
        (self.bin / "npx").write_text(self.NPX)
        (self.bin / "npx").chmod(0o755)

    def _run(self, cli_body, steps=None, install_cli=True, root=None, job_env=None):
        from unittest import mock
        cache = Path(tempfile.mkdtemp()) / "ms-playwright"
        (cache / "chromium-1223").mkdir(parents=True)  # the host has an older build only
        root = root or _git_repo(tempfile.mkdtemp())
        if cli_body is not None:
            self.stub.write_text("#!/bin/sh\n" + cli_body)
            self.stub.chmod(0o755)
            if install_cli:
                cli = root / "dashboard" / "node_modules" / ".bin" / "playwright"
                cli.parent.mkdir(parents=True)
                cli.write_bytes(self.stub.read_bytes())
                cli.chmod(0o755)
        job = {"runs-on": "ubuntu-latest", "defaults": {"run": {"working-directory": "dashboard"}},
               "steps": steps or [self.INSTALL, self.E2E], **({"env": job_env} if job_env else {})}
        (root / "dashboard").mkdir(exist_ok=True)
        results: list = []
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": str(cache),
                                          "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                                          "CI_MIRROR_TEST_CANARY": "planted-not-a-secret",
                                          mirror.EXEC_ROOT_ENV: str(self.exec_root),
                                          mirror.EXEC_MIN_FREE_ENV: "0"}):
            os.environ.pop("PLAYWRIGHT_DOWNLOAD_HOST", None)
            mirror.run_job("w.yml", {}, "e2e", job, root, ctx, [], results)
        return results, cache, root

    def _statuses(self, res):
        return [(r["step"], r["status"]) for r in res]

    def _interrupt_at_launch(self, signum, install_handlers):
        """Send `signum` to this process right after the step's process group is launched,
        before Popen returns to the mirror, and report whether the installer survived."""
        import signal, subprocess, time
        from unittest import mock
        pidfile = Path(tempfile.mkdtemp()) / "pid"
        real = subprocess.Popen

        def launch_then_signal(cmd, *a, **k):
            proc = real(cmd, *a, **k)
            if k.get("start_new_session"):  # the step's own group, not git and the like
                for _ in range(200):  # let the installer write its pid first
                    if pidfile.exists() and pidfile.read_text().strip():
                        break
                    time.sleep(0.05)
                os.kill(os.getpid(), signum)
            return proc
        old = mirror.install_signal_handlers() if install_handlers else None
        try:
            with mock.patch.object(subprocess, "Popen", launch_then_signal):
                with self.assertRaises(KeyboardInterrupt):
                    self._run(f'echo $$ > {shlex.quote(str(pidfile))}\nsleep 30\n')
        finally:
            if old:
                mirror.restore_signal_handlers(old)
        return self._survived(int(pidfile.read_text()))

    def _survived(self, pid):
        import time
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            time.sleep(0.05)
        try:
            os.killpg(os.getpgid(pid), 9)
        except ProcessLookupError:
            pass
        return True

    def test_the_missing_build_is_installed_into_the_shared_cache(self):
        res, cache, _ = self._run(self.GOOD)
        self.assertEqual(self._statuses(res), [("Install Playwright Chromium", "PASS"),
                                               ("e2e", "PASS")], res)
        self.assertTrue((cache / "chromium-1243" / "chrome").is_file())  # shared, persists
        # exactly as the workflow says: --with-deps is the CLI's to honour, not ours to drop
        self.assertEqual((cache.parent / "args").read_text().split(),
                         ["install", "--with-deps", "chromium"])

    def test_the_launched_executable_is_not_under_volumes(self):
        launched = Path(tempfile.mkdtemp()) / "launched"
        res, _, _ = self._run(self.GOOD, steps=[
            self.INSTALL,
            {"name": "e2e",
             "run": f'printf "%s" "$PLAYWRIGHT_BROWSERS_PATH/chromium-1243/chrome" > {shlex.quote(str(launched))}\n'
                    f'test -f "$PLAYWRIGHT_BROWSERS_PATH/chromium-1243/chrome"'},
        ])
        self.assertEqual(self._statuses(res), [("Install Playwright Chromium", "PASS"),
                                               ("e2e", "PASS")], res)
        chrome = Path(launched.read_text())
        self.assertTrue(str(chrome).endswith("/chromium-1243/chrome"), chrome)
        self.assertTrue(chrome.resolve().is_relative_to(self.exec_root.resolve()), chrome)
        self.assertFalse(mirror.under_volumes(chrome))
        self.assertFalse(mirror.under_volumes(chrome.parent))

    def test_job_cleanup_removes_the_exec_copy(self):
        res, _, _ = self._run(self.GOOD)
        self.assertTrue(all(r["status"] == "PASS" for r in res), res)
        self.assertEqual(list(self.exec_root.glob("ci-mirror-exec-*")), [])

    def test_job_cleanup_removes_the_exec_copy_on_failure(self):
        self._run('echo failed >&2\nexit 1\n')
        self.assertEqual(list(self.exec_root.glob("ci-mirror-exec-*")), [])

    def test_the_install_gets_the_jobs_isolation_not_the_gates_env(self):
        # review of b8c1cf40, P1: the CLI saw the real HOME and every gate variable
        res, cache, _ = self._run(self.GOOD)
        seen = (cache.parent / "seen").read_text()
        self.assertIn("CANARY=unset", seen)
        self.assertNotIn(f"HOME={Path.home()} ", seen)

    def test_a_cli_the_jobs_own_npm_ci_creates_is_used(self):
        # review of b8c1cf40, P1: a fresh checkout gets node_modules from the job's npm ci
        res, cache, _ = self._run(self.GOOD, install_cli=False, steps=[
            {"name": "npm ci (stand-in)",
             "run": f"mkdir -p node_modules/.bin && cp {shlex.quote(str(self.stub))} node_modules/.bin/playwright"},
            self.INSTALL, self.E2E])
        self.assertEqual([s for _, s in self._statuses(res)], ["PASS", "PASS", "PASS"], res)

    def test_install_deps_is_not_a_browser_install(self):
        # review of b8c1cf40, P1: `install\b` read install-deps as `install -deps`
        res, cache, _ = self._run('echo "$@" > "$PLAYWRIGHT_BROWSERS_PATH/../args"\nexit 1\n', steps=[
            {"name": "deps", "run": "npx playwright install-deps chromium"},
            {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("deps", "SKIP-setup"), ("e2e", "PASS")], res)
        self.assertFalse((cache.parent / "args").exists())

    def test_an_unparseable_install_line_fails_that_job_only(self):
        # review of b8c1cf40, P1: shlex ValueError crashed the whole mirror; now the shell
        # rejects it, as it would on the runner
        res, _, _ = self._run(self.GOOD, steps=[
            {"name": "pw", "run": 'npx playwright install "chromium'}, self.E2E])
        self.assertEqual(self._statuses(res), [("pw", "FAIL"), ("e2e", "SKIP-filter")], res)

    def test_a_continued_install_line_is_joined_and_installed(self):
        # review of e8808db1, P0: a trailing backslash before the block's newline
        res, cache, _ = self._run(self.GOOD, steps=[
            {"name": "pw", "run": "npx playwright install chromium \\\n"}, self.E2E])
        self.assertEqual(self._statuses(res), [("pw", "PASS"), ("e2e", "PASS")], res)
        self.assertEqual((cache.parent / "args").read_text().split(), ["install", "chromium"])

    def test_a_failed_install_fails_the_step_not_the_tests(self):
        res, _, _ = self._run('echo "download failed: offline" >&2\nexit 1\n')
        self.assertEqual(self._statuses(res), [("Install Playwright Chromium", "FAIL"),
                                               ("e2e", "SKIP-filter")], res)
        self.assertIn("offline", res[0]["detail"])

    def test_no_cli_fails_the_step(self):
        res, _, _ = self._run(None)
        self.assertEqual(self._statuses(res)[0], ("Install Playwright Chromium", "FAIL"), res)
        self.assertIn("not found", res[0]["detail"])

    def test_an_interrupt_during_the_install_reaps_its_process_group(self):
        # Bugbot on PR 116: the install group was never in ctx.step_groups, so a
        # KeyboardInterrupt left the downloader running against the shared cache
        from unittest import mock
        import subprocess, time
        pidfile = Path(tempfile.mkdtemp()) / "pid"
        real_popen, real_communicate = subprocess.Popen, subprocess.Popen.communicate
        steps = set()

        def launch(cmd, *a, **k):
            proc = real_popen(cmd, *a, **k)
            if k.get("start_new_session"):
                steps.add(proc.pid)
            return proc

        def interrupt(self_, *a, **k):
            if self_.pid not in steps:
                return real_communicate(self_, *a, **k)  # git and the like run normally
            for _ in range(200):  # let the installer write its pid first
                if pidfile.exists() and pidfile.read_text().strip():
                    break
                time.sleep(0.05)
            raise KeyboardInterrupt
        with mock.patch.object(subprocess, "Popen", launch), \
                mock.patch.object(real_popen, "communicate", interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self._run(f'echo $$ > {shlex.quote(str(pidfile))}\nsleep 30\n')
        self.assertFalse(self._survived(int(pidfile.read_text())),
                         "install process still running after the interrupt")

    def test_r1_interrupt_at_launch_boundary_reaps_the_group(self):
        # review of 9affe9a9, P1-INSTALL-INTERRUPT-WINDOW: SIGINT landing after Popen and
        # before the group was recorded left the downloader running. It must stay pending.
        import signal
        self.assertFalse(self._interrupt_at_launch(signal.SIGINT, install_handlers=False),
                         "installer still running after SIGINT at the launch boundary")

    def test_r2_sighup_at_launch_boundary_reaps_the_group(self):
        # review of 81956f31, P1-SIGHUP-INSTALL-LAUNCH-WINDOW: main() turns SIGHUP into
        # KeyboardInterrupt, and SIGHUP was not held across launch and registration
        import signal
        self.assertFalse(self._interrupt_at_launch(signal.SIGHUP, install_handlers=True),
                         "installer still running after SIGHUP at the launch boundary")

    def test_r1_a_compound_install_line_is_refused_not_run(self):
        # review of 9affe9a9, P1-COMPOUND-SETUP-FALSE-PASS: `... && exit 1` was SKIP-setup
        # and e2e passed. Superseded by round 1 of 3b63c52b: running a compound line sent
        # whatever rode along on it to the real shell, so it is refused whole; the install
        # line must stand alone. Either way a failing tail can never come out as a PASS.
        tail = Path(tempfile.mkdtemp()) / "tail-ran"
        for run in ("npx playwright install chromium && exit 1",
                    f"npx playwright install chromium && echo ok > {shlex.quote(str(tail))}"):
            res, cache, _ = self._run(self.GOOD, steps=[{"name": "pw", "run": run}, self.E2E])
            self.assertEqual(self._statuses(res), [("pw", "FAIL"), ("e2e", "SKIP-filter")], res)
            self.assertIn("plain setup commands", res[0]["detail"])
            self.assertFalse(tail.exists(), "the tail of the install line ran")
            self.assertFalse((cache.parent / "args").exists(), "the install CLI started")

    def test_r1_a_cli_symlink_runs_as_the_shell_resolves_it(self):
        # review of 9affe9a9, P1-EXTERNAL-CLI-SYMLINK: the mirror ran a CLI the workspace
        # check had not vetted and reported SKIP-setup. The step now runs exactly what the
        # step's shell resolves, as the runner would, and its status is that program's.
        outside = Path(tempfile.mkdtemp())
        marker = outside / "ran"
        target = outside / "playwright"
        target.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\n" + self.GOOD)
        target.chmod(0o755)
        root = _git_repo(tempfile.mkdtemp())
        link = root / "dashboard" / "node_modules" / ".bin" / "playwright"
        link.parent.mkdir(parents=True)
        link.symlink_to(target)
        res, _, _ = self._run(None, root=root)
        self.assertTrue(marker.exists())
        self.assertEqual(self._statuses(res), [("Install Playwright Chromium", "PASS"),
                                               ("e2e", "PASS")], res)
        target.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexit 3\n")
        res, _, _ = self._run(None, root=root)
        self.assertEqual(self._statuses(res), [("Install Playwright Chromium", "FAIL"),
                                               ("e2e", "SKIP-filter")], res)

    def test_r2_a_failing_redirection_fails_the_step(self):
        # review of 81956f31, P1-PLAYWRIGHT-REDIRECTION-FALSE-PASS: bash fails the
        # redirection before the CLI starts; the mirror passed it as setup
        absent = Path(tempfile.mkdtemp()) / "absent" / "marker"
        res, cache, _ = self._run(self.GOOD, steps=[
            {"name": "pw", "run": f"npx playwright install chromium > {shlex.quote(str(absent))}"}, self.E2E])
        self.assertEqual(self._statuses(res), [("pw", "FAIL"), ("e2e", "SKIP-filter")], res)
        self.assertFalse((cache.parent / "args").exists())  # the CLI never started

    def test_r2_the_step_env_reaches_the_install(self):
        # review of 81956f31, P1-PLAYWRIGHT-STEP-ENV-OMITTED: step.env was dropped, so a
        # valid install that needs PLAYWRIGHT_DOWNLOAD_HOST failed
        body = ('[ "$PLAYWRIGHT_DOWNLOAD_HOST" = https://mirror.example ] || '
                '{ echo missing-host; exit 17; }\n' + self.GOOD)
        res, cache, _ = self._run(body, steps=[
            dict(self.INSTALL, env={"PLAYWRIGHT_DOWNLOAD_HOST": "https://mirror.example"}),
            self.E2E])
        self.assertEqual(self._statuses(res), [("Install Playwright Chromium", "PASS"),
                                               ("e2e", "PASS")], res)
        self.assertTrue((cache / "chromium-1243" / "chrome").is_file())

    def test_a_step_level_browsers_path_wins_over_the_shared_cache(self):
        # GitHub step precedence: a step's own PLAYWRIGHT_BROWSERS_PATH is where it installs
        mine = Path(tempfile.mkdtemp()) / "mine"
        res, cache, _ = self._run(self.GOOD, steps=[
            dict(self.INSTALL, env={"PLAYWRIGHT_BROWSERS_PATH": str(mine)}),
            {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res)[0], ("Install Playwright Chromium", "PASS"), res)
        self.assertTrue((mine / "chromium-1243" / "chrome").is_file())
        self.assertFalse((cache / "chromium-1243").exists())

    def test_rv_a_compound_setup_line_that_is_not_an_install_runs(self):
        # review of 9b530f3d, P1: dropping 81956f31's refusal re-opened the round-1 shape
        # for setup lines that install no browsers: only the start of a line was checked,
        # so `install-deps && exit 1` was SKIP-setup and the job passed
        res, _, _ = self._run(self.GOOD, steps=[
            {"name": "deps", "run": "npx playwright install-deps && exit 1"},
            {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("deps", "FAIL"), ("e2e", "SKIP-filter")], res)
        absent = Path(tempfile.mkdtemp()) / "absent" / "x"
        res, _, _ = self._run(self.GOOD, steps=[
            {"name": "say", "run": f"echo hi > {shlex.quote(str(absent))}"}, {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("say", "FAIL"), ("e2e", "SKIP-filter")], res)

    def test_rv_a_plain_setup_step_is_still_skipped(self):
        # the positive control for the test above: nothing but setup commands still skips
        res, cache, _ = self._run('echo "$@" > "$PLAYWRIGHT_BROWSERS_PATH/../args"\nexit 1\n', steps=[
            {"name": "deps", "run": "npx playwright install-deps chromium\necho ready\ncd ."},
            {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("deps", "SKIP-setup"), ("e2e", "PASS")], res)
        self.assertFalse((cache.parent / "args").exists())

    def test_rv_a_mistyped_install_is_not_skipped(self):
        # review of 9b530f3d, P3: `installl` matched the setup prefix and was skipped
        res, _, _ = self._run('[ "$1" = install ] || { echo "unknown command $1"; exit 1; }\n' + self.GOOD,
                              steps=[{"name": "pw", "run": "npx playwright installl chromium"},
                                     {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("pw", "FAIL"), ("e2e", "SKIP-filter")], res)

    def test_rv_a_workflow_browsers_path_is_kept_and_not_recopied(self):
        # review of 9b530f3d: the guard keeping a workflow's own path was untested, and the
        # host cache was re-copied (and could FAIL the step) for a job that never reads it
        from unittest import mock
        mine = Path(tempfile.mkdtemp()) / "mine"
        with mock.patch.object(mirror, "refresh_browser_copy") as refresh:
            res, cache, _ = self._run(self.GOOD, job_env={"PLAYWRIGHT_BROWSERS_PATH": str(mine)})
        self.assertEqual(self._statuses(res), [("Install Playwright Chromium", "PASS"),
                                               ("e2e", "PASS")], res)
        self.assertTrue((mine / "chromium-1243" / "chrome").is_file())
        self.assertFalse((cache / "chromium-1243").exists())
        refresh.assert_not_called()

    def test_rv_sigterm_at_launch_boundary_reaps_the_group(self):
        # review of 9b530f3d: SIGTERM was in the held set but no launch-window test held it
        import signal
        self.assertFalse(self._interrupt_at_launch(signal.SIGTERM, install_handlers=True),
                         "installer still running after SIGTERM at the launch boundary")

    def _stub(self, name, body):
        (self.bin / name).write_text("#!/bin/sh\n" + body)
        (self.bin / name).chmod(0o755)

    def test_rr_a_hash_glued_to_a_word_hides_nothing(self):
        # re-review of 728c302e, P1: shlex starts a comment at `#` inside a word, bash
        # does not, so `echo ready#&& exit 1` was SKIP-setup while bash exits 1
        for run in ("echo ready#&& exit 1", "echo hi\x1c#; exit 1",
                    "echo a#'\necho ';exit 1;'\necho b#'"):
            res, _, _ = self._run(self.GOOD, steps=[{"name": "s", "run": run},
                                                   {"name": "e2e", "run": "true"}])
            self.assertEqual(self._statuses(res), [("s", "FAIL"), ("e2e", "SKIP-filter")], (run, res))

    def test_rr_a_hyphenated_npm_command_is_not_setup(self):
        # re-review of 728c302e, P1: `npm install-test` runs the tests after installing
        log = Path(tempfile.mkdtemp()) / "npm.log"
        self._stub("npm", f'echo "$@" >> {shlex.quote(str(log))}\nexit 1\n')
        res, _, _ = self._run(self.GOOD, steps=[{"name": "it", "run": "npm install-test"},
                                               {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("it", "FAIL"), ("e2e", "SKIP-filter")], res)
        self.assertIn("cannot run locally", res[0]["detail"])  # refused, not skipped or run
        self.assertFalse(log.exists())

    def test_rr_a_cd_into_a_missing_directory_is_not_skipped(self):
        # re-review of 728c302e, P3: bash fails `cd missing`; skipping it dropped that
        res, _, _ = self._run(self.GOOD, steps=[{"name": "cd", "run": "cd does-not-exist"},
                                               {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("cd", "FAIL"), ("e2e", "SKIP-filter")], res)

    def test_rr_expansion_and_split_quotes_are_not_skipped(self):
        # re-review of 728c302e, P3: these guards survived mutation
        # each case holds only the construct under test, and must be refused, not skipped
        d = Path(tempfile.mkdtemp())
        qa, qb = shlex.quote(f"{d}/a"), shlex.quote(f"{d}/b")
        for run in (f"echo $(touch {qa})", f"echo `touch {qb}`", 'echo "a\necho b"'):
            res, _, _ = self._run(self.GOOD, steps=[{"name": "s", "run": run}])
            self.assertEqual(self._statuses(res), [("s", "FAIL")], (run, res))
            self.assertIn("cannot run locally", res[0]["detail"])
        self.assertEqual(list(d.iterdir()), [])  # nothing ran on this machine

    def test_rr_a_compound_python_install_never_touches_the_host_interpreter(self):
        # re-review of 728c302e, P2: with no job venv a compound pip line ran on the host
        log = Path(tempfile.mkdtemp()) / "pip.log"
        self._stub("pip", f'echo "$@" >> {shlex.quote(str(log))}\n')
        res, _, _ = self._run(self.GOOD, steps=[
            {"name": "deps", "run": "pip install --upgrade pip && pip install -r requirements.txt"},
            {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("deps", "FAIL"), ("e2e", "SKIP-filter")], res)
        self.assertIn("cannot run locally", res[0]["detail"])
        self.assertFalse(log.exists(), "pip ran against the host")

    def test_rr_a_quoted_version_pin_is_still_plain_setup(self):
        # positive control: this repo's own `pip install 'PyYAML==6.0.2'` form still skips
        log = Path(tempfile.mkdtemp()) / "pip.log"
        self._stub("pip", f'echo "$@" >> {shlex.quote(str(log))}\n')
        res, _, _ = self._run(self.GOOD, steps=[
            {"name": "deps", "run": "python3 -m pip install --disable-pip-version-check 'PyYAML==6.0.2' \"pytest>=8\""},
            {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("deps", "SKIP-setup"), ("e2e", "PASS")], res)

    def test_rr_a_step_level_browsers_path_skips_the_recopy(self):
        # re-review of 728c302e, P3: the step-env clause of the re-copy gate was untested
        from unittest import mock
        mine = Path(tempfile.mkdtemp()) / "mine"
        with mock.patch.object(mirror, "refresh_browser_copy") as refresh:
            res, _, _ = self._run(self.GOOD, steps=[
                dict(self.INSTALL, env={"PLAYWRIGHT_BROWSERS_PATH": str(mine)}),
                {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res)[0], ("Install Playwright Chromium", "PASS"), res)
        refresh.assert_not_called()

    def test_r4_invalid_set_and_cd_lines_are_not_skipped(self):
        # review of 597140af, P1: `set -q` (invalid option) and `cd . .` (too many
        # arguments) fail under bash -e, and were skipped as plain setup
        for run in ("set -q", "cd . ."):
            res, _, _ = self._run(self.GOOD, steps=[{"name": "s", "run": run},
                                                   {"name": "e2e", "run": "true"}])
            self.assertEqual(self._statuses(res), [("s", "FAIL"), ("e2e", "SKIP-filter")], (run, res))

    def test_r4_common_python_setup_lines_are_still_skipped(self):
        # review of 597140af, P2: these were SKIP on main and became false FAILs
        log = Path(tempfile.mkdtemp()) / "pip.log"
        self._stub("pip", f'echo "$@" >> {shlex.quote(str(log))}\n')
        for run in ('pip install -e ".[dev]"', "pip install -r requirements.txt  # deps",
                    'cd "."\npip install -r requirements.txt'):
            res, _, _ = self._run(self.GOOD, steps=[{"name": "deps", "run": run},
                                                   {"name": "e2e", "run": "true"}])
            self.assertEqual(self._statuses(res), [("deps", "SKIP-setup"), ("e2e", "PASS")], (run, res))
        self.assertFalse(log.exists(), "pip ran against the host")

    def test_r4_a_compound_project_installer_is_refused_not_skipped(self):
        # review of 597140af: `uv sync && uv run pytest` was skipped on main, hiding the
        # tests. It is refused (not run on this machine, review of 137d94a3) and never skipped.
        log = Path(tempfile.mkdtemp()) / "uv.log"
        self._stub("uv", f'echo "$@" >> {shlex.quote(str(log))}\n')
        res, _, _ = self._run(self.GOOD, steps=[{"name": "deps", "run": "uv sync && uv run pytest"}])
        self.assertEqual(self._statuses(res), [("deps", "FAIL")], res)
        self.assertIn("cannot run locally", res[0]["detail"])
        self.assertFalse(log.exists())

    def test_r4_a_setup_step_in_another_shell_is_not_skipped(self):
        # review of 597140af, P3: `echo hi` under `shell: python` fails on GitHub
        res, _, _ = self._run(self.GOOD, steps=[{"name": "s", "shell": "python", "run": "echo hi"}])
        self.assertEqual(self._statuses(res), [("s", "FAIL")], res)

    def test_r5_a_compound_host_global_setup_is_refused_not_run(self):
        # review of 137d94a3, P1: running a non-plain setup step changed this machine
        log = Path(tempfile.mkdtemp()) / "calls.log"
        self._stub("corepack", f'echo corepack "$@" >> {shlex.quote(str(log))}\n')
        self._stub("npm", f'echo npm "$@" >> {shlex.quote(str(log))}\n')
        for run in ("corepack enable && corepack prepare pnpm@9 --activate",
                    "npm install -g pnpm@9 && pnpm --version"):
            res, _, _ = self._run(self.GOOD, steps=[{"name": "s", "run": run},
                                                   {"name": "e2e", "run": "true"}])
            self.assertEqual(self._statuses(res), [("s", "FAIL"), ("e2e", "SKIP-filter")], (run, res))
            self.assertIn("cannot run locally", res[0]["detail"])
        self.assertFalse(log.exists(), "a host-global installer ran")

    def test_r5_python_extras_and_expression_pins_are_plain(self):
        # review of 137d94a3, P2: main skipped these; they became false FAILs
        log = Path(tempfile.mkdtemp()) / "pip.log"
        self._stub("pip", f'echo "$@" >> {shlex.quote(str(log))}\n')
        for run in ("pip install -e .[dev]", "pip install .[test,lint]",
                    'pip install "pkg==${{ github.sha }}"'):
            res, _, _ = self._run(self.GOOD, steps=[{"name": "deps", "run": run},
                                                   {"name": "e2e", "run": "true"}])
            self.assertEqual(self._statuses(res), [("deps", "SKIP-setup"), ("e2e", "PASS")], (run, res))
        self.assertFalse(log.exists())

    def test_r5_an_unsearchable_directory_does_not_crash_the_mirror(self):
        # review of 137d94a3, P1: is_dir() raised PermissionError, which only Unrunnable
        # was caught for, and the whole mirror died with no result
        root = _git_repo(tempfile.mkdtemp())
        locked = root / "dashboard" / "locked"
        (locked / "sub").mkdir(parents=True)
        locked.chmod(0)
        try:
            res, _, _ = self._run(self.GOOD, root=root, steps=[{"name": "s", "run": "cd locked/sub"}])
        finally:
            locked.chmod(0o755)
        self.assertEqual(len(res), 1, res)
        self.assertEqual(res[0]["status"], "FAIL", res)

    def test_a_failed_recopy_after_install_fails_as_the_environment(self):
        # Bugbot on PR 116: refresh dropped the copy, the re-clone failed, the step still
        # returned success and the e2e steps died as test failures
        from unittest import mock
        with mock.patch.object(mirror, "clone_browsers", return_value=None):
            res, _, _ = self._run(self.GOOD)
        self.assertEqual(res[0]["step"], "Install Playwright Chromium")
        self.assertEqual(res[0]["status"], "FAIL", res)
        self.assertIn("environment: re-copying the Playwright browsers", res[0]["detail"])

    # Round-1 review of 3b63c52b (Codex, 26/10/2026): three P1s, each a way a setup step
    # reached the real shell, or was skipped, without the allowlist having read all of it.

    def test_r6_p1_1_install_text_in_an_echo_or_comment_is_not_a_browser_install(self):
        # `echo playwright install; <anything>` matched BROWSER_INSTALL and ran for real
        marker = Path(tempfile.mkdtemp()) / "ran"
        for run in (f"echo playwright install; touch {shlex.quote(str(marker))}",
                    f"npm ci # playwright install\ntouch {shlex.quote(str(marker))}",
                    f"echo playwright install && touch {shlex.quote(str(marker))}"):
            res, cache, _ = self._run(self.GOOD, steps=[{"name": "s", "run": run},
                                                       {"name": "e2e", "run": "true"}])
            self.assertEqual(self._statuses(res), [("s", "FAIL"), ("e2e", "SKIP-filter")], (run, res))
            self.assertFalse(marker.exists(), f"ran for real: {run!r}")
            self.assertFalse((cache.parent / "args").exists())

    def test_r6_p1_1_plain_echo_or_comment_of_the_words_is_skipped_not_run(self):
        # positive control: with nothing riding along, the words are text, the step is
        # plain setup, and it is skipped (the CLI never starts)
        for run in ("echo playwright install", "npm ci # playwright install"):
            res, cache, _ = self._run(self.GOOD, steps=[{"name": "s", "run": run},
                                                       {"name": "e2e", "run": "true"}])
            self.assertEqual(self._statuses(res), [("s", "SKIP-setup"), ("e2e", "PASS")], (run, res))
            self.assertFalse((cache.parent / "args").exists(), run)

    def test_r6_p1_1_a_compound_real_install_is_refused_not_run(self):
        marker = Path(tempfile.mkdtemp()) / "ran"
        res, cache, _ = self._run(self.GOOD, steps=[
            {"name": "pw", "run": f"npx playwright install chromium && touch {shlex.quote(str(marker))}"},
            {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("pw", "FAIL"), ("e2e", "SKIP-filter")], res)
        self.assertFalse(marker.exists())
        self.assertFalse((cache.parent / "args").exists())

    def test_r6_p1_2_install_text_with_no_node_modules_does_not_reach_the_shell(self):
        # needs_install saw `npm install` inside an echo, found no node_modules, and ran the
        # whole line through the real shell
        marker = Path(tempfile.mkdtemp()) / "ran"
        for run in (f"echo npm install && touch {shlex.quote(str(marker))}", f"echo npm ci; touch {shlex.quote(str(marker))}"):
            res, _, root = self._run(self.GOOD, steps=[
                {"name": "s", "run": run, "working-directory": "."}, {"name": "e2e", "run": "true"}])
            self.assertFalse((root / "node_modules").exists())
            self.assertEqual(self._statuses(res), [("s", "FAIL"), ("e2e", "SKIP-filter")], (run, res))
            self.assertIn("plain setup commands", res[0]["detail"])
            self.assertFalse(marker.exists(), f"ran for real: {run!r}")

    def test_r6_p1_2_a_plain_install_with_no_node_modules_still_runs(self):
        # positive control: the install the mirror exists to run is not refused
        log = Path(tempfile.mkdtemp()) / "npm.log"
        self._stub("npm", f'echo "$@" >> {shlex.quote(str(log))}\n')
        res, _, _ = self._run(self.GOOD, steps=[
            {"name": "i", "run": "npm ci --ignore-scripts", "working-directory": "."},
            {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("i", "PASS"), ("e2e", "PASS")], res)
        self.assertEqual(log.read_text().strip(), "ci --ignore-scripts")

    def test_r6_p1_3_an_earlier_missing_cd_is_not_hidden_by_a_later_good_one(self):
        # only the last cd was checked: `cd missing` then `cd /real` ended somewhere that
        # exists, so the step was skipped while bash fails at the first line
        real = tempfile.mkdtemp()
        res, _, _ = self._run(self.GOOD, steps=[
            {"name": "cd", "run": f"cd does-not-exist\ncd {shlex.quote(str(real))}"}, {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("cd", "FAIL"), ("e2e", "SKIP-filter")], res)

    def test_r6_p1_3_a_chain_of_existing_directories_is_still_skipped(self):
        # positive control
        root = _git_repo(tempfile.mkdtemp())
        (root / "dashboard" / "a" / "b").mkdir(parents=True)
        res, _, _ = self._run(self.GOOD, root=root, steps=[
            {"name": "cd", "run": "cd a\ncd b"}, {"name": "e2e", "run": "true"}])
        self.assertEqual(self._statuses(res), [("cd", "SKIP-setup"), ("e2e", "PASS")], res)


if __name__ == "__main__":
    unittest.main()
