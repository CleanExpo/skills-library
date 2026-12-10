"""The release tool runs under the database write gate, and the gate stays as strict as it is (UNI-3860).

On 10/12/2026 the gate refused every run of pr_release_gate.py: "a program reaches a database
and contains a write statement". The tool held the migration tool's name as a bare quoted word
(a folder in a path), and the gate reads a bare tool name in a command-running script as a
command, because it cannot follow a value from where it is written to where it runs.

Two fixes that taught the gate to tell such a name from a command were each broken the same
way (11/12/2026): a name bound first and used later (a variable, a tuple, an `env` prefix, a
ternary, a mapping value, a path that ends in the tool, a lookup) ran just the same, and the
gate let it through. So the gate is unchanged and the release tool spells its path as one
literal. Named limit: any command-running script holding a migration tool's bare name is
refused, whatever it does with it.

These tests pin both halves: the repo's own release tool is permitted, and every shape that
reached a migration write through either rejected fix stays refused.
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
RELEASE_TOOL = REPO / "skills" / "pr-release-gate" / "scripts" / "pr_release_gate.py"


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, HOME=self.tmp.name, USERPROFILE=self.tmp.name)

    def gate(self, command: str) -> subprocess.CompletedProcess:
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
        return subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), text=True,
                              capture_output=True, env=self.env, timeout=60, cwd=self.tmp.name)

    def gate_on_program(self, name: str, body: str, runner: str) -> subprocess.CompletedProcess:
        path = Path(self.tmp.name) / name
        path.write_text(body, encoding="utf-8")
        return self.gate(f"{runner} {shlex.quote(str(path))}")  # TMPDIR may hold spaces


class TheReleaseToolRuns(GateCase):
    def test_the_repos_own_release_tool_is_permitted(self):
        for sub in ("--help", "verify", "provision"):
            with self.subTest(sub=sub):
                got = self.gate(f"python3 {shlex.quote(str(RELEASE_TOOL))} {sub}")
                self.assertEqual(got.returncode, 0, got.stderr)

    def test_the_release_tool_holds_no_bare_migration_tool_name(self):
        # The cause, checked at its source: one quoted word naming a migration tool.
        text = RELEASE_TOOL.read_text(encoding="utf-8")
        for tool in ("prisma", "supabase", "drizzle-kit", "knex", "sequelize"):
            with self.subTest(tool=tool):
                self.assertNotIn(f'"{tool}"', text)
                self.assertNotIn(f"'{tool}'", text)


class EveryForwardedMigrationStaysRefused(GateCase):
    CASES = [
        ("whole.py", 'import subprocess\nsubprocess.run("npx prisma migrate deploy", shell=True)\n', "python3"),
        ("list.py", 'import subprocess\nsubprocess.run(["prisma", "db", "push"])\n', "python3"),
        ("concat_string.py", 'import os, sys\nos.system("prisma " + sys.argv[1])\n', "python3"),
        ("concat_list.py", 'import subprocess, sys\nsubprocess.run(["prisma"] + sys.argv[1:])\n', "python3"),
        ("runner_list.py", 'import subprocess, sys\nsubprocess.run(["npx", "prisma"] + sys.argv[1:])\n', "python3"),
        ("assigned.py", 'import subprocess\ncmd = ["prisma", "migrate", "deploy"]\nsubprocess.run(cmd)\n', "python3"),
        ("bare_call.py", 'import subprocess, sys\nsubprocess.run(["prisma", sys.argv[1]])\n', "python3"),
        ("multiline.py", 'import subprocess\nsubprocess.run([\n    "npx",\n    "prisma", "migrate", "deploy",\n])\n', "python3"),
        ("node.js", "require('child_process').execSync('npx prisma migrate deploy')\n", "node"),
        # Each of these got through one of the two rejected fixes (11/12/2026).
        ("variable.py", 'import subprocess\ntool = "prisma"\nsubprocess.run([tool, "migrate", "deploy"])\n', "python3"),
        ("tuple.py", 'import subprocess\nsubprocess.run(("prisma", "migrate", "deploy"))\n', "python3"),
        ("env_prefix.py", 'import subprocess\nsubprocess.run(["env", "prisma", "migrate", "deploy"])\n', "python3"),
        ("ternary.js", "const {spawnSync} = require('child_process'); const c = 1;\n"
                       "spawnSync(c ? 'prisma' : 'npx', ['migrate', 'deploy'])\n", "node"),
        ("mapping_value.py", 'import subprocess\nTOOLS = {"db": "prisma"}\n'
                             'subprocess.run([TOOLS["db"], "db", "push"])\n', "python3"),
        ("path_exe.py", 'import subprocess\nfrom pathlib import Path\nexe = Path("/usr/local/bin") / "prisma"\n'
                        'subprocess.run([str(exe), "migrate", "deploy"])\n', "python3"),
        ("lookup_exe.py", 'import subprocess\nBIN = "pri" + "sma"\nCMDS = {"prisma": BIN}\n'
                          'subprocess.run([CMDS["prisma"], "migrate", "deploy"])\n', "python3"),
    ]

    def test_every_shape(self):
        for name, body, runner in self.CASES:
            with self.subTest(case=name):
                got = self.gate_on_program(name, body, runner)
                self.assertEqual(got.returncode, 2, f"{name}: {got.stderr}")


if __name__ == "__main__":
    unittest.main()
