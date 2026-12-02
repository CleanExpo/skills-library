"""A step's process group is the one the mirror started, not whatever holds its number
(UNI-3621, 28/11/2026).

The mirror remembered each step's process group by number alone. A 65-minute receipt run
passed every suite and every named step, then failed on "could not stop process group(s)
[71535] that this job's steps started". Process 71535 was a macOS preferences service for
another account, started by launchd minutes after the step that once held that number had
ended. The system reissues numbers; the mirror read the new holder as its own leftover,
and had also sent it TERM and KILL.

The identity is not a clock. A step's shell is the mirror's own child, and the system
does not reissue a number while its process is an uncollected child. So a group is the
step's while the mirror has not collected the shell, and once it has, any process
holding the number is a stranger (the first review of this change found that a recorded
start time cannot say that: two processes can share one).

ReusedNumberTests is the red-first class: each test there fails on the code before this
change (ecfb06a4). SameInstantReuseTests fails on the first version of this change
(efdb705b), which compared start times. RealLeftoverTests holds the rule that must not
weaken: a process a step really left behind is still found, stopped, and reported when
it cannot be stopped.
"""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401

POSIX_ONLY = unittest.skipIf(
    sys.platform == "win32",
    "POSIX process groups; on Windows the Job Object handle is the identity "
    "(test_ci_mirror_win_containment.py)")


def tearDownModule():
    mirror.discard_scratch()


def _remembered(pid: int):
    """The record of a finished step that once held `pid`: its shell has run and been
    collected by the mirror. The code before UNI-3621 remembered the bare number, which
    is what makes the red run a real failure of behaviour and not a missing name."""
    group = getattr(mirror, "StepGroup", None)
    if group is None:
        return pid
    shell = subprocess.Popen(["true"])
    shell.wait()
    return group(pid, shell)


def _running(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                           capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _gone_within(pid: int, secs: float) -> bool:
    deadline = time.time() + secs
    while _running(pid) and time.time() < deadline:
        time.sleep(0.05)
    return not _running(pid)


def _repo(d: str) -> Path:
    root = Path(d)
    subprocess.run(["git", "init", "-q", d], check=True)
    (root / "f").write_text("x")
    subprocess.run(["git", "-C", d, "add", "."], check=True)
    subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "i"], check=True)
    return root


def _signals_sent(calls) -> list:
    return [c for c in calls if c[1] in (signal.SIGTERM, signal.SIGKILL)]


class _Stranger:
    """A process this mirror did not start, leading its own group: what a reissued number
    points at."""

    def __enter__(self):
        self.proc = subprocess.Popen(["sleep", "300"], start_new_session=True)
        return self.proc

    def __exit__(self, *exc):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()


def _run_job_capturing_reap(script: str):
    """Run a one-step job; return (results, what the job's end was asked to reap)."""
    asked: list = []
    real = mirror.reap_groups

    def reap(groups, *a, **kw):
        asked.extend(list(groups))
        return real(groups, *a, **kw)
    with tempfile.TemporaryDirectory() as d:
        root = _repo(d)
        job = {"runs-on": "self-hosted", "steps": [{"name": "s", "run": script}]}
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        results: list = []
        with mock.patch.object(mirror, "reap_groups", reap):
            mirror.run_job("w.yml", {}, "j", job, root, ctx, [], results)
    return results, asked


@POSIX_ONLY
class ReusedNumberTests(unittest.TestCase):
    def test_a_reissued_number_is_not_signalled_and_not_a_leftover(self):
        with _Stranger() as stranger:
            groups = [_remembered(stranger.pid)]
            left = mirror.reap_groups(groups, grace_s=0.5)
            time.sleep(0.2)
            self.assertIsNone(stranger.poll(),
                              "the mirror stopped a process it did not start: the number "
                              "was reissued after the step's own shell was collected")
            self.assertEqual(left, [], "a reissued number is not this job's leftover")

    def test_a_reissued_number_held_by_another_account_does_not_fail_the_job(self):
        # 28/11/2026 as measured: the new holder belonged to another account, so every
        # signal, the existence probe included, answered "operation not permitted".
        with _Stranger() as stranger:
            calls: list = []

            def refused(pgid, sig):
                calls.append((pgid, sig))
                raise PermissionError(1, "Operation not permitted")
            groups = [_remembered(stranger.pid)]
            with mock.patch.object(mirror.os, "killpg", refused):
                left = mirror.reap_groups(groups, grace_s=0.5)
            self.assertEqual(left, [], "a refusal about a stranger was read as a leftover")
            self.assertEqual(_signals_sent(calls), [],
                             "TERM or KILL was attempted on a reissued number")

    def test_a_finished_step_with_nothing_left_is_forgotten_before_the_job_ends(self):
        # The number of an empty group is free for the system to reissue, so it is not
        # carried to the end of the job at all.
        results, asked = _run_job_capturing_reap("true")
        self.assertEqual([r["status"] for r in results], ["PASS"], results)
        self.assertEqual(asked, [], "a finished step's number was still remembered at the "
                                    "end of the job, with nothing of the step left to hold it")


