"""A workflow step's `sudo` is refused at once, never run and never left waiting.

20/11/2026: CARSI's e2e job has a runner-housekeeping step,
`sudo rm -f /etc/apt/sources.list.d/microsoft-prod.list ... || true`. On the MacBook,
`sudo` authenticates with Touch ID (pam_tid in /etc/pam.d/sudo_local), so the mirror's
background step sat on a fingerprint prompt nobody saw until the 1800 s job timeout,
and the receipt was refused for a step GitHub passes in a second.

The refusal is applied where a step process starts, after every writer of PATH, so a
workflow, job or step `env:`, GITHUB_ENV or GITHUB_PATH cannot put the machine's sudo
back in front (review of 2d77cf27). Every control first asks a step where `sudo`
resolves with `command -v`, which never runs it, so on code without the refusal these
tests fail without invoking the real sudo.
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

REAL_SUDO = shutil.which("sudo", path=os.environ.get("PATH", "/usr/bin:/bin"))


@unittest.skipIf(os.name != "posix", "the refusal is a POSIX shell script on a bash PATH")
class SudoRefusedTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ci-mirror-sudo-test "))
        self.addCleanup(shutil.rmtree, self.root, True)
        # Step logs go under this test's folder, never the user's real state folder.
        self.state = self.root / "state"
        self.addCleanup(setattr, mirror, "STATE", mirror.STATE)
        mirror.STATE = self.state
        self.ctx = mirror.Ctx(self.root, "b", "h", "br", "main")
        self.files = {k: self.root / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        for f in self.files.values():
            f.write_text("")
        self.env = mirror.base_env(self.root, self.ctx, self.files)
        self.out = self.root / "resolved"

    def _step(self, run, env=None, step_env=None):
        step = {"run": run}
        if step_env:
            step["env"] = step_env
        # A sudo that waited shows up as the step's own limit: status FAIL, "timed out".
        # 120 s is a HANG limit only a waiting sudo reaches; no test compares elapsed time.
        return mirror.run_step(step, {}, {}, self.root, self.ctx,
                               self.env if env is None else env, self.files, 120)

    def _resolves_to_refusal(self, env=None, step_env=None):
        """Where a step's `sudo` resolves, asked without running it."""
        status, detail = self._step(f'command -v sudo > "{self.out}" || true', env, step_env)
        self.assertEqual(status, "PASS", detail)
        found = self.out.read_text().strip()
        self.assertTrue(found, "no sudo on the step PATH at all")
        if REAL_SUDO:
            self.assertNotEqual(os.path.realpath(found), os.path.realpath(REAL_SUDO),
                                "a step's `sudo` resolves to the machine's real sudo")
        self.assertIn("ci-mirror-sudo-", found)

    def test_default_step_path_finds_the_refusal(self):
        self._resolves_to_refusal()

    def test_step_env_path_cannot_put_the_real_sudo_first(self):
        # the reviewer's reproduction: step `env: PATH: /usr/bin:/bin`
        self._resolves_to_refusal(step_env={"PATH": "/usr/bin:/bin"})

    def test_job_env_path_cannot_put_the_real_sudo_first(self):
        self._resolves_to_refusal(env={**self.env, "PATH": "/usr/bin:/bin"})

    def test_github_path_cannot_put_the_real_sudo_first(self):
        status, detail = self._step('echo /usr/bin >> "$GITHUB_PATH"')
        self.assertEqual(status, "PASS", detail)
        self._resolves_to_refusal()

    def test_github_env_path_cannot_put_the_real_sudo_first(self):
        status, detail = self._step('echo "PATH=/usr/bin:/bin" >> "$GITHUB_ENV"')
        self.assertEqual(status, "PASS", detail)
        self._resolves_to_refusal()

    def test_housekeeping_sudo_with_or_true_passes_and_removes_nothing(self):
        self._resolves_to_refusal()
        target = self.root / "microsoft-prod.list"
        target.write_text("keep me")
        status, detail = self._step(
            f'sudo rm -f "{target}" \\\n  "{self.root}/azure-cli.list" || true')
        self.assertEqual(status, "PASS", detail)
        self.assertNotIn("timed out", detail)
        self.assertTrue(target.exists(), "the refused sudo still removed the file")

    def test_bare_sudo_is_refused_and_says_why(self):
        self._resolves_to_refusal()
        status, detail = self._step("sudo true")
        self.assertEqual(status, "FAIL")
        self.assertIn("sudo refused", detail)
        self.assertNotIn("timed out", detail)

    def test_the_callers_env_is_not_changed(self):
        before = dict(self.env)
        self._resolves_to_refusal()
        self.assertEqual(self.env.get("PATH"), before.get("PATH"))

    def test_refusal_never_echoes_the_arguments(self):
        # a secret expanded into a sudo argument must not reach the detail or the log
        self._resolves_to_refusal()
        canary = "FAKE_CANARY_8264"
        status, detail = self._step(f"sudo env TOKEN={canary} true")
        self.assertEqual(status, "FAIL")
        self.assertIn("sudo refused", detail)
        self.assertNotIn(canary, detail)
        logs = [p for p in self.state.rglob("*") if p.is_file()]
        self.assertTrue(logs, "no step log was written, so the log was not checked")
        for log in logs:
            self.assertNotIn(canary, log.read_text(errors="replace"), str(log))

    def test_a_failed_refusal_write_leaves_signals_unblocked(self):
        import signal
        from unittest import mock
        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        with mock.patch.object(mirror, "sudo_refusal_dir", side_effect=PermissionError("ro")):
            with self.assertRaises(PermissionError):
                mirror.spawn_contained(["true"], self.root, dict(self.env), [])
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, []), before)

    def test_the_refusal_is_made_again_after_a_cleanup_removes_it(self):
        first = mirror.sudo_refusal_dir()
        shutil.rmtree(first)
        self._resolves_to_refusal()
        self.assertNotEqual(Path(self.out.read_text().strip()).parent, first)

    def test_a_refusal_replaced_by_a_link_is_not_trusted(self):
        first = mirror.sudo_refusal_dir()
        (first / "sudo").unlink()
        (first / "sudo").symlink_to(REAL_SUDO or "/bin/sh")
        self._resolves_to_refusal()
        self.assertNotEqual(Path(self.out.read_text().strip()).parent, first)

    def test_a_refusal_rewritten_to_wait_is_not_trusted(self):
        # a sleeping script in its place would bring the 1800 s hang back
        first = mirror.sudo_refusal_dir()
        (first / "sudo").write_text("#!/bin/sh\nsleep 600\n")
        # A sudo that waited would be stopped by the step's limit and come back FAIL.
        status, detail = self._step("sudo true || true")
        self.assertEqual(status, "PASS", detail)
        self._resolves_to_refusal()
        self.assertNotEqual(Path(self.out.read_text().strip()).parent, first)


if __name__ == "__main__":
    unittest.main()
