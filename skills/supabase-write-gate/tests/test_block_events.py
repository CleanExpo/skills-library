"""Every database-gate refusal writes one block event of fixed constants, and nothing else changes.

Founder approval 06/12/2026: every hook block is logged with a rule name, so a weekly report can
tell real blocks from wrong ones. The gate writes the event itself (hooks/lib/hook_block_events.py);
nothing is inferred from a transcript.

What is proved here:
  * each refusal path writes exactly one event with its own reason id; an allowed call writes none;
  * the decision is byte-identical to the gate before events existed (fixtures/block_events_golden.json,
    made from origin/main 6db55a1e), with logging on and with the log folder unwritable;
  * no text from the command reaches the log;
  * the set of refusal sites equals the set of log calls: every refusal reason is built by why() with a
    constant id (or passed up from one that was), every refusal is written by refuse(), and the ids in
    the code are exactly the ids exercised below.
"""
from __future__ import annotations

import ast
import base64
import importlib.util
import io
import json
import os
import re
import runpy
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import supabase_gate_block_event_cases as cases  # noqa: E402

# A key-SHAPED marker (letters, digits, underscore), assembled at run time so no
# key-shaped literal is committed (UNI-3814). FAKE0000 is the distinct piece the
# tests look for in the log.
FAKE_LIVE_KEY = "sk" + "_live_" + "FAKE" + "0" * 20

GATE_PATH = HERE.parents[2] / "hooks" / "PreToolUse" / "supabase_write_gate.py"
golden = cases.golden
GOLDEN = golden.load_golden(HERE / "fixtures" / "block_events_golden.json")
HOOK = "supabase-write-gate"

# Reason ids with no subprocess case (they need a stand-in, a crash, or are unreachable from a
# real call): each has its own test below.
DIRECT_REASONS = {"management-api-write", "nested-too-deep-encoded", "unreadable-segment",
                  "program-script-write", "interpreter-script-write", "gate-error-db-adjacent",
                  "gate-crashed", "gate-load-failed", "unclassified-refusal"}
# Functions that build a refusal reason: every return of text in them goes through why()/inner().
REASON_BUILDERS = {"bash_reason", "_script_reason", "_named_script_body", "sql_refusal"}
PASS_UP = {"why", "inner", "bash_reason", "_script_reason", "sql_refusal", "command_refusal", "next"}


def read_events(directory: str) -> list[dict]:
    out = []
    for path in sorted(Path(directory).glob("*.jsonl")):
        out += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return out


