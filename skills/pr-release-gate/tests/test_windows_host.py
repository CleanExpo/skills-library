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

The first review of f45a6510 found three more defects in those fixes, each with its own test
below: a set NVM_HOME holding "$" was skipped, an icacls that could not start left its folder
behind, and copytree copied through a directory junction.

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

    def test_nvm_home_holding_a_dollar_sign_is_still_searched(self):
        # Review of f45a6510: a set NVM_HOME such as C:\tools\$nodes was skipped because the
        # expanded path still held "$".
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "$nodes"
            exe = home / "v22.1.0" / "node.exe"
            exe.parent.mkdir(parents=True)
            exe.write_text("")

            def fake_run(argv, **_kw):
                return subprocess.CompletedProcess(argv, 0, stdout="v22.1.0\n", stderr="")

            with mock.patch.dict(os.environ, {"NVM_HOME": str(home)}), \
                    mock.patch.object(gate.subprocess, "run", side_effect=fake_run):
                found = gate.installed_nodes()
        self.assertIn(((22, 1, 0), exe.resolve().parent), found)

    def test_nvm_home_holding_glob_brackets_is_still_searched(self):
        # PR 390 review: a set NVM_HOME such as C:\tools\[node] was read as glob syntax, so
        # the Node 22 inside it was missed. Only the folder is escaped; v* stays a wildcard.
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "[node]"
            exe = home / "v22.1.0" / "node.exe"
            exe.parent.mkdir(parents=True)
            exe.write_text("")

            def fake_run(argv, **_kw):
                return subprocess.CompletedProcess(argv, 0, stdout="v22.1.0\n", stderr="")

            with mock.patch.dict(os.environ, {"NVM_HOME": str(home)}), \
                    mock.patch.object(gate.subprocess, "run", side_effect=fake_run):
                found = gate.installed_nodes()
        self.assertIn(((22, 1, 0), exe.resolve().parent), found)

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

    def test_icacls_that_cannot_start_leaves_no_folder(self):
        # Review of f45a6510: FileNotFoundError from launching icacls skipped the cleanup.
        with tempfile.TemporaryDirectory() as base:
            missing = FileNotFoundError(2, "The system cannot find the file specified")
            with mock.patch.object(ir.subprocess, "run", side_effect=missing):
                with self.assertRaises(OSError):
                    ir._sandbox_mkdtemp("review-copy-", Path(base), platform="win32")
            self.assertEqual(list(Path(base).iterdir()), [],
                             "a folder whose icacls never ran is removed, never left behind")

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

    def test_a_junction_in_the_cache_refuses_the_copy(self):
        # Review of f45a6510: copytree copies through a directory junction, so files outside
        # the cache reached the job as plain files that links_escape() could not see. The
        # junction is faked (isjunction answers yes for one folder) so this runs on any host.
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            outside = src / "chromium-1" / "outside"
            outside.mkdir(parents=True)
            (outside / "secret.txt").write_text("private")
            home = Path(tmp) / "home"
            home.mkdir()
            real = getattr(os.path, "isjunction", lambda p: False)

            def fake_isjunction(path):
                return Path(path).name == "outside" or real(path)

            with mock.patch.object(ci_mirror.os.path, "isjunction", fake_isjunction, create=True):
                dest = ci_mirror.clone_browsers(str(src), str(home), "win32", environ={})
            self.assertIsNone(dest, "a cache holding a junction gives the job no browser")
            self.assertEqual(list(home.rglob("secret.txt")), [],
                             "nothing behind the junction is copied into the job")

    def test_a_link_to_another_drive_counts_as_escaping(self):
        # PR 390 review: on Windows a link from C: to D: made os.path.commonpath raise
        # ValueError ("Paths don't have the same drive"), which crashed the whole mirror. A
        # link that cannot share a root with the copy is outside it, so it escapes.
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "tree"
            tree.mkdir()
            (tree / "link").write_text("")

            def no_common_root(paths):
                raise ValueError("Paths don't have the same drive")

            with mock.patch.object(ci_mirror.os.path, "islink", lambda p: Path(p).name == "link"), \
                    mock.patch.object(ci_mirror.os.path, "commonpath", no_common_root):
                self.assertTrue(ci_mirror.links_escape(tree))

    def _without_isjunction(self):
        """Python before 3.12 (GitHub's estate-checks run 3.11) has no os.path.isjunction."""
        if hasattr(os.path, "isjunction"):
            return mock.patch.object(ci_mirror.os.path, "isjunction", new=None)
        return mock.patch.object(ci_mirror.os.path, "isjunction", new=None, create=True)

    def test_older_python_without_isjunction_still_copies_a_plain_cache(self):
        # The release gate's CI mirror on bf164593: Python 3.11 had no isjunction and every
        # browser copy was refused, so the plain cache in test_win32_copies_without_cp failed.
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src" / "chromium-1"
            src.mkdir(parents=True)
            (src / "x.txt").write_text("hi")
            home = Path(tmp) / "home"
            home.mkdir()
            with self._without_isjunction():
                dest = ci_mirror.clone_browsers(str(src.parent), str(home), "win32", environ={})
            self.assertIsNotNone(dest, "a cache with no junction must still be copied")

    def test_older_python_reads_the_reparse_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            outside = src / "chromium-1" / "outside"
            outside.mkdir(parents=True)
            (outside / "secret.txt").write_text("private")
            home = Path(tmp) / "home"
            home.mkdir()
            real_lstat = os.lstat

            def fake_lstat(path, *a, **kw):
                st = real_lstat(path, *a, **kw)
                if Path(path).name == "outside":
                    return mock.Mock(st_reparse_tag=0xA0000003, st_mode=st.st_mode)
                return st

            with self._without_isjunction(), \
                    mock.patch.object(ci_mirror.os, "lstat", side_effect=fake_lstat):
                dest = ci_mirror.clone_browsers(str(src), str(home), "win32", environ={})
            self.assertIsNone(dest, "a junction found by its reparse tag refuses the copy")
            self.assertEqual(list(home.rglob("secret.txt")), [])


if __name__ == "__main__":
    unittest.main()
