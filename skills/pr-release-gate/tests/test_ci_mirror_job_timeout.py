"""The mirror's step time limit is sized from evidence, not invented (UNI-3575, 26/11/2026).

A job with no `timeout-minutes` runs for up to 360 minutes on GitHub. The mirror killed every
such step at a fixed 30 minutes, so estate-checks' full suite, which measured 29m17s on
GitHub and about 33 minutes on a loaded MacBook, was reported as "a GitHub PR check would
fail" while GitHub passed the same head. That blocked receipts for healthy changes on 26/11
(6c124cf9 once, fe434ab2 once).

Now (founder rule 8: a long check gets a limit of about twice its last measured run):
- a declared `timeout-minutes` is used as declared; GitHub enforces the same number;
- otherwise the limit is twice the step's last measured passing run, never below 30 minutes
  and never above GitHub's 360; with no measurement yet it is 120 minutes;
- a step killed at a limit GitHub does not enforce is reported as a hang to diagnose, never
  as a GitHub verdict;
- estate-checks declares its own limit, sized to the measured runs.
"""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills/pr-release-gate/scripts"))
import ci_mirror as m  # noqa: E402
import mirror_state  # noqa: E402,F401

# Slowest passing `checks` job since the limit was first declared (UNI-3575, merged
# 26/11/2026 15:32 UTC): 49.8 min on the MacBook runner, job 140049189254, started
# 26/11/2026 16:36 UTC, rounded up. Slower passes before then (up to 82.3 min) also fit under
# twice this. On 30/11/2026 a busy MacBook was cancelled at the old 70 (UNI-3677).
SLOWEST_MEASURED_MINUTES = 50


class StepLimitTests(unittest.TestCase):
    def test_declared_job_limit_is_used_exactly(self):
        self.assertEqual(m.step_limit_s({"timeout-minutes": 70}, None), (70 * 60, True))
        self.assertEqual(m.step_limit_s({"timeout-minutes": "15"}, 1.0), (15 * 60, True))

    def test_undeclared_limit_is_twice_the_last_measured_run(self):
        # The real case: a 1976 s suite must not be killed at 1800 s.
        self.assertEqual(m.step_limit_s({}, 1976.5), (3953, False))

    def test_undeclared_limit_has_a_floor_and_githubs_ceiling(self):
        self.assertEqual(m.step_limit_s({}, 5.0), (1800, False))
        self.assertEqual(m.step_limit_s({}, 5 * 3600.0), (360 * 60, False))

    def test_undeclared_and_never_measured_gets_a_generous_first_limit(self):
        self.assertEqual(m.step_limit_s({}, None), (120 * 60, False))

    def test_timeout_at_a_limit_github_does_not_enforce_is_not_called_a_github_verdict(self):
        detail = m.timeout_detail(3953, declared=False, measured=1976.5)
        self.assertIn("hang", detail)
        self.assertIn("360", detail)
        self.assertNotIn("GitHub would fail", detail)
        self.assertIn("timed out after 1800s", m.timeout_detail(1800, declared=True, measured=None))
        self.assertIn("GitHub enforces it too", m.timeout_detail(1800, declared=True, measured=None))


class DurationHistoryTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="ci-mirror-durations-"))
        self.addCleanup(__import__("shutil").rmtree, self.d, True)
        self.f = self.d / "step-durations.json"

    def test_a_passing_run_is_remembered_and_read_back(self):
        m.remember_duration(self.f, "k", 1976.5)
        self.assertEqual(m.measured_duration(self.f, "k"), 1976.5)
        self.assertIsNone(m.measured_duration(self.f, "other"))

    def test_a_garbled_history_reads_as_unmeasured_not_as_a_crash(self):
        self.f.write_text("{not json")
        self.assertIsNone(m.measured_duration(self.f, "k"))
        m.remember_duration(self.f, "k", 10.0)
        self.assertEqual(json.loads(self.f.read_text())["k"], 10.0)

    def test_an_unwritable_history_never_fails_the_mirror(self):
        self.d.chmod(0o500)
        self.addCleanup(self.d.chmod, 0o700)
        m.remember_duration(self.f, "k", 10.0)  # must not raise
        self.assertIsNone(m.measured_duration(self.f, "k"))

    def test_a_system_without_fchmod_still_remembers(self):
        # Windows has no os.fchmod before Python 3.13. The call raised AttributeError, which
        # nothing caught: the step failed and a .tmp file stayed in the state folder (UNI-3647).
        import os
        from types import SimpleNamespace
        from unittest import mock
        without = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if k != "fchmod"})
        with mock.patch.object(m, "os", without):
            m.remember_duration(self.f, "k", 10.0)
        self.assertEqual(m.measured_duration(self.f, "k"), 10.0)
        self.assertEqual([p.name for p in self.d.iterdir()], [self.f.name])

    def test_a_write_that_fails_leaves_no_tmp_file(self):
        from unittest import mock
        with mock.patch.object(m.os, "replace", side_effect=PermissionError("in use")):
            m.remember_duration(self.f, "k", 10.0)  # must not raise
        self.assertEqual(list(self.d.iterdir()), [])

    def test_a_write_never_touches_another_writers_file(self):
        # The name was <history>.<pid>.tmp. A second writer in this process, or a live run whose
        # pid looks the same from another container, had the same one: it was overwritten, and
        # the clean-up after a failed write removed it (review of 830e2a2b).
        import os
        from unittest import mock
        theirs = self.f.with_name(f"{self.f.name}.{os.getpid()}.tmp")
        theirs.write_text("another writer")
        with mock.patch.object(m.os, "replace", side_effect=PermissionError("in use")):
            m.remember_duration(self.f, "k", 10.0)
        self.assertEqual([p.name for p in self.d.iterdir()], [theirs.name])
        m.remember_duration(self.f, "k", 10.0)
        self.assertEqual(theirs.read_text(), "another writer")
        self.assertEqual(m.measured_duration(self.f, "k"), 10.0)


