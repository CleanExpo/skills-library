"""The gate's steps run in the runtime a GitHub runner gives them (22/10/2026).

Two gaps, both found releasing Pi-Dev-Ops fix/mesh-fleet-security-invoker on the Mac mini:

1. SIGINT. A gate started with `nohup ... &` inherits SIGINT as SIG_IGN, an ignored signal
   survives exec, and nine Pi-Dev-Ops tests that send a real Ctrl-C failed. A runner starts
   every step with SIGINT at its default, so every child the gate starts must too.

2. Python. A setup-python pin found no `.venv-py<version>` (only ever made by hand), fell
   back to a bare interpreter with none of the job's packages, and the job failed for want
   of uvicorn. A venv shared between jobs or runs is also wrong: a job could pass on packages
   another job, or an older head, installed (review of e41a10ad). Each job now gets a new
   venv, as a runner gives each job a fresh interpreter, and its installs always run.
"""
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401

PIN = f"{sys.version_info.major}.{sys.version_info.minor}"
# Exits 1 when it starts with SIGINT or SIGQUIT ignored (`&` ignores both), 0 at defaults.
# Quoted: inside a mirror job the interpreter is the job's venv on the Mac mini's SSD,
# "/Volumes/Mini Mini 2T Storage/...", and unquoted the shell ran "/Volumes/Mini" (exit 127).
PROBE = (f"{shlex.quote(sys.executable)} -c \"import signal,sys;"
         f"sys.exit(1 if signal.SIG_IGN in (signal.getsignal(signal.SIGINT),"
         f" signal.getsignal(signal.SIGQUIT)) else 0)\"")


def _ignore_int_and_quit():
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGQUIT, signal.SIG_IGN)


def tearDownModule():
    mirror.discard_scratch()


def _ignoring_sigint(driver: str) -> subprocess.CompletedProcess:
    """Run `driver` in a Python whose SIGINT and SIGQUIT are ignored, as `... &` leaves it."""
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(driver)], cwd=str(SCRIPTS),
        env=mirror_state.child_env(),
        capture_output=True, text=True, timeout=120, preexec_fn=_ignore_int_and_quit)


class SigintParityTests(unittest.TestCase):
    def test_the_probe_sees_an_ignored_sigint(self):
        # The control: without this the three tests below could pass on a probe that
        # cannot tell the difference.
        for only in (signal.SIGINT, signal.SIGQUIT):
            proc = subprocess.run(PROBE, shell=True,
                                  preexec_fn=lambda s=only: signal.signal(s, signal.SIG_IGN))
            self.assertEqual(proc.returncode, 1, only)

    def test_a_mirror_step_starts_with_sigint_at_its_default(self):
        proc = _ignoring_sigint(f"""
            import sys, tempfile
            from pathlib import Path
            import ci_mirror as mirror
            root = Path(tempfile.mkdtemp())
            files = {{k: root / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}}
            for f in files.values():
                f.write_text("")
            ctx = mirror.Ctx(root, "b", "h", "br", "main")
            env = {{"PATH": "/usr/bin:/bin", "HOME": str(root)}}
            status, detail = mirror.run_step({{"run": {PROBE!r}}}, {{}}, {{}}, root, ctx, env, files, 60)
            mirror.discard_scratch()
            print(status, detail)
            sys.exit(0 if status == "PASS" else 3)
        """)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_a_gate_test_command_starts_with_sigint_at_its_default(self):
        proc = _ignoring_sigint(f"""
            import sys, tempfile
            from pathlib import Path
            import pr_release_gate as gate
            try:
                gate.run_tests(Path(tempfile.mkdtemp()), [{{"command": {PROBE!r}, "exit_code": 0}}])
            except ValueError as exc:
                print(exc)
                sys.exit(3)
        """)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_a_provisioning_command_starts_with_sigint_at_its_default(self):
        proc = _ignoring_sigint(f"""
            import sys, tempfile
            from pathlib import Path
            import pr_release_gate as gate
            root = Path(tempfile.mkdtemp())
            gate.assert_node_version = lambda root: None
            gate.provision_steps = lambda root: [(root, {PROBE!r})]
            try:
                gate.provision(root)
            except ValueError as exc:
                print(exc)
                sys.exit(3)
        """)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


def _job(*runs: str, pin: str = PIN) -> dict:
    steps = [{"uses": "actions/setup-python@v5", "with": {"python-version": pin}}]
    return {"steps": steps + [{"run": r} for r in runs]}


class _Ctx:
    """The parts of mirror.Ctx these functions read."""

    def __init__(self):
        self.python_venv = None

    def sub(self, text):
        return text


def _interpreter_dir(tmp: Path) -> Path:
    """A PATH entry holding `python<PIN>`, the name setup-python's pin resolves to."""
    d = tmp / "interp"
    d.mkdir()
    os.symlink(sys.executable, d / f"python{PIN}")
    return d


def _site_packages(venv: Path) -> Path:
    return next((venv / "lib").glob("python*/site-packages"))


