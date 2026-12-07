"""Every release-gate hook refusal writes one block event of fixed constants, and nothing else changes.

Founder approval 06/12/2026: every hook block is logged with a rule name, so a weekly report can
tell real blocks from wrong ones. The hook writes the event itself (hooks/lib/hook_block_events.py);
nothing is inferred from a transcript.

What is proved here:
  * each refusal path writes exactly one event with its own reason id; an allowed command writes none;
  * the decision is byte-identical to the gate before events existed (fixtures/block_events_golden.json,
    made from origin/main 6db55a1e), with logging on and with the log folder unwritable;
  * no text from the command reaches the log;
  * the set of refusal sites equals the set of log calls: every refusal goes through refuse(), the
    reason ids in the code are exactly the ids exercised below, and a refusal that somehow wrote no
    event is still counted by the catch-all.
"""
from __future__ import annotations

import ast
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
import pr_gate_block_event_cases as cases  # noqa: E402

# A key-SHAPED marker (letters, digits, underscore), assembled at run time so no
# key-shaped literal is committed (UNI-3814). FAKE0000 is the distinct piece the
# tests look for in the log.
FAKE_LIVE_KEY = "sk" + "_live_" + "FAKE" + "0" * 20

GATE_PATH = HERE.parent / "scripts" / "pr_release_gate.py"
golden = cases.golden
GOLDEN = golden.load_golden(HERE / "fixtures" / "block_events_golden.json")
HOOK = "pr-release-gate"

# Reason ids that have no subprocess case: they need a fake WSL, a fake publication, a crash or a
# silent refusal. Each has its own test below.
DIRECT_REASONS = {"wsl-delegate-unrunnable", "wsl-delegate-refused", "receipt-publish-refused",
                  "gate-crashed", "unclassified-refusal",
                  # the ssh hand-off (main #366): a fake ssh runner or a patched host list
                  "ssh-gate-unavailable", "ssh-gate-refused", "ssh-gate-no-allow",
                  "ssh-release-unparsed", "ssh-release-served-shell", "ssh-pr-create"}

# Functions that write the gate's BLOCKED message. HOOK_MODE ones must do it only through refuse();
# the others are the gate's command-line actions, which are not hook refusals.
HOOK_MODE = {"wsl_delegated_hook", "ssh_delegated_hook", "agent_forbidden_refusal", "non_draft_create_refusal",
             "_release_is_plain", "_hook", "_hook_command", "update_branch_hook", "hook",
             "_hook_recorded", "refuse"}
REFUSING_HELPERS = {"_release_is_plain", "agent_forbidden_refusal", "non_draft_create_refusal"}


def read_events(directory: str) -> list[dict]:
    out = []
    for path in sorted(Path(directory).glob("*.jsonl")):
        out += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return out


