#!/usr/bin/env python3
"""Positive control for test_ledger_owner.py: it must FAIL on the guard.py from before the fix.

The pre-fix guard is the one the vendoring commit added, byte for byte as installed on the PC
(sha256 faea850e...). It is found by the commit that added the file, so a rebase does not
break the control. Exit 0 only when the tests fail on that guard and pass on the current one.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REL = "hooks/unite-loop-breaker/plugin/scripts/guard.py"
TESTS = HERE / "test_ledger_owner.py"


def git_exe():
    """git by name, else Git for Windows' standard place: donectl runs recipes with only the
    system folders on PATH, and Git for Windows does not install into them."""
    import shutil
    found = shutil.which("git")
    if found:
        return found
    for candidate in (os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "cmd", "git.exe"),):
        if os.path.isfile(candidate):
            return candidate
    print("UNPROVEN: git not found on PATH or in the standard Git for Windows folder")
    sys.exit(2)


def git(*args):
    return subprocess.run([git_exe(), "-C", str(HERE), *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout


def run_tests(guard):
    env = dict(os.environ, UNITE_GUARD_PY=str(guard))
    return subprocess.run([sys.executable, "-m", "pytest", str(TESTS), "-q", "-p", "no:cacheprovider"],
                          env=env, capture_output=True, text=True, encoding="utf-8", errors="replace").returncode


added = git("log", "--format=%H", "--diff-filter=A", "--", ":(top)" + REL).split()
if len(added) != 1:
    print("UNPROVEN: expected one commit adding %s, found %d" % (REL, len(added)))
    sys.exit(2)
with tempfile.TemporaryDirectory() as tmp:
    old = Path(tmp) / "guard.py"
    old.write_text(git("show", "%s:%s" % (added[0], REL)), encoding="utf-8")
    under_old = run_tests(old)
under_new = run_tests(HERE / "plugin" / "scripts" / "guard.py")
ok = under_old != 0 and under_new == 0
print("%s: tests on pre-fix guard (%s) exit=%d, on current guard exit=%d"
      % ("PASS" if ok else "FAIL", added[0][:8], under_old, under_new))
sys.exit(0 if ok else 1)
