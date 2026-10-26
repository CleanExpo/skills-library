#!/usr/bin/env python3
"""Tests for install/install_guardian.py. HOME is always a temp dir. Run: python3 test_install_guardian.py"""
import os, shutil, subprocess, sys, tempfile, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
INST = os.path.join(os.path.dirname(HERE), "install", "install_guardian.py")


def run(home, *args):
    env = dict(os.environ, HOME=home, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([sys.executable, INST, *args], capture_output=True, text=True, env=env)
    return r.returncode, r.stdout


def test_dry_run_writes_nothing(tmp):
    rc, out = run(tmp, "--dry-run")
    assert rc == 0 and "would copy" in out, out
    assert not os.path.exists(os.path.join(tmp, ".local"))


def test_install_is_idempotent_and_backs_up_a_differing_file(tmp):
    bin_ = os.path.join(tmp, ".local", "bin"); os.makedirs(bin_)
    open(os.path.join(bin_, "jobs_lock.py"), "w").write("old\n")
    rc, out = run(tmp)
    assert rc == 0 and "backup     jobs_lock.py" in out, out
    baks = [n for n in os.listdir(bin_) if n.startswith("jobs_lock.py.bak-")]
    assert len(baks) == 1 and open(os.path.join(bin_, baks[0])).read() == "old\n"
    assert sorted(n for n in os.listdir(bin_) if ".bak-" not in n) == ["guardian-watcher.py", "jev-cap-watcher.py", "jobs_lock.py"]
    rc, out = run(tmp)
    assert rc == 0 and out.count("unchanged") == 3 and "backup" not in out, out
    assert len([n for n in os.listdir(bin_) if ".bak-" in n]) == 1
    assert not os.path.exists(os.path.join(tmp, "Library"))   # launchd untouched


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        tmp = tempfile.mkdtemp(prefix="guardian-inst-test-")
        try:
            fn(tmp); print("PASS " + name)
        except BaseException:  # noqa: BLE001
            failed += 1; print("FAIL %s\n%s" % (name, traceback.format_exc()))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print("%d/%d passed" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
