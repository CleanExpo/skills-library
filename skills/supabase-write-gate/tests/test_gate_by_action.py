"""The database gate knows a tool by what it does, not by what its server is called (UNI-3634).

29/11/2026: the Claude desktop app names its Supabase connector by an id, so
`mcp__8777c965-...__apply_migration` held no "supabase", was registered for nothing, and exited 0.
The same kind: a shell command sent through any tool not called Bash or PowerShell was never read.
A list of names is what let both exist, so the cases below use names nobody listed.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
GATE = REPO / "hooks" / "PreToolUse" / "supabase_write_gate.py"

ID = "mcp__8777c965-460d-4500-92f4-872faed47b19__"
UNKNOWN = "mcp__some_new_server__"
REF = "abcdefghijklmnopqrst"      # 20 lowercase letters, the shape of every project reference
BRANCH = "11111111-2222-3333-4444-555555555555"


class ByAction(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, HOME=self.tmp.name, USERPROFILE=self.tmp.name)

    def run_gate(self, tool, tool_input):
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
        return subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), text=True,
                              capture_output=True, env=self.env, timeout=60, cwd=self.tmp.name)

    def check(self, cases, want):
        for tool, tool_input in cases:
            with self.subTest(tool=tool, tool_input=tool_input):
                got = self.run_gate(tool, tool_input)
                self.assertEqual(got.returncode, want, f"{tool}: {got.stderr}")


class IdNamedWritesAreRefused(ByAction):
    def test_every_write_action_of_the_connector(self):
        actions = [
            ("apply_migration", {"project_id": REF, "name": "m", "query": "create table x()"}),
            ("execute_sql", {"project_id": REF, "query": "drop table x"}),
            ("deploy_edge_function", {"project_id": REF, "name": "f", "files": []}),
            ("create_branch", {"project_id": REF, "name": "develop"}),
            ("create_project", {"name": "n", "region": "us-east-1", "organization_id": "o"}),
            ("delete_branch", {"branch_id": BRANCH}),
            ("merge_branch", {"branch_id": BRANCH}),
            ("reset_branch", {"branch_id": BRANCH, "migration_version": "1"}),
            ("rebase_branch", {"branch_id": BRANCH}),
            ("pause_project", {"project_id": REF}),
            ("restore_project", {"project_id": REF}),
            ("run_notebook", {"project_id": REF, "notebook_id": "n", "expected_updated_at": "t"}),
            ("create_notebook", {"project_id": REF, "name": "n"}),
            ("delete_notebook", {"project_id": REF, "notebook_id": "n"}),
        ]
        self.check([(server + a, i) for server in (ID, UNKNOWN) for a, i in actions], 2)

    def test_the_action_is_enough_when_the_project_is_spelled_another_way(self):
        self.check([
            (ID + "apply_migration", {"name": "m", "query": "create table x()"}),
            (ID + "apply_migration", {"project_id": "p", "query": "create table x()"}),
            (ID + "apply-migration", {"project_id": "p", "query": "create table x()"}),
            (ID + "applyMigration", {"projectId": "p", "query": "create table x()"}),
            (ID + "execute_sql", {"project_id": "p", "query": "delete from x"}),
            (ID + "execute_sql", {"project_id": "p", "query": ""}),
            (ID + "execute_sql", {"projectId": "p", "sql": "delete from x"}),
            (ID + "execute_sql", {"query": "select 1", "sql": "delete from x"}),
            (ID + "deploy_edge_function", {"project_id": "p"}),
            (ID + "deleteBranch", {"branchId": BRANCH}),
            (ID + "create-branch", {"projectId": "p", "name": "develop"}),
        ], 2)

    def test_a_write_nobody_has_predicted_is_known_by_the_project_it_names(self):
        self.check([
            (ID + "obliterate_everything", {"project_id": REF}),
            (UNKNOWN + "rotate_keys", {"project_ref": REF}),
            (UNKNOWN + "rotate_keys", {"projectRef": REF}),
            (UNKNOWN + "rotateKeys", {"projectId": REF}),
            (UNKNOWN + "rotate-keys", {"project-id": REF}),
            (UNKNOWN + "rotate_keys", {"PROJECT_ID": REF}),
        ], 2)


class OneInputNeverHidesAnother(ByAction):
    """No gate may read the first of two inputs and stop (found twice: SQL keys, command keys)."""

    def test_two_commands(self):
        bad = "supabase db push --linked"
        self.check([(t, {a: "echo safe", b: bad}) for t in ("mcp__terminal__run", "Bash")
                    for a, b in (("command", "cmd"), ("cmd", "command"), ("command", "Command"))], 2)

    def test_a_command_whose_words_are_in_another_input(self):
        self.check([("mcp__x__run", {"command": "supabase", "args": ["db", "push", "--linked"]}),
                    ("mcp__x__run", {"cmd": "supabase", "argv": ["db", "push"]}),
                    ("mcp__x__run", {"command": "supabase", "arguments": "db push"}),
                    ("mcp__x__run", {"command": ["supabase"], "args": ["db", "push"]})], 2)
        self.check([("mcp__x__run", {"command": "npm", "args": ["run", "dev"]}),
                    ("mcp__x__run", {"command": "ls", "args": {"a": 1}})], 0)

    def test_two_statements_or_two_projects(self):
        self.check([(ID + "execute_sql", {"query": "select 1", "Query": "delete from x"}),
                    (ID + "execute_sql", {"sql": "select 1", "SQL": "delete from x"}),
                    (UNKNOWN + "rotate", {"project_id": "p", "projectId": REF}),
                    (UNKNOWN + "rotate", {"projectId": REF, "project_id": "p"})], 2)


class ReadsStayOpen(ByAction):
    def test_reads_in_any_spelling(self):
        self.check([(ID + a, {"projectId": REF}) for a in
                    ("listTables", "list-tables", "getAdvisors", "query-logs")], 0)

    def test_id_named_reads(self):
        self.check([(ID + action, dict({"project_id": REF}, **more)) for action, more in [
            ("list_tables", {"schemas": ["public"]}), ("list_migrations", {}),
            ("list_branches", {}), ("list_extensions", {}), ("list_edge_functions", {}),
            ("get_advisors", {"type": "security"}), ("get_project", {}),
            ("get_publishable_keys", {}), ("generate_typescript_types", {}),
            ("list_notebooks", {}), ("get_notebook", {"notebook_id": "n"}),
            ("query_logs", {"sql": "select distinct source from logs"}),
            ("execute_sql", {"query": "select count(*) from users"}),
        ]], 0)

    def test_the_service_in_front_of_the_action(self):
        for prefix in ("mcp__codex_apps__supabase_", "mcp__codex_apps__supabase."):
            self.check([(prefix + "list_tables", {"project_id": REF}),
                        (prefix + "execute_sql", {"project_id": REF, "query": "select 1"}),
                        (prefix + "get_cost", {"type": "branch"})], 0)
            self.check([(prefix + "execute_sql", {"project_id": REF, "query": "drop table x"}),
                        (prefix + "apply_migration", {"name": "m", "query": "create table x()"}),
                        (prefix + "merge_branch", {"branch_id": BRANCH})], 2)

    def test_reads_with_no_project(self):
        self.check([(ID + "list_projects", {}), (ID + "list_organizations", {}),
                    (ID + "search_docs", {"graphql_query": "{ a }"}),
                    (ID + "get_cost", {"type": "branch", "organization_id": "o"}),
                    (ID + "confirm_cost", {"type": "branch", "amount": 0})], 0)

    def test_the_named_connector_keeps_the_same_reads(self):
        self.check([("mcp__claude_ai_Supabase__" + a, {"project_id": REF})
                    for a in ("list_notebooks", "get_notebook", "query_logs")], 0)


class UnrelatedToolsAreNotCaught(ByAction):
    def test_the_same_word_on_another_service(self):
        self.check([
            ("mcp__github__create_branch", {"owner": "o", "repo": "r", "branch": "b"}),
            ("mcp__gitlab__create_branch", {"project_id": "42", "branch": "b", "ref": "main"}),
            ("mcp__c8fe798f__create_branch", {"fileKey": "k" * 22, "branchName": "b"}),
            ("mcp__48b93976__create_project", {"requestBody": {"name": "n"}}),
            ("mcp__48b93976__pause_project", {"projectId": "prj_1"}),
            ("mcp__92285e39__create-project", {"name": "n", "workspaceId": "w"}),
            ("mcp__2f101dc2__save_project", {"name": "n"}),
            ("mcp__db__query", {"project_id": "my-project-1", "query": "select 1"}),
            ("mcp__other__delete_thing", {"project_id": "my-project-1"}),
            ("mcp__railway__list_projects", {}),
            ("mcp__other__create_project", {"name": "n", "organization_id": "o"}),
        ], 0)

    def test_built_in_tools(self):
        self.check([
            ("Read", {"file_path": "x"}), ("Grep", {"pattern": "supabase db push"}),
            ("Write", {"file_path": "x.sql", "content": "drop table x; supabase db push"}),
            ("Agent", {"prompt": "run supabase db push", "description": "d"}),
            ("Skill", {"skill": "supabase", "args": "db push"}),
            ("Monitor", {"ws": {"url": "wss://x"}, "description": "supabase db push"}),
            ("mcp__Claude_Browser__computer", {"action": "type", "text": "supabase db push"}),
            ("TaskStop", {}),
        ], 0)

    def test_no_input_at_all(self):
        self.check([("AnyTool", None), ("AnyTool", []), ("AnyTool", "x")], 0)


SHELLS = ["Monitor", "mcp__terminal__run_in_terminal", "mcp__Desktop_Commander__start_process",
          "mcp__48c3672a-168d-4a88-8346-7787d72b6a5a__start_process", "mcp__92285e39__fork-exec",
          "mcp__new_server__shell_exec"]


class AnyToolThatCarriesACommandIsReadAsAShell(ByAction):
    def test_writes(self):
        commands = ["supabase db push --linked", "npx prisma migrate deploy",
                    f'psql -h db.{REF}.supabase.co -c "DROP TABLE users"']
        self.check([(t, {"command": c, "timeout_ms": 1}) for t in SHELLS for c in commands], 2)

    def test_the_other_key_shells_use(self):
        self.check([("mcp__new_server__run", {"cmd": "supabase db push"}),
                    ("shell", {"command": ["bash", "-lc", "supabase db push"]})], 2)

    def test_powershell_spelling_is_read_too(self):
        script = Path(self.tmp.name) / "deploy.ps1"
        script.write_text("supabase db push --linked\n", encoding="utf-8")
        self.check([("mcp__terminal__run_in_terminal", {"command": f'powershell -File "{script}"'}),
                    ("mcp__terminal__run_in_terminal", {"command": "supa`base db push"})], 2)

    def test_ordinary_commands_and_reads_pass(self):
        commands = ["git status", "npm run dev", "ls -la", "supabase --version",
                    "tail -f app.log | grep --line-buffered ERROR"]
        self.check([(t, {"command": c}) for t in SHELLS for c in commands], 0)

    def test_a_command_that_is_not_text_is_not_a_shell(self):
        self.check([("mcp__new_server__run", {"command": {"a": 1}}),
                    ("mcp__new_server__run", {"command": {"text": "supabase db push"}}),
                    ("mcp__new_server__run", {"command": ""})], 0)


if __name__ == "__main__":
    unittest.main()
