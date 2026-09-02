#!/usr/bin/env python3
"""Proves stop-verify-git.py cannot report a clean tree when it did not learn the tree state.

The old code returned (True, "status check skipped") from a bare `except`, so a crashed
or timed-out `git status` silently switched the guard off. It also ignored returncode, so
a failed git call with empty stdout also read as clean.

Asserts on check_git_status()'s return value, never on a log line the subject writes.
Run: python hooks/test_stop_verify_git.py
"""
import importlib.util
import pathlib
import subprocess
import sys
import types

HOOK = pathlib.Path(__file__).parent / "stop-verify-git.py"
spec = importlib.util.spec_from_file_location("svg", HOOK)
svg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(svg)

PASS, FAIL = [], []


def check(name, got_clean, want_clean, msg=""):
    if got_clean == want_clean:
        PASS.append(name); print("PASS  %s" % name)
    else:
        FAIL.append(name)
        print("FAIL  %s\n        clean=%r want=%r  msg=%r" % (name, got_clean, want_clean, msg))


class FakeCompleted:
    def __init__(self, rc, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def with_run(fn):
    real = subprocess.run
    svg.subprocess.run = fn
    try:
        return svg.check_git_status()
    finally:
        svg.subprocess.run = real


# --- the fail-open holes the guard exists to close ----------------------
clean, msg = with_run(lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 10)))
check("t1_timeout_is_not_clean", clean, False, msg)

clean, msg = with_run(lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("git not on PATH")))
check("t2_git_missing_is_not_clean", clean, False, msg)

clean, msg = with_run(lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
check("t3_oserror_is_not_clean", clean, False, msg)

clean, msg = with_run(lambda *a, **k: FakeCompleted(128, "", "fatal: not a git repository"))
check("t4_nonzero_exit_is_not_clean", clean, False, msg)

clean, msg = with_run(lambda *a, **k: FakeCompleted(1, "", ""))
check("t5_nonzero_with_empty_stdout_is_not_clean", clean, False, msg)

# --- behaviour that must NOT change -------------------------------------
clean, msg = with_run(lambda *a, **k: FakeCompleted(0, ""))
check("t6_real_clean_tree_is_clean", clean, True, msg)

clean, msg = with_run(lambda *a, **k: FakeCompleted(0, " M a.py\n?? b.py\n"))
check("t7_dirty_tree_is_not_clean", clean, False, msg)

print("\n%d/%d passed" % (len(PASS), len(PASS) + len(FAIL)))
sys.exit(1 if FAIL else 0)
