"""The machine-wide mirror lock is fair and visible (22/10/2026).

Every release gate on the Mac runs ci_mirror.py, and one flock serialises them all. On
22/10/2026 `lsof` showed nine processes on that lock: two `--help` calls blocked 39 min and
1 h 46 min, a run that had waited 1 h 50 min still waiting while newer runs went first, and
nothing said so -- Phill noticed before any agent did. A bare flock is not first-come-first-
served on macOS: with arrivals landing while the lock is held, the kernel hands it to
whichever woken waiter wins the race.

Every test here uses a throwaway HOME. The real lock under ~/.local/state is shared with
other sessions' live runs and must never be touched by a test.
"""
from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as m  # noqa: E402  (HelpDoesNotWaitTests holds the lock through m._lock)

# One participant: waits for its "go" file, takes the lock through the real code, logs the
# moment it holds it, then keeps it until `release` exists or `hold` seconds pass.
PARTICIPANT = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
import ci_mirror as m
name, go, log, release, hold = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], float(sys.argv[6])
open(go + ".ready", "w").close()
while not os.path.exists(go):
    time.sleep(0.002)
repo = sys.argv[7] if len(sys.argv) > 7 else "/repos/" + name
lock = m.acquire_mirror_lock(repo)
with open(log, "a") as f:
    f.write(name + "\n")
end = time.time() + hold
while time.time() < end and not os.path.exists(release):
    time.sleep(0.01)
"""


def _env(home: Path, **extra) -> dict:
    import yaml  # a fake HOME hides user site-packages, so hand the child yaml's path
    # USERPROFILE too: on Windows Path.home() reads USERPROFILE, not HOME, so without it
    # every participant there used the REAL ~/.local/state lock (found 07/11/2026 on the
    # founder's PC: the test HOME stayed empty while the participants ran).
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home),
               PYTHONPATH=str(Path(yaml.__file__).resolve().parent.parent),
               PR_RELEASE_GATE_MIN_FREE_GB="0", CI_MIRROR_QUEUE_POLL_S="0.02",
               CI_MIRROR_QUEUE_REFRESH_S="0.2")
    env.pop("CI_MIRROR_NESTED", None)
    env.pop("CI_MIRROR_WARN_MIN", None)
    # One slot unless a test asks for more: the fairness tests below were written for the
    # single machine-wide lock and still prove the queue's order with exactly that.
    env["CI_MIRROR_SLOTS"] = "1"
    env.update(extra)
    return env


def _home(test: unittest.TestCase) -> Path:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    home = Path(tmp.name)
    state = home / ".local" / "state" / "pr-release-gate" / "ci-mirror"
    state.mkdir(parents=True)
    (state / ".last-sweep").touch()  # a run that just swept: never touch real temp dirs
    return home


def _state(home: Path) -> Path:
    return home / ".local" / "state" / "pr-release-gate" / "ci-mirror"


def _enrolled(home: Path) -> int:
    """How many runs have joined the queue in this HOME: _join_queue bumps .queue.seq
    under the queue's own lock before a run starts waiting, and never lowers it."""
    try:
        return int((_state(home) / ".queue.seq").read_text().strip() or 0)
    except (OSError, ValueError):
        return 0


QUEUED = "ci_mirror: queued for the machine-wide mirror lock"


def _waiting(ps, name: str) -> bool:
    """Whether `name` is in the wait loop: it prints QUEUED only after _join_queue has
    returned, i.e. after its ticket is written and the queue's short guard lock is released.
    The ticket file alone is not enough: it exists while the guard is still held, and a run
    stopped there blocks every later run from joining at all."""
    return QUEUED in ps.err(name)


