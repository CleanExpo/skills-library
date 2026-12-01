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

    def run_bash(self, *argv):
        env = {**os.environ, "HOME": self.home.as_posix(), "USERPROFILE": str(self.home)}
        r = subprocess.run([BASH, *argv], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def silent(self, *args):
        self.run_bash(SCRIPT.as_posix(), *args)

    def text(self):
        line = self.file.read_bytes().decode("utf-8")
        self.assertTrue(line.endswith("\n") and line.count("\n") == 1 and "\r" not in line, repr(line))
        epoch, text = line[:-1].split("|", 1)
        self.assertLess(abs(time.time() - int(epoch)), 120)
        return text

    def call(self, *args):
        self.silent(*args)
        return self.text()

    def test_text_is_set_and_a_touch_keeps_it(self):
        self.assertEqual(self.call("Unite-Group", "discovery"), "Unite-Group discovery")
        self.file.write_bytes(b"1|Unite-Group discovery\n")
        self.assertEqual(self.call(), "Unite-Group discovery")

    def test_text_with_line_breaks_stays_one_line(self):
        # printf makes the breaks: Git for Windows drops them from a command-line argument.
        self.run_bash("-c", 'exec "$BASH" "$0" "$(printf "two\\nlines\\rx")" more', SCRIPT.as_posix())
        self.assertEqual(self.text(), "two lines x more")
        self.assertEqual(self.call(), "two lines x more")

    def test_a_write_that_cannot_happen_is_silent(self):
        (self.home / ".claude").rmdir()
        self.silent("text")
        self.silent()

    def test_a_touch_with_no_earlier_text_says_working(self):
        self.assertEqual(self.call(), "working")


if __name__ == "__main__":
    unittest.main()
