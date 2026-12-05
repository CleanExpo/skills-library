"""Phase 1 runs under the interpreter the shepherd's machine really uses (UNI-3748, AC-25).

The MacBook runs the shepherd under /usr/bin/python3, 3.9. This suite fails if that
interpreter is missing or is no longer 3.9, and runs every other Phase 1 suite under it,
several at a time so that the whole run fits one suite's time limit.

Watched failing: a missing interpreter, another version, and a `match` statement planted in
a copy of the shepherd.
"""
from __future__ import annotations

import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pr_owner_harness as h
import strict_main
from test_pr_isolation import SUITES

PY39 = "/usr/bin/python3"
OTHERS = tuple(s for s in SUITES if s != "test_pr_py39")
AT_ONCE = 4


def not_the_interpreter(path):
    """Why `path` is not the Python 3.9 these suites must run under, or None."""
    try:
        r = subprocess.run([path, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                           capture_output=True, text=True, timeout=60)
    except OSError as exc:
        return "%s cannot be run (%s)" % (path, type(exc).__name__)
    if r.returncode or r.stdout.strip() != "3.9":
        return "%s is not Python 3.9: exit %d, %r" % (path, r.returncode, r.stdout.strip() or r.stderr[-200:])
    return None


def under_39(suite, **extra):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **extra)
    r = subprocess.run([PY39, str(h.TESTS / (suite + ".py"))], capture_output=True, text=True,
                       timeout=800, env=env)
    return r.returncode, r.stdout + r.stderr


class Python39(unittest.TestCase):
    def test_the_interpreter_is_there_and_is_3_9(self):
        self.assertIsNone(not_the_interpreter(PY39))

    def test_every_other_phase_1_suite_passes_under_it(self):
        self.assertIsNone(not_the_interpreter(PY39))
        failed = {}
        with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
            jobs = {pool.submit(under_39, suite): suite for suite in OTHERS}
            for job in concurrent.futures.as_completed(jobs):
                suite = jobs[job]
                code, said = job.result()
                last = said.strip().splitlines()[-1:] or ["no output"]
                print("%s under %s: exit %d, %s" % (suite, PY39, code, last[0]), file=sys.stderr, flush=True)
                if code:
                    failed[suite] = said[-3000:]
        self.assertEqual(sorted(failed), [], "\n\n".join("%s\n%s" % kv for kv in sorted(failed.items())))


class MutantsGoRed(unittest.TestCase):
    def test_a_missing_interpreter_fails(self):
        self.assertIn("cannot be run", not_the_interpreter("/usr/bin/python3-that-is-not-there"))

    def test_another_version_fails(self):
        sb = h.Sandbox(self)
        other = sb.root / "other-python"
        sb.put(other, "#!/bin/sh\necho 3.14\n", "", mode=0o755)
        self.assertIn("is not Python 3.9", not_the_interpreter(str(other)))

    def copy_of_the_scripts(self):
        """The scripts under test as they are, with the one helper a sandbox takes from beside
        them: a sandbox's own copy already has its board line rewritten and cannot be one."""
        root = Path(tempfile.mkdtemp(prefix="pr-owner-py39-"))
        self.addCleanup(shutil.rmtree, root, True)
        scripts = root / "skills/pr-release-gate/scripts"
        shutil.copytree(h.SCRIPTS, scripts, ignore=shutil.ignore_patterns("__pycache__"))
        (root / "skills/guardian/scripts").mkdir(parents=True)
        shutil.copy2(h.SCRIPTS.parents[1] / "guardian/scripts/jobs_lock.py", root / "skills/guardian/scripts")
        return scripts

    def test_a_planted_match_statement_goes_red(self):
        scripts = self.copy_of_the_scripts()
        code, said = under_39("test_pr_waiting", PR_OWNER_SCRIPTS=str(scripts))
        self.assertEqual(code, 0, said[-2000:])  # the unplanted copy passes
        shepherd = scripts / "pr_shepherd.py"
        source = shepherd.read_text()
        self.assertEqual(source.count("def cycle(a):\n"), 1, "planting failed")
        shepherd.write_text(source.replace("def cycle(a):\n", "def cycle(a):\n    match a:\n        case None:\n"
                                           "            pass\n"))
        code, said = under_39("test_pr_waiting", PR_OWNER_SCRIPTS=str(scripts))
        self.assertNotEqual(code, 0, said[-2000:])
        self.assertIn("SyntaxError", said)


if __name__ == "__main__":
    strict_main.main()
