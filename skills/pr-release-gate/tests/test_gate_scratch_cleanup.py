"""The release gate's temporary checkouts (pr-gate-head-*, pr-gate-merged-*) do not outlive the run.

20/12/2026 (queue job 62, disk-trend-20261220.txt): about 9 GB of full repository checkouts
named pr-gate-head-* and pr-gate-merged-* sat in the Mac mini's per-user temp folder.
`mirror_in_clean_checkout` removes its checkout in a `finally`, but a queue job's time limit
ends the gate with SIGTERM, whose default action kills Python without running any `finally`,
and SIGKILL can never be caught. Two fixes, both tested here:

1. While a checkout exists, SIGTERM and SIGHUP end the run as Ctrl-C does (ci_mirror's own
   handler), so the `finally` removes the checkout and the run still fails.
2. The checkout's name carries the gate's pid and the folder holds an owner file naming it;
   ci_mirror's existing stale sweep (the one owner of that rule) reclaims a dead run's
   checkout and keeps a live run's, a fresh one, one any process has open, one without the
   owner file, and every pid-less legacy name (never provably dead; review of e162def6).
3. A stopped run whose checkout is still open in another process (an orphaned step) leaves
   it for the sweep instead of deleting it under that process.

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
from unittest.mock import patch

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
    import subprocess
    scripts, repo, head, ready, orphan = sys.argv[1:6]
    spec = importlib.util.spec_from_file_location("gate_child", Path(scripts) / "pr_release_gate.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    gate.provision = lambda worktree: None   # nothing to install in the fixture

    def run(worktree):
        if orphan == "1":   # a step in its own session that the stop does not reach
            worker = subprocess.Popen(["sleep", "900"], cwd=worktree, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            Path(ready + ".orphan").write_text(str(worker.pid))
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

    def _start(self, ready: Path, orphan: bool = False) -> subprocess.Popen:
        env = {**os.environ, "TMPDIR": str(self.tmp)}
        child = subprocess.Popen([sys.executable, "-c", CHILD, str(SCRIPTS), str(self.repo),
                                  self.head, str(ready), "1" if orphan else "0"], env=env,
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
        owner = (scratch / mirror.GATE_OWNER_FILE).read_text().strip()
        self.assertEqual(owner, str(child.pid), "the owner file does not name the gate's pid")
        child.kill()
        child.communicate(timeout=60)

    def test_stopped_run_leaves_a_checkout_still_in_use_then_the_sweep_takes_it(self):
        ready = self.base / "ready"
        child = self._start(ready, orphan=True)
        checkout = Path(ready.read_text())
        scratch = checkout.parent
        orphan = int(Path(str(ready) + ".orphan").read_text())
        self.addCleanup(lambda: subprocess.run(["kill", "-9", str(orphan)], capture_output=True))
        held = mirror.open_paths() or set()
        deadline = time.time() + 20
        while not any(h.startswith(os.path.realpath(checkout)) for h in held):
            self.assertLess(time.time(), deadline, "the orphan never took the checkout as cwd")
            time.sleep(0.2)
            held = mirror.open_paths() or set()
        child.send_signal(signal.SIGTERM)
        _, err = child.communicate(timeout=180)
        self.assertNotEqual(child.returncode, 0)
        self.assertTrue(checkout.exists(), "deleted a checkout another process was still using")
        self.assertIn("left for ci_mirror's stale sweep", err)
        self.assertEqual(mirror.sweep_stale([str(self.tmp)], 0), [],
                         "the sweep removed a checkout still open in a process")
        os.kill(orphan, signal.SIGKILL)
        time.sleep(0.5)
        removed = mirror.sweep_stale([str(self.tmp)], 0)
        self.assertEqual([os.path.realpath(p) for p in removed], [os.path.realpath(scratch)])
        self.assertFalse(scratch.exists())


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


class SweepReclaimsKilledRunCheckoutsTests(unittest.TestCase):
    """ci_mirror.sweep_stale over injected roots, with the gate's checkout names."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="gate-sweep-test-")).resolve()
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])

    def _leftover(self, name: str, age_hours: float = 0.0, owner: str | None = None) -> Path:
        path = self.root / name
        (path / "head").mkdir(parents=True)
        if owner is not None:
            (path / mirror.GATE_OWNER_FILE).write_text(owner + "\n")
        (path / "head" / "big.bin").write_bytes(b"x" * 1024)
        if age_hours:
            old = time.time() - age_hours * 3600
            os.utime(path, (old, old))
        return path

    def _owned(self, label: str, age_hours: float = 7) -> Path:
        pid = str(_dead_pid())
        return self._leftover(f"pr-gate-{label}-{pid}-abcd1234", age_hours, owner=pid)

    def test_dead_run_removed_live_fresh_unowned_and_legacy_kept(self):
        dead = self._owned("head")
        dead_merged = self._owned("merged")
        live = self._leftover(f"pr-gate-head-{os.getpid()}-live1234", 7, owner=str(os.getpid()))
        fresh = self._owned("head", age_hours=0)
        no_owner = self._leftover(f"pr-gate-head-{_dead_pid()}-nownr123", age_hours=7)
        wrong_owner = self._leftover(f"pr-gate-head-{_dead_pid()}-wrong123", 7, owner="1")
        legacy_old = self._leftover("pr-gate-head-g9snrm86", age_hours=7)
        legacy_fresh = self._leftover("pr-gate-merged-e67zmdcd")
        other_tool = self._leftover("pr-gate-minimax-abcd1234", age_hours=7)
        removed = mirror.sweep_stale([str(self.root)], 6.0)
        for gone in (dead, dead_merged):
            self.assertFalse(gone.exists(), f"a killed run's checkout was kept: {gone.name}")
        for kept in (live, fresh, no_owner, wrong_owner, legacy_old, legacy_fresh, other_tool):
            self.assertTrue(kept.exists(), f"swept something it must keep: {kept.name}")
        self.assertEqual(len(removed), 2)

    def test_checkout_a_process_is_using_is_kept(self):
        busy = self._owned("head")
        holder = subprocess.Popen(["sleep", "60"], cwd=busy / "head")
        self.addCleanup(holder.kill)
        mirror.sweep_stale([str(self.root)], 6.0)
        self.assertTrue(busy.exists(), "removed a checkout a running process has as its cwd")

    def test_nothing_removed_when_lsof_cannot_say(self):
        dead = self._owned("head")
        real = mirror.open_paths
        mirror.open_paths = lambda: None
        self.addCleanup(setattr, mirror, "open_paths", real)
        self.assertEqual(mirror.sweep_stale([str(self.root)], 6.0), [])
        self.assertTrue(dead.exists())

    @unittest.skipUnless(any(map(os.path.exists, mirror.LSOF)), "no lsof on this machine")
    def test_lsof_is_found_when_the_path_lacks_its_folder(self):
        # The scheduled reviewer's PATH has no /usr/sbin, where macOS keeps lsof.
        with patch.dict(os.environ, {"PATH": str(self.root)}), open(self.root / "held", "w"):
            self.assertIn(str(self.root / "held"), mirror.open_paths() or set())

    def test_partial_lsof_output_counts_as_unknown(self):
        real = mirror.subprocess.run

        def partial(*args, **kwargs):
            return subprocess.CompletedProcess(args[0], 1, "p1\nn/tmp/other\n", "partial")
        mirror.subprocess.run = partial
        self.addCleanup(setattr, mirror.subprocess, "run", real)
        self.assertIsNone(mirror.open_paths(), "a failed lsof was read as a complete listing")


if __name__ == "__main__":
    unittest.main()
