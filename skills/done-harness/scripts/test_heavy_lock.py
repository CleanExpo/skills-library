"""Controls for heavy_lock.py, the shared first-come-first-served heavy-run lock (UNI-3542).

Every waiter here is a real separate process, and the interop tests use the real
/usr/bin/lockf, because the defects are between processes. Plain Python, as
scripts/run-estate-checks.py runs it:
    python3 skills/done-harness/scripts/test_heavy_lock.py      (exit 1 on any failure)
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import heavy_lock  # noqa: E402

HL = os.path.join(HERE, "heavy_lock.py")
LOCKF = "/usr/bin/lockf"
PY = sys.executable
SPAWNED = []  # every child, so a failing test never leaves a holder or waiter behind


def spawn(args, **kw):
    p = subprocess.Popen(args, **kw)
    SPAWNED.append(p)
    return p


def wait_for(pred, what, limit=20.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.05)
    raise AssertionError("timed out waiting for: " + what)


def waiters(lock):
    return [w for w in heavy_lock.status(lock)["waiters"] if w.get("alive")]


def gate_cmd(gate):
    """Hold until the gate file exists; gives up after 60 s so a failed test leaves no orphan."""
    return [PY, "-c", "import os,sys,time\nt=time.time()\n"
            "while not os.path.exists(sys.argv[1]) and time.time()-t<60: time.sleep(0.05)", gate]


HOLD_SRC = ("import os,sys,time\ns=time.time(); open(sys.argv[2],'w').close()\n"
            "while not os.path.exists(sys.argv[1]) and time.time()-s<60: time.sleep(0.05)\n"
            "if len(sys.argv) > 3: open(sys.argv[3],'a').write('%s %r %r\\n' % (sys.argv[4], s, time.time()))")


def bare_holder(lock, gate, flags=("-k",), log=None, name="BARE"):
    """A real /usr/bin/lockf holding `lock` until `gate` exists. Returns once it holds:
    the held command itself writes a ready file, so no sleep stands in for "it has started"."""
    ready = gate + ".ready"
    extra = [log, name] if log else []
    p = spawn([LOCKF] + list(flags) + [lock, PY, "-c", HOLD_SRC, gate, ready] + extra)
    wait_for(lambda: os.path.exists(ready), "bare lockf holder to start")
    return p


def record_cmd(log, name, hold=0.0):
    """A command that appends `name start end` to log, holding for `hold` seconds."""
    return [PY, "-c",
            "import sys,time; s=time.time(); time.sleep(%r); "
            "open(sys.argv[1],'a').write('%%s %%r %%r\\n' %% (sys.argv[2], s, time.time()))"
            % hold, log, name]


def hl_run(lock, cmd, wait=None):
    args = [PY, HL, "run", "--lock", lock]
    if wait is not None:
        args += ["--wait", str(wait)]
    return spawn(args + ["--"] + cmd, stderr=subprocess.PIPE, text=True)


def read_log(log):
    if not os.path.exists(log):
        return []
    rows = []
    for line in open(log).read().splitlines():
        name, s, e = line.split()
        rows.append((name, float(s), float(e)))
    return rows


def test_three_waiters_are_served_in_arrival_order(tmp):
    # Three trials, so a lock with no ordering passes by chance at most 1 in 216.
    for trial in range(3):
        lock = os.path.join(tmp, "fifo-%d.lock" % trial)
        log = os.path.join(tmp, "fifo-%d.log" % trial)
        gate = os.path.join(tmp, "gate-%d" % trial)
        holder = hl_run(lock, gate_cmd(gate))
        wait_for(lambda: heavy_lock.status(lock)["holder"] is not None, "first holder")
        procs = []
        for i, name in enumerate(("A", "B", "C")):
            procs.append(hl_run(lock, record_cmd(log, name, 0.1)))
            # Arrival order is enforced by waiting for each ticket before the next starts.
            wait_for(lambda: len(waiters(lock)) == i + 1, "ticket %s" % name)
        open(gate, "w").close()
        for p in [holder] + procs:
            assert p.wait(timeout=60) == 0, p.stderr.read()
        order = [r[0] for r in read_log(log)]
        assert order == ["A", "B", "C"], "trial %d served %s" % (trial, order)


def test_a_dead_waiter_does_not_block_the_queue(tmp):
    lock = os.path.join(tmp, "dead.lock")
    log = os.path.join(tmp, "dead.log")
    gate = os.path.join(tmp, "dead-gate")
    holder = hl_run(lock, gate_cmd(gate))
    wait_for(lambda: heavy_lock.status(lock)["holder"] is not None, "holder")
    doomed = hl_run(lock, record_cmd(log, "DOOMED"))
    wait_for(lambda: len(waiters(lock)) == 1, "doomed ticket")
    live = hl_run(lock, record_cmd(log, "LIVE"))
    wait_for(lambda: len(waiters(lock)) == 2, "live ticket")
    os.kill(doomed.pid, signal.SIGKILL)  # a crash: no cleanup code runs
    doomed.wait(timeout=10)
    open(gate, "w").close()
    assert holder.wait(timeout=30) == 0
    try:
        rc = live.wait(timeout=20)
    except subprocess.TimeoutExpired:
        live.kill()
        raise AssertionError("the live waiter is stuck behind a dead waiter's ticket: %s"
                             % heavy_lock.status(lock))
    assert rc == 0 and [r[0] for r in read_log(log)] == ["LIVE"]
    assert heavy_lock.status(lock)["waiters"] == [], "the dead ticket was left in the queue"


def _bare_lockf_excludes_ticket_holder(tmp, flags):
    tag = "k" if flags else "nok"
    lock = os.path.join(tmp, "interop-%s.lock" % tag)
    log = os.path.join(tmp, "interop-%s.log" % tag)
    gate = os.path.join(tmp, "interop-%s-gate" % tag)
    bare = bare_holder(lock, gate, flags, log=log)
    ticket = hl_run(lock, record_cmd(log, "TICKET"))
    # Release only once the ticket process is live (queued, or wrongly already run).
    wait_for(lambda: waiters(lock) or "TICKET" in [r[0] for r in read_log(log)],
             "ticket process to reach the queue")
    time.sleep(0.5)  # a ticket holder that ignores the real lock runs inside this window
    open(gate, "w").close()
    assert bare.wait(timeout=30) == 0
    assert ticket.wait(timeout=30) == 0, ticket.stderr.read()
    rows = dict((r[0], r[1:]) for r in read_log(log))
    assert set(rows) == {"BARE", "TICKET"}, rows
    assert rows["TICKET"][0] >= rows["BARE"][1], (
        "ticket holder ran while bare lockf %s held the lock: %s" % (flags, rows))


def test_a_bare_lockf_holder_excludes_a_ticket_holder(tmp):
    _bare_lockf_excludes_ticket_holder(tmp, ["-k"])


def test_a_bare_lockf_holder_without_k_excludes_a_ticket_holder(tmp):
    # lockf without -k unlinks the file on exit: the case the inode re-check exists for.
    _bare_lockf_excludes_ticket_holder(tmp, [])


def test_a_ticket_holder_excludes_bare_lockf(tmp):
    lock = os.path.join(tmp, "reverse.lock")
    gate = os.path.join(tmp, "reverse-gate")
    holder = hl_run(lock, gate_cmd(gate))
    wait_for(lambda: heavy_lock.status(lock)["holder"] is not None, "holder")
    rc = subprocess.run([LOCKF, "-k", "-t", "0", lock, "true"], capture_output=True).returncode
    open(gate, "w").close()
    holder.wait(timeout=30)
    assert rc == 75, "bare lockf got the lock while a ticket holder held it (rc=%s)" % rc


def test_a_lock_wait_that_expires_never_runs_the_command(tmp):
    lock = os.path.join(tmp, "expire.lock")
    log = os.path.join(tmp, "expire.log")
    gate = os.path.join(tmp, "expire-gate")
    bare = bare_holder(lock, gate)
    p = hl_run(lock, record_cmd(log, "RAN"), wait=0.5)
    try:
        rc = p.wait(timeout=30)
        err = p.stderr.read()
    finally:
        open(gate, "w").close()  # released only after the waiter has given up
        bare.wait(timeout=30)
    assert rc == heavy_lock.EXIT_LOCK_WAIT and "did not run: lock wait" in err, (rc, err)
    assert read_log(log) == []
    assert heavy_lock.status(lock)["waiters"] == []


def test_the_run_timeout_starts_after_the_lock_is_acquired(tmp):
    lock = os.path.join(tmp, "timer.lock")
    log = os.path.join(tmp, "timer.log")
    gate = os.path.join(tmp, "timer-gate")
    bare = bare_holder(lock, gate)
    p = spawn([PY, HL, "run", "--lock", lock, "--timeout", "5", "--"]
              + record_cmd(log, "RAN", 0.1), stderr=subprocess.PIPE, text=True)
    wait_for(lambda: len(waiters(lock)) == 1, "the timed job to queue")
    time.sleep(6)  # queued longer than its whole time limit
    open(gate, "w").close()
    rc = p.wait(timeout=30)
    bare.wait(timeout=30)
    assert rc == 0, "a 0.1 s job with a 5 s limit failed after a 6 s queue wait: %s %s" % (
        rc, p.stderr.read())


def main():
    if not os.path.exists(LOCKF) or not heavy_lock.available():
        print("CANNOT RUN: needs %s and fcntl.flock (macOS). Not a pass." % LOCKF)
        return 1
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        tmp = tempfile.mkdtemp(prefix="heavylock-")
        try:
            fn(tmp)
            print("ok   " + name)
        except Exception:  # noqa: BLE001
            failed += 1
            print("FAIL " + name)
            traceback.print_exc()
        finally:
            for p in SPAWNED:
                if p.poll() is None:
                    p.kill()
                    p.wait()
            del SPAWNED[:]
            shutil.rmtree(tmp, ignore_errors=True)
    print("%d/%d passed" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