class JobLoopTests(unittest.TestCase):
    """The step loop uses the measured history, and records a passing run."""

    def setUp(self):
        import os, shutil, subprocess
        from unittest import mock
        self.mock = mock
        tmp_root = "/private/tmp" if m.under_volumes(tempfile.gettempdir()) else None
        self.d = Path(tempfile.mkdtemp(dir=tmp_root))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = self.d / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "f").write_text("x")
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-qm", "i"], check=True)
        self.state = self.d / "state"
        self.state.mkdir()
        p = mock.patch.object(m, "STATE", self.state)
        p.start()
        self.addCleanup(p.stop)
        self.env = mock.patch.dict(os.environ, {m.EXEC_ROOT_ENV: str(self.d), m.EXEC_MIN_FREE_ENV: "0"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_job(self, run):
        results = []
        ctx = m.Ctx(self.root, "b", "h", "br", "main")
        job = {"runs-on": "self-hosted", "steps": [{"name": "s", "run": run}]}
        m.run_job("w.yml", {}, "j", job, self.root, ctx, [], results)
        return results

    def test_a_passing_step_is_measured_and_a_slower_hang_is_stopped_as_a_hang(self):
        self.run_job("true")
        key = m.duration_key(self.root, "w.yml", "j", "s")
        self.assertIsNotNone(m.measured_duration(m.durations_path(), key))
        with self.mock.patch.object(m, "STEP_FLOOR_S", 1):
            results = self.run_job("sleep 5")
        step = [r for r in results if "s" in str(r)]
        text = json.dumps(results)
        self.assertIn("FAIL", text, step)
        self.assertIn("not a GitHub verdict", text)


class HistoryPrivacyTests(unittest.TestCase):
    """Review of 1c5cb5e4 (P1): the key held the origin URL, so a remote with a token in it
    put the token in a world-readable file. The history now holds only a hash of the key,
    and is written owner-only."""

    def setUp(self):
        import shutil, subprocess
        self.d = Path(tempfile.mkdtemp(prefix="ci-mirror-privacy-"))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = self.d / "repo"
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "remote", "add", "origin",
                        "https://reviewer:synthetic-test-value@example.invalid/repo.git"], check=True)
        self.f = self.d / "state" / "step-durations.json"

    def test_a_credential_in_the_remote_never_reaches_the_key_or_the_file(self):
        key = m.duration_key(self.root, "w.yml", "j", "s")
        self.assertNotIn("synthetic-test-value", key)
        self.assertNotIn("example.invalid", key)
        m.remember_duration(self.f, key, 12.0)
        self.assertNotIn("synthetic-test-value", self.f.read_text())
        self.assertEqual(m.measured_duration(self.f, key), 12.0)

    def test_keys_still_separate_repositories_workflows_jobs_and_steps(self):
        keys = {m.duration_key(self.root, "w.yml", "j", "s"), m.duration_key(self.root, "w.yml", "j", "t"),
                m.duration_key(self.root, "w.yml", "k", "s"), m.duration_key(self.root, "v.yml", "j", "s"),
                m.duration_key(self.d, "w.yml", "j", "s")}
        self.assertEqual(len(keys), 5)

    def test_the_history_is_owner_only_even_when_it_already_existed_wider(self):
        self.f.parent.mkdir(parents=True)
        self.f.write_text("{}")
        self.f.chmod(0o644)
        m.remember_duration(self.f, "k", 1.0)
        self.assertEqual(self.f.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.f.parent.glob("*.tmp")), [])


class FixedLimitIsolationTests(JobLoopTests):
    """A caller passing a fixed limit (the other mirror suites) must not touch the history."""

    def test_a_fixed_limit_neither_reads_nor_writes_the_history(self):
        ctx = m.Ctx(self.root, "b", "h", "br", "main")
        job = {"steps": [{"name": "s", "run": "true"}]}
        rows = []
        files = {k: self.d / "gh" / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        files["GITHUB_ENV"].parent.mkdir()
        for f in files.values():
            f.write_text("")
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.d), "GITHUB_WORKSPACE": str(self.root)}
        m.run_steps("w.yml", {}, "j", job, self.root, ctx, [], env, files, 60,
                    lambda *a: rows.append(a))
        self.assertEqual([r[1] for r in rows], ["PASS"], rows)
        self.assertFalse(m.durations_path().exists())


class WorkflowLimitTests(unittest.TestCase):
    def test_estate_checks_declares_a_limit_sized_to_measured_runs(self):
        text = (ROOT / ".github/workflows/estate-checks.yml").read_text()
        job = text[text.index("\n  checks:"):]
        found = re.search(r"^    timeout-minutes:\s*(\d+)\s*$", job, re.M)
        self.assertIsNotNone(found, "estate-checks' checks job must declare timeout-minutes")
        minutes = int(found.group(1))
        self.assertGreaterEqual(minutes, 2 * SLOWEST_MEASURED_MINUTES)
        self.assertLess(minutes, 360, "a limit is only useful if a hang is caught well before GitHub's")


if __name__ == "__main__":
    unittest.main()
