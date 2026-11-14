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
    """Run the suite with the stdlib runner (pytest may not be importable under donectl).

    Returns 'failed' only for a real test failure, 'ok' only for a clean run, and 'error'
    when the suite could not run at all, so "could not run" never reads as "detected".
    """
    env = dict(os.environ, UNITE_GUARD_PY=str(guard))
    p = subprocess.run([sys.executable, str(TESTS)], env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    tail = (p.stderr or "").strip().splitlines()[-1:] or [""]
    if p.returncode == 0 and tail[0].startswith("OK"):
        return "ok"
    if p.returncode != 0 and tail[0].startswith("FAILED (failures=") and "errors=" not in tail[0]:
        return "failed"
    return "error: exit=%d last=%r" % (p.returncode, tail[0][:120])


added = git("log", "--format=%H", "--diff-filter=A", "--", ":(top)" + REL).split()
if len(added) != 1:
    print("UNPROVEN: expected one commit adding %s, found %d" % (REL, len(added)))
    sys.exit(2)
with tempfile.TemporaryDirectory() as tmp:
    old = Path(tmp) / "guard.py"
    old.write_text(git("show", "%s:%s" % (added[0], REL)), encoding="utf-8")
    under_old = run_tests(old)
under_new = run_tests(HERE / "plugin" / "scripts" / "guard.py")
ok = under_old == "failed" and under_new == "ok"
print("%s: tests on pre-fix guard (%s): %s; on current guard: %s"
      % ("PASS" if ok else "FAIL", added[0][:8], under_old, under_new))
sys.exit(0 if ok else 1)
