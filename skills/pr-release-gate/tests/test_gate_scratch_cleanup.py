"""The release gate's temporary checkouts (pr-gate-head-*, pr-gate-merged-*) do not outlive the run.

20/12/2026 (queue job 62, disk-trend-20261220.txt): about 9 GB of full repository checkouts
named pr-gate-head-* and pr-gate-merged-* sat in the Mac mini's per-user temp folder.
`mirror_in_clean_checkout` removes its checkout in a `finally`, but a queue job's time limit
ends the gate with SIGTERM, whose default action kills Python without running any `finally`,
and SIGKILL can never be caught. Two fixes, both tested here:

1. While a checkout exists, SIGTERM and SIGHUP end the run as Ctrl-C does (ci_mirror's own
   handler), so the `finally` removes the checkout and the run still fails.
2. The checkout's name carries the gate's pid, and ci_mirror's existing stale sweep (the one
   owner of that rule) recognises the name: a dead run's checkout is reclaimed, a live run's,
   a fresh one or one any process has open is kept. Pid-less names from older gates are
   reclaimed only past the age floor.

The sweep tests use injected roots only; they never touch the machine's real temp folders.
"""
from __future__ import annotations

import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mirror = _load("ci_mirror_scratch_cleanup_under_test", "ci_mirror.py")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


def make_repo(base: Path) -> tuple[Path, str]:
    repo = base / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    return repo, git(repo, "rev-parse", "HEAD")


# Runs in a child: load the gate, start a clean-checkout mirror whose `run` signals readiness
# and then waits, as a long mirror step does. The parent sends SIGTERM, as `timeout` does.
CHILD = textwrap.dedent("""
    import importlib.util, sys, time
    from pathlib import Path
    scripts, repo, head, ready = sys.argv[1:5]
    spec = importlib.util.spec_from_file_location("gate_child", Path(scripts) / "pr_release_gate.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    gate.provision = lambda worktree: None   # nothing to install in the fixture

    def run(worktree):
        Path(ready).write_text(str(worktree))
        time.sleep(120)
        return {"verdict": "PASS"}
    gate.mirror_in_clean_checkout(Path(repo), head, "head", run)
    print("RECEIPT-WOULD-BE-WRITTEN")
""")


class SigtermRemovesCheckoutTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="gate-scratch-test-")).resolve()
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.base)])
        self.tmp = self.base / "tmp"
        self.tmp.mkdir()
        self.repo, self.head = make_repo(self.base)

    def _start(self, ready: Path) -> subprocess.Popen:
        env = {**os.environ, "TMPDIR": str(self.tmp)}
        child = subprocess.Popen([sys.executable, "-c", CHILD, str(SCRIPTS), str(self.repo),
                                  self.head, str(ready)], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        deadline = time.time() + 60
        while not ready.exists():
            if child.poll() is not None or time.time() > deadline:
                out, err = child.communicate()
                self.fail(f"the child never reached the mirror (rc {child.returncode}):\n{out}\n{err}")
            time.sleep(0.05)
        return child

    def _assert_clean(self, checkout: Path) -> None:
        self.assertFalse(checkout.exists(), f"the temporary checkout survived: {checkout}")
        left = sorted(p.name for p in self.tmp.iterdir() if p.name.startswith("pr-gate-"))
        self.assertEqual(left, [], "a pr-gate-* folder was left in the temp folder")
        listed = git(self.repo, "worktree", "list", "--porcelain")
        self.assertNotIn(str(checkout), listed, "the worktree is still registered")

    def test_sigterm_mid_run_removes_the_checkout_and_the_run_fails(self):
        ready = self.base / "ready"
        child = self._start(ready)
        checkout = Path(ready.read_text())
        self.assertTrue(checkout.exists())
        child.send_signal(signal.SIGTERM)
        out, err = child.communicate(timeout=60)
        self.assertNotEqual(child.returncode, 0, "a terminated run must not read as a pass")
        self.assertNotIn("RECEIPT-WOULD-BE-WRITTEN", out)
        self._assert_clean(checkout)

    def test_sighup_mid_run_removes_the_checkout(self):
        ready = self.base / "ready"
        child = self._start(ready)
        checkout = Path(ready.read_text())
        child.send_signal(signal.SIGHUP)
        child.communicate(timeout=60)
        self.assertNotEqual(child.returncode, 0)
        self._assert_clean(checkout)

    def test_checkout_name_carries_the_pid_and_the_sweep_knows_it(self):
        ready = self.base / "ready"
        child = self._start(ready)
        scratch = Path(ready.read_text()).parent
        self.assertTrue(scratch.name.startswith(f"pr-gate-head-{child.pid}-"), scratch.name)
        m = mirror.SCRATCH_NAME.fullmatch(scratch.name)
        self.assertIsNotNone(m, "ci_mirror's stale sweep cannot recognise the gate's checkout")
        self.assertEqual(m.group(1), str(child.pid))
        child.kill()
        child.communicate(timeout=60)


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


class SweepReclaimsKilledRunCheckoutsTests(unittest.TestCase):
    """ci_mirror.sweep_stale over injected roots, with the gate's checkout names."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="gate-sweep-test-")).resolve()
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])

    def _leftover(self, name: str, age_hours: float = 0.0) -> Path:
        path = self.root / name
        (path / "head").mkdir(parents=True)
        (path / "head" / "big.bin").write_bytes(b"x" * 1024)
        if age_hours:
            old = time.time() - age_hours * 3600
            os.utime(path, (old, old))
        return path

    def test_dead_run_removed_live_and_fresh_kept(self):
        dead = self._leftover(f"pr-gate-head-{_dead_pid()}-abcd1234", age_hours=7)
        dead_merged = self._leftover(f"pr-gate-merged-{_dead_pid()}-wxyz_678", age_hours=7)
        live = self._leftover(f"pr-gate-head-{os.getpid()}-live1234", age_hours=7)
        legacy_old = self._leftover("pr-gate-head-g9snrm86", age_hours=7)
        legacy_fresh = self._leftover("pr-gate-merged-e67zmdcd")
        other_tool = self._leftover("pr-gate-minimax-abcd1234", age_hours=7)
        removed = mirror.sweep_stale([str(self.root)], 6.0)
        for gone in (dead, dead_merged, legacy_old):
            self.assertFalse(gone.exists(), f"a killed run's checkout was kept: {gone.name}")
        for kept in (live, legacy_fresh, other_tool):
            self.assertTrue(kept.exists(), f"swept something it must keep: {kept.name}")
        self.assertEqual(len(removed), 3)

    def test_checkout_a_process_is_using_is_kept(self):
        busy = self._leftover("pr-gate-head-busy1234", age_hours=7)
        holder = subprocess.Popen(["sleep", "60"], cwd=busy / "head")
        self.addCleanup(holder.kill)
        mirror.sweep_stale([str(self.root)], 6.0)
        self.assertTrue(busy.exists(), "removed a checkout a running process has as its cwd")

    def test_nothing_removed_when_lsof_cannot_say(self):
        dead = self._leftover(f"pr-gate-head-{_dead_pid()}-abcd1234", age_hours=7)
        real = mirror.open_paths
        mirror.open_paths = lambda: None
        self.addCleanup(setattr, mirror, "open_paths", real)
        self.assertEqual(mirror.sweep_stale([str(self.root)], 6.0), [])
        self.assertTrue(dead.exists())


if __name__ == "__main__":
    unittest.main()
