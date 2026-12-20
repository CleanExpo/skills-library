"""Runs the full-journey-audit self-tests. Each self-test was seen to fail on a planted bug."""
import subprocess, sys, unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


class SelfTests(unittest.TestCase):
    def run_selftest(self, name):
        r = subprocess.run([sys.executable, str(SCRIPTS / name), "--self-test"], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("FAIL", r.stdout)

    def test_discover(self):
        self.run_selftest("discover.py")

    def test_scaffold(self):
        self.run_selftest("scaffold.py")

    def test_matrix(self):
        self.run_selftest("matrix.py")


if __name__ == "__main__":
    unittest.main()
