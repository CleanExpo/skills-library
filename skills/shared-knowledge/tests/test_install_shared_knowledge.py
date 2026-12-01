#!/usr/bin/env python3
"""install_shared_knowledge.py: copies only on a content change, backs up, verifies by sha256, is
idempotent, and --check exits non-zero on drift. Every run targets a temp --dest; never ~/.local/bin."""
import hashlib, json, os, shutil, subprocess, sys, tempfile, traceback
HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
INSTALLER = os.path.join(SKILL, "install", "install_shared_knowledge.py")
SCRIPTS = os.path.join(SKILL, "scripts")
FILES = ("sot_board.py", "sot_compact.py", "sot_hook.py")


def run(*args):
    return subprocess.run([sys.executable, INSTALLER, *args], capture_output=True, text=True, timeout=60)


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def snapshot(d):
    return {n: (sha(os.path.join(d, n)), os.stat(os.path.join(d, n)).st_mtime_ns) for n in sorted(os.listdir(d))}


def test_fresh_install_matches_the_source_and_is_executable(tmp):
    dest = os.path.join(tmp, "bin")
    r = run("--dest", dest)
    assert r.returncode == 0, r.stdout + r.stderr
    for n in FILES:
        assert sha(os.path.join(dest, n)) == sha(os.path.join(SCRIPTS, n)), n
        assert os.access(os.path.join(dest, n), os.X_OK), n
        assert "installed %s" % os.path.join(dest, n) in r.stdout, r.stdout


def test_second_install_changes_nothing(tmp):
    dest = os.path.join(tmp, "bin")
    assert run("--dest", dest).returncode == 0
    before = snapshot(dest)
    r = run("--dest", dest)
    assert r.returncode == 0, r.stdout + r.stderr
    assert snapshot(dest) == before, (before, snapshot(dest))   # no rewrite, no backup file
    assert r.stdout.count("unchanged") == len(FILES) and "updated" not in r.stdout, r.stdout


def test_check_is_red_on_a_stale_or_missing_copy(tmp):
    dest = os.path.join(tmp, "bin")
    assert run("--dest", dest).returncode == 0
    r = run("--check", "--dest", dest)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout
    with open(os.path.join(dest, "sot_hook.py"), "a") as f:
        f.write("# an older hand-installed copy\n")
    r = run("--check", "--dest", dest)
    assert r.returncode != 0 and "DRIFT sot_hook.py" in r.stdout, r.stdout
    os.remove(os.path.join(dest, "sot_board.py"))
    r = run("--check", "--dest", dest)
    assert r.returncode != 0 and "DRIFT sot_board.py: not installed" in r.stdout, r.stdout
    r = run("--check", "--dest", os.path.join(tmp, "nothing-here"))
    assert r.returncode != 0 and r.stdout.count("DRIFT") == len(FILES), r.stdout


def test_install_replaces_a_stale_copy_and_keeps_a_backup(tmp):
    dest = os.path.join(tmp, "bin")
    os.makedirs(dest)
    stale = os.path.join(dest, "sot_hook.py")
    open(stale, "w").write("# old copy with no board mode\n")
    old = sha(stale)
    r = run("--dest", dest)
    assert r.returncode == 0, r.stdout + r.stderr
    assert sha(stale) == sha(os.path.join(SCRIPTS, "sot_hook.py"))
    backups = [n for n in os.listdir(dest) if n.startswith("sot_hook.py.bak-shared-knowledge-")]
    assert len(backups) == 1 and sha(os.path.join(dest, backups[0])) == old, backups
    assert not os.access(os.path.join(dest, backups[0]), os.X_OK)
    assert "updated %s" % stale in r.stdout and backups[0] in r.stdout, r.stdout
    assert run("--check", "--dest", dest).returncode == 0


def test_the_installed_hook_reads_the_board_with_its_installed_reader(tmp):
    dest = os.path.join(tmp, "bin")
    assert run("--dest", dest).returncode == 0
    ops = os.path.join(tmp, "ops")
    os.makedirs(ops)
    json.dump({"jobs": [{"id": "J1", "title": "mine", "status": "todo", "assigned_to": "PC"}]},
              open(os.path.join(ops, "jobs.json"), "w"))
    e = dict(os.environ, SOT_OPS=ops, SOT_STATE=os.path.join(tmp, "state"), HOME=os.path.join(tmp, "home"),
             PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([sys.executable, os.path.join(dest, "sot_hook.py"), "board", "--machine", "PC"],
                       capture_output=True, text=True, timeout=30, env=e)
    assert r.returncode == 0 and "[J1] mine" in r.stdout, r.stdout + r.stderr


def _module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("isk", INSTALLER)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def test_two_updates_in_the_same_second_keep_both_backups(tmp):
    from pathlib import Path
    m = _module()
    src, d = Path(tmp) / "src.py", Path(tmp) / "hook.py"
    d.write_text("v0\n")
    src.write_text("v1\n"); m.install_one(src, d, "STAMP")
    src.write_text("v2\n"); m.install_one(src, d, "STAMP")
    backups = sorted(n for n in os.listdir(tmp) if n.startswith("hook.py.bak-shared-knowledge-STAMP"))
    assert len(backups) == 2, backups
    assert sorted(open(os.path.join(tmp, b)).read() for b in backups) == ["v0\n", "v1\n"], backups


def test_a_symlinked_destination_is_refused_not_replaced(tmp):
    from pathlib import Path
    m = _module()
    src, real, d = Path(tmp) / "src.py", Path(tmp) / "real.py", Path(tmp) / "hook.py"
    src.write_text("new\n"); real.write_text("old\n"); d.symlink_to(real)
    try:
        m.install_one(src, d, "S")
    except OSError:
        pass
    else:
        raise AssertionError("symlink dest was replaced")
    assert d.is_symlink() and real.read_text() == "old\n"


def test_a_matching_but_non_executable_copy_is_drift_and_is_repaired(tmp):
    dest = os.path.join(tmp, "bin")
    assert run("--dest", dest).returncode == 0
    os.chmod(os.path.join(dest, "sot_hook.py"), 0o644)
    assert run("--check", "--dest", dest).returncode == 1
    assert run("--dest", dest).returncode == 0
    assert os.access(os.path.join(dest, "sot_hook.py"), os.X_OK)


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]

if __name__ == "__main__":
    passed = 0
    for t in TESTS:
        tmp = tempfile.mkdtemp(prefix="sk-install-")
        try:
            t(tmp); passed += 1; print("PASS", t.__name__)
        except Exception:
            traceback.print_exc(); print("FAIL", t.__name__)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print("%d/%d passed" % (passed, len(TESTS)))
    sys.exit(0 if passed == len(TESTS) else 1)
