"""On Windows the gate runs its commands through Git Bash with pipefail (UNI-4022).

Seen on the PC on 15/12/2026: `issue --affected-tests` records a POSIX-quoted command, and the
gate handed it to cmd.exe, which cannot read single quotes, so no receipt could be issued.
cmd.exe has no pipefail either, so `false | cat` passed there (RA-7254 was open on Windows).
affected_tests.py started a bare `bash`, which on Windows can be the WSL launcher in System32.

CATCHES: a quoted command that does not run; a failed pipeline stage that passes; a command
whose text is changed on its way into Git Bash (Windows programs re-read their command line:
`exit${IFS}3` arrived as `exit$IFS3` and passed); a bash.exe that is not Git for Windows, by
whatever path it is named, or one named by a relative PATH entry; a missing Git Bash read as
anything but a refusal; a gate script that starts a bare `bash` again.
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

GIT = "C:\\Program Files\\Git"
OTHER = "D:\\Tools\\Git"


def install(root: str) -> list[str]:
    return [root + r"\cmd\git.exe", root + r"\bin\bash.exe", root + r"\usr\bin\bash.exe"]


class Finder(unittest.TestCase):
    def find(self, path: str, present: list[str], **env: str):
        helper = load("gate_windows_shell_finder", "host_bash.py")
        have = {p.lower() for p in present}
        return helper.windows_bash({"PATH": path, **env}, lambda p: p.lower() in have)

    def test_every_git_folder_on_path_leads_to_the_one_bash(self):
        # bin\bash.exe puts Git's own tools on PATH; usr\bin\bash.exe does not, so
        # `false | cat` there failed for want of cat.
        for folder in (r"\cmd", r"\bin", r"\usr\bin", r"\mingw64\bin", "\\CMD\\"):
            with self.subTest(folder=folder):
                self.assertEqual(self.find(OTHER + folder, install(OTHER)),
                                 OTHER + r"\bin\bash.exe")

    def test_a_bash_that_is_not_git_for_windows_is_passed_over(self):
        # System32 and WindowsApps hold the WSL launcher; a short name spells the same folder.
        for folder in (r"C:\Windows\System32", r"C:\WINDOW~1\SYSTEM~1", r"C:\Windows\SysWOW64",
                       r"C:\Users\A B\AppData\Local\Microsoft\WindowsApps", r"C:\cygwin64\bin"):
            with self.subTest(folder=folder):
                there = [folder + r"\bash.exe"]
                self.assertIsNone(self.find(folder, there))
                self.assertEqual(self.find(folder, there + install(GIT)), GIT + r"\bin\bash.exe")

    def test_a_relative_or_empty_path_entry_is_never_searched(self):
        # The gate runs inside the repository it checks: a Git folder there must not be found.
        have = [f for root in ("", ".", "tools", r"\tools", "C:tools") for f in install(root)]
        for path in ("", ".", r"tools\bin", r"\tools\bin", r"C:tools\bin", r".\bin", ";;"):
            with self.subTest(path=path):
                self.assertIsNone(self.find(path, have + ["bash.exe", r"bin\bash.exe"]))

    def test_program_files_is_read_from_the_environment(self):
        self.assertEqual(self.find("", install(r"E:\PF\Git"), ProgramFiles=r"E:\PF"),
                         r"E:\PF\Git\bin\bash.exe")


class GateOnWindows(unittest.TestCase):
    """pipefail_argv's Windows branch, reached on any system."""

    def argv(self, found, command="false | cat"):
        helper = load("gate_windows_shell_argv", "host_bash.py")
        with mock.patch.object(helper, "windows_bash", lambda: found), \
                mock.patch.object(gate, "_host_bash", lambda: helper), \
                mock.patch.object(gate.os, "name", "nt"):
            return gate.pipefail_argv(command)

    def test_the_command_goes_to_git_bash_with_pipefail(self):
        self.assertEqual(self.argv("B", "npm run test")[:-1], ["B", "-o", "pipefail", "-c"])

    def test_nothing_windows_rereads_is_left_in_the_words(self):
        # A quote, a double backslash, or an argument with no space is what gets re-read.
        word = self.argv("B", "exit${IFS}3;'a\\\\b' \"c\" *.py\n~")[-1]
        self.assertIn(" ", word)
        self.assertNotIn('"', word)
        self.assertNotIn("\\\\", word)
        self.assertRegex(word, r"\Aeval \$'(?:[A-Za-z0-9 /._:,=@%+-]|\\x[0-9a-f]{2})*'\Z")

    def test_a_nul_is_refused_not_a_place_to_cut_the_command(self):
        with self.assertRaisesRegex(ValueError, "NUL"):
            self.argv("B", "true\0; false")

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

    def test_the_command_arrives_unchanged(self):
        for text in ("back\\slash \\\\two \\\\\\\\four", "it's \"quoted\" \\\"x\\\"", "*.py ?", "{a,b}",
                     "~ $HOME `x` $(y)", "tab\there", "line1\nline2", "trail\\", "\u00e9 \u65e5", "@x %PATH% ^&"):
            with self.subTest(text=text):
                done = subprocess.run(gate.pipefail_argv(f"printf %s {shlex.quote(text)}"),
                                      cwd=SCRIPTS, capture_output=True)
                self.assertEqual(done.stdout.decode("utf-8"), text, done.stderr)

    def test_a_failing_command_with_no_space_in_it_is_refused(self):
        for command in ("exit${IFS}3", "(exit${IFS}4)", "false"):
            with self.subTest(command=command):
                with self.assertRaisesRegex(ValueError, "verification failed"):
                    gate.run_tests(self.root, [{"command": command, "exit_code": 0}])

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
