"""The suites reach nothing real, and Phase 1 can neither merge nor push (UNI-3748, AC-10).

In the sandbox every outside command is a stand-in, and one nobody faked refuses. No argument
list in a Phase 1 file asks to merge, mark ready, update a branch, push or enable auto-merge,
dead branches included: the scan reads the source, not what ran. Every Phase 1 suite ends in
the strict main, which fails a run of no tests or with a skip.

Each guard is watched failing on something planted in a copy, named in this file.
"""
from __future__ import annotations

import ast
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pr_owner_harness as h
import strict_main

PYTHON_FILES = ("pr_shepherd.py", "board_outbox.py", "shepherd_watch.py", "pr_merge_ready.py",
                "receipt_autopublish.py")
WRAPPER = "pr_shepherd_all.sh"
FORBIDDEN = {"merge", "ready", "update-branch", "push", "--auto"}
IN_A_PATH = re.compile(r"/(merge|merges|update-branch)\b|--auto\b")
RUNNERS = {"run", "_run", "run_group", "Popen", "call", "check_call", "check_output", "system"}
GH_HELPERS = {"gh", "gh_json"}
COMMANDS = {"gh", "git", "ssh", "pr", "api"}
SH_FORBIDDEN = re.compile(r"\b(gh|git)\b[^\n;|&]*\s(merge|ready|update-branch|push)\b|--auto\b")
STAND_INS = ("gh", "ssh", "git", "launchctl", "claude", "codex")
SUITES = ("test_pr_classify", "test_pr_waiting", "test_pr_pagination", "test_pr_exclusions",
          "test_pr_unreadable", "test_pr_limits", "test_board_holds", "test_pr_withhold",
          "test_founder_view", "test_pr_isolation", "test_shepherd_watch", "test_pr_py39")