def _stop_outside_guard(home: Path, proc: subprocess.Popen, attempts: int = 200) -> None:
    """SIGSTOP `proc` at a moment it does not hold the queue's short guard lock.

    Every poll in _queue_ahead takes that guard exclusively, so a waiter frozen mid-poll
    holds it and no later run can even join the queue: the test would then measure a
    frozen guard, not fairness. Stop, probe the guard without blocking, and resume and
    retry while it is held."""
    guard_path = _state(home) / ".queue.lock"
    for _ in range(attempts):
        proc.send_signal(signal.SIGSTOP)
        with open(guard_path, "a") as guard:
            if m._try_lock(guard):
                return  # closing the file releases the probe's own lock
        proc.send_signal(signal.SIGCONT)
        time.sleep(0.005)
    raise AssertionError("could not stop the waiter outside the queue guard")


def _wait_for(pred, timeout: float, what: str):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


class _Participants:
    def __init__(self, test: unittest.TestCase, home: Path, **env):
        self.home, self.dir = home, home / "p"
        self.dir.mkdir(exist_ok=True)
        self.env = _env(home, **env)
        self.log = self.dir / "order.log"
        self.procs: dict[str, subprocess.Popen] = {}
        test.addCleanup(self.stop)

    def spawn(self, name: str, hold: float = 0.0, repo: str | None = None) -> subprocess.Popen:
        err = open(self.dir / f"{name}.err", "w")
        p = subprocess.Popen(
            [sys.executable, "-c", PARTICIPANT, str(SCRIPTS), name, str(self.dir / f"{name}.go"),
             str(self.log), str(self.dir / f"{name}.release"), str(hold)] + ([repo] if repo else []),
            env=self.env, stdout=err, stderr=err)
        err.close()
        self.procs[name] = p
        _wait_for(lambda: (self.dir / f"{name}.go.ready").exists(), 30, f"{name} to start")
        return p

    def go(self, name: str):
        (self.dir / f"{name}.go").touch()

    def release(self, name: str):
        (self.dir / f"{name}.release").touch()

    def err(self, name: str) -> str:
        return (self.dir / f"{name}.err").read_text()

    def order(self) -> list[str]:
        return self.log.read_text().split() if self.log.exists() else []

    def stop(self):
        for p in self.procs.values():
            if p.poll() is None:
                p.kill()
            p.wait()


class HelpDoesNotWaitTests(unittest.TestCase):
    def test_help_answers_while_another_run_holds_the_lock(self):
        home = _home(self)
        held = open(_state(home) / ".mirror.lock", "w")
        self.addCleanup(held.close)
        # Through the module's own lock, not flock directly: `import fcntl` here was the
        # last of the 8 collection errors that kept this whole suite from running on
        # Windows. What this test is about is `--help` not waiting; that the lock excludes
        # anyone at all is proven separately, and `_lock` is the only thing a real mirror
        # takes, so holding it this way is what a second run looks like on both platforms.
        m._lock(held)
        for flag in ("--help", "-h"):
            with self.subTest(flag=flag):
                try:
                    r = subprocess.run([sys.executable, str(SCRIPTS / "ci_mirror.py"), flag],
                                       env=_env(home), capture_output=True, text=True, timeout=20)
                except subprocess.TimeoutExpired:
                    self.fail(f"{flag} waited for another run's mirror lock")
                self.assertEqual(r.returncode, 0, r.stderr[-500:])
                self.assertIn("usage:", r.stdout)


