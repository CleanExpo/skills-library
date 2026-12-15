"""The shared file lock: one holder at a time, released when the holder dies, on every OS.

Run: python hooks/lib/test_file_lock.py

Each test locks a file in a temporary folder. A second process holds the lock where the
test needs "another holder", because locks are per process on POSIX (flock is per open
file description) and per handle on Windows; a child process is the case callers face.
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import file_lock  # noqa: E402

# The child takes the lock, says "held", then waits until stdin closes or it is killed.
HOLDER = (
    "import sys\n"
    f"sys.path.insert(0, {str(HERE)!r})\n"
    "import file_lock\n"
    "f = open(sys.argv[1], 'a+')\n"
    "assert file_lock.try_lock(f), 'child could not take a free lock'\n"
    "print('held', flush=True)\n"
    "sys.stdin.read()\n"
)


class FileLockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "x.lock")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("owner record\n")

    def tearDown(self):
        self.tmp.cleanup()

    def _holder(self):
        p = subprocess.Popen([sys.executable, "-c", HOLDER, self.path],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.assertEqual(p.stdout.readline().strip(), "held")
        return p

    def test_a_held_lock_refuses_a_second_holder(self):
        p = self._holder()
        try:
            with open(self.path, "a+") as f:
                self.assertFalse(file_lock.try_lock(f))
                self.assertFalse(file_lock.try_lock_shared(f))
        finally:
            p.stdin.close()
            p.wait(timeout=30)

    def test_the_lock_is_released_when_its_holder_is_killed(self):
        p = self._holder()
        p.kill()
        p.wait(timeout=30)
        with open(self.path, "a+") as f:
            deadline = time.monotonic() + 10
            while not file_lock.try_lock(f):
                self.assertLess(time.monotonic(), deadline, "a dead holder kept its lock")
                time.sleep(0.05)
            file_lock.unlock(f)

    def test_unlock_lets_the_next_holder_in(self):
        # The handle stays open, so only unlock() (not closing the file) can release it.
        with open(self.path, "a+") as f, open(self.path, "a+") as other:
            self.assertTrue(file_lock.try_lock(f))
            self.assertFalse(file_lock.try_lock(other))
            file_lock.unlock(f)
            self.assertTrue(file_lock.try_lock(other))
            file_lock.unlock(other)

    def test_a_locked_file_stays_readable_and_keeps_its_position(self):
        p = self._holder()
        try:
            with open(self.path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "owner record\n")
        finally:
            p.stdin.close()
            p.wait(timeout=30)
        with open(self.path, "r+", encoding="utf-8") as f:
            f.seek(3)
            self.assertTrue(file_lock.try_lock(f))
            self.assertEqual(f.tell(), 3)
            file_lock.unlock(f)
            self.assertEqual(f.tell(), 3)

    def test_a_raw_descriptor_works_and_keeps_its_position(self):
        fd = os.open(self.path, os.O_RDWR)
        try:
            os.lseek(fd, 5, os.SEEK_SET)
            self.assertTrue(file_lock.try_lock(fd))
            self.assertEqual(os.lseek(fd, 0, os.SEEK_CUR), 5)
            p = subprocess.Popen([sys.executable, "-c",
                                  f"import sys; sys.path.insert(0, {str(HERE)!r}); import file_lock;"
                                  f" f = open({self.path!r}, 'a+');"
                                  " sys.exit(0 if not file_lock.try_lock(f) else 1)"])
            self.assertEqual(p.wait(timeout=30), 0, "a second process took a held lock")
            file_lock.unlock(fd)
        finally:
            os.close(fd)

    def test_an_error_that_is_not_contention_is_raised_not_reported_busy(self):
        # A closed descriptor is a fault, not "another holder". Reporting it as busy would
        # make callers wait and retry, then say the claim is taken, hiding the real fault.
        fd = os.open(self.path, os.O_RDWR)
        os.close(fd)
        with self.assertRaises(OSError):
            file_lock.try_lock(fd)

    def test_lock_waits_until_the_holder_goes(self):
        p = self._holder()
        with open(self.path, "a+") as f:
            start = time.monotonic()
            threading.Timer(0.5, p.stdin.close).start()  # the holder leaves after 0.5 s
            file_lock.lock(f)
            self.assertGreaterEqual(time.monotonic() - start, 0.4)
            file_lock.unlock(f)
        p.wait(timeout=30)


if __name__ == "__main__":
    unittest.main()