def called(node):
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def strings(node):
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def argument_lists(tree):
    """(line, the strings) of everything that can become a command: the arguments of a process
    runner or a gh helper, and any list that starts like a command, wherever it sits."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and called(node) in RUNNERS | GH_HELPERS:
            yield node.lineno, [s for a in node.args for s in strings(a)]
        elif isinstance(node, (ast.List, ast.Tuple)) and node.elts \
                and isinstance(node.elts[0], ast.Constant) and node.elts[0].value in COMMANDS:
            yield node.lineno, strings(node)


def forbidden_in_python(source):
    found = set()
    for line, words in argument_lists(ast.parse(source)):
        found.update((line, w) for w in words if w in FORBIDDEN or IN_A_PATH.search(w))
    return sorted(found)


def forbidden_in_shell(source):
    code = [(n, line) for n, line in enumerate(source.splitlines(), 1) if not line.lstrip().startswith("#")]
    return [(n, line.strip()) for n, line in code if SH_FORBIDDEN.search(line)]


class StandIns(unittest.TestCase):
    def all_stand_in(self, sb):
        path = sb.env()["PATH"]
        for name in STAND_INS:
            self.assertEqual(shutil.which(name, path=path), str(sb.bin / name), "%s is not a stand-in" % name)

    def test_every_outside_command_is_a_stand_in(self):
        self.all_stand_in(h.Sandbox(self))

    def test_the_stand_ins_run_when_the_interpreter_path_holds_a_space(self):
        # A `#!` line is cut at the first space. The mirrored runner's virtual environment sits in
        # such a folder, and there the gh stand-in could not be started at all.
        spaced = Path(tempfile.mkdtemp(prefix="a space ")).resolve()
        self.addCleanup(shutil.rmtree, spaced, True)
        (spaced / "python3").symlink_to(Path(sys.executable).resolve())
        with mock.patch.object(sys, "executable", str(spaced / "python3")):
            sb = h.Sandbox(self)
        r = sb.run([sb.bin / "gh", "pr", "merge", "1"])
        self.assertIn("refused", r.stderr + r.stdout)
        for name in ("python3", "shepherd-python"):
            r = sb.run([sb.bin / name, "-c", "print('ran')"])
            self.assertEqual(r.stdout.split(), ["ran"], r.stderr)

    def test_a_call_nobody_faked_refuses(self):
        sb = h.Sandbox(self)
        pulls = "repos/%s/pulls/1" % h.RA
        for argv in (["gh", "pr", "merge", "1"], ["gh", "api", "-X", "PUT", pulls + "/merge"],
                     ["gh", "api", pulls, "-X", "PATCH"], ["gh", "api", pulls, "--method=PATCH"],
                     ["gh", "api", pulls + "/merge"], ["gh", "api", pulls, "-f", "state=closed"],
                     ["git", "push", "origin", "HEAD"], ["launchctl", "list"], ["claude", "-p", "x"],
                     ["codex", "exec", "x"]):
            with self.subTest(argv=argv):
                r = sb.run([sb.bin / argv[0], *argv[1:]])
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn("refused", r.stderr + r.stdout)

    def test_the_interpreter_the_wrapper_is_given_puts_the_stand_ins_back(self):
        sb = h.Sandbox(self)
        r = sb.run([sb.bin / "shepherd-python", "-c",
                    "import shutil; print(shutil.which('gh')); print(shutil.which('launchctl'))"],
                   PATH="/opt/homebrew/bin:/usr/bin:/bin")
        self.assertEqual(r.stdout.split(), [str(sb.bin / "gh"), str(sb.bin / "launchctl")], r.stderr)

    def test_mutant_a_missing_stand_in_is_seen(self):
        sb = h.Sandbox(self)
        (sb.bin / "launchctl").unlink()
        with self.assertRaisesRegex(AssertionError, "launchctl is not a stand-in"):
            self.all_stand_in(sb)


class NoWayToMergeOrPush(unittest.TestCase):
    def source(self, name):
        return (h.SCRIPTS / name).read_text()

    def test_no_argument_list_in_a_phase_1_python_file_merges_readies_updates_or_pushes(self):
        for name in PYTHON_FILES:
            with self.subTest(name):
                self.assertEqual(forbidden_in_python(self.source(name)), [])

    def test_the_scan_reads_the_argument_lists_that_are_there(self):
        # positive control: a scan that found no command list would find nothing forbidden either
        words = {w for _, found in argument_lists(ast.parse(self.source("pr_shepherd.py"))) for w in found}
        self.assertTrue({"gh", "comment", "attest", "api", "list"} <= words, sorted(words)[:60])

    def test_the_wrapper_runs_no_such_command(self):
        self.assertEqual(forbidden_in_shell(self.source(WRAPPER)), [])

    def test_mutant_a_planted_dead_branch_is_seen_in_each_form(self):
        base = self.source("pr_shepherd.py")
        for planted, word in (('    run(["gh", "pr", "merge", "1"])', "merge"),
                              ('    argv = ["gh", "pr", "ready", "1"]', "ready"),
                              ('    gh_json("api", "-X", "PUT", f"repos/{x}/pulls/1/update-branch")',
                               "/pulls/1/update-branch"),
                              ('    subprocess.Popen(["git", "-C", x, "push"])', "push"),
                              ('    run(["gh", "pr", "edit", "1", "--auto"])', "--auto")):
            with self.subTest(word):
                found = forbidden_in_python(base + "\nif False:\n" + planted + "\n")
                self.assertEqual([w for _, w in found], [word])

    def test_mutant_a_planted_dead_branch_in_the_wrapper_is_seen(self):
        for planted in ("if false; then gh pr merge 1; fi", "false && git -C x push", "gh pr ready 1"):
            with self.subTest(planted):
                self.assertEqual(len(forbidden_in_shell(self.source(WRAPPER) + "\n" + planted + "\n")), 1)


class StrictSuites(unittest.TestCase):
    def run_suite(self, body):
        with tempfile.TemporaryDirectory() as d:
            suite = Path(d) / "test_planted.py"
            suite.write_text("import sys, unittest\nsys.path.insert(0, %r)\nimport strict_main\n%s\n"
                             "strict_main.main()\n" % (str(h.TESTS), body))
            return subprocess.run([sys.executable, "-B", str(suite)], capture_output=True, text=True,
                                  timeout=120).returncode

    def test_a_suite_of_no_tests_or_with_a_skip_fails_and_a_passing_one_does_not(self):
        passing = "class T(unittest.TestCase):\n    def test_a(self):\n        pass"
        skipped = passing + "\n    @unittest.skip('x')\n    def test_b(self):\n        pass"
        self.assertEqual(self.run_suite(passing), 0)
        self.assertNotEqual(self.run_suite(""), 0)
        self.assertNotEqual(self.run_suite(skipped), 0)

    def ends_strictly(self, source):
        last = ast.parse(source).body[-1]
        return isinstance(last, ast.If) and "__main__" in ast.dump(last.test) \
            and [ast.unparse(s) for s in last.body] == ["strict_main.main()"]

    def test_every_phase_1_suite_ends_in_the_strict_main(self):
        for name in SUITES:
            with self.subTest(name):
                self.assertTrue(self.ends_strictly((h.TESTS / (name + ".py")).read_text()))

    def test_mutant_a_suite_ending_in_the_plain_main_is_seen(self):
        self.assertFalse(self.ends_strictly('import unittest\nif __name__ == "__main__":\n    unittest.main()\n'))


if __name__ == "__main__":
    strict_main.main()
