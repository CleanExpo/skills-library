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

import contextlib
import os
import shutil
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
            (tree / "target").write_text("")
            # A real link, not a patched os.path.islink: ci_mirror.os.path IS posixpath, and
            # Python 3.9's realpath calls islink itself, so the patch made it readlink a plain
            # file and raise EINVAL on the Mac (UNI-4023, where this blocked a review start).
            (tree / "link").symlink_to(tree / "target")

            def no_common_root(paths):
                raise ValueError("Paths don't have the same drive")

            with mock.patch.object(ci_mirror.os.path, "commonpath", no_common_root):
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


@contextlib.contextmanager
def _os_without(*names):
    """Run with these os functions absent, as on Windows (no os.pread; no os.fchmod before
    Python 3.13). Restored afterwards."""
    saved = {n: getattr(os, n) for n in names if hasattr(os, n)}
    for n in saved:
        delattr(os, n)
    try:
        yield
    finally:
        for n, fn in saved.items():
            setattr(os, n, fn)


class LedgerAppendOnWindows(unittest.TestCase):
    """UNI-3895: append_ledger read the last byte with os.pread, so on Windows every `issue`
    refused with "module 'os' has no attribute 'pread'" and no receipt could be issued."""

    def test_torn_tail_is_repaired_without_pread_or_fchmod(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ledger = state / "ledger.jsonl"
            ledger.write_bytes(b'{"a": 1}')  # a killed run left a line with no newline
            with mock.patch.object(gate, "STATE_DIR", state), _os_without("pread", "fchmod"):
                gate.append_ledger({"b": 2})
                gate.append_ledger({"c": 3})
            self.assertEqual(ledger.read_bytes().decode().splitlines(),
                             ['{"a": 1}', '{"b": 2}', '{"c": 3}'])

    @unittest.skipUnless(sys.platform == "win32", "the Windows ledger lock only")
    def test_a_second_issuer_waits_for_the_ledger_lock(self):
        # The C runtime emulates O_APPEND on Windows with a seek and then a write, so two
        # issuers could both seek to one offset and the second record overwrote the first
        # (PR 394, CodeRabbit). The size check, newline check and write now run under an
        # exclusive lock; an append must wait while another holder has it.
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ledger = state / "ledger.jsonl"
            with mock.patch.object(gate, "STATE_DIR", state):
                done = threading.Event()
                errors: list[BaseException] = []

                def append():
                    try:
                        gate.append_ledger({"b": 2})
                    except BaseException as exc:  # noqa: BLE001 - reported below
                        errors.append(exc)
                    finally:
                        done.set()

                with gate._ledger_lock(ledger):
                    worker = threading.Thread(target=append)
                    worker.start()
                    self.assertFalse(done.wait(1.0), "the append ran while the lock was held")
                    self.assertFalse(ledger.exists() and ledger.read_bytes())
                self.assertTrue(done.wait(30.0), "the append never ran after the lock was freed")
                worker.join()
            self.assertEqual(errors, [])
            self.assertEqual(ledger.read_bytes().decode().splitlines(), ['{"b": 2}'])

    def test_the_lock_is_a_no_op_where_append_is_atomic(self):
        # POSIX O_APPEND writes are atomic, so there the lock takes nothing and makes no file.
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.jsonl"
            with mock.patch.dict(sys.modules, {"msvcrt": None}):
                with gate._ledger_lock(ledger):
                    pass
            self.assertEqual(list(Path(tmp).iterdir()), [])


class CodexPreflightOnWindows(unittest.TestCase):
    """UNI-3876: Codex on Windows runs commands in PowerShell, and the preflight asked it for a
    POSIX line. Nothing was made, no tool was listed, and no PC review could start."""

    TOOLS_OUT = ("C:\\Program Files\\nodejs\\node.exe\r\n"
                 "C:\\Users\\x\\AppData\\Local\\Microsoft\\WindowsApps\\python3.exe\r\n"
                 "C:\\Program Files\\Git\\cmd\\git.exe\r\n")

    def test_win32_prompt_is_powershell(self):
        prompt = ir._preflight_prompt("abc123", platform="win32")
        self.assertIn("ONE PowerShell command", prompt)
        for posix_only in ("&&", "command -v", '"$TMPDIR/'):
            self.assertNotIn(posix_only, prompt)
        self.assertIn('"$env:TMPDIR\\preflight-abc123"', prompt)
        self.assertIn('"$env:TMPDIR\\tools-abc123.txt"', prompt)
        for tool in ir.CODEX_PREFLIGHT_TOOLS:
            self.assertIn(f"'{tool}'", prompt)

    def test_posix_prompt_is_unchanged(self):
        prompt = ir._preflight_prompt("abc123", platform="darwin")
        self.assertIn('mkdir "$TMPDIR/preflight-abc123" && node -e', prompt)
        self.assertIn(f'for t in {" ".join(ir.CODEX_PREFLIGHT_TOOLS)}; do command -v "$t"', prompt)

    def test_windows_tool_paths_read_as_tool_names(self):
        names = ir._preflight_tool_names(self.TOOLS_OUT, platform="win32")
        self.assertEqual(sorted(names), sorted(ir.CODEX_PREFLIGHT_TOOLS))
        self.assertEqual(ir._preflight_tool_names("/usr/bin/node\n/usr/bin/git\n", platform="linux"),
                         ["node", "git"])

    def _run_the_powershell_line(self, root: Path):
        prompt = ir._preflight_prompt("real01", platform="win32")
        command = prompt.split("\n\n")[1]
        env = dict(os.environ, TMPDIR=str(root), TEMP=str(root), TMP=str(root))
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                       env=env, capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertTrue((root / "preflight-real01").is_dir())
        self.assertTrue([p for p in root.iterdir() if p.name.startswith("node-")])
        tools_file = root / "tools-real01.txt"
        self.assertTrue(tools_file.is_file(), f"no tools file under {root}")
        listed = ir._preflight_tool_names(tools_file.read_text(), "win32")
        # Every tool, as the real preflight demands: a list with node alone would pass a
        # looser check while the preflight refuses (discovery review of b4ec0cbd, P2).
        self.assertEqual(sorted(listed), sorted(ir.CODEX_PREFLIGHT_TOOLS))

    @unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell")
                         and all(shutil.which(t) for t in ir.CODEX_PREFLIGHT_TOOLS),
                         "real PowerShell and every preflight tool only")
    def test_the_powershell_line_really_makes_the_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._run_the_powershell_line(Path(tmp))

    @unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell")
                         and all(shutil.which(t) for t in ir.CODEX_PREFLIGHT_TOOLS),
                         "real PowerShell and every preflight tool only")
    def test_a_bracketed_temp_folder_still_gets_its_tools_file(self):
        # lane_environment puts TMPDIR under the --out folder, and a folder such as
        # C:\reviews\[release] is legal. PowerShell reads [ ] in a -Path value as a wildcard,
        # so the tools file was never written and the preflight refused (PR 394, CodeRabbit).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "[release]"
            root.mkdir()
            self._run_the_powershell_line(root)


if __name__ == "__main__":
    unittest.main()
