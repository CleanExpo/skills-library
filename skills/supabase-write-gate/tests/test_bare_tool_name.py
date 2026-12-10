"""A migration tool's bare name in program text is a name, not a command (10/12/2026).

On 10/12/2026 the gate refused every run of pr_release_gate.py, and its own file, as "a
program reaches a database and contains a write statement". Both files run commands, so the
program reader looked for command-shaped literals, and found:
  * `root / "prisma" / "schema.prisma"`: a folder name, read as the command `prisma`;
  * `CLI_READ_SUBCOMMANDS["prisma"]`: a dictionary key, read as the list literal `["prisma"]`.
A tool given no arguments was then judged a write, so no release receipt could be issued.

The design change: a one-word string literal with no surrounding space is a name (a command
written that way runs the tool with no subcommand, which changes nothing), and `x[...]`
straight after a name, a closing bracket or a quote is a subscript, not a list. A literal that
leaves room for arguments (`"prisma " + x`, `["prisma"] + argv`) still counts, so every
forwarded migration shape below stays refused.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
GATE = REPO / "hooks" / "PreToolUse" / "supabase_write_gate.py"


class BareToolName(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, HOME=self.tmp.name, USERPROFILE=self.tmp.name)

    def gate_on_program(self, name: str, body: str, runner: str = "python3") -> subprocess.CompletedProcess:
        path = Path(self.tmp.name) / name
        path.write_text(body, encoding="utf-8")
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": f"{runner} {shlex.quote(str(path))}"}}  # TMPDIR may hold spaces
        return subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), text=True,
                              capture_output=True, env=self.env, timeout=60, cwd=self.tmp.name)

    def check(self, cases, want):
        for name, body, runner in cases:
            with self.subTest(case=name):
                got = self.gate_on_program(name, body, runner)
                self.assertEqual(got.returncode, want, f"{name}: {got.stderr}")


class NamesAreNotCommands(BareToolName):
    def test_a_folder_name_in_a_path(self):
        self.check([("folder.py",
                     'import subprocess\nfrom pathlib import Path\n'
                     'subprocess.run(["git", "status"])\n'
                     'root = Path(".")\n'
                     'if (root / "prisma" / "schema.prisma").is_file():\n'
                     '    subprocess.run(["npx", "prisma", "generate"])\n', "python3")], 0)

    def test_a_dictionary_key(self):
        self.check([("key.py",
                     'import subprocess\n'
                     'READS = {"prisma": {"generate", "validate"}, "supabase": {"status"}}\n'
                     'subprocess.run(["ls"])\n'
                     'reads = READS["prisma"]\n'
                     'also = READS[ "supabase" ]\n', "python3")], 0)

    def test_a_tool_name_compared_or_printed(self):
        self.check([("compare.py",
                     'import subprocess, sys\n'
                     'subprocess.run(["ls"])\n'
                     'if sys.argv[1] == "prisma":\n'
                     '    print("prisma")\n', "python3")], 0)


class ForwardedMigrationsStayRefused(BareToolName):
    def test_every_command_shape_that_can_reach_a_write(self):
        self.check([
            ("whole.py", 'import subprocess\nsubprocess.run("npx prisma migrate deploy", shell=True)\n', "python3"),
            ("list.py", 'import subprocess\nsubprocess.run(["prisma", "db", "push"])\n', "python3"),
            ("concat_string.py", 'import os, sys\nos.system("prisma " + sys.argv[1])\n', "python3"),
            ("concat_list.py", 'import subprocess, sys\nsubprocess.run(["prisma"] + sys.argv[1:])\n', "python3"),
            ("runner_list.py", 'import subprocess, sys\nsubprocess.run(["npx", "prisma"] + sys.argv[1:])\n', "python3"),
            ("assigned.py", 'import subprocess\ncmd = ["prisma", "migrate", "deploy"]\nsubprocess.run(cmd)\n', "python3"),
            ("multiline.py", 'import subprocess\nsubprocess.run([\n    "npx",\n    "prisma", "migrate", "deploy",\n])\n', "python3"),
            ("bare_call.py",'import subprocess, sys\nsubprocess.run(["prisma", sys.argv[1]])\n', "python3"),
            ("node.js", "require('child_process').execSync('npx prisma migrate deploy')\n", "node"),
        ], 2)


if __name__ == "__main__":
    unittest.main()
