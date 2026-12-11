"""The release gate on a Windows host (UNI-3867, 11/12/2026).

Three faults stopped a Synthex release on the PC. Each test below holds one fix and was
watched failing on the code before it:

1. Node search: Node 22 was installed by nvm-windows (NVM_HOME\\v22.x\\node.exe) and the gate
   refused "NODE VERSION MISMATCH", because NODE_SEARCH_GLOBS only knew Mac and Linux paths.
2. Review folders: Python 3.13 makes mkdtemp folders owner-only on Windows, so the Codex
   sandbox could not read the review copy ("Access is denied", no report). Both the review
   temp folder and the review copy holder must come from _sandbox_mkdtemp, which turns
   inheritance back on.
3. Browser copy: clone_browsers ran the Unix `cp`, which does not exist for Python on
   Windows, and the whole CI mirror crashed with FileNotFoundError.

Tests 1 and 3 run on any host (they fake the Windows pieces); the real-ACL half of test 2 runs
only on Windows.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import ci_mirror  # noqa: E402
import independent_review as ir  # noqa: E402
import pr_release_gate as gate  # noqa: E402


class NodeSearchFindsNvmWindows(unittest.TestCase):
    def test_nvm_home_node_is_found(self):
        with tempfile.TemporaryDirectory() as home:
            exe = Path(home) / "v22.23.3" / "node.exe"
            exe.parent.mkdir()
            exe.write_text("")

            def fake_run(argv, **_kw):
                return subprocess.CompletedProcess(argv, 0, stdout="v22.23.3\n", stderr="")

            with mock.patch.dict(os.environ, {"NVM_HOME": home}), \
                    mock.patch.object(gate.subprocess, "run", side_effect=fake_run):
                found = gate.installed_nodes()
        self.assertIn(((22, 23, 3), exe.resolve().parent), found)

    def test_unset_nvm_home_searches_nothing_literal(self):
        calls: list[str] = []
        real_glob = __import__("glob").glob

        def spy(pattern, *a, **kw):
            calls.append(pattern)
            return real_glob(pattern, *a, **kw)

        env = {k: v for k, v in os.environ.items() if k != "NVM_HOME"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("glob.glob", side_effect=spy):
            gate.installed_nodes()
        self.assertFalse([c for c in calls if "$NVM_HOME" in c],
                         "an unset NVM_HOME must not be globbed as a literal path")


class ReviewFoldersOpenToTheSandbox(unittest.TestCase):
    def test_both_review_folders_use_the_one_helper(self):
        source = (SCRIPTS / "independent_review.py").read_text(encoding="utf-8")
        for prefix in ("review-tmp-", "review-copy-"):
            self.assertIn(f'_sandbox_mkdtemp("{prefix}"', source)
            self.assertNotIn(f'tempfile.mkdtemp(prefix="{prefix}"', source)

    def test_win32_runs_icacls_and_a_failure_stops_the_lane(self):
        with tempfile.TemporaryDirectory() as base:
            ok = subprocess.CompletedProcess([], 0, stdout="", stderr="")
            with mock.patch.object(ir.subprocess, "run", return_value=ok) as run:
                folder = ir._sandbox_mkdtemp("review-copy-", Path(base), platform="win32")
            self.assertEqual(run.call_args.args[0][:1], ["icacls"])
            self.assertIn("/inheritance:e", run.call_args.args[0])
            self.assertTrue(folder.is_dir())

            bad = subprocess.CompletedProcess([], 5, stdout="", stderr="Access is denied.")
            with mock.patch.object(ir.subprocess, "run", return_value=bad):
                with self.assertRaises(OSError):
                    ir._sandbox_mkdtemp("review-copy-", Path(base), platform="win32")
            self.assertEqual(sorted(p.name for p in Path(base).iterdir()), [folder.name],
                             "a refused folder is removed, never left behind")

    @unittest.skipUnless(sys.platform == "win32", "real Windows ACLs only")
    def test_real_folder_inherits_its_parent_acl(self):
        with tempfile.TemporaryDirectory() as base:
            folder = ir._sandbox_mkdtemp("review-copy-", Path(base))
            acl = subprocess.run(["icacls", str(folder)], capture_output=True, text=True).stdout
        self.assertIn("(I)", acl, "the folder must inherit its parent's entries")


class BrowserCopyOnWindows(unittest.TestCase):
    def test_win32_copies_without_cp(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src" / "chromium-1"
            src.mkdir(parents=True)
            (src / "x.txt").write_text("hi")
            home = Path(tmp) / "home"
            home.mkdir()

            def no_cp(argv, **_kw):
                if argv and argv[0] == "cp":
                    raise FileNotFoundError(2, "The system cannot find the file specified")
                return subprocess.CompletedProcess(argv, 0, b"", b"")

            with mock.patch.object(ci_mirror.subprocess, "run", side_effect=no_cp):
                dest = ci_mirror.clone_browsers(str(src.parent), str(home), "win32", environ={})
            self.assertIsNotNone(dest)
            self.assertEqual((Path(dest) / "chromium-1" / "x.txt").read_text(), "hi")


if __name__ == "__main__":
    unittest.main()
