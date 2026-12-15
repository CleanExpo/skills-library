"""On Windows the gate runs its commands through Git Bash with pipefail (UNI-4022).

Seen on the PC on 15/12/2026: `issue --affected-tests` records a POSIX-quoted command, and the
gate handed it to cmd.exe, which cannot read single quotes, so no receipt could be issued.
cmd.exe has no pipefail either, so `false | cat` passed there (RA-7254 was open on Windows).
affected_tests.py started a bare `bash`, which on Windows can be the WSL launcher in System32.

CATCHES: a quoted command that does not run; a failed pipeline stage that passes; a WSL
launcher, or a bash.exe named by a relative PATH entry, being chosen; a missing Git Bash read
as anything but a refusal; a gate script that starts a bare `bash` again.
MISSES: a bare `bash` built any way other than a list literal (named limit). The finder's
rules run on every system (it takes its environment and file check as arguments); the
real-process tests prove the Windows path only when run on Windows.
"""
from __future__ import annotations

import ast
import importlib.util
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = load("gate_windows_shell_gate", "pr_release_gate.py")
affected = load("gate_windows_shell_affected", "affected_tests.py")

WSL = r"C:\Windows\System32\bash.exe"
STORE = r"C:\Users\A B\AppData\Local\Microsoft\WindowsApps\bash.exe"
GIT = r"C:\Program Files\Git\bin\bash.exe"
OTHER_GIT = r"D:\Tools\Git\usr\bin\bash.exe"


class Finder(unittest.TestCase):
    def find(self, path: str, *present: str, **env: str):
        helper = load("gate_windows_shell_finder", "host_bash.py")
        have = {p.lower() for p in present}
        return helper.windows_bash({"PATH": path, **env}, lambda p: p.lower() in have)

    def test_a_wsl_launcher_first_on_path_is_passed_over(self):
        path = r"C:\Windows\System32;D:\Tools\Git\usr\bin"
        self.assertEqual(self.find(path, WSL, OTHER_GIT), OTHER_GIT)

    def test_only_launchers_on_path_falls_back_to_the_git_install(self):
        path = r"c:\windows\SYSTEM32;C:\Users\A B\AppData\Local\Microsoft\WindowsApps"
        self.assertEqual(self.find(path, WSL, STORE, GIT), GIT)

    def test_no_git_bash_is_none_never_a_launcher(self):
        path = r"C:\Windows\System32;C:\Users\A B\AppData\Local\Microsoft\WindowsApps"
        self.assertIsNone(self.find(path, WSL, STORE))

    def test_a_relative_or_empty_path_entry_is_never_searched(self):
        # The gate runs inside the repository it checks: a bash.exe there must not be found.
        for path in ("", ".", "tools", r"\tools", "C:tools", ";;"):
            with self.subTest(path=path):
                have = [p + r"\bash.exe" for p in (".", "tools", r"\tools", "C:tools")]
                self.assertIsNone(self.find(path, "bash.exe", *have))

    def test_program_files_is_read_from_the_environment(self):
        self.assertEqual(self.find("", r"E:\PF\Git\bin\bash.exe", ProgramFiles=r"E:\PF"),
                         r"E:\PF\Git\bin\bash.exe")


class GateOnWindows(unittest.TestCase):
    """pipefail_argv's Windows branch, reached on any system."""

    def argv(self, found):
        helper = mock.Mock(**{"windows_bash.return_value": found})
        with mock.patch.object(gate, "_host_bash", lambda: helper), \
                mock.patch.object(gate.os, "name", "nt"):
            return gate.pipefail_argv("false | cat")

    def test_the_command_goes_to_git_bash_with_pipefail(self):
        self.assertEqual(self.argv(GIT), [GIT, "-o", "pipefail", "-c", "false | cat"])

    def test_no_git_bash_refuses(self):
        with self.assertRaisesRegex(ValueError, "Git Bash"):
            self.argv(None)


class RealCommands(unittest.TestCase):
    """Real processes, through the same two entry points the receipt uses."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "a folder with spaces"
        self.root.mkdir()
        self.script = self.root / "probe.py"
        self.script.write_text("import sys\nopen(sys.argv[1], 'w').write('ran')\n"
                               "raise SystemExit(int(sys.argv[2]))\n", encoding="utf-8")

    def command(self, status: int) -> str:
        self.mark = self.root / f"mark {status}"
        return " ".join(shlex.quote(w) for w in (sys.executable, str(self.script),
                                                 str(self.mark), str(status)))

    def test_a_posix_quoted_command_runs(self):
        gate.run_tests(self.root, [{"command": self.command(0), "exit_code": 0}])
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "ran")

    def test_a_failing_command_is_refused_after_it_ran(self):
        with self.assertRaisesRegex(ValueError, r"verification failed \(3\)"):
            gate.run_tests(self.root, [{"command": self.command(3), "exit_code": 0}])
        self.assertTrue(self.mark.is_file(), "refused without running the command")

    def test_a_failed_pipeline_stage_is_refused(self):
        with self.assertRaisesRegex(ValueError, "verification failed"):
            gate.run_tests(self.root, [{"command": "false | cat", "exit_code": 0}])

    def test_affected_tests_start_a_bash_that_sees_this_machines_paths(self):
        # The WSL launcher cannot see a C: path, so it fails this; Git Bash and POSIX pass.
        seen = subprocess.run(affected.bash(f"test -f {shlex.quote(str(self.script))}"))
        self.assertEqual(seen.returncode, 0)
        piped = subprocess.run(affected.bash("false | cat"))
        self.assertNotEqual(piped.returncode, 0)


def bare_bash_lists(source: str) -> list[int]:
    """Lines holding a list literal whose first word is "bash"."""
    return [n.lineno for n in ast.walk(ast.parse(source))
            if isinstance(n, ast.List) and n.elts
            and isinstance(n.elts[0], ast.Constant) and n.elts[0].value == "bash"]


class OneOwner(unittest.TestCase):
    def test_detector_sees_a_bare_bash(self):
        self.assertEqual(bare_bash_lists('run(["bash", "-c", x])\nrun([y, "bash"])'), [1])

    def test_no_gate_script_starts_a_bare_bash(self):
        scripts = sorted(SCRIPTS.glob("*.py"))
        self.assertIn(SCRIPTS / "affected_tests.py", scripts)
        found = {p.name: lines for p in scripts
                 if (lines := bare_bash_lists(p.read_text(encoding="utf-8")))}
        # ci_mirror's lists are GitHub's shell words; its one exec replaces word 0 with
        # host_bash() before it starts anything.
        self.assertEqual(sorted(found), ["ci_mirror.py"], found)


if __name__ == "__main__":
    unittest.main()
