"""A process a step backgrounds does not outlive its job, on Windows (02/11/2026).

test_ci_mirror_reap.py proves this for POSIX with process groups and a self-SIGINT, and
is skipped on win32: `os.kill(os.getpid(), SIGINT)` there does not raise
KeyboardInterrupt, it terminates the process. This file is the Windows half, so the skip
loses no coverage of the behaviour that matters -- only of the POSIX mechanism.

The escape it must catch: a step backgrounds a process and the shell exits, so the
survivor's parent is gone. `taskkill /T` walks parent-child links and misses exactly
that one; a Job Object holds it whatever its parentage.

The negative case is measured in the same run. Without it, "the survivor is gone" could
be true for any reason -- the survivor never starting, for instance -- and would prove
nothing.

The survivor reports its own Windows pid. Git Bash's `$!` is an MSYS pid that tasklist
cannot resolve, and an earlier draft of this check reported a live survivor as dead
because of it.
"""
import os
import shutil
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

SURVIVOR = """import os, sys, time
with open(sys.argv[1], "w") as fh:
    fh.write(str(os.getpid()))
time.sleep(90)
"""


def _git_bash():
    """A bash that is not the WSL launcher. Windows CreateProcess searches System32 before
    PATH, so a bare "bash" in list-form Popen gets System32's bash.exe (WSL) whatever PATH
    says; on the founder's PC that launcher fails (COM+ 0x80110474) and every survivor
    script below silently never ran. shutil.which follows PATH order instead, and the
    System32/WindowsApps launchers are refused by location."""
    candidates = [shutil.which("bash"),
                  os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "bin", "bash.exe")]
    for c in candidates:
        if not c or not os.path.isfile(c):
            continue
        low = os.path.normcase(os.path.abspath(c))
        if os.path.normcase("\\System32\\") in low or os.path.normcase("\\WindowsApps\\") in low:
            continue
        return c
    return None


BASH = _git_bash() if sys.platform == "win32" else None


def _alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                         capture_output=True, text=True).stdout
    return str(pid) in out


def _gone_within(pid: int, secs: float) -> bool:
    end = time.time() + secs
    while time.time() < end:
        if not _alive(pid):
            return True
        time.sleep(0.2)
    return not _alive(pid)


@unittest.skipUnless(sys.platform == "win32", "Windows Job Object containment")
class WindowsStepContainmentTests(unittest.TestCase):
    def setUp(self):
        if BASH is None:
            self.skipTest("no Git Bash on this host; the WSL bash launcher cannot run these scripts")
        self.tmp = Path(tempfile.mkdtemp(prefix="ci-mirror-contain-"))
        self.survivor = self.tmp / "survivor.py"
        self.survivor.write_text(SURVIVOR, encoding="utf-8")
        self.strays: list[int] = []

    def tearDown(self):
        for pid in self.strays:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           capture_output=True, text=True)

    def _script(self, pidfile: Path) -> str:
        # Background the survivor and exit, so it is re-parented. Its stdio is detached,
        # as a real step's background server is (`npm run dev >log &`): a survivor still
        # holding the step's stdout keeps communicate() waiting on it for the full sleep.
        return (f"py -3 '{self.survivor.as_posix()}' '{pidfile.as_posix()}' "
                ">/dev/null 2>&1 &\nexit 0\n")

    def _survivor_pid(self, pidfile: Path, secs: float = 20.0) -> int:
        end = time.time() + secs
        while time.time() < end:
            if pidfile.exists() and pidfile.read_text().strip():
                return int(pidfile.read_text().strip())
            time.sleep(0.1)
        raise AssertionError(f"{pidfile} never got a pid")

    def _spawn(self, pidfile: Path, groups: list):
        child = mirror.spawn_contained([BASH, "-c", self._script(pidfile)],
                                       self.tmp, dict(os.environ), groups)
        child.communicate(timeout=60)
        self.assertEqual(child.returncode, 0, "the step's shell should have exited cleanly")
        return child

    def test_an_uncontained_survivor_outlives_its_shell(self):
        """The negative control: without containment the survivor really does escape, so
        the positive cases below are not passing for some unrelated reason."""
        pidfile = self.tmp / "uncontained.pid"
        subprocess.run([BASH, "-c", self._script(pidfile)], cwd=self.tmp,
                       env=dict(os.environ), capture_output=True, text=True, timeout=60)
        pid = self._survivor_pid(pidfile)
        self.strays.append(pid)
        self.assertTrue(_alive(pid), "an uncontained survivor should outlive its shell")

    def test_kill_contained_ends_a_survivor_whose_parent_is_gone(self):
        groups: list[int] = []
        pidfile = self.tmp / "contained.pid"
        child = self._spawn(pidfile, groups)
        pid = self._survivor_pid(pidfile)
        self.strays.append(pid)
        self.assertTrue(_alive(pid), "the survivor should be running before the kill")
        self.assertTrue(mirror._group_alive(child.pid),
                        "the job should report the container alive while the survivor runs")
        self.assertTrue(mirror.kill_contained(child.pid, hard=True),
                        "kill_contained should report the kill as delivered")
        self.assertTrue(_gone_within(pid, 5.0), "the survivor should be gone")
        self.assertFalse(mirror._group_alive(child.pid),
                         "the job should report the container empty")

    def test_reap_groups_ends_the_container_and_reports_nothing_left(self):
        groups: list[int] = []
        pidfile = self.tmp / "reaped.pid"
        self._spawn(pidfile, groups)
        pid = self._survivor_pid(pidfile)
        self.strays.append(pid)
        self.assertTrue(_alive(pid), "the survivor should be running before the reap")
        self.assertEqual(mirror.reap_groups(groups, grace_s=3.0), [],
                         "reap_groups should report nothing left behind")
        self.assertTrue(_gone_within(pid, 5.0), "the survivor should be gone after the reap")
        self.assertEqual(groups, [], "the recorded containers should be cleared")

    def test_a_failed_assignment_fails_the_step_rather_than_running_it_loose(self):
        """Fail closed. A step that cannot be contained is never run uncontained: the
        Unrunnable this raises is what run_steps records as a step FAIL with the reason."""
        original = mirror._win_assign
        mirror._win_assign = lambda job, handle: mirror._win_fail("AssignProcessToJobObject")
        self.addCleanup(setattr, mirror, "_win_assign", original)
        groups: list[int] = []
        with self.assertRaises(mirror.Unrunnable) as caught:
            mirror.spawn_contained(["bash", "-c", "exit 0"], self.tmp,
                                   dict(os.environ), groups)
        self.assertIn("Job Object", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