class FreshVenvTests(unittest.TestCase):
    def _setup(self, tmp: Path, job: dict):
        ctx = _Ctx()
        env = {"PATH": f"{_interpreter_dir(tmp)}:/usr/bin:/bin", "GITHUB_WORKSPACE": str(tmp)}
        note = mirror.check_runtime(job["steps"][0], ctx, env)
        return ctx, env, note

    def test_the_pin_gets_a_real_venv_first_on_path_outside_the_repo(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            ctx, env, note = self._setup(tmp, _job('pip install "x==1"'))
            self.assertIsNone(note)
            self.assertIsNotNone(ctx.python_venv)
            self.assertFalse(str(ctx.python_venv).startswith(str(tmp)))
            self.assertEqual(env["PATH"].split(":")[0], str(ctx.python_venv / "bin"))
            reports = subprocess.run([str(ctx.python_venv / "bin" / "python"), "-c",
                                      "import sys;print(sys.prefix != sys.base_prefix)"],
                                     capture_output=True, text=True)
            self.assertEqual(reports.stdout.strip(), "True")

    def test_a_second_job_never_sees_what_the_first_installed(self):
        # Review of e41a10ad, finding 2: a shared venv let job B import job A's package.
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            first, _, _ = self._setup(tmp, _job("pip -q install leftover"))
            (_site_packages(first.python_venv) / "leftover.py").write_text("")
            os.unlink(tmp / "interp" / f"python{PIN}")
            os.rmdir(tmp / "interp")
            second, _, _ = self._setup(tmp, _job("echo installs nothing"))
            self.assertNotEqual(first.python_venv, second.python_venv)
            self.assertFalse((_site_packages(second.python_venv) / "leftover.py").exists())

    def test_every_form_of_python_install_runs_in_a_fresh_venv(self):
        # Review of e41a10ad, findings 1 and 2: an install the mirror skipped left the job
        # on whatever an earlier run had installed. In a fresh venv every install runs.
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            forms = ["pip install -r req.txt", "pip -q install x",
                     "python -m pip --disable-pip-version-check install x",
                     "python -m pip  install x", "pip install .", "uv pip sync req.txt",
                     "poetry install"]
            job = _job(*forms)
            ctx, _, _ = self._setup(tmp, job)
            for step in job["steps"][1:]:
                self.assertTrue(mirror.needs_install(step, job, {}, tmp, ctx), step["run"])

    def test_no_other_venv_answers_for_a_tool_the_job_did_not_install(self):
        # Review of 4d2d4a57: the worktree's .venv stayed on PATH behind the job's venv,
        # so a tool the job forgot to install still ran and the step passed.
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            other = tmp / ".venv"
            (other / "bin").mkdir(parents=True)
            (other / "pyvenv.cfg").write_text("home = /usr/bin\n")
            tool = other / "bin" / "leftover-tool"
            tool.write_text("#!/bin/sh\nexit 0\n")
            tool.chmod(0o755)
            ctx = _Ctx()
            env = {"PATH": f"{other / 'bin'}:{_interpreter_dir(tmp)}:/usr/bin:/bin",
                   "GITHUB_WORKSPACE": str(tmp)}
            mirror.check_runtime(_job()["steps"][0], ctx, env)
            self.assertIsNone(shutil.which("leftover-tool", path=env["PATH"]))
            self.assertIn("/usr/bin", env["PATH"].split(":"))

    def test_the_job_venv_is_not_built_from_another_venv(self):
        # Review of cabcba91: the interpreter was found on a PATH that still held the
        # worktree's .venv, so the job's venv was built from the worktree's python.
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            other = tmp / ".venv"
            (other / "bin").mkdir(parents=True)
            (other / "pyvenv.cfg").write_text("home = /usr/bin\n")
            os.symlink(sys.executable, other / "bin" / f"python{PIN}")
            used = []
            real = mirror.fresh_venv
            mirror.fresh_venv = lambda need, exe: used.append(exe) or real(need, exe)
            try:
                env = {"PATH": f"{other / 'bin'}:{_interpreter_dir(tmp)}:/usr/bin:/bin",
                       "GITHUB_WORKSPACE": str(tmp)}
                mirror.check_runtime(_job()["steps"][0], _Ctx(), env)
            finally:
                mirror.fresh_venv = real
            self.assertEqual(len(used), 1)
            self.assertFalse(used[0].startswith(str(other)), used[0])

    def test_a_pin_found_only_inside_another_venv_warns_and_drops_it(self):
        # Review of cfbf43a6: the fallback read the unfiltered PATH and ran the job on
        # the venv silently.
        with tempfile.TemporaryDirectory() as t:
            other = Path(t) / ".venv"
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(other)], check=True)
            if not (other / "bin" / f"python{PIN}").exists():
                os.symlink(other / "bin" / "python", other / "bin" / f"python{PIN}")
            linked = Path(t) / "linked-bin"
            os.symlink(other / "bin", linked)
            # Remainder must not contain a system interpreter: this image has
            # /bin/python3.12, so `/bin` would make the pin resolvable after the
            # foreign venv is dropped — which is correct, but not what this case
            # is proving.
            empty = Path(t) / "empty-bin"
            empty.mkdir()
            for entry in (other / "bin", linked):
                ctx = _Ctx()
                env = {"PATH": f"{entry}:{empty}", "GITHUB_WORKSPACE": t}
                note = mirror.check_runtime(_job()["steps"][0], ctx, env)
                self.assertIn("none installed", note or "", entry)
                self.assertIsNone(ctx.python_venv)
                self.assertEqual(env["PATH"], str(empty), entry)

    def test_without_a_job_venv_a_pip_step_keeps_the_old_rule(self):
        with tempfile.TemporaryDirectory() as t:
            step = {"run": "pip install x"}
            self.assertFalse(mirror.needs_install(step, {}, {}, Path(t), _Ctx()))

    def test_with_no_interpreter_for_the_pin_it_reports_instead_of_guessing(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            job = _job('pip install "x==1"', pin="3.99")
            ctx = _Ctx()
            env = {"PATH": "/usr/bin:/bin", "GITHUB_WORKSPACE": str(tmp)}
            note = mirror.check_runtime(job["steps"][0], ctx, env)
            self.assertIn("pins Python 3.99; none installed", note)
            self.assertIsNone(ctx.python_venv)
            self.assertEqual(env["PATH"], "/usr/bin:/bin")


class ScratchSweepTests(unittest.TestCase):
    """Review of cabcba91: a killed run's job venvs were left behind, because the sweep did
    not know their name. Every scratch prefix must be one the sweep recognises."""

    def test_a_dead_runs_job_venv_is_swept(self):
        with tempfile.TemporaryDirectory() as t:
            dead = subprocess.run([sys.executable, "-c", "import os;print(os.getpid())"],
                                  capture_output=True, text=True).stdout.strip()
            left = Path(t) / f"ci-mirror-venv-{dead}-abcd1234"
            (left / f"py{PIN}" / "bin").mkdir(parents=True)
            os.utime(left, (0, 0))
            mirror.sweep_stale([t], 0)
            self.assertFalse(left.exists())

    def test_a_dead_runs_exec_copy_is_swept(self):
        with tempfile.TemporaryDirectory() as t:
            dead = subprocess.run([sys.executable, "-c", "import os;print(os.getpid())"],
                                  capture_output=True, text=True).stdout.strip()
            left = Path(t) / f"ci-mirror-exec-{dead}-abcd1234"
            (left / "ms-playwright" / "chromium-1").mkdir(parents=True)
            os.utime(left, (0, 0))
            mirror.sweep_stale([t], 0)
            self.assertFalse(left.exists())

    def test_a_prefix_the_sweep_cannot_read_is_refused(self):
        with self.assertRaises(ValueError):
            mirror.scratch_dir("ci-mirror-unknown-")


class RunStepsTests(unittest.TestCase):
    """The wiring: a job's own pip install runs inside its own venv, on every run."""

    def _run(self, root: Path, job: dict, interp: Path) -> dict:
        files = {k: root / ".gh" / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        files["GITHUB_ENV"].parent.mkdir(exist_ok=True)
        for f in files.values():
            f.write_text("")
        env = {"PATH": f"{interp}:/usr/bin:/bin", "HOME": str(root), "GITHUB_WORKSPACE": str(root)}
        seen: dict = {}
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        mirror.run_steps("wf", {}, "job", job, root, ctx, [], env, files, 300,
                         lambda name, status, detail="", secs=0.0: seen.__setitem__(name, status))
        return seen

    def test_install_runs_in_the_venv_on_every_run(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "req.txt").write_text("# nothing to install\n")
            interp = _interpreter_dir(root)
            job = _job("python -m pip install -r req.txt",
                       "python -c \"import sys; sys.exit(0 if sys.prefix != sys.base_prefix else 4)\"")
            job["steps"][1]["name"] = "install"
            job["steps"][2]["name"] = "runs in the venv"
            for _ in range(2):
                seen = self._run(root, job, interp)
                self.assertEqual(seen["install"], "PASS")
                self.assertEqual(seen["runs in the venv"], "PASS")

    def test_a_job_without_a_pin_does_not_inherit_the_last_jobs_venv(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "req.txt").write_text("# nothing to install\n")
            interp = _interpreter_dir(root)
            files = {k: root / ".gh" / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
            files["GITHUB_ENV"].parent.mkdir(exist_ok=True)
            for f in files.values():
                f.write_text("")
            ctx = mirror.Ctx(root, "b", "h", "br", "main")
            seen: dict = {}
            record = lambda name, status, detail="", secs=0.0: seen.__setitem__(name, status)
            for job in (_job("echo pinned"), {"steps": [{"name": "install",
                                                          "run": "pip install -r req.txt"}]}):
                env = {"PATH": f"{interp}:/usr/bin:/bin", "HOME": str(root),
                       "GITHUB_WORKSPACE": str(root)}
                mirror.run_steps("wf", {}, "job", job, root, ctx, [], env, files, 300, record)
            self.assertEqual(seen["install"], "SKIP-setup")


if __name__ == "__main__":
    unittest.main()
