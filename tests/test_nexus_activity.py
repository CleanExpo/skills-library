"""nexus-activity.sh writes one line, <epoch>|<text>, and a call with no text keeps the last text.

HOME is a temporary folder, so the real ~/.claude/nexus-activity is never touched.
Run: python tests/test_nexus_activity.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "nexus-activity.sh"
# On Windows a bare `bash` can be WSL, which has another disk and another HOME.
GIT_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")
BASH = (str(GIT_BASH) if GIT_BASH.is_file() else None) if sys.platform == "win32" else shutil.which("bash")


@unittest.skipUnless(BASH, "no bash here (on Windows: Git Bash)")
class NexusActivity(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="nexus-"))
        self.addCleanup(shutil.rmtree, str(self.home), True)
        (self.home / ".claude").mkdir()
        self.file = self.home / ".claude" / "nexus-activity"

    def call(self, *args):
        env = {**os.environ, "HOME": self.home.as_posix()}
        r = subprocess.run([BASH, SCRIPT.as_posix(), *args], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        line = self.file.read_text(encoding="utf-8")
        self.assertTrue(line.endswith("\n") and line.count("\n") == 1, repr(line))
        epoch, text = line[:-1].split("|", 1)
        self.assertLess(abs(time.time() - int(epoch)), 120)
        return text

    def test_text_is_set_and_a_touch_keeps_it(self):
        self.assertEqual(self.call("Unite-Group", "discovery"), "Unite-Group discovery")
        self.file.write_bytes(b"1|Unite-Group discovery\n")
        self.assertEqual(self.call(), "Unite-Group discovery")

    def test_a_touch_with_no_earlier_text_says_working(self):
        self.assertEqual(self.call(), "working")


if __name__ == "__main__":
    unittest.main()
