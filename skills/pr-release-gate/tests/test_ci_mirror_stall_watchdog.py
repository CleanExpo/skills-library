"""A frozen scratch drive ends the mirror as a named failure, never a hang or a pass (UNI-3859).

On 10/12/2026 ci_mirror.py sat 8 hours in os.open() on an SSD that had stopped answering after
its start-up probe. The test reproduces the freeze with a FIFO that has no writer: opening it
for reading blocks in the kernel for ever, as the dead drive did. A child process is used so the
watchdog's os._exit cannot take the test runner with it, and every wait has a hard limit.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

CHILD = """
import os, sys
sys.path.insert(0, {scripts!r})
import ci_mirror
ci_mirror.start_watchdog(2)
ci_mirror.beat("opening the scratch file")
os.open({fifo!r}, os.O_RDONLY)  # no writer: blocks in the kernel like the frozen drive
print("UNREACHABLE")
"""


@unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO (POSIX)")
class FrozenOpenTests(unittest.TestCase):
    def test_frozen_open_ends_as_named_failure_with_exit_3(self):
        with tempfile.TemporaryDirectory(prefix="stall-") as tmp:
            fifo = os.path.join(tmp, "frozen")
            os.mkfifo(fifo)
            began = time.monotonic()
            try:
                proc = subprocess.run([sys.executable, "-c", CHILD.format(scripts=str(SCRIPTS), fifo=fifo)],
                                      capture_output=True, text=True, timeout=20)
            except subprocess.TimeoutExpired as exc:
                self.fail(f"the child hung past 20 s: nothing ended the frozen open (stderr={exc.stderr!r})")
            self.assertEqual(proc.returncode, 3, proc.stderr)
            self.assertLess(time.monotonic() - began, 20)
            self.assertIn("CI_MIRROR_STALLED", proc.stderr)
            self.assertIn("opening the scratch file", proc.stderr)
            self.assertIn("File ", proc.stderr)  # faulthandler's traceback line
            self.assertIn("never a pass", proc.stderr)
            self.assertNotIn("UNREACHABLE", proc.stdout)


class BeatWindowTests(unittest.TestCase):
    def setUp(self):
        self.fired: list[int] = []
        self.dog = mirror.StallWatchdog(1.0, exit_fn=self.fired.append, poll_s=0.05)
        self.dog.start()

    def test_unarmed_watchdog_never_fires(self):
        time.sleep(1.5)  # queued behind another mirror: no beat yet
        self.assertEqual(self.fired, [])

    def test_allow_s_longer_than_stall_s_does_not_fire_early(self):
        self.dog.beat("long step", allow_s=5)
        time.sleep(2.5)  # past STALL_S (1 s), inside allow_s + grace
        self.assertEqual(self.fired, [])

    def test_plain_beat_fires_after_stall_s(self):
        self.dog.beat("idle")
        deadline = time.monotonic() + 10
        while not self.fired and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.fired, [3])

    def test_beat_is_a_noop_when_no_watchdog_started(self):
        self.assertIsNone(mirror._watchdog)
        mirror.beat("anything")  # importing starts no thread and beating is harmless

    def test_invalid_env_falls_back_to_default(self):
        for bad in ("0", "-5", "abc", "inf", "nan"):
            os.environ[mirror.STALL_ENV] = bad
            try:
                self.assertEqual(mirror.stall_limit_s(), mirror.DEFAULT_STALL_S)
            finally:
                del os.environ[mirror.STALL_ENV]
        os.environ[mirror.STALL_ENV] = "42"
        try:
            self.assertEqual(mirror.stall_limit_s(), 42.0)
        finally:
            del os.environ[mirror.STALL_ENV]


if __name__ == "__main__":
    unittest.main()
