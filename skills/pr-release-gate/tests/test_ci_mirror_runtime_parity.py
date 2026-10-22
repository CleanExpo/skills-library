"""The gate's steps run in the runtime a GitHub runner gives them (22/10/2026).

Two gaps, both found releasing Pi-Dev-Ops fix/mesh-fleet-security-invoker on the Mac mini:

1. SIGINT. A gate started with `nohup ... &` inherits SIGINT as SIG_IGN, an ignored signal
   survives exec, and nine Pi-Dev-Ops tests that send a real Ctrl-C failed. A runner starts
   every step with SIGINT at its default, so every child the gate starts must too.

2. Python. A setup-python pin found no `.venv-py<version>` (only ever made by hand), fell
   back to a bare interpreter with none of the job's packages, and the job failed for want
   of uvicorn. One hand-made venv shared by every job is also wrong: a job could pass on
   packages another job installed. Each job now gets a cached venv keyed by the pin and by
   its own pip install steps (the step text and every requirements file they read).
"""
import hashlib
import os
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

PIN = f"{sys.version_info.major}.{sys.version_info.minor}"
# Exits 1 when it starts with SIGINT ignored, 0 when SIGINT is at its default.
PROBE = (f"{sys.executable} -c \"import signal,sys;"
         f"sys.exit(1 if signal.getsignal(signal.SIGINT) == signal.SIG_IGN else 0)\"")


def tearDownModule():
    mirror.discard_scratch()


def _ignoring_sigint(driver: str) -> subprocess.CompletedProcess:
    """Run `driver` in a Python whose SIGINT is ignored, as `nohup ... &` leaves it."""
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(driver)], cwd=str(SCRIPTS),
        capture_output=True, text=True, timeout=120,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))


class SigintParityTests(unittest.TestCase):
    def test_the_probe_sees_an_ignored_sigint(self):
        # The control: without this the three tests below could pass on a probe that
        # cannot tell the difference.
        proc = subprocess.run(PROBE, shell=True,
                              preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))
        self.assertEqual(proc.returncode, 1)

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

    def __init__(self, cache: Path):
        self.venv_cache = cache
        self.python_venv = None

    def sub(self, text):
        return text


def _interpreter_dir(tmp: Path) -> Path:
    """A PATH entry holding `python<PIN>`, the name setup-python's pin resolves to."""
    d = tmp / "interp"
    d.mkdir()
    os.symlink(sys.executable, d / f"python{PIN}")
    return d