def load_gate():
    spec = importlib.util.spec_from_file_location("supabase_write_gate_under_test", GATE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Exit(Exception):
    """Stands in for os._exit so a test can run the gate's own entry point."""

    def __init__(self, code):
        self.code = code


class DatabaseGateBlockEvents(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = cases.Fixture()
        cls.gate = str(GATE_PATH)

    @classmethod
    def tearDownClass(cls):
        cls.fixture.close()

    def run_logged(self, case, log_dir):
        return self.fixture.run(self.gate, case, log_dir)

    # -- one event per refusal, none for an allowed call, decision unchanged --------------------
    def test_every_path_writes_one_event_and_keeps_its_decision(self):
        for case in cases.CASES:
            name, reason = case[0], case[3]
            with self.subTest(case=name), golden.tempdir() as log_dir:
                code, stderr = self.run_logged(case, log_dir)
                events = read_events(log_dir)
                if reason is None:
                    self.assertEqual((code, events), (0, []), name)
                else:
                    self.assertEqual(code, 2, name)
                    self.assertEqual(len(events), 1, (name, events))
                    self.assertEqual((events[0]["hook"], events[0]["reason"]), (HOOK, reason), name)
                    self.assertEqual(set(events[0]), {"ts", "hook", "reason", "session", "host"})
                self.assertEqual({"code": code, "stderr": stderr}, GOLDEN[name], name)

    def test_unwritable_log_dir_changes_no_decision(self):
        with golden.tempdir() as tmp:
            blocker = Path(tmp) / "a-file"
            blocker.write_text("x")
            unwritable = str(blocker / "sub")  # a folder under a regular file cannot be made
            for case in cases.CASES:
                with self.subTest(case=case[0]):
                    got = self.run_logged(case, unwritable)
                    self.assertEqual({"code": got[0], "stderr": got[1]}, GOLDEN[case[0]], case[0])

    # -- nothing from the command reaches the log ------------------------------------------------
    def test_command_text_never_reaches_the_log(self):
        secret = FAKE_LIVE_KEY
        for name in ("client-write-statement", "pg-restore", "cli-write-subcommand", "eval",
                     "untokenisable", "rest-write"):
            case = next(c for c in cases.CASES if c[0] == name)
            tainted = (case[0], case[1], case[2] + " " + secret, case[3])
            with self.subTest(case=name), golden.tempdir() as log_dir:
                code, _ = self.run_logged(tainted, log_dir)
                self.assertEqual(code, 2)
                raw = b"".join(p.read_bytes() for p in Path(log_dir).iterdir())
                self.assertTrue(raw)
                for text in (secret, "sk_live", cases.DSN, cases.HOST, "u:p@"):
                    self.assertNotIn(text.encode(), raw)

    def test_sql_text_never_reaches_the_log(self):
        secret = FAKE_LIVE_KEY
        case = ("x", "mcp", ("execute_sql", {"project_id": cases.PROJECT,
                                             "query": f"delete from users where k = '{secret}'"}), None)
        with golden.tempdir() as log_dir:
            self.assertEqual(self.run_logged(case, log_dir)[0], 2)
            raw = b"".join(p.read_bytes() for p in Path(log_dir).iterdir())
            self.assertNotIn(secret.encode(), raw)
            self.assertNotIn(cases.PROJECT.encode(), raw)

    # -- the paths that need a stand-in ----------------------------------------------------------
    def in_process(self):
        gate = load_gate()
        log_dir = golden.tempdir()
        patch = mock.patch.dict(os.environ, {"HOOK_BLOCK_LOG_DIR": log_dir.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(log_dir.cleanup)
        return gate, log_dir.name

    def test_the_management_api_rule_has_its_own_id(self):
        gate, _ = self.in_process()
        # api.supabase.com also matches the REST pattern, which is read first, so a real call
        # reaches the REST rule; with it out of the way the management rule answers.
        with mock.patch.object(gate, "SUPABASE_REST", re.compile(r"(?!)")):
            reason = gate.bash_reason("curl -X POST https://api.supabase.com/v1/projects/x/database/query -d y")
        self.assertEqual(reason.rid, "management-api-write")

    def test_the_encoded_payload_depth_rule_has_its_own_id(self):
        gate, _ = self.in_process()
        payload = base64.b64encode("ls".encode("utf-16-le")).decode()
        reason = gate.bash_reason(golden.command("powershell", "-EncodedCommand", payload), depth=3)
        self.assertEqual(reason.rid, "nested-too-deep-encoded")

    def test_an_unreadable_segment_has_its_own_id(self):
        gate, _ = self.in_process()
        reason = gate.bash_reason("powershell -EncodedCommand !!!!")
        self.assertEqual(getattr(reason, "rid", None), "unreadable-segment", reason)

    def test_script_rules_have_their_own_ids(self):
        gate, _ = self.in_process()
        with golden.tempdir() as tmp:
            py = Path(tmp) / "w.py"
            py.write_text("import psycopg2\npsycopg2.connect(host='" + cases.HOST
                          + "').cursor().execute('DROP TABLE x')\n")
            self.assertEqual(gate._script_reason(str(py), "python", 0, ()).rid, "program-script-write")
            direct = gate.bash_reason(golden.command("python3", py.as_posix()))
            self.assertEqual(direct.rid, "interpreter-script-write")

    def test_a_gate_that_could_not_run_on_a_database_command_writes_its_event(self):
        gate, log_dir = self.in_process()
        gate._events.reset()
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "psql -h " + cases.HOST}})
        err = io.StringIO()
        with mock.patch.object(gate, "command_refusal", side_effect=RuntimeError("boom")), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)), redirect_stderr(err):
            self.assertEqual(gate.main(), 2)
        self.assertIn("DID NOT RUN", err.getvalue())
        self.assertEqual([e["reason"] for e in read_events(log_dir)], ["gate-error-db-adjacent"])
        # the same failure on a command that names no database permits, and writes nothing
        gate._events.reset()
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
        with mock.patch.object(gate, "command_refusal", side_effect=RuntimeError("boom")), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)), redirect_stderr(io.StringIO()):
            self.assertEqual(gate.main(), 0)
        self.assertEqual(len(read_events(log_dir)), 1)

    def run_entry_point(self, log_dir, patches=(), stdin="{}"):
        """The gate's own `__main__` block, with os._exit turned into an exception."""
        def fake_exit(code):
            raise Exit(code)

        err = io.StringIO()
        with mock.patch.dict(os.environ, {"HOOK_BLOCK_LOG_DIR": log_dir}), \
                mock.patch.object(os, "_exit", fake_exit), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin)), redirect_stderr(err):
            for patch in patches:
                patch.start()
            try:
                with self.assertRaises(Exit) as caught:
                    runpy.run_path(str(GATE_PATH), run_name="__main__")
            finally:
                mock.patch.stopall()
        return caught.exception.code, err.getvalue()

    def test_a_crash_is_a_refusal_with_an_event(self):
        with golden.tempdir() as log_dir:
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
            code, err = self.run_entry_point(
                log_dir, [mock.patch("json.load", side_effect=RuntimeError("boom"))], payload)
            self.assertEqual(code, 2)
            self.assertIn("the gate failed to run", err)
            self.assertEqual([e["reason"] for e in read_events(log_dir)], ["gate-crashed"])

    def test_a_gate_that_cannot_load_writes_its_event(self):
        with golden.tempdir() as log_dir:
            code, err = self.run_entry_point(
                log_dir, [mock.patch.dict(sys.modules, {"tool_call": None})])
            self.assertEqual(code, 2)
            self.assertIn("could not load", err)
            self.assertEqual([e["reason"] for e in read_events(log_dir)], ["gate-load-failed"])

    def test_a_silent_refusal_is_still_counted(self):
        gate, log_dir = self.in_process()
        gate._events.reset()
        with mock.patch.object(gate, "main", return_value=2):
            self.assertEqual(gate._main_recorded(), 2)
        self.assertEqual([e["reason"] for e in read_events(log_dir)], ["unclassified-refusal"])

    # -- the set of refusal sites equals the set of log calls -----------------------------------
    def tree(self):
        return ast.parse(GATE_PATH.read_text(encoding="utf-8"))

    def functions(self):
        return {n.name: n for n in ast.walk(self.tree()) if isinstance(n, ast.FunctionDef)}

    def test_no_refusal_reason_is_plain_text(self):
        for name in REASON_BUILDERS:
            node = self.functions()[name]
            for ret in (n for n in ast.walk(node) if isinstance(n, ast.Return) and n.value is not None):
                leaves, stack = [], [ret.value]
                while stack:
                    cur = stack.pop()
                    if isinstance(cur, ast.IfExp):
                        stack += [cur.body, cur.orelse]
                    elif isinstance(cur, ast.Tuple):
                        stack += cur.elts
                    else:
                        leaves.append(cur)
                for leaf in leaves:
                    ok = (isinstance(leaf, ast.Constant) and leaf.value is None) or isinstance(leaf, ast.Name) or (
                        isinstance(leaf, ast.Call) and isinstance(leaf.func, ast.Name) and leaf.func.id in PASS_UP)
                    self.assertTrue(ok, f"{name} line {ret.lineno}: a reason that is not built by why()/inner(): "
                                        f"{ast.unparse(leaf)[:70]}")

    def test_the_gate_writes_its_blocked_message_only_through_refuse(self):
        for name, node in self.functions().items():
            if name == "refuse":
                continue
            for call in ast.walk(node):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "write" and call.args):
                    self.assertNotIn("BLOCKED", ast.dump(call.args[0]), f"{name} writes BLOCKED itself")
        # no bare `return 2` anywhere in a function but refuse()
        for name, node in self.functions().items():
            if name == "refuse":
                continue
            for ret in (n for n in ast.walk(node) if isinstance(n, ast.Return)):
                self.assertFalse(isinstance(ret.value, ast.Constant) and ret.value.value == 2,
                                 f"{name} line {ret.lineno}: a bare `return 2`")

    def test_refuse_logs_before_it_writes(self):
        body = [ast.unparse(s) for s in self.functions()["refuse"].body
                if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
        self.assertTrue(body[0].startswith("_record("), body)
        # The write sits in a try: a broken stderr must not turn a refusal into a crash.
        self.assertTrue(body[1].startswith("try:\n    sys.stderr.write("), body)
        self.assertEqual(body[-1], "return 2")

    def test_every_reason_id_is_a_literal_and_every_literal_is_exercised(self):
        in_code = set()
        for call in ast.walk(self.tree()):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
                continue
            if call.func.id in ("why", "refuse", "_record") and call.args:
                first = call.args[0]
                if isinstance(first, ast.Name) and first.id == "reason_id":
                    continue  # a helper passing its own argument on
                if isinstance(first, ast.Call):  # block(getattr(reason, "rid", ...)) style
                    continue
                self.assertIsInstance(first, ast.Constant, f"line {call.lineno}: reason id not a constant")
                in_code.add(first.value)
        in_code |= {c.args[1].value for c in ast.walk(self.tree())
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                    and c.func.attr == "record" and len(c.args) == 2 and isinstance(c.args[1], ast.Constant)}
        exercised = {c[3] for c in cases.CASES if c[3]} | DIRECT_REASONS
        self.assertEqual(in_code, exercised)
        for reason in in_code:
            self.assertRegex(reason, r"^[a-z0-9-]{1,48}$")
        self.assertEqual(self.functions()["block"].body[-1].value.args[0].func.id, "getattr")


if __name__ == "__main__":
    unittest.main()
