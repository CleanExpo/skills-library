"""A migration tool's bare name in program text is a name, not a command (10/12/2026).

On 10/12/2026 the gate refused every run of pr_release_gate.py, and its own file, as "a
program reaches a database and contains a write statement". Both files run commands, so the
program reader looked for command-shaped literals, and found:
  * `root / "prisma" / "schema.prisma"`: a folder name, read as the command `prisma`;
  * `CLI_READ_SUBCOMMANDS["prisma"]`: a dictionary key, read as the list literal `["prisma"]`.
A tool given no arguments was then judged a write, so no release receipt could be issued.

The design: a tool's bare name stays a command by default, because a name bound first and used
later (a variable, a tuple, a mapping value, a ternary, `env <tool>`) runs just the same. A first
fix that guessed where commands stand let five such shapes through (review, 11/12/2026); they
are pinned below. Only two shapes are provably names: a path part beside the `/` operator, and
a subscript key `x["..."]` (also no longer read as a one-word list).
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
    """Only two shapes are provably names. Everything else stays a command (fail closed)."""

    def test_a_folder_name_in_a_path(self):
        self.check([("folder.py",
                     'import subprocess\nfrom pathlib import Path\n'
                     'subprocess.run(["git", "status"])\n'
                     'root = Path(".")\n'
                     'if (root / "prisma" / "schema.prisma").is_file():\n'
                     '    subprocess.run("npx prisma generate", shell=True)\n', "python3")], 0)

    def test_a_subscript_key(self):
        self.check([("key.py",
                     'import subprocess\n'
                     'subprocess.run(["ls"])\n'
                     'reads = READS["prisma"]\n'
                     'also = READS["supabase"]\n', "python3")], 0)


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

    def test_a_name_bound_first_and_used_later(self):
        # Each was refused before the fix and let through by its first version (review, 11/12/2026).
        self.check([
            ("variable.py", 'import subprocess\ntool = "prisma"\nsubprocess.run([tool, "migrate", "deploy"])\n', "python3"),
            ("tuple.py", 'import subprocess\nsubprocess.run(("prisma", "migrate", "deploy"))\n', "python3"),
            ("env_prefix.py", 'import subprocess\nsubprocess.run(["env", "prisma", "migrate", "deploy"])\n', "python3"),
            ("ternary.js", "const {spawnSync} = require('child_process'); const c = 1;\n"
                           "spawnSync(c ? 'prisma' : 'npx', ['migrate', 'deploy'])\n", "node"),
            ("mapping_value.py", 'import subprocess\nTOOLS = {"db": "prisma"}\n'
                                 'subprocess.run([TOOLS["db"], "db", "push"])\n', "python3"),
        ], 2)


if __name__ == "__main__":
    unittest.main()