@POSIX_ONLY
class SameInstantReuseTests(unittest.TestCase):
    """First review of this change (efdb705b): the recorded start time was whole seconds,
    so a new holder of the number that started in the same second read as the step's
    own and was sent SIGKILL. Nothing the process table shows may make a stranger the
    step's: here the table is made to show, for the step's number, exactly the row the
    step's own shell had while it ran."""

    def _finished_step_and_its_old_row(self):
        groups: list = []
        child = mirror.spawn_contained(["bash", "-c", "sleep 0.6"], Path(tempfile.mkdtemp()),
                                       dict(os.environ), groups)
        row = mirror._proc_table()[child.pid]
        child.communicate(timeout=30)
        return groups, child.pid, row

    def test_a_holder_with_the_same_table_row_is_not_signalled_once_the_shell_is_collected(self):
        groups, number, row = self._finished_step_and_its_old_row()
        calls: list = []

        def recorded(pgid, sig):
            calls.append((pgid, sig))
        with mock.patch.object(mirror, "_proc_table", lambda: {number: row}), \
                mock.patch.object(mirror.os, "killpg", recorded):
            delivered = mirror.kill_contained(groups[0], hard=True)
            alive = mirror._group_alive(groups[0])
            left = mirror.reap_groups(groups, grace_s=0.3)
        self.assertEqual(_signals_sent(calls), [],
                         "a process that only looks like the step's shell was signalled")
        self.assertFalse(delivered)
        self.assertFalse(alive)
        self.assertEqual(left, [])

    def test_the_shell_is_the_steps_own_until_the_mirror_collects_it(self):
        # The other half of the rule: while the shell is uncollected the number is the
        # step's whatever the table says about anything else, and the group is stopped.
        groups: list = []
        child = mirror.spawn_contained(["sleep", "300"], Path(tempfile.mkdtemp()),
                                       dict(os.environ), groups)
        try:
            self.assertIs(groups[0].child, child)
            self.assertTrue(mirror._group_alive(groups[0]))
            self.assertTrue(mirror.kill_contained(groups[0], hard=True))
            self.assertTrue(_gone_within(child.pid, 5.0))
        finally:
            child.kill()
            child.communicate()


@POSIX_ONLY
class RealLeftoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.strays: list = []

    def tearDown(self):
        for pid in self.strays:
            if _running(pid):
                os.kill(pid, signal.SIGKILL)

    def _step_with_a_survivor(self, groups: list) -> int:
        child = mirror.spawn_contained(
            ["bash", "-c", "sleep 300 > /dev/null 2>&1 &\necho $!"],
            self.tmp, dict(os.environ), groups)
        out, _ = child.communicate(timeout=30)
        survivor = int(out.strip())
        self.strays.append(survivor)
        return survivor

    def test_a_real_survivor_is_reported_alive_and_then_stopped(self):
        groups: list = []
        survivor = self._step_with_a_survivor(groups)
        self.assertEqual(len(groups), 1)
        self.assertIsNotNone(groups[0].child, "the step's group carries no handle on its shell")
        self.assertTrue(mirror._group_alive(groups[0]),
                        "a group holding a running survivor must read as alive")
        self.assertEqual(mirror.reap_groups(groups, grace_s=3.0), [])
        self.assertTrue(_gone_within(survivor, 5.0), "the survivor outlived the reap")
        self.assertEqual(groups, [])

    def test_a_survivor_that_cannot_be_stopped_is_still_reported(self):
        groups: list = []
        survivor = self._step_with_a_survivor(groups)
        number = int(groups[0])
        real = os.killpg

        def denied(pgid, sig):
            if sig in (signal.SIGTERM, signal.SIGKILL):
                raise PermissionError(1, "Operation not permitted")
            return real(pgid, sig)
        with mock.patch.object(mirror.os, "killpg", denied):
            left = mirror.reap_groups(groups, grace_s=0.3)
        self.assertEqual(left, [number], "a leftover that could not be stopped was not reported")
        self.assertTrue(_running(survivor))

    def test_a_step_with_a_survivor_stays_recorded_until_the_job_ends(self):
        pidfile = self.tmp / "child.pid"
        results, asked = _run_job_capturing_reap(
            f"sleep 300 > /dev/null 2>&1 &\necho $! > '{pidfile}'")
        self.assertEqual([r["status"] for r in results], ["PASS"], results)
        self.assertEqual(len(asked), 1, "the step's group was dropped while its survivor ran")
        survivor = int(pidfile.read_text())
        self.strays.append(survivor)
        self.assertTrue(_gone_within(survivor, 5.0), "the survivor outlived its job")

    def test_a_group_holding_only_a_finished_uncollected_shell_is_not_alive(self):
        # macOS answers "operation not permitted" for such a group, which the old code
        # read as alive; the shell is finished, so there is nothing to stop.
        groups: list = []
        child = mirror.spawn_contained(["true"], self.tmp, dict(os.environ), groups)
        try:
            deadline = time.time() + 5
            while _running(child.pid) and time.time() < deadline:
                time.sleep(0.05)
            self.assertFalse(_running(child.pid))
            self.assertFalse(mirror._group_alive(groups[0]))
            self.assertEqual(mirror.reap_groups(groups, grace_s=0.3), [])
        finally:
            child.communicate()