def load_gate():
    spec = importlib.util.spec_from_file_location("pr_release_gate_under_test", GATE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HookBlockEvents(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = cases.Fixture()
        cls.gate = str(GATE_PATH)

    @classmethod
    def tearDownClass(cls):
        cls.fixture.close()

    def run_logged(self, case, log_dir):
        return self.fixture.run(self.gate, case, log_dir)

    # -- one event per refusal, none for an allowed command, decision unchanged -----------------
    def test_every_path_writes_one_event_and_keeps_its_decision(self):
        for case in cases.CASES:
            name, _kind, _value, reason, exact = case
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
                    self.assertIn("PR release gate BLOCKED: ", stderr)
                if exact:
                    self.assertEqual({"code": code, "stderr": stderr}, GOLDEN[name], name)

    def test_unwritable_log_dir_changes_no_decision(self):
        with golden.tempdir() as tmp:
            blocker = Path(tmp) / "a-file"
            blocker.write_text("x")
            unwritable = str(blocker / "sub")  # a folder under a regular file cannot be made
            for case in cases.CASES:
                name, exact = case[0], case[4]
                with self.subTest(case=name):
                    with golden.tempdir() as good:
                        want = self.run_logged(case, good)
                    got = self.run_logged(case, unwritable)
                    self.assertEqual(got, want, name)
                    if exact:
                        self.assertEqual({"code": got[0], "stderr": got[1]}, GOLDEN[name], name)

    # -- nothing from the command reaches the log ------------------------------------------------
    def test_command_text_never_reaches_the_log(self):
        secret = FAKE_LIVE_KEY
        for name in ("no-verify", "force-push", "pr-merge", "pr-create-not-draft", "git-dir",
                     "multiline", "pr-nonliteral", "wsl-bad-flag", "git-alias"):
            case = next(c for c in cases.CASES if c[0] == name)
            tainted = (case[0], case[1], case[2] + " " + secret, case[3], False)
            with self.subTest(case=name), golden.tempdir() as log_dir:
                code, _ = self.run_logged(tainted, log_dir)
                self.assertEqual(code, 2)
                raw = b"".join(p.read_bytes() for p in Path(log_dir).iterdir())
                self.assertTrue(raw)
                self.assertNotIn(secret.encode(), raw)
                self.assertNotIn(b"sk_live", raw)
                self.assertNotIn(str(self.fixture.repo).encode(), raw)
                self.assertLess(len(raw), 512 * len(raw.splitlines()))

    # -- the paths that need a stand-in ----------------------------------------------------------
    def in_process(self):
        gate = load_gate()
        log_dir = golden.tempdir()
        patch = mock.patch.dict(os.environ, {"HOOK_BLOCK_LOG_DIR": log_dir.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(log_dir.cleanup)
        return gate, log_dir.name

    def test_wsl_hand_off_failures_each_write_their_event(self):
        gate, log_dir = self.in_process()

        def cannot_run(*_a, **_k):
            raise OSError("no wsl")

        class Refused:
            returncode, stdout, stderr = 1, "", ""

        with redirect_stderr(io.StringIO()):
            self.assertEqual(gate.wsl_delegated_hook(None, None, ["git", "status"], runner=cannot_run), 2)
            self.assertEqual(
                gate.wsl_delegated_hook(None, None, ["git", "status"], runner=lambda *a, **k: Refused()), 2)
        self.assertEqual([e["reason"] for e in read_events(log_dir)],
                         ["wsl-delegate-unrunnable", "wsl-delegate-refused"])

    def test_ssh_hand_off_refusals_each_write_their_event(self):
        gate, log_dir = self.in_process()
        inner = 'git -C "/tmp/a b/pr-1" push origin fix/x'

        def cannot_run(*_a, **_k):
            raise OSError("no ssh")

        def answers(code, stdout):
            return lambda *_a, **_k: type("P", (), {"returncode": code, "stdout": stdout, "stderr": ""})()

        with redirect_stderr(io.StringIO()), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(gate.ssh_delegated_hook("mini", inner, runner=cannot_run), 2)
            self.assertEqual(gate.ssh_delegated_hook("mini", inner, runner=answers(2, "")), 2)
            self.assertEqual(gate.ssh_delegated_hook("mini", inner, runner=answers(0, "no line\n")), 2)
            with mock.patch.object(gate, "remote_gate_hosts", return_value={"mini"}), \
                    mock.patch.object(gate, "ssh_delegated_hook", return_value=0) as delegated:
                self.assertEqual(gate._hook_command(f"ssh other '{inner}'", "Bash", None), 2)
                self.assertEqual(gate._hook_command(f"ssh mini '{inner}'", "mcp__desktop__start_process", None), 2)
                self.assertEqual(gate._hook_command("ssh mini 'gh pr create --draft'", "Bash", None), 2)
                delegated.assert_not_called()
        self.assertEqual([e["reason"] for e in read_events(log_dir)],
                         ["ssh-gate-unavailable", "ssh-gate-refused", "ssh-gate-no-allow",
                          "ssh-release-unparsed", "ssh-release-served-shell", "ssh-pr-create"])

    def test_publication_refusal_writes_its_event(self):
        gate, log_dir = self.in_process()
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        command = "gh pr create --draft"
        with mock.patch.object(gate, "release_targets", return_value=[str(self.fixture.repo)]), \
                mock.patch.object(gate, "verify_receipt", return_value=0), \
                mock.patch.object(gate, "publish_if_required", return_value=1), \
                redirect_stderr(io.StringIO()):
            code = gate._hook_command(command, "Bash", str(self.fixture.repo))
        self.assertEqual(code, 1)
        self.assertEqual([e["reason"] for e in read_events(log_dir)], ["receipt-publish-refused"])

    def test_a_silent_refusal_is_still_counted(self):
        gate, log_dir = self.in_process()
        gate._block_events().reset()
        with mock.patch.object(gate, "_hook", return_value=2):
            self.assertEqual(gate._hook_recorded(), 2)
        self.assertEqual([e["reason"] for e in read_events(log_dir)], ["unclassified-refusal"])

    def test_a_recorded_refusal_is_not_counted_twice(self):
        gate, log_dir = self.in_process()
        gate._block_events().reset()
        with mock.patch.object(gate, "_hook", side_effect=lambda: gate.refuse("multiline-git", "x")), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(gate._hook_recorded(), 2)
        self.assertEqual([e["reason"] for e in read_events(log_dir)], ["multiline-git"])

    def test_a_crash_of_the_hook_is_a_refusal_with_an_event(self):
        with golden.tempdir() as log_dir:
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
            err = io.StringIO()
            def exit_here(code):  # hook mode ends with os._exit; catch it in this process
                raise SystemExit(code)
            with mock.patch.dict(os.environ, {"HOOK_BLOCK_LOG_DIR": log_dir}), \
                    mock.patch.dict(sys.modules, {"tool_call": None}), \
                    mock.patch.object(sys, "argv", [str(GATE_PATH), "hook"]), \
                    mock.patch.object(sys, "stdin", io.StringIO(payload)), \
                    mock.patch.object(os, "_exit", side_effect=exit_here), \
                    redirect_stderr(err), self.assertRaises(SystemExit) as caught:
                runpy.run_path(str(GATE_PATH), run_name="__main__")
            self.assertEqual(caught.exception.code, 2)
            self.assertIn("PR release gate BLOCKED:", err.getvalue())
            self.assertEqual([e["reason"] for e in read_events(log_dir)], ["gate-crashed"])

    def test_a_refusal_with_a_broken_stderr_still_exits_2(self):
        """Review of a97c929c (P1, also on main 00a54fac): with stderr broken, writing the refusal
        raised and the shutdown flush turned exit 2 into 120. Claude Code treats only 2 as a
        block, so the refused call could proceed. Runs the real gate as its own process."""
        import subprocess
        with golden.tempdir() as log_dir:
            read_end, write_end = os.pipe()
            os.close(read_end)  # nobody reads: every write to the gate's stderr fails
            try:
                env = dict(os.environ, HOOK_BLOCK_LOG_DIR=log_dir)
                done = subprocess.run([sys.executable, str(GATE_PATH), "hook"], input=b"not json",
                                      stdout=subprocess.DEVNULL, stderr=write_end, env=env,
                                      timeout=120)
            finally:
                os.close(write_end)
            self.assertEqual(done.returncode, 2)
            self.assertEqual([e["reason"] for e in read_events(log_dir)], ["malformed-payload"])

    # -- the set of refusal sites equals the set of log calls -----------------------------------
    def tree(self):
        return ast.parse(GATE_PATH.read_text(encoding="utf-8"))

    def functions(self):
        return {n.name: n for n in ast.walk(self.tree()) if isinstance(n, ast.FunctionDef)}

    @staticmethod
    def writes_blocked(node: ast.AST) -> list[ast.Call]:
        found = []
        for call in ast.walk(node):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "write" and call.args
                    and "BLOCKED" in ast.dump(call.args[0])):
                found.append(call)
        return found

    def test_hook_mode_writes_its_blocked_message_only_through_refuse(self):
        for name, node in self.functions().items():
            if name in HOOK_MODE and name != "refuse":
                self.assertEqual(self.writes_blocked(node), [], f"{name} writes BLOCKED itself")

    def test_refuse_logs_before_it_writes_and_is_the_only_hook_mode_writer(self):
        body = self.functions()["refuse"].body
        stmts = [ast.unparse(s) for s in body
                 if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
        self.assertTrue(stmts[0].startswith("record_block("), stmts)
        # The write sits in a try (a broken stderr must not crash a refusal), right after the log.
        self.assertIn("PR release gate BLOCKED", stmts[1])
        self.assertEqual(stmts[-1], "return 2")

    def test_every_literal_return_2_in_hook_mode_follows_a_logging_refusal(self):
        for name, node in self.functions().items():
            if name not in HOOK_MODE or name == "refuse":
                continue
            parents = {child: parent for parent in ast.walk(node) for child in ast.iter_child_nodes(parent)}
            for ret in (n for n in ast.walk(node) if isinstance(n, ast.Return)):
                if not (isinstance(ret.value, ast.Constant) and ret.value.value == 2):
                    continue
                up, ok = ret, False
                while up in parents:
                    up = parents[up]
                    if isinstance(up, (ast.If, ast.IfExp)) and any(
                            isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                            and c.func.id in REFUSING_HELPERS for c in ast.walk(up.test)):
                        ok = True
                        break
                self.assertTrue(ok, f"{name} line {ret.lineno}: a bare `return 2` with no logging refusal")

    def test_the_refusing_helpers_call_refuse(self):
        for name in REFUSING_HELPERS:
            calls = {c.func.id for c in ast.walk(self.functions()[name])
                     if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
            self.assertIn("refuse", calls, name)

    def test_blocked_messages_outside_hook_mode_are_the_known_command_line_actions(self):
        writers = {n for n, node in self.functions().items()
                   if n not in HOOK_MODE and self.writes_blocked(node)}
        # The gate's command-line actions, not hook refusals. A new writer has to be added here
        # on purpose, with a reason it is not a hook refusal (or routed through refuse()).
        # _hook_entry is hook mode's crash exit (the code that used to sit loose under
        # `if __name__ == "__main__"`): it writes BLOCKED only after recording gate-crashed.
        self.assertEqual(writers, {"resign_after_update", "take_main", "pr_create", "publish", "attest",
                                   "_hook_entry"})
        entry = ast.unparse(self.functions()["_hook_entry"])
        self.assertLess(entry.index('record_block("gate-crashed")'.replace('"', "'")),
                        entry.index("PR release gate BLOCKED"))

    def test_reason_ids_in_the_code_are_literals_and_all_exercised(self):
        in_code = set()
        for call in ast.walk(self.tree()):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                    and call.func.id in ("refuse", "record_block")):
                first = call.args[0]
                if isinstance(first, ast.Name) and first.id == "reason_id":
                    continue  # refuse() passing its own argument on to record_block()
                self.assertIsInstance(first, ast.Constant, f"line {call.lineno}: reason id not a constant")
                in_code.add(first.value)
        exercised = {c[3] for c in cases.CASES if c[3]} | DIRECT_REASONS
        self.assertEqual(in_code, exercised)
        for reason in in_code:
            self.assertRegex(reason, r"^[a-z0-9-]{1,48}$")


if __name__ == "__main__":
    unittest.main()
