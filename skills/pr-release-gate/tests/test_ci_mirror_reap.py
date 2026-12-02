"""A process a step backgrounds does not outlive its job (06/10/2026).

GitHub discards each job's machine. The mirror runs every job on this one, so a step's
`npm run dev &` from CCW-CRM's `security` job was still running when `smoke-erp` started
its own, and Next refused a second dev server in the same folder.
"""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401


def tearDownModule():
    # every Ctx and job HOME made here is a registered scratch dir (12/10/2026)
    mirror.discard_scratch()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A reaped-but-unwaited child would still answer; ask ps for its state.
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                           capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _repo(d: str) -> Path:
    root = Path(d)
    subprocess.run(["git", "init", "-q", d], check=True)
    (root / "f").write_text("x")
    subprocess.run(["git", "-C", d, "add", "."], check=True)
    subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "i"], check=True)
    return root


class _InterruptOnAppend(list):
    """Sends SIGINT the moment a step's group is about to be recorded (review P1)."""

    def __init__(self):
        super().__init__()
        self.seen: list[int] = []

    def append(self, pid):
        self.seen.append(pid)
        # Let the shell read its script first; run_step unlinks it on the way out, and a
        # shell that never read it exits on its own, which would pass this test vacuously.
        time.sleep(0.5)
        os.kill(os.getpid(), signal.SIGINT)
        super().append(pid)


# Skipped on win32, not repaired there, because every mechanism this file uses is POSIX
# and the Windows equivalent is a different one. `os.kill(os.getpid(), SIGINT)` does not
# raise KeyboardInterrupt on Windows -- it terminates the process with exit 2 -- so this
# file killed its own pytest runner and the whole suite ended with no summary at all
# (02/11/2026, founder's PC). `_alive()` needs `os.kill(pid, 0)` and `ps`, neither of
# which answers there either. Windows containment is a Job Object, and
# test_ci_mirror_win_containment.py proves the same behaviour through that path, planted
# escape and negative control included, so this skip loses the mechanism and not the
# coverage.
@unittest.skipIf(sys.platform == "win32",
                 "POSIX process groups and a self-SIGINT; the Windows path is covered by "
                 "test_ci_mirror_win_containment.py")
class ReapJobProcessesTests(unittest.TestCase):
    def test_an_interrupt_while_recording_the_group_still_reaps_it(self):
        from unittest import mock
        # A launcher that backgrounds this suite (`nohup ... &`) starts it with SIGINT
        # ignored, so the SIGINT below would never become KeyboardInterrupt and the step's
        # `sleep 300` would run out (libm-1016a, 16/10/2026). Install the default handler.
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        with tempfile.TemporaryDirectory() as d:
            root = _repo(d)
            job = {"runs-on": "self-hosted", "steps": [{"name": "s", "run": "sleep 300"}]}
            ctx = mirror.Ctx(root, "b", "h", "br", "main")
            groups = _InterruptOnAppend()
            real = mirror.run_steps

            def run_steps(*a, **kw):
                ctx.step_groups = groups
                return real(*a, **kw)
            try:
                with mock.patch.object(mirror, "run_steps", run_steps):
                    with self.assertRaises(KeyboardInterrupt):
                        mirror.run_job("w.yml", {}, "j", job, root, ctx, [], [])
                self.assertEqual(len(groups.seen), 1)
                deadline = time.time() + 3
                while _alive(groups.seen[0]) and time.time() < deadline:
                    time.sleep(0.05)
                self.assertFalse(_alive(groups.seen[0]), "interrupted step's group outlived its job")
            finally:
                for pid in groups.seen:
                    if _alive(pid):
                        os.killpg(pid, signal.SIGKILL)

    def test_a_group_that_cannot_be_stopped_fails_the_job(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            root = _repo(d)
            pidfile = root / "child.pid"
            job = {"runs-on": "self-hosted", "steps": [{
                "name": "start server",
                "run": f"sleep 300 > /dev/null 2>&1 &\necho $! > '{pidfile}'",  # TMPDIR may hold a space
            }]}
            ctx = mirror.Ctx(root, "b", "h", "br", "main")
            results: list = []
            real_killpg = os.killpg

            def denied(pgid, sig):
                if sig in (signal.SIGTERM, signal.SIGKILL):
                    raise PermissionError(1, "Operation not permitted")
                return real_killpg(pgid, sig)
            pid = None
            try:
                with mock.patch.object(mirror.os, "killpg", denied):
                    mirror.run_job("w.yml", {}, "j", job, root, ctx, [], results)
                pid = int(pidfile.read_text())
                self.assertTrue(_alive(pid))
                fails = [r for r in results if r["status"] == "FAIL"]
                self.assertEqual(len(fails), 1, results)
                self.assertIn("could not stop process group", fails[0]["detail"])
            finally:
                if pid and _alive(pid):
                    os.kill(pid, signal.SIGKILL)

    def test_a_backgrounded_child_is_gone_when_the_job_returns(self):
        with tempfile.TemporaryDirectory() as d:
            root = _repo(d)
            pidfile = root / "child.pid"
            job = {"runs-on": "self-hosted", "steps": [{
                "name": "start server",
                "run": f"sleep 300 > /dev/null 2>&1 &\necho $! > '{pidfile}'",  # TMPDIR may hold a space
            }]}
            ctx = mirror.Ctx(root, "b", "h", "br", "main")
            results: list = []
            pid = None
            try:
                mirror.run_job("w.yml", {}, "j", job, root, ctx, [], results)
                self.assertEqual([r["status"] for r in results], ["PASS"], results)
                pid = int(pidfile.read_text())
                deadline = time.time() + 3
                while _alive(pid) and time.time() < deadline:
                    time.sleep(0.05)
                self.assertFalse(_alive(pid), f"background child {pid} outlived its job")
            finally:
                if pid and _alive(pid):
                    os.kill(pid, 9)


if __name__ == "__main__":
    unittest.main()
