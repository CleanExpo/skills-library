#!/usr/bin/env python3
"""A mirror test never writes to the real home folder (UNI-3647 part 1, found by UNI-3643).

The mirror keeps logs, step times and its lock in one folder under the home folder. Its tests
called it in their own process, so they wrote there too: on the PC and on the Mini, on main.
mirror_state.py moves that folder. Every file here that imports the mirror imports it next.

    python3 skills/pr-release-gate/tests/test_mirror_state.py
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror  # noqa: E402
import mirror_state  # noqa: E402

MOVES_A_CHILD = {"child_env", "home_env"}


def imports(node: ast.AST, name: str) -> bool:
    return (isinstance(node, ast.Import) and any(a.name == name for a in node.names)
            or isinstance(node, ast.ImportFrom) and node.module == name)


def faults(source: str) -> list[str]:
    """What is wrong with one test file, in words."""
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    found = []
    ours = [n for n in nodes if imports(n, "ci_mirror")]
    followed = [a for a, b in zip(tree.body, tree.body[1:])
                if imports(a, "ci_mirror") and imports(b, "mirror_state")]
    if len(ours) != len(followed):
        found.append("imports ci_mirror and does not import mirror_state on the next line")
    starts = any(isinstance(n, ast.Constant) and isinstance(n.value, str)
                 and (n.value == "ci_mirror.py" or "import ci_mirror" in n.value) for n in nodes)
    called = {getattr(n.func, "attr", getattr(n.func, "id", "")) for n in nodes if isinstance(n, ast.Call)}
    if starts and not called & MOVES_A_CHILD:
        found.append("starts the mirror in another process and calls neither child_env() nor home_env()")
    return found


class EveryMirrorTestMovesTheFolder(unittest.TestCase):
    def test_every_file_here_follows_the_rule(self):
        wrong, seen = [], 0
        for path in sorted(TESTS.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            seen += "import ci_mirror" in source
            if path.name != "mirror_state.py":  # the owner itself
                wrong += [f"{path.name}: {f}" for f in faults(source)]
        self.assertGreater(seen, 20, "the search found too few mirror tests to mean anything")
        self.assertEqual(wrong, [])

    def test_the_rule_sees_each_way_of_breaking_it(self):
        good = "import ci_mirror as m\nimport mirror_state\n"
        self.assertEqual(faults(good), [])
        self.assertEqual(faults('run(["python3", "ci_mirror.py"], env=child_env())\n'), [])
        for bad in ("import ci_mirror as m\n",
                    "import ci_mirror as m\nimport os\nimport mirror_state\n",
                    "import mirror_state\nimport ci_mirror\n",
                    "from ci_mirror import run_step\n",
                    good + "def f():\n    import ci_mirror\n",
                    'run(["python3", str(SCRIPTS / "ci_mirror.py")])\n',
                    'run("import sys\\nimport ci_mirror as m\\n")\n',
                    'run(f"import ci_mirror as m; m.go({x})")\n'):
            self.assertTrue(faults(bad), bad)


class TheFolderIsOurOwn(unittest.TestCase):
    def test_the_mirror_in_this_process_uses_it(self):
        real = Path.home() / ".local" / "state" / "pr-release-gate" / "ci-mirror"
        self.assertNotEqual(ci_mirror.STATE, real)
        self.assertEqual(ci_mirror.STATE, mirror_state.STATE)
        self.assertIn(mirror_state.HOME, ci_mirror.durations_path().parents)

    def test_a_child_uses_the_same_one(self):
        out = subprocess.run([sys.executable, "-c", "import ci_mirror; print(ci_mirror.STATE)"], cwd=SCRIPTS,
                             env=mirror_state.child_env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), str(mirror_state.STATE), out.stderr[-800:])

    def test_a_child_gets_the_names_it_was_given(self):
        self.assertEqual(mirror_state.child_env(CI_MIRROR_SLOTS="1")["CI_MIRROR_SLOTS"], "1")

    def test_no_run_under_it_sweeps_this_machines_temp_folders(self):
        # An empty home has no sweep stamp, so a run would list and clear real temp folders. A stamp
        # made now counts for an hour, and the gate runs every affected test in one process.
        self.assertGreater((mirror_state.STATE / ".last-sweep").stat().st_mtime, time.time() + 7 * 86400)
        with mock.patch.dict(os.environ, CI_MIRROR_STALE_HOURS="1"):
            self.assertEqual(mirror_state.child_env()["CI_MIRROR_STALE_HOURS"], "0")

    def _left_by(self, code: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.pathsep.join([str(SCRIPTS), str(TESTS), os.environ.get("PYTHONPATH", "")])
            env = dict(os.environ, TMPDIR=tmp, TEMP=tmp, TMP=tmp, PYTHONPATH=path)
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr[-800:])
            self.assertEqual(out.stdout.strip(), "there", "control: the folder exists while the process runs")
            return sorted(p.name for p in Path(tmp).iterdir())

    def test_it_is_gone_when_the_process_ends(self):
        self.assertEqual(self._left_by(
            "import ci_mirror, mirror_state as s\n"
            "print('there' if s.STATE.is_dir() else 'gone')"), [])

    @unittest.skipUnless(hasattr(os, "fork"), "no fork on this system")
    def test_a_forked_child_that_ends_does_not_take_it_away(self):
        self.assertEqual(self._left_by(
            "import os, sys, ci_mirror, mirror_state as s\n"
            "pid = os.fork()\n"
            "if pid == 0: sys.exit(0)\n"
            "os.waitpid(pid, 0)\n"
            "print('there' if s.STATE.is_dir() else 'gone')"), [])


if __name__ == "__main__":
    unittest.main()
