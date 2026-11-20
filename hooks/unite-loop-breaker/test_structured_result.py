"""post-bash decides "failed" from the harness's structured result, never from words in output.

A read-only probe that `tail`s a progress log full of historic FAIL / 403 lines was banked as a
failed command (305 parked records on the PC, 20/11/2026). The words belong to an earlier run;
this run's own result is the event name (PostToolUse = the command returned; PostToolUseFailure
= it did not, with `error` holding "Exit code N" plus the output), an explicit exit code or
interrupted flag in tool_response, and, for a test runner only, the runner's own summary line.

Every case runs guard.py as a process with HOME and CLAUDE_PLUGIN_DATA in a temporary folder, so
no real ledger is read or written. UNITE_GUARD_PY selects another guard.py (positive_control.py).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = Path(os.environ.get("UNITE_GUARD_PY") or HERE / "plugin" / "scripts" / "guard.py")
LEDGER = "unite-loop-ledger.json"
CWD = "/work/repo"
HISTORY = ("2026-11-01 FAIL gh api repos/x/y -> HTTP 403\n"
           "2026-11-02 error: 401 Unauthorized\nchecks have failed\n")


class StructuredResultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.folder = self.home / ".claude" / "plugins" / "data" / "unite-loop-breaker-unite-group"
        self.folder.mkdir(parents=True)
        (self.folder / LEDGER).write_text(json.dumps(
            {"attempts": {}, "hypotheses": [], "sessions": {}, "seq": 0}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    # -- helpers ---------------------------------------------------------------------------
    def feed(self, raw: str):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PLUGIN_DATA"}
        env["HOME"] = env["USERPROFILE"] = str(self.home)
        env["CLAUDE_PLUGIN_DATA"] = str(self.folder)
        return subprocess.run([sys.executable, str(GUARD), "post-bash"], input=raw, env=env,
                              capture_output=True, text=True, timeout=60)

    def post(self, cmd, event="PostToolUse", **fields):
        payload = {"hook_event_name": event, "session_id": "s", "cwd": CWD, "tool_name": "Bash",
                   "tool_input": {"command": cmd}}
        payload.update(fields)
        return self.feed(json.dumps(payload))

    def ok(self, stdout="", **extra):
        resp = {"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False}
        resp.update(extra)
        return {"tool_response": resp}

    def attempts(self):
        return json.loads((self.folder / LEDGER).read_text(encoding="utf-8"))["attempts"]

    def open_failures(self):
        return [r for r in self.attempts().values() if r.get("fails", 0) >= 1 and not r.get("resolved")]

    # -- the eight planted cases -----------------------------------------------------------
    def test_1_exit_zero_with_historic_fail_text_is_not_a_failure(self):
        self.post("git show HEAD:ra-overnight/progress.log | tail -40", **self.ok(HISTORY))
        self.assertEqual(self.open_failures(), [], "words in an old log are not this run's result")

    def test_2_limit_a_missing_receipt_marker_is_invisible_to_a_generic_classifier(self):
        # The hook cannot know which receipt a command was meant to print. Exit 0 with no marker
        # is recorded as a pass; a check for a named receipt belongs in dod_gate.py (TaskCompleted),
        # which is given the task's own words. This pins the limit so nobody mistakes it for cover.
        self.post("gh pr checks 123", **self.ok("no receipt marker here\n"))
        self.assertEqual(self.open_failures(), [])

    def test_3_nonzero_exit_with_empty_output_is_a_failure(self):
        self.post("git push origin main", event="PostToolUseFailure", error="")
        self.assertEqual(len(self.open_failures()), 1)

    def test_3b_an_explicit_nonzero_exit_code_in_the_response_is_a_failure(self):
        self.post("git push origin main", **self.ok("", exit_code=1))
        self.assertEqual(len(self.open_failures()), 1)

    def test_3c_an_interrupted_command_is_a_failure(self):
        self.post("git push origin main", **self.ok("", interrupted=True))
        self.assertEqual(len(self.open_failures()), 1)

    def test_4_exit_zero_with_a_runner_summary_of_failures_is_a_failure(self):
        # `|| true` or a pipe made the exit code 0. The runner's own summary line still says
        # failures, and the command is a test runner, so the structured summary decides.
        self.post("npm test 2>&1 | tail -20 || true", **self.ok(
            " Test Files  1 failed | 4 passed (5)\n      Tests  3 failed | 40 passed (43)\n"))
        recs = self.open_failures()
        self.assertEqual([r["cls"] for r in recs], ["test-fail"])

    def test_4b_the_same_summary_quoted_by_a_non_runner_command_is_not_a_failure(self):
        self.post("git show HEAD:CHANGELOG.md", **self.ok("      Tests  3 failed | 40 passed (43)\n"))
        self.assertEqual(self.open_failures(), [])

    def test_4c_a_runner_summary_with_zero_failures_is_a_pass(self):
        self.post("npm test", **self.ok("      Tests  0 failed | 43 passed (43)\n"))
        self.assertEqual(self.open_failures(), [])

    def test_5_a_pass_after_a_failure_is_recorded_and_history_is_kept(self):
        cmd = "git push origin main"
        self.post(cmd, event="PostToolUseFailure", error="Exit code 1\nerror: failed to push some refs")
        self.post(cmd, **self.ok("To origin\n   abc..def  main\n" + HISTORY))
        self.assertEqual(self.open_failures(), [], "the current run passed")
        rec = next(iter(self.attempts().values()))
        self.assertTrue(rec["resolved"])
        self.assertEqual(rec["fails"], 1, "the earlier failure stays on the record")
        self.assertTrue(rec["errors"])

    def test_6_a_failed_command_that_quotes_an_old_pass_line_stays_failed(self):
        self.post("gh pr checks 123", event="PostToolUseFailure",
                  error="Exit code 1\nearlier run: all checks passed\nPASS ci / build\nsome checks were not successful")
        recs = self.open_failures()
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["cls"], "ci-red")

    def test_7_truncated_hook_input_fails_closed(self):
        self.feed('{"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_in')
        self.assertEqual(len(self.open_failures()), 1, "an unreadable result is not a pass")

    def test_7b_a_success_event_with_no_structured_response_fails_closed(self):
        self.post("git status")  # PostToolUse but no tool_response at all
        self.assertEqual(len(self.open_failures()), 1)

    def test_8_a_real_403_from_a_failed_current_call_is_an_auth_failure(self):
        self.post("gh api repos/CleanExpo/x/actions/runs", event="PostToolUseFailure",
                  error="Exit code 1\ngh: HTTP 403: Resource not accessible by integration")
        recs = self.open_failures()
        self.assertEqual([r["cls"] for r in recs], ["auth"])


if __name__ == "__main__":
    unittest.main()