class JobFingerprintTests(unittest.TestCase):
    def test_it_follows_the_contents_of_a_requirements_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "req.lock").write_text("# v1\n")
            job = _job("pip install --require-hashes -r req.lock")
            first = mirror.job_python_installs(job, root, _Ctx(root))
            (root / "req.lock").write_text("# v2\n")
            self.assertNotEqual(first, mirror.job_python_installs(job, root, _Ctx(root)))

    def test_jobs_installing_different_things_get_different_fingerprints(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = mirror.job_python_installs(_job('pip install "ruff==0.15.10"'), root, _Ctx(root))
            b = mirror.job_python_installs(_job('pip install "pytest>=8"'), root, _Ctx(root))
            self.assertNotEqual(a, b)

    def test_steps_that_install_nothing_do_not_change_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plain = mirror.job_python_installs(_job('pip install "ruff==0.15.10"'), root, _Ctx(root))
            more = mirror.job_python_installs(
                _job('pip install "ruff==0.15.10"', "ruff check ."), root, _Ctx(root))
            self.assertEqual(plain, more)

    def test_a_requirements_file_that_is_missing_is_named_not_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(mirror.Unrunnable) as caught:
                mirror.job_python_installs(_job("pip install -r nope.lock"), root, _Ctx(root))
            self.assertIn("nope.lock", str(caught.exception))


class ManagedVenvTests(unittest.TestCase):
    def _setup(self, tmp: Path, job: dict):
        ctx = _Ctx(tmp / "cache")
        env = {"PATH": f"{_interpreter_dir(tmp)}:/usr/bin:/bin", "GITHUB_WORKSPACE": str(tmp)}
        note = mirror.check_runtime(job["steps"][0], ctx, env, job=job, root=tmp)
        return ctx, env, note

    def test_the_pin_gets_a_venv_of_its_own_first_on_path(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            ctx, env, note = self._setup(tmp, _job('pip install "x==1"'))
            self.assertIsNone(note)
            self.assertIsNotNone(ctx.python_venv)
            self.assertTrue(str(ctx.python_venv).startswith(str(tmp / "cache")))
            self.assertEqual(env["PATH"].split(":")[0], str(ctx.python_venv / "bin"))
            reports = subprocess.run([str(ctx.python_venv / "bin" / "python"), "-c",
                                      "import sys;print(sys.prefix != sys.base_prefix)"],
                                     capture_output=True, text=True)
            self.assertEqual(reports.stdout.strip(), "True")

    def test_the_jobs_install_runs_until_it_has_succeeded_once(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            job = _job('pip install "x==1"')
            ctx, _, _ = self._setup(tmp, job)
            install = job["steps"][1]
            self.assertTrue(mirror.needs_install(install, job, {}, tmp, ctx))
            mirror.mark_python_installed(ctx)
            self.assertFalse(mirror.needs_install(install, job, {}, tmp, ctx))

    def test_a_changed_lockfile_selects_a_different_venv(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            (tmp / "req.lock").write_text("# v1\n")
            job = _job("pip install --require-hashes -r req.lock")
            first, _, _ = self._setup(tmp, job)
            (tmp / "req.lock").write_text("# v2\n")
            os.unlink(tmp / "interp" / f"python{PIN}")
            os.rmdir(tmp / "interp")
            second, _, _ = self._setup(tmp, job)
            self.assertNotEqual(first.python_venv, second.python_venv)

    def test_with_no_interpreter_for_the_pin_it_reports_instead_of_guessing(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            job = _job('pip install "x==1"', pin="3.99")
            ctx = _Ctx(tmp / "cache")
            env = {"PATH": "/usr/bin:/bin", "GITHUB_WORKSPACE": str(tmp)}
            note = mirror.check_runtime(job["steps"][0], ctx, env, job=job, root=tmp)
            self.assertIn("pins Python 3.99; none installed", note)
            self.assertIsNone(ctx.python_venv)
            self.assertEqual(env["PATH"], "/usr/bin:/bin")


class RunStepsTests(unittest.TestCase):
    """The wiring: a job's own pip install runs inside its venv, once."""

    def _run(self, root: Path, ctx, job: dict, interp: Path) -> list[tuple[str, str]]:
        files = {k: root / ".gh" / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        files["GITHUB_ENV"].parent.mkdir(exist_ok=True)
        for f in files.values():
            f.write_text("")
        env = {"PATH": f"{interp}:/usr/bin:/bin", "HOME": str(root), "GITHUB_WORKSPACE": str(root)}
        seen: list[tuple[str, str]] = []
        mirror.run_steps("wf", {}, "job", job, root, ctx, [], env, files, 300,
                         lambda name, status, detail="", secs=0.0: seen.append((name, status)))
        return seen

    def test_install_runs_in_the_venv_and_is_skipped_once_it_has_succeeded(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "req.txt").write_text("# nothing to install\n")
            interp = _interpreter_dir(root)
            job = _job("python -m pip install -r req.txt",
                       "python -c \"import sys; sys.exit(0 if sys.prefix != sys.base_prefix else 4)\"")
            job["steps"][1]["name"] = "install"
            job["steps"][2]["name"] = "runs in the venv"
            ctx = mirror.Ctx(root, "b", "h", "br", "main")
            ctx.venv_cache = root / "cache"
            first = dict(self._run(root, ctx, job, interp))
            self.assertEqual(first["install"], "PASS")
            self.assertEqual(first["runs in the venv"], "PASS")
            ctx = mirror.Ctx(root, "b", "h", "br", "main")
            ctx.venv_cache = root / "cache"
            second = dict(self._run(root, ctx, job, interp))
            self.assertEqual(second["install"], "SKIP-setup")
            self.assertEqual(second["runs in the venv"], "PASS")


if __name__ == "__main__":
    unittest.main()
