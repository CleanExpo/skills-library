"""A shell command that cannot reach a database passes without being tokenised (06/12/2026).

195 refusals in 14 days: harmless commands the lexer could not split, or that only mention
bash / bash.exe. The pre-filter (cannot_reach_a_database) passes a command only when it has no
database marker, no way to build or fetch a command, and names no script or existing file.

RED FIRST: HARMLESS_UNTOKENISABLE / HARMLESS_BASH cases were exit 2 before the change.
CONTROLS: every STAYS_BLOCKED case must be exit 2 before AND after.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parents[3] / "hooks" / "PreToolUse" / "supabase_write_gate.py"

# Harmless, no database anywhere. Each was refused before the change.
HARMLESS_UNTOKENISABLE = [
    'echo "unterminated',
    "echo it's a plain note",
    'ls "a b',
    '"C:/Program Files/Git/bin/bash.exe" -c \'echo "hi\'',
]
# Harmless commands that only name bash / bash.exe; these pass before and after.
HARMLESS_BASH = [
    '"C:/Program Files/Git/bin/bash.exe" -c "ls"',
    'bash.exe -c "echo hello"',
    "ls -la",
]
# Controls: must stay refused, before and after.
STAYS_BLOCKED = [
    'psql -h db.abcdefghijklmnop.supabase.co -c "DROP TABLE users"',
    "npx supabase db push",
    'echo "unterminated DATABASE_URL',
    'psql "postgresql://u@db.abcdefghijklmnop.supabase.co/postgres" -c "DELETE FROM t',
    "npx prisma migrate deploy",
    'echo "unterminated $(echo ps)ql',
    'echo "unterminated; bash ./nonexistent-script.sh',
]


class PrefilterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, HOME=self.tmp.name, USERPROFILE=self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def exit_code(self, command: str) -> int:
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
        return subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), capture_output=True,
                              text=True, env=self.env, timeout=60, cwd=self.tmp.name).returncode

    def test_harmless_untokenisable_passes(self):
        for command in HARMLESS_UNTOKENISABLE:
            with self.subTest(command=command):
                self.assertEqual(self.exit_code(command), 0, command)

    def test_harmless_bash_passes(self):
        for command in HARMLESS_BASH:
            with self.subTest(command=command):
                self.assertEqual(self.exit_code(command), 0, command)

    def test_database_and_hiding_shapes_stay_blocked(self):
        for command in STAYS_BLOCKED:
            with self.subTest(command=command):
                self.assertEqual(self.exit_code(command), 2, command)

    def test_a_script_naming_a_database_stays_blocked(self):
        script = Path(self.tmp.name) / "run it.txt"
        script.write_text("#!/bin/bash\nnpx supabase db push\n", encoding="utf-8")
        self.assertEqual(self.exit_code(f'bash "{script.as_posix()}'), 2)
        self.assertEqual(self.exit_code(f"bash {script.as_posix().replace(' ', chr(92) + ' ')}"), 2)
        self.assertEqual(self.exit_code(f'bash "{script.as_posix()}"'), 2)


if __name__ == "__main__":
    unittest.main()
