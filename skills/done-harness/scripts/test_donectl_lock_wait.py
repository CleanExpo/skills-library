"""Controls for UNI-3542: a criterion's time limit starts when the heavy lock is held.

Recipes are written `/usr/bin/lockf <shared lock> cmd`. Before UNI-3542 the criterion
timer wrapped lockf, so time queued behind other jobs counted against the check and
correct code read FAILED, exit 124 (RA-8109, RA-8608). Each test builds a real
throwaway repository and contract through donectl, and holds the lock from a real
separate /usr/bin/lockf process. Plain Python, as scripts/run-estate-checks.py runs it:
    python3 skills/done-harness/scripts/test_donectl_lock_wait.py      (exit 1 on any failure)
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import donectl  # noqa: E402
from test_donectl_verify import crit, locked, make_repo  # noqa: E402
import heavy_lock  # noqa: E402
from test_heavy_lock import SPAWNED, bare_holder  # noqa: E402

LOCKF = "/usr/bin/lockf"


def lock_file(tmp):
    d = os.path.join(tmp, "hot tmp")  # the real lock path has spaces in it
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "ra-heavy.lock")


def hold(lock, tmp):
    """A real /usr/bin/lockf holding `lock` until release() is called. Returns once it holds."""
    gate = os.path.join(tmp, "release.gate")
    p = bare_holder(lock, gate)

    def release():
        open(gate, "w").close()
        p.wait(timeout=30)
    return release


def release_after_queued(lock, release, seconds):
    """In the background: once a waiter is in the queue, keep holding `seconds` more, then release."""
    def run():
        end = time.monotonic() + 60
        while not heavy_lock.status(lock)["waiters"] and time.monotonic() < end:
            time.sleep(0.05)
        time.sleep(seconds)
        release()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th


def test_a_lock_held_past_the_time_limit_is_not_a_code_failure(tmp):
    lock = lock_file(tmp)
    flag = os.path.join(os.environ["HOME"], "ran.flag")
    locked([crit("C1", "/usr/bin/lockf -k '%s' /usr/bin/touch '%s'" % (lock, flag), timeout=2)])
    release = hold(lock, tmp)
    th = release_after_queued(lock, release, 3)  # queued 3 s; the criterion may run 2 s
    try:
        out, rc = donectl.verify()
    finally:
        th.join(timeout=70)
        release()
    m = out["matrix"][0]
    assert not (m.get("exit_code") == 124 and m["evidence"] == "FAILED"), (
        "queue time was counted against the check: %s" % m)
    assert m["evidence"] == "PROVEN" and rc == 0 and out["verification_status"] == "PASS", out
    assert m["lock_wait_s"] >= 3 and m["duration_s"] < 2, m
    assert m["recipe"].startswith("/usr/bin/lockf"), "the report must keep the recipe as locked"
    assert os.path.exists(flag)


def test_a_wait_past_the_cap_reports_did_not_run_never_failed_or_passed(tmp):
    lock = lock_file(tmp)
    flag = os.path.join(os.environ["HOME"], "ran.flag")
    locked([crit("C1", "/usr/bin/lockf '%s' /usr/bin/touch '%s'" % (lock, flag), timeout=30)])
    release = hold(lock, tmp)  # held until both verifies have returned
    os.environ[donectl.LOCK_WAIT_ENV] = "1"
    try:
        out, rc = donectl.verify()
        part, prc = donectl.verify(only=["C1"])
    finally:
        os.environ.pop(donectl.LOCK_WAIT_ENV, None)
        release()
    m = out["matrix"][0]
    assert m["evidence"] == "UNPROVEN" and m["result"] == "DID_NOT_RUN_LOCK_WAIT", m
    assert "did not run: lock wait" in m["reason"] and "exit_code" not in m, m
    assert rc == 1 and out["verification_status"] == "BLOCKED", out
    assert any("did not run: lock wait" in b for b in out["blockers"]), out["blockers"]
    assert not any("no recipe" in b for b in out["blockers"]), out["blockers"]
    assert prc == 1 and part["subset_result"] == "NOT_RUN", part
    assert donectl.status()["verification_status"] != "PASS"
    assert not os.path.exists(flag), "the recipe ran without the lock"


def test_the_time_limit_still_applies_once_the_lock_is_held(tmp):
    lock = lock_file(tmp)
    locked([crit("C1", "/usr/bin/lockf -k '%s' /bin/sleep 5" % lock, timeout=1)])
    out, _ = donectl.verify()
    m = out["matrix"][0]
    assert m["evidence"] == "FAILED" and m["exit_code"] == 124, m


def test_the_lock_is_released_after_the_recipe(tmp):
    lock = lock_file(tmp)
    locked([crit("C1", "/usr/bin/lockf -k '%s' /bin/sleep 5" % lock, timeout=1),
            crit("C2", "/usr/bin/lockf -k '%s' true" % lock)])
    os.environ[donectl.LOCK_WAIT_ENV] = "20"  # a leaked lock fails in 20 s, not 4 h
    try:
        out, _ = donectl.verify()
    finally:
        os.environ.pop(donectl.LOCK_WAIT_ENV, None)
    assert [m["evidence"] for m in out["matrix"]] == ["FAILED", "PROVEN"], out["matrix"]
    rc = subprocess.run([LOCKF, "-k", "-t", "0", lock, "true"]).returncode
    assert rc == 0, "the lock was still held after verify returned"


def test_a_lockf_that_cannot_open_its_file_still_fails(tmp):
    """Review P1 at daa99f8f: `lockf -w` on a read-only lock file exits 73, but the takeover
    opened it read-only and certified the criterion PROVEN. Wherever bare lockf would fail
    to open the file, the criterion must still read FAILED, never PROVEN."""
    ro = os.path.join(tmp, "ro.lock")
    open(ro, "w").close()
    os.chmod(ro, 0o444)
    gone = os.path.join(tmp, "no-such-dir", "x.lock")  # lockf cannot create it either
    locked([crit("C1", "/usr/bin/lockf -w -k '%s' /usr/bin/true" % ro),
            crit("C2", "/usr/bin/lockf -k '%s' /usr/bin/true" % gone)])
    os.environ[donectl.LOCK_WAIT_ENV] = "20"
    try:
        out, rc = donectl.verify()
    finally:
        os.environ.pop(donectl.LOCK_WAIT_ENV, None)
    for m in out["matrix"]:
        assert m["evidence"] == "FAILED" and m["exit_code"] != 0, m
    assert rc == 1 and out["verification_status"] == "FAIL", out


def test_only_the_exact_lockf_prefix_is_taken_over(tmp):
    r = donectl._recipe_lock
    assert r("/usr/bin/lockf '/a b/x.lock' /usr/bin/timeout 600 npx vitest run") == (
        "/a b/x.lock", None, "/usr/bin/timeout 600 npx vitest run")
    assert r('/usr/bin/lockf -k -t 30 "/a/x.lock" npm run a && npm run b') == (
        "/a/x.lock", 30, "npm run a && npm run b")
    assert r("/usr/bin/lockf -s /a/x.lock echo $HOME") == ("/a/x.lock", None, "echo $HOME")
    for untouched in ("/usr/bin/lockf -n /a/x.lock true",      # -n changes meaning
                      "/usr/bin/lockf -w /a/x.lock true",      # -w needs a writable open
                      "/usr/bin/lockf -kw /a/x.lock true",
                      "/usr/bin/lockf \"$LOCK\" true",            # expansion
                      "/usr/bin/lockf x.lock true",              # relative path
                      "lockf /a/x.lock true",                    # name, not identity
                      "/usr/bin/lockf /a/x.lock",                # no command
                      "echo /usr/bin/lockf /a/x.lock true"):
        assert r(untouched) is None, untouched


def main():
    if not os.path.exists(LOCKF) or donectl._load_heavy_lock() is None:
        print("CANNOT RUN: needs %s and heavy_lock with fcntl.flock (macOS). Not a pass." % LOCKF)
        return 1
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    start_cwd = os.getcwd()
    home = os.environ.get("HOME")
    for name, fn in tests:
        tmp = tempfile.mkdtemp(prefix="donectl-lockwait-")
        try:
            make_repo(tmp)
            os.makedirs(os.environ["HOME"], exist_ok=True)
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
            os.chdir(start_cwd)
            if home is not None:
                os.environ["HOME"] = home
            shutil.rmtree(tmp, ignore_errors=True)
    print("%d/%d passed" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
