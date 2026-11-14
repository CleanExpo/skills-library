#!/usr/bin/env python3
"""Positive control: every guard the two suites claim to protect is shown able to fail.

A check that cannot fail is the defect this file exists to catch. It was found twice in this
work: a control that read "the suite could not run" as "the suite detected the defect", and
(review of dad16c56) an installer test that stayed green with the check it guards deleted. So
the rule is structural, not one test at a time: each claimed guard has a planted mutant here,
and the control passes only when the suite FAILS under every mutant and PASSES on the real code.

Mutants are written into temporary copies, never into the real files. Each anchor must occur
exactly once, or the control reports UNPROVEN (exit 2) instead of testing something else.

  guard.py      the pre-fix guard (from the commit that added the file), and the guard with
                the stale-pointer heartbeat check removed -> test_ledger_owner.py must fail
  installer     source-type check, plugins-folder check, symlink check, and the whole boundary
                check each removed -> test_install.py must fail

Not mutated here: the installer's "resolves outside the marketplace" check. On Linux every
way out is a symlink, which the symlink check refuses first; the check is there for Windows
junctions, which os.path.islink does not report and the Linux CI cannot create.

Exit 0 only when every mutant run is a real test failure and both clean runs pass.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD_REL = "hooks/unite-loop-breaker/plugin/scripts/guard.py"
GUARD = HERE / "plugin" / "scripts" / "guard.py"
INSTALLER = HERE / "install" / "install-unite-loop-breaker.py"
LEDGER_TESTS = HERE / "test_ledger_owner.py"
INSTALL_TESTS = HERE / "test_install.py"


def unproven(msg):
    print("UNPROVEN: " + msg)
    sys.exit(2)


def git_exe():
    """git by name, else Git for Windows' standard place: donectl runs recipes with only the
    system folders on PATH, and Git for Windows does not install into them."""
    found = shutil.which("git")
    if found:
        return found
    candidate = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "cmd", "git.exe")
    if os.path.isfile(candidate):
        return candidate
    unproven("git not found on PATH or in the standard Git for Windows folder")


def git(*args):
    try:
        return subprocess.run([git_exe(), "-C", str(HERE), *args], capture_output=True, text=True,
                              encoding="utf-8", check=True).stdout
    except subprocess.CalledProcessError:
        # In WSL, a worktree made by Windows git names its git folder by a Windows path, which
        # Linux git cannot follow. Windows git can, given the Windows form of this folder.
        win = r"/mnt/c/Program Files/Git/cmd/git.exe"
        if not (shutil.which("wslpath") and os.path.isfile(win)):
            raise
        here = subprocess.run(["wslpath", "-w", str(HERE)], capture_output=True, text=True, check=True).stdout.strip()
        return subprocess.run([win, "-C", here, *args], capture_output=True, text=True,
                              encoding="utf-8", check=True).stdout


def run_tests(tests, env_var, subject):
    """Run a suite with the stdlib runner against `subject` (pytest may not be importable
    under donectl). 'failed' only for a real test failure, 'ok' only for a clean run, and
    'error' when the suite could not run, so "could not run" never reads as "detected"."""
    env = dict(os.environ, **{env_var: str(subject)})
    p = subprocess.run([sys.executable, str(tests)], env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    tail = (p.stderr or "").strip().splitlines()[-1:] or [""]
    if p.returncode == 0 and tail[0].startswith("OK") and "skipped" not in tail[0]:
        return "ok"
    if p.returncode != 0 and tail[0].startswith("FAILED (failures=") and "errors=" not in tail[0]:
        return "failed"
    return "error: exit=%d last=%r" % (p.returncode, tail[0][:120])


def mutant(source, anchor, replacement, dest):
    text = source.read_text(encoding="utf-8")
    if text.count(anchor) != 1:
        unproven("anchor occurs %d times in %s: %r" % (text.count(anchor), source.name, anchor[:60]))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text.replace(anchor, replacement), encoding="utf-8")
    return dest


INSTALLER_MUTANTS = (
    ("installer without the source-type check",
     'if source.get("source") != "directory" or not source.get("path"):', 'if not source.get("path"):'),
    ("installer without the plugins-folder check", "if inside(plugins, real_market):", "if False:"),
    ("installer without the symlink check", "            if os.path.islink(cur):", "            if False:"),
    ("installer without any boundary check",
     '    plugins = os.path.realpath(os.path.expanduser("~/.claude/plugins"))',
     '    return None\n    plugins = os.path.realpath(os.path.expanduser("~/.claude/plugins"))'),
)


def main():
    added = git("log", "--format=%H", "--diff-filter=A", "--", ":(top)" + GUARD_REL).split()
    if len(added) != 1:
        unproven("expected one commit adding %s, found %d" % (GUARD_REL, len(added)))
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        prefix = tmp / "prefix" / "guard.py"
        prefix.parent.mkdir()
        prefix.write_text(git("show", "%s:%s" % (added[0], GUARD_REL)), encoding="utf-8")
        results.append(("pre-fix guard (%s)" % added[0][:8], run_tests(LEDGER_TESTS, "UNITE_GUARD_PY", prefix)))
        nobeat = mutant(GUARD, "_beat(h) > _beat(recorded)]", "False]", tmp / "nobeat" / "guard.py")
        results.append(("guard without the heartbeat check", run_tests(LEDGER_TESTS, "UNITE_GUARD_PY", nobeat)))
        for i, (label, anchor, replacement) in enumerate(INSTALLER_MUTANTS):
            root = tmp / ("installer%d" % i)
            shutil.copytree(HERE / "plugin", root / "plugin")  # the installer copies from ../plugin
            m = mutant(INSTALLER, anchor, replacement, root / "install" / INSTALLER.name)
            results.append((label, run_tests(INSTALL_TESTS, "UNITE_INSTALLER_PY", m)))
    clean = [("current guard", run_tests(LEDGER_TESTS, "UNITE_GUARD_PY", GUARD)),
             ("current installer", run_tests(INSTALL_TESTS, "UNITE_INSTALLER_PY", INSTALLER))]
    ok = all(r == "failed" for _, r in results) and all(r == "ok" for _, r in clean)
    for label, r in results:
        print("  mutant  %-45s %s" % (label, r))
    for label, r in clean:
        print("  clean   %-45s %s" % (label, r))
    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


main()
