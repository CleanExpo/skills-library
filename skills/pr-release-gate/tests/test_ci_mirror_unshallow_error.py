"""ci_mirror must report why `git fetch --unshallow` failed, not discard it.

When a local step makes the clone shallow and the unshallow fetch fails, the reason git
printed is the only thing that tells a reviewer or Phill what to fix. The old code threw
that output away and recorded a bare "--unshallow failed".
"""
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as m  # noqa: E402
import mirror_state  # noqa: E402,F401


class UnshallowErrorTests(unittest.TestCase):
    def test_failed_unshallow_reports_git_stderr(self):
        recorded = []
        ctx = mock.MagicMock()
        ctx.condition.return_value = True
        ctx.sub.side_effect = lambda s: s
        ctx.job_failed = False
        ctx.python_venv = None
        job = {"steps": [{"name": "build", "run": "python3 -m pytest -q"}]}
        failed_fetch = subprocess.CompletedProcess(
            args=[], returncode=128, stdout="", stderr="fatal: could not read from remote")

        def fake_git(root, *args):
            if args == ("rev-parse", "--is-shallow-repository"):
                return "true"
            return ""

        with mock.patch.object(m, "git", side_effect=fake_git), \
                mock.patch.object(m.subprocess, "run", return_value=failed_fetch), \
                mock.patch.object(m, "run_step", return_value=("PASS", "")):
            m.run_steps("wf", {}, "job", job, Path("/tmp"), ctx, {}, {}, [], 60,
                        lambda name, status, detail="", secs=0.0:
                        recorded.append((name, status, detail)))

        fails = [d for (_n, s, d) in recorded if s == "FAIL"]
        self.assertTrue(fails, f"expected a FAIL record, got {recorded}")
        self.assertIn("fatal: could not read from remote", fails[0])


if __name__ == "__main__":
    unittest.main()
