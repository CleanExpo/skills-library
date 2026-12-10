"""Payloads that drive the database gate down each refusal path, for the block-event tests.

Not a test file. `test_block_events.py` runs these through the real hook entry point
(`supabase_write_gate.py`, a subprocess), and `python supabase_gate_block_event_cases.py <gate> > golden.json`
prints the decision of any copy of the gate: `fixtures/block_events_golden.json` was made that way
from the gate as it was BEFORE block events (origin/main 6db55a1e).

A case is (id, how the payload is built, the text, the reason id its refusal must record or None for
an allowed call). Messages are compared byte for byte; the only machine text, the temp folder, is
replaced with <TMP>.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hook-block-report" / "scripts"))
import block_event_golden as golden  # noqa: E402

DSN = "postgres://u:p@db.prod.example.com/app"
PREFIX = "mcp__claude_ai_Supabase__"
PROJECT = "abcdefghijklmnopqrst"
HOST = "db.prod.example.com"


def nest(wrapper: str, command: str, times: int = 5) -> str:
    """`wrapper` around `command`, `times` deep, quoted at each level."""
    for _ in range(times):
        command = wrapper + shlex.quote(command)
    return command

CASES = [
    # --- payload and tool level
    ("not-json", "raw", "notjson", "malformed-payload"),
    ("mcp-apply-migration", "mcp", ("apply_migration", {"project_id": PROJECT, "name": "x", "query": "select 1"}),
     "non-read-tool"),
    ("mcp-create-project", "mcp", ("create_project", {"name": "n", "region": "r", "organization_id": "o"}),
     "non-read-tool"),
    ("mcp-sql-empty", "mcp", ("execute_sql", {"project_id": PROJECT, "query": "  "}), "sql-empty"),
    ("mcp-sql-unlexable", "mcp", ("execute_sql", {"project_id": PROJECT, "query": "select 'abc"}),
     "sql-unlexable"),
    ("mcp-sql-write", "mcp", ("execute_sql", {"project_id": PROJECT, "query": "delete from users"}),
     "sql-write-construct"),
    ("mcp-sql-second-statement", "mcp",
     ("execute_sql", {"project_id": PROJECT, "query": "select 1; set x to 1"}), "sql-statement-lead"),
    ("mcp-sql-volatile", "mcp",
     ("execute_sql", {"project_id": PROJECT, "query": "select nextval('s')"}), "sql-volatile-function"),
    ("mcp-sql-not-a-read", "mcp", ("execute_sql", {"project_id": PROJECT, "query": "foo bar"}),
     "sql-not-a-read"),
    # --- shell level
    ("untokenisable", "bash", "psql " + DSN + " -c \"select 1", "untokenisable"),
    ("heredoc-program-writes", "bash",
     "python3 - <<'EOF'\nimport psycopg2\nc = psycopg2.connect('" + DSN + "')\nc.cursor().execute('DROP TABLE x')\nEOF",
     "inline-program-writes"),
    ("rest-write", "bash", "curl -X POST https://" + PROJECT + ".supabase.co/rest/v1/users -d '{}'",
     "rest-api-write"),
    ("pg-restore", "bash", "pg_restore -d " + DSN + " dump.bak", "pg-restore"),
    ("client-stdin", "bash", "psql " + DSN + " -c 'select 1' <<EOF\ndrop table x;\nEOF", "client-fed-stdin"),
    ("client-no-statement", "bash", "psql " + DSN, "client-no-statement"),
    ("client-write-statement", "bash", "psql " + DSN + " -c 'drop table x'", "client-write-statement"),
    ("eval", "bash", "CMD='psql " + DSN + "'; eval \"$CMD\"", "opaque-executor"),
    ("ssh-write", "bash", "ssh box " + shlex.quote("psql -h " + HOST + " -c 'drop table x'"),
     "client-write-statement"),
    ("bun-eval-write", "bash", "bun -e \"await sql`DROP TABLE x`\" " + DSN, "inline-runner-write"),
    ("shell-substitution", "bash", "bash -c 'psql -h " + HOST + " -c \"$(cat q.sql)\"'", "shell-substitution-payload"),
    ("shell-stdin", "bash", "echo 'psql -h " + HOST + " -c x' | bash", "shell-stdin-unreadable"),
    ("python-decode-exec", "bash",
     "python3 -c \"import base64,psycopg2;exec(base64.b64decode('eA=='))\"", "decode-then-execute"),
    ("python-inline-write", "bash",
     "python3 -c \"import psycopg2;psycopg2.connect(host='" + HOST + "').cursor().execute('DROP TABLE x')\"",
     "interpreter-inline-write"),
    ("cli-write-subcommand", "bash", "supabase db push", "non-readonly-subcommand"),
    ("script-writes", "script", "psql " + DSN + " -c 'drop table x'\n", "client-write-statement"),
    ("script-oversize", "script-oversize", "", "script-unreadable"),
    # RA-8946: a script handed a migration tool's write subcommand (a decoy launcher).
    ("script-forwards-migration", "script-forward", "npx prisma migrate deploy", "forwarded-migration"),
    ("nested-payload", "bash", nest("bash -c ", "psql -h " + HOST + " -c x"), "nested-too-deep-payload"),
    ("nested-ssh", "bash", nest("ssh box ", "psql -h " + HOST + " -c x"), "nested-too-deep-ssh"),
    ("nested-scripts", "script-chain", "", "nested-too-deep-script"),
    # --- allowed: nothing is written
    ("mcp-list-tables", "mcp", ("list_tables", {"project_id": PROJECT}), None),
    ("mcp-sql-read", "mcp", ("execute_sql", {"project_id": PROJECT, "query": "select 1"}), None),
    ("not-a-database", "bash", "ls -la", None),
    ("psql-read", "bash", "psql " + DSN + " -c 'select 1'", None),
    ("other-tool", "raw", json.dumps({"tool_name": "Read", "tool_input": {"file_path": "x"}}), None),
]


class Fixture:
    def __init__(self) -> None:
        self.tmp = golden.tempdir()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        (self.root / "write.sh").write_text("psql " + DSN + " -c 'drop table x'\n")
        (self.root / "forward.py").write_text("import subprocess, sys\nsubprocess.run(sys.argv[1:])\n")
        (self.root / "big.sh").write_text("# " + "x" * 1_000_100 + "\npsql -h " + HOST + " -c 'select 1'\n")
        for level in range(5):  # s0 runs s1 runs s2 ...: a chain deeper than the gate reads
            (self.root / f"s{level}.sh").write_text(golden.command("bash", (self.root / f"s{level + 1}.sh").as_posix()) + "\n")

    def close(self) -> None:
        self.tmp.cleanup()

    def env(self, log_dir: str | None) -> dict:
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        for name in ("CLAUDE_SESSION_ID", "HOOK_BLOCK_LOG_DIR"):
            env.pop(name, None)
        if log_dir is not None:
            env["HOOK_BLOCK_LOG_DIR"] = log_dir
        return env

    def payload(self, kind: str, value) -> str:
        if kind == "raw":
            return value
        if kind == "mcp":
            action, inputs = value
            return json.dumps({"tool_name": PREFIX + action, "tool_input": inputs})
        command = value
        if kind == "script":
            command = golden.command("bash", (self.root / "write.sh").as_posix())
        elif kind == "script-forward":
            command = golden.command("python3", (self.root / "forward.py").as_posix()) + " " + value
        elif kind == "script-oversize":
            command = golden.command("bash", (self.root / "big.sh").as_posix())
        elif kind == "script-chain":
            command = golden.command("bash", (self.root / "s0.sh").as_posix())
        return json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})

    def normal(self, text: str) -> str:
        return golden.neutral(text, (self.tmp.name,))

    def run(self, gate: str, case: tuple, log_dir: str | None = None) -> tuple[int, str]:
        _, kind, value, _ = case
        proc = subprocess.run([sys.executable, gate], input=self.payload(kind, value), capture_output=True,
                              text=True, env=self.env(log_dir), cwd=self.root)
        return proc.returncode, self.normal(proc.stderr)


if __name__ == "__main__":
    fixture = Fixture()
    try:
        out = {}
        for case in CASES:
            code, stderr = fixture.run(sys.argv[1], case)
            out[case[0]] = {"code": code, "stderr": stderr}
        print(json.dumps(out, indent=1, sort_keys=True))
    finally:
        fixture.close()
