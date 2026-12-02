"""The timeout shim decision asks whether `timeout` is GNU's, not whether it exists.

Windows ships C:/Windows/System32/timeout.exe, which waits for a keypress and cannot run
a command. `which timeout` (not a Windows command) crashed the mirror there; the obvious
repair, `shutil.which("timeout")`, would have found System32's and installed no shim.
These controls run on POSIX with fake `timeout` programs on a private PATH.
"""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as m  # noqa: E402
import mirror_state  # noqa: E402,F401


def _fake_timeout(test, body: str) -> str:
    d = tempfile.mkdtemp(prefix="ci-mirror-timeout-probe-")
    test.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
    exe = Path(d) / "timeout"
    exe.write_text("#!/bin/sh\n" + body + "\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return d


@unittest.skipIf(os.name != "posix", "fake programs here are POSIX shell scripts")
class GnuTimeoutProbeTests(unittest.TestCase):
    def test_absent_timeout_is_not_gnu(self):
        empty = tempfile.mkdtemp(prefix="ci-mirror-timeout-probe-")
        self.addCleanup(os.rmdir, empty)
        self.assertFalse(m.gnu_timeout_on_path(empty))

    def test_a_timeout_that_cannot_run_commands_is_not_trusted(self):
        # System32/timeout.exe's answer to --version, observed on the founder's PC.
        d = _fake_timeout(self, 'echo "ERROR: Invalid value for timeout (/T)"; exit 1')
        self.assertFalse(m.gnu_timeout_on_path(d))

    def test_a_non_gnu_timeout_that_exits_zero_is_not_trusted(self):
        d = _fake_timeout(self, 'echo "timeout (busybox) 1.36"; exit 0')
        self.assertFalse(m.gnu_timeout_on_path(d))

    def test_gnu_coreutils_timeout_is_used_as_is(self):
        d = _fake_timeout(self, 'echo "timeout (GNU coreutils) 8.32"; exit 0')
        self.assertTrue(m.gnu_timeout_on_path(d))


if __name__ == "__main__":
    unittest.main()