class FairQueueTests(unittest.TestCase):
    def test_waiters_are_served_in_arrival_order(self):
        # Arrivals every 0.1 s while each holder keeps the lock 0.3 s: the queue builds
        # up behind the first holder. A bare flock served this out of order 3 runs in 3.
        home = _home(self)
        ps = _Participants(self, home)
        names = [f"r{i:02d}" for i in range(16)]
        for n in names:
            ps.spawn(n, hold=0.3)
        # Arrival is ENROLMENT, not the moment a process is told to go: each run is let go
        # only after the previous one has joined the queue. Before 07/11/2026 a fixed 0.1 s
        # gap stood in for that, and under load (a full suite beside another session's live
        # mirror) r01 reached the queue before r00 had, so the test failed on a fair queue.
        for i, n in enumerate(names):
            ps.go(n)
            _wait_for(lambda: _enrolled(home) >= i + 1, 30, f"{n} to join the queue")
        for p in ps.procs.values():
            p.wait(timeout=120)
        self.assertEqual(ps.order(), names)

    def test_a_newer_run_does_not_jump_a_waiter_that_is_slow_to_wake(self):
        # The bare flock hands a freed lock to whoever asks first. A waiter that is not on
        # a CPU at that moment (stopped here; throttled background sessions in life) lost
        # it to every newer run that arrived in the gap.
        home = _home(self)
        ps = _Participants(self, home)
        ps.spawn("holder", hold=60)
        ps.go("holder")
        _wait_for(lambda: ps.order() == ["holder"], 30, "holder to take the lock")
        early = ps.spawn("early", hold=0)
        ps.go("early")
        # Stopped only once it is waiting IN the queue. A fixed 0.5 s used to stand in for
        # that; under load early was stopped before it enrolled, so late was rightly first.
        _wait_for(lambda: _waiting(ps, "early"), 30, "early to be waiting in the queue")
        _stop_outside_guard(home, early)
        self.addCleanup(lambda: early.poll() is None and early.send_signal(signal.SIGCONT))
        ps.release("holder")
        ps.procs["holder"].wait(timeout=15)
        late = ps.spawn("late", hold=0)
        ps.go("late")
        _wait_for(lambda: _waiting(ps, "late"), 30, "late to be waiting in the queue")
        # Nobody holds the lock, so late must report the waiter everyone is behind. Waited
        # for rather than slept on: a late that jumped the queue takes the lock and never
        # prints this, so the wait fails; one that is merely slow is not a failure.
        want = f"first in line: pid {early.pid} (repo /repos/early)"
        _wait_for(lambda: want in ps.err("late"), 15, "late to report it is behind early")
        time.sleep(0.5)  # a late that took the lock anyway would be logged by now
        self.assertEqual(ps.order(), ["holder"], "late took the lock while early was waiting")
        early.send_signal(signal.SIGCONT)
        _wait_for(lambda: len(ps.order()) == 3, 15, "both waiters to run: " + str(ps.order()))
        self.assertEqual(ps.order(), ["holder", "early", "late"])

    def test_a_waiter_that_died_does_not_block_the_queue(self):
        # A SIGKILLed waiter leaves its ticket file behind; nothing can clean it up.
        home = _home(self)
        ps = _Participants(self, home)
        ps.spawn("holder", hold=60)
        ps.go("holder")
        _wait_for(lambda: ps.order() == ["holder"], 30, "holder to take the lock")
        dead = ps.spawn("dead", hold=0)
        ps.go("dead")
        queue = _state(home) / "queue"
        _wait_for(lambda: queue.is_dir() and any(queue.iterdir()), 10, "dead's ticket")
        dead.send_signal(signal.SIGKILL)
        dead.wait()
        self.assertTrue(any(queue.iterdir()), "the killed waiter's ticket must still be on disk")
        ps.spawn("next", hold=0)
        ps.go("next")
        time.sleep(0.3)
        ps.release("holder")
        _wait_for(lambda: ps.order() == ["holder", "next"], 15,
                  "the waiter behind a dead ticket to get the lock")

    def test_the_wait_names_position_and_holder(self):
        home = _home(self)
        ps = _Participants(self, home)
        holder = ps.spawn("holder", hold=60)
        ps.go("holder")
        _wait_for(lambda: ps.order() == ["holder"], 30, "holder to take the lock")
        ps.spawn("first", hold=0)
        ps.go("first")
        time.sleep(0.2)
        ps.spawn("second", hold=0)
        ps.go("second")
        _wait_for(lambda: "position 2 of 2" in ps.err("second"), 10,
                  "second to report position 2 of 2: " + ps.err("second")[-400:])
        _wait_for(lambda: "position 1 of 2" in ps.err("first"), 10,
                  "first to report position 1 of 2: " + ps.err("first")[-400:])
        line = [ln for ln in ps.err("second").splitlines() if "position 2 of 2" in ln][-1]
        self.assertIn(f"pid {holder.pid}", line)
        self.assertIn("/repos/holder", line)
        self.assertRegex(line, r"running \d+m\d\ds")
        # refreshed periodically, not printed once
        _wait_for(lambda: ps.err("second").count("position 2 of 2") >= 3, 10, "a refreshed line")
        ps.release("holder")
        _wait_for(lambda: ps.order() == ["holder", "first", "second"], 15, "the queue to drain")