@POSIX_ONLY
class UnidentifiableTests(unittest.TestCase):
    """What cannot be identified is neither signalled nor called a verdict."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_a_bare_number_is_refused_not_signalled(self):
        with _Stranger() as stranger:
            with self.assertRaises(TypeError):
                mirror.reap_groups([stranger.pid], grace_s=0.3)
            self.assertIsNone(stranger.poll(), "a bare number was signalled")

    def test_an_unreadable_process_table_sends_no_signal(self):
        with _Stranger() as stranger:
            def unreadable():
                raise mirror.ProcTableUnreadable("ps: planted failure")
            groups = [_remembered(stranger.pid)]
            with mock.patch.object(mirror, "_proc_table", unreadable):
                with self.assertRaises(mirror.ProcTableUnreadable):
                    mirror.reap_groups(groups, grace_s=0.3)
            self.assertIsNone(stranger.poll())
            self.assertEqual(groups, [])

    def test_a_job_that_cannot_list_processes_is_unproven_on_this_host_not_failed(self):
        def unreadable(groups, *a, **kw):
            raise mirror.ProcTableUnreadable("ps: planted failure")
        with tempfile.TemporaryDirectory() as d:
            root = _repo(d)
            job = {"runs-on": "self-hosted", "steps": [{"name": "s", "run": "true"}]}
            ctx = mirror.Ctx(root, "b", "h", "br", "main")
            results: list = []
            with mock.patch.object(mirror, "reap_groups", unreadable):
                mirror.run_job("w.yml", {}, "j", job, root, ctx, [], results)
        self.assertEqual([(r["step"], r["status"]) for r in results],
                         [("s", "PASS"), ("*", "UNAVAILABLE-host")], results)
        self.assertIn("planted failure", results[1]["detail"])
        self.assertEqual(mirror.mirror_verdict(results), "UNPROVEN-HOST")


class ProcessTableParsingTests(unittest.TestCase):
    def test_ps_rows_keep_group_and_state(self):
        text = ("    1     1 Ss  \n"
                "71535 71535 Ss  \n"
                "67820 67813 Z   \n")
        table = mirror._parse_ps(text)
        self.assertEqual(table[71535], mirror.ProcRow(71535, "Ss"))
        self.assertEqual(table[67820].pgid, 67813)
        self.assertTrue(table[67820].state.startswith("Z"))
        self.assertEqual(len(table), 3)

    def test_a_ps_row_that_cannot_be_read_is_not_skipped(self):
        # A skipped row is an invisible process: its group would read as empty.
        for bad in ("71535 71535 Ss\ngarbage here\n", "71535 71535\n", "71535 x Ss\n",
                    "71535 71535 Ss extra\n", ""):
            with self.assertRaises(mirror.ProcTableUnreadable, msg=repr(bad)):
                mirror._parse_ps(bad)

    def test_linux_stat_survives_a_command_name_with_spaces_and_brackets(self):
        stat = ("4242 (tmux: server (1) x) S 1 4200 4200 0 -1 4194560 100 0 0 0 5 3 0 0 "
                "20 0 1 0 987654 1000000 200 18446744073709551615 1 1 0 0 0 0 0 0 0 0 0 0 "
                "17 3 0 0 0 0 0")
        self.assertEqual(mirror._parse_proc_stat(stat), mirror.ProcRow(4200, "S"))

    def test_a_linux_stat_that_cannot_be_read_is_not_skipped(self):
        with self.assertRaises(mirror.ProcTableUnreadable):
            mirror._parse_proc_stat("4242 (sh) S 1")
        with self.assertRaises(mirror.ProcTableUnreadable):
            mirror._parse_proc_stat("4242 (sh) S 1 notanumber 4200")

    @POSIX_ONLY
    def test_the_live_table_sees_this_process_and_a_child_in_its_own_group(self):
        table = mirror._proc_table()
        self.assertEqual(table[os.getpid()].pgid, os.getpgrp())
        child = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            deadline = time.time() + 5
            while mirror._proc_table().get(child.pid, mirror.ProcRow(0, "")).pgid != child.pid \
                    and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(mirror._proc_table()[child.pid].pgid, child.pid)
        finally:
            child.kill()
            child.wait()

    @unittest.skipIf(sys.platform == "win32" or sys.platform.startswith("linux"),
                     "the ps reader; Linux reads /proc")
    def test_a_table_that_does_not_show_this_process_is_refused(self):
        # Positive control inside the reader: a listing without the reader itself in it
        # is not evidence that a group is empty.
        with mock.patch.object(mirror, "_parse_ps", lambda text: {1: mirror.ProcRow(1, "Ss")}):
            with self.assertRaises(mirror.ProcTableUnreadable):
                mirror._proc_table()


if __name__ == "__main__":
    unittest.main()
