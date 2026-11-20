"""A workflow step's `sudo` is refused at once, never run and never left waiting.

20/11/2026: CARSI's e2e job has a runner-housekeeping step,
`sudo rm -f /etc/apt/sources.list.d/microsoft-prod.list ... || true`. On the MacBook,
`sudo` authenticates with Touch ID (pam_tid in /etc/pam.d/sudo_local), so the mirror's
background step sat on a fingerprint prompt nobody saw until the 1800 s job timeout,
and the receipt was refused for a step GitHub passes in a second.

A runner is disposable; this machine is shared, so the mirror must never run a step's
sudo. base_env puts a refusing `sudo` first on every step's PATH: it exits 1 straight
away with a reason, and the workflow's own `|| true` decides, as on a runner without
sudo rights. These controls check where `sudo` resolves BEFORE running anything, so on
code without the refusal they fail without ever invoking the real sudo.
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402


@unittest.skipIf(os.name != "posix", "the refusal is a POSIX shell script on a bash PATH")
class SudoRefusedTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ci-mirror-sudo-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.ctx = mirror.Ctx(self.root, "b", "h", "br", "main")
        self.files = {k: self.root / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        for f in self.files.values():
            f.write_text("")
        self.env = mirror.base_env(self.root, self.ctx, self.files)

    def _step_sudo(self) -> str:
        found = shutil.which("sudo", path=self.env["PATH"])
        self.assertIsNotNone(found, "no sudo at all on the step PATH")
        real = shutil.which("sudo", path=os.environ.get("PATH", "/usr/bin:/bin"))
        # Checked before anything runs: on code without the refusal this is the
        # system sudo, and running it is exactly the hang being guarded against.
        self.assertNotEqual(os.path.realpath(found), os.path.realpath(real) if real else None,
                            "a step's `sudo` resolves to the machine's real sudo")
        return found

    def test_step_sudo_is_the_refusal_not_the_machine_sudo(self):
        self._step_sudo()

    def test_housekeeping_sudo_with_or_true_passes_fast_and_removes_nothing(self):
        self._step_sudo()
        target = self.root / "microsoft-prod.list"
        target.write_text("keep me")
        start = time.time()
        status, detail = mirror.run_step(
            {"run": f'sudo rm -f "{target}" \\\n  "{self.root}/azure-cli.list" || true'},
            {}, {}, self.root, self.ctx, self.env, self.files, 60)
        self.assertEqual(status, "PASS", detail)
        self.assertLess(time.time() - start, 20)
        self.assertTrue(target.exists(), "the refused sudo still removed the file")

    def test_bare_sudo_fails_fast_and_says_why(self):
        self._step_sudo()
        start = time.time()
        status, detail = mirror.run_step({"run": "sudo true"}, {}, {}, self.root, self.ctx,
                                         self.env, self.files, 60)
        self.assertEqual(status, "FAIL")
        self.assertLess(time.time() - start, 20)
        self.assertIn("sudo", detail)
        self.assertNotIn("timed out", detail)


if __name__ == "__main__":
    unittest.main()