class OverlongWarningTests(unittest.TestCase):
    def test_an_overlong_holder_and_wait_warn_and_the_holder_is_not_killed(self):
        home = _home(self)
        ps = _Participants(self, home, CI_MIRROR_WARN_MIN="0.01")  # 0.6 s
        holder = ps.spawn("holder", hold=60)
        ps.go("holder")
        _wait_for(lambda: ps.order() == ["holder"], 30, "holder to take the lock")
        ps.spawn("waiter", hold=0)
        ps.go("waiter")
        _wait_for(lambda: "WARNING" in ps.err("waiter") and "has waited" in ps.err("waiter"),
                  10, "the overlong warnings: " + ps.err("waiter")[-600:])
        text = ps.err("waiter")
        held = [ln for ln in text.splitlines() if "WARNING" in ln and f"pid {holder.pid}" in ln]
        self.assertTrue(held, "no warning names the overlong holder:\n" + text[-600:])
        self.assertIn("0.01-minute bound (CI_MIRROR_WARN_MIN)", held[-1])
        self.assertIn("not killed", held[-1])
        self.assertIsNone(holder.poll(), "the overlong holder must never be killed")
        ps.release("holder")
        _wait_for(lambda: ps.order() == ["holder", "waiter"], 15, "the waiter to get the lock")

    def test_no_warning_inside_the_bound(self):
        home = _home(self)
        ps = _Participants(self, home)  # default bound: 60 minutes
        ps.spawn("holder", hold=60)
        ps.go("holder")
        _wait_for(lambda: ps.order() == ["holder"], 30, "holder to take the lock")
        ps.spawn("waiter", hold=0)
        ps.go("waiter")
        _wait_for(lambda: ps.err("waiter").count("position 1 of 1") >= 2, 10, "status lines")
        self.assertNotIn("WARNING", ps.err("waiter"))
        ps.release("holder")


WORKFLOW = """name: fixture
on:
  pull_request:
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - name: Record
        run: python3 '{rec}' {name} '{log}'
"""

RECORD = """import sys, time
name, log = sys.argv[1], sys.argv[2]
with open(log, "a") as f:
    f.write(f"start {name} {time.time()}\\n")
time.sleep(1.5)
with open(log, "a") as f:
    f.write(f"end {name} {time.time()}\\n")
"""


def _git(repo: Path, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _fixture_repo(base: Path, name: str, rec: Path, log: Path) -> Path:
    repo = base / name
    (repo / ".github" / "workflows").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "base.txt").write_text("base\n")
    (repo / ".github" / "workflows" / "fixture.yml").write_text(
        WORKFLOW.format(rec=rec, name=name, log=log))
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "switch", "-qc", "feature")
    (repo / "change.txt").write_text("change\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "change")
    return repo


class SerialisationTests(unittest.TestCase):
    def test_two_concurrent_real_runs_never_overlap(self):
        home = _home(self)
        work = home / "work"
        work.mkdir()
        rec, log = work / "rec.py", work / "steps.log"
        rec.write_text(RECORD)
        repos = [_fixture_repo(work, n, rec, log) for n in ("alpha", "beta")]
        procs = [subprocess.Popen([sys.executable, str(SCRIPTS / "ci_mirror.py"), "--repo", str(r),
                                   "--json", str(work / f"{r.name}.json")],
                                  env=_env(home), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True) for r in repos]
        outs = [p.communicate(timeout=300)[0] for p in procs]
        for r, p, out in zip(repos, procs, outs):
            self.assertEqual(p.returncode, 0, f"{r.name}:\n{out[-1500:]}")
            self.assertEqual(json.loads((work / f"{r.name}.json").read_text())["verdict"], "PASS")
        spans = {}
        for line in log.read_text().splitlines():
            kind, name, t = line.split()
            spans.setdefault(name, {})[kind] = float(t)
        self.assertEqual(set(spans), {"alpha", "beta"}, log.read_text())
        a, b = sorted(spans.values(), key=lambda s: s["start"])
        self.assertLessEqual(a["end"], b["start"], f"the two runs overlapped: {spans}")


class ParallelSlotsTests(unittest.TestCase):
    """Several mirrors at once (20/11/2026). One machine-wide lock meant every release gate
    on the Mini waited for every other: PRs sat for hours behind one another's mirrors while
    the machine had cores to spare. The lock is now CI_MIRROR_SLOTS lock files; the queue
    still decides who goes next, and one worktree still never runs two mirrors at once."""

    def _real_runs(self, slots: str):
        home = _home(self)
        work = home / "work"
        work.mkdir()
        rec, log = work / "rec.py", work / "steps.log"
        rec.write_text(RECORD)
        repos = [_fixture_repo(work, n, rec, log) for n in ("alpha", "beta")]
        procs = [subprocess.Popen([sys.executable, str(SCRIPTS / "ci_mirror.py"), "--repo", str(r),
                                   "--json", str(work / f"{r.name}.json")],
                                  env=_env(home, CI_MIRROR_SLOTS=slots), stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True) for r in repos]
        outs = [p.communicate(timeout=300)[0] for p in procs]
        for r, p, out in zip(repos, procs, outs):
            self.assertEqual(p.returncode, 0, f"{r.name}:\n{out[-1500:]}")
            self.assertEqual(json.loads((work / f"{r.name}.json").read_text())["verdict"], "PASS")
        spans = {}
        for line in log.read_text().splitlines():
            kind, name, t = line.split()
            spans.setdefault(name, {})[kind] = float(t)
        return sorted(spans.values(), key=lambda s: s["start"])

    def test_two_real_runs_overlap_with_two_slots(self):
        a, b = self._real_runs("2")
        self.assertLess(b["start"], a["end"], "with two slots the second run still waited")

    def test_a_third_run_waits_while_both_slots_are_held(self):
        home = _home(self)
        ps = _Participants(self, home, CI_MIRROR_SLOTS="2")
        a, b = ps.spawn("a", hold=60), ps.spawn("b", hold=60)
        ps.go("a")
        ps.go("b")
        _wait_for(lambda: sorted(ps.order()) == ["a", "b"], 30, "both slots to be taken")
        ps.spawn("c", hold=0)
        ps.go("c")
        _wait_for(lambda: "2 of 2 slots in use" in ps.err("c"), 15,
                  "c to report both slots busy: " + ps.err("c")[-400:])
        line = [ln for ln in ps.err("c").splitlines() if "2 of 2 slots in use" in ln][-1]
        self.assertIn(f"pid {a.pid}", line)
        self.assertIn(f"pid {b.pid}", line)
        time.sleep(0.3)
        self.assertEqual(sorted(ps.order()), ["a", "b"], "c ran while both slots were held")
        ps.release("a")
        _wait_for(lambda: len(ps.order()) == 3, 15, "c to take the freed slot")
        self.assertIsNone(b.poll(), "b still holds its slot")

    def test_the_same_worktree_never_runs_two_mirrors(self):
        # A mirror cleans up the gitignored files it created; a second mirror in the same
        # worktree would have its build output removed under it.
        home = _home(self)
        ps = _Participants(self, home, CI_MIRROR_SLOTS="3")
        ps.spawn("first", hold=60, repo="/repos/shared")
        ps.go("first")
        _wait_for(lambda: ps.order() == ["first"], 30, "first to take a slot")
        ps.spawn("second", hold=0, repo="/repos/shared")
        ps.go("second")
        _wait_for(lambda: "same worktree" in ps.err("second"), 15,
                  "second to say it waits for its own worktree: " + ps.err("second")[-400:])
        time.sleep(0.3)
        self.assertEqual(ps.order(), ["first"], "two mirrors ran in one worktree")
        ps.release("first")
        ps.procs["first"].wait(timeout=15)  # reaped, as the gate reaps its mirror
        _wait_for(lambda: ps.order() == ["first", "second"], 15, "second to run after first")

    def test_an_older_mirror_on_the_bare_lock_holds_one_slot_only(self):
        home = _home(self)
        legacy = open(_state(home) / ".mirror.lock", "w")
        self.addCleanup(legacy.close)
        m._lock(legacy)  # what a copy of ci_mirror.py without slots takes
        ps = _Participants(self, home, CI_MIRROR_SLOTS="2")
        ps.spawn("new", hold=60)
        ps.go("new")
        _wait_for(lambda: ps.order() == ["new"], 15, "a run to take the second slot")
        ps.spawn("third", hold=0)
        ps.go("third")
        _wait_for(lambda: _waiting(ps, "third"), 15, "third to queue")
        time.sleep(0.3)
        self.assertEqual(ps.order(), ["new"], "a run went past an older mirror's lock")
        legacy.close()
        _wait_for(lambda: ps.order() == ["new", "third"], 15, "third to take slot 0")

    def test_slot_count_default_and_bad_values(self):
        default = max(1, min(3, (os.cpu_count() or 1) // 3))
        cases = {None: default, "2": 2, "1": 1, "0": default, "abc": default, "99": default}
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                old = os.environ.pop("CI_MIRROR_SLOTS", None)
                try:
                    if raw is not None:
                        os.environ["CI_MIRROR_SLOTS"] = raw
                    with unittest.mock.patch("sys.stderr", io.StringIO()):
                        self.assertEqual(m._slot_count(), want)
                finally:
                    os.environ.pop("CI_MIRROR_SLOTS", None)
                    if old is not None:
                        os.environ["CI_MIRROR_SLOTS"] = old


class GateStreamsTheWaitTests(unittest.TestCase):
    """The release gate captured the mirror's output and printed it only at the end, so a
    run stuck in the queue said nothing to the session waiting on it."""

    def test_mirror_stderr_reaches_the_gate_while_the_mirror_still_runs(self):
        import pr_release_gate as gate
        home = _home(self)
        release = home / "release"
        fake = home / "fake_mirror.py"
        fake.write_text(
            "import json, os, sys, time\n"
            "out = sys.argv[sys.argv.index('--json') + 1]\n"
            "print('ci_mirror: queued for the machine-wide mirror lock: position 3 of 3', "
            "file=sys.stderr, flush=True)\n"
            f"while not os.path.exists({str(release)!r}):\n"
            "    time.sleep(0.02)\n"
            "os.makedirs(os.path.dirname(out), exist_ok=True)\n"
            "json.dump({'head_sha': 'abc', 'verdict': 'PASS', 'results': []}, open(out, 'w'))\n")
        old = gate.CI_MIRROR, gate.STATE_DIR, sys.stderr
        captured = io.StringIO()
        gate.CI_MIRROR, gate.STATE_DIR, sys.stderr = fake, home / "gate-state", captured
        result = {}
        try:
            t = threading.Thread(target=lambda: result.update(r=gate.run_ci_mirror(home, "abc")))
            t.start()
            try:
                _wait_for(lambda: "position 3 of 3" in captured.getvalue(), 10,
                          "the mirror's queue line to reach the gate's stderr")
                self.assertTrue(t.is_alive(), "the line must arrive while the mirror runs")
            finally:
                release.touch()
                t.join(30)
        finally:
            gate.CI_MIRROR, gate.STATE_DIR, sys.stderr = old
        self.assertEqual(result["r"]["verdict"], "PASS")


if __name__ == "__main__":
    unittest.main()
