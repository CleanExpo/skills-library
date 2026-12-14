"""B2 controls use synthetic native events; never launch a vendor executable."""
import copy
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import independent_review as legacy
import lane_registry
import b2_review as b2

BASE, HEAD, SESSION = "a" * 40, "b" * 40, "synthetic-session"


class B2Controls(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.log = self.root / "tests.txt"
        self.log.write_text("Synthetic deterministic test result: exit 0\n")
        self.evidence = {"base_sha": BASE, "head_sha": HEAD,
                         "tests": [{"argv": ["synthetic-test"], "exit_code": 0,
                                    "output": str(self.log),
                                    "sha256": hashlib.sha256(self.log.read_bytes()).hexdigest()}]}
        self.report = {"schema": 2, "implementation_agent": "codex",
                       "reviewer_agent": "claude", "reviewer_session_id": SESSION,
                       "base_sha": BASE, "head_sha": HEAD, "verdict": "PASS",
                       "blocking_findings": [], "mode": "verdict",
                       "reviewed_at": datetime.now(timezone.utc).isoformat(),
                       "coverage": {"reviewed": ["one.py"], "not_reviewed": []},
                       "checklist": [{"id": cid, "verdict": "PASS" if cid in legacy.DESK_CHECKLIST_ITEMS else "N/A",
                                      "evidence": "Read supplied exact-SHA file and test output",
                                      "reason": "Code supplies execution evidence; reviewer has no tools"}
                                     for cid in sorted(legacy.CHECKLIST_IDS)]}
        self.events = [
            {"type": "system", "subtype": "init", "session_id": SESSION,
             "tools": [], "mcp_servers": []},
            {"type": "assistant", "session_id": SESSION,
             "message": {"stop_reason": "end_turn", "content": [
                 {"type": "text", "text": "The quoted example says refused; this is prose."}]}},
            {"type": "result", "subtype": "success", "session_id": SESSION,
             "is_error": False, "permission_denials": [], "result": json.dumps(self.report)}]

    def admit(self, events=None, evidence=None, primary="codex", exit_code=0):
        return b2.admit("\n".join(json.dumps(e) for e in (self.events if events is None else events)),
                        exit_code, self.evidence if evidence is None else evidence,
                        BASE, HEAD, SESSION, primary, ["one.py"])

    def reject(self, reason, **kwargs):
        report, why = self.admit(**kwargs)
        self.assertIsNone(report, "B2 accepted forbidden " + reason)
        self.assertIn(reason, why)

    def test_valid_exact_sha_review_and_quoted_refusal_prose(self):
        report, why = self.admit()
        self.assertEqual(report, self.report, why)

    def test_commandless_reviewer_cannot_claim_mutation_execution(self):
        mutant = {"file": "one.py", "planted": "flip == to !=",
                  "test_command": "python3 -m pytest",
                  "exit_under_mutant": 1, "exit_restored": 0}
        for verdict, extra in [("PASS", {"mutants": [mutant]}),
                               ("N/A", {"mutants": [mutant]}),
                               ("N/A", {"mutants": []})]:
            with self.subTest(verdict=verdict, extra=extra):
                report = copy.deepcopy(self.report)
                item = next(e for e in report["checklist"] if e["id"] == "mutation-control")
                item.update({"verdict": verdict, **extra})
                events = copy.deepcopy(self.events)
                events[-1]["result"] = json.dumps(report)
                self.reject("commandless mutation", events=events)

    def test_actual_refusal_never_yields_verdict(self):
        self.events.insert(2, {"type": "system", "subtype": "permission_denied", "session_id": SESSION})
        self.reject("event")

    def test_terminal_denial_cannot_be_hidden_by_pass_text(self):
        self.events[-1]["permission_denials"] = [{"tool_name": "Bash"}]
        self.reject("denial")

    def test_missing_evidence(self):
        self.reject("evidence", evidence={})

    def test_wrong_sha(self):
        self.evidence["head_sha"] = "c" * 40
        self.reject("SHA")

    def test_same_vendor(self):
        self.report["implementation_agent"] = "claude"
        self.events[-1]["result"] = json.dumps(self.report)
        self.reject("vendor", primary="claude")

    def test_wrong_report_sha(self):
        self.report["head_sha"] = "c" * 40
        self.events[-1]["result"] = json.dumps(self.report)
        self.reject("SHA")

    def test_missing_or_changed_test_output(self):
        self.log.write_text("Changed bytes")
        self.reject("evidence")
        self.log.unlink()
        self.reject("evidence")

    def test_boolean_exit_and_failed_test_refused(self):
        for value in [True, 1]:
            evidence = copy.deepcopy(self.evidence)
            evidence["tests"][0]["exit_code"] = value
            self.reject("evidence", evidence=evidence)

    def test_incomplete_stream_and_failed_process(self):
        self.reject("completion", events=self.events[:-1])
        self.reject("process", exit_code=1)

    def test_wrong_session(self):
        self.events[1]["session_id"] = "other-session"
        self.reject("session")

    def test_tools_and_mcp_must_be_explicitly_empty(self):
        for key in ["tools", "mcp_servers"]:
            events = copy.deepcopy(self.events)
            events[0][key] = ["unexpected"]
            self.reject("init", events=events)
            del events[0][key]
            self.reject("init", events=events)

    def test_tool_attempt_or_model_refusal(self):
        self.events[1]["message"]["content"] = [{"type": "tool_use", "name": "Bash"}]
        self.reject("content")
        self.events[1]["message"]["content"] = [{"type": "text", "text": "text"}]
        self.events[1]["message"]["stop_reason"] = "refusal"
        self.reject("refusal")

    def test_unknown_event_or_trailing_record(self):
        self.reject("event", events=[*self.events[:-1], {"type": "unknown", "session_id": SESSION}, self.events[-1]])
        self.reject("completion", events=self.events + [copy.deepcopy(self.events[-1])])

    def test_duplicate_json_keys_refused(self):
        stream = "\n".join(json.dumps(e) for e in self.events)
        stream = stream.replace('"permission_denials": []', '"permission_denials": [1], "permission_denials": []')
        report, why = b2.admit(stream, 0, self.evidence, BASE, HEAD, SESSION, "codex", ["one.py"])
        self.assertIsNone(report, why)

    def test_captured_test_bytes_are_verified_again(self):
        original = Path.read_bytes
        reads = []
        def reading(path):
            if path == self.log:
                reads.append(path)
                if len(reads) == 2:
                    return b"altered after validation\n"
            return original(path)
        run_dir = self.root / "capture"
        run_dir.mkdir()
        with patch.object(b2, "_identity"), patch.object(b2, "_git", return_value=b"one.py\0"), \
             patch.object(b2.subprocess, "run", return_value=Mock(returncode=1)), \
             patch.object(Path, "read_bytes", reading):
            with self.assertRaisesRegex(ValueError, "captured.*evidence"):
                b2.prepare(self.root, run_dir, self.evidence, BASE, HEAD, "brief", SESSION)

    def test_cleanup_reaps_when_child_exits_between_probe_and_kill(self):
        proc = Mock(pid=123)
        with patch.object(b2.os, "killpg", side_effect=[None, ProcessLookupError]):
            self.assertFalse(b2.cleanup(proc))
        proc.communicate.assert_called_once_with(timeout=5)

    def test_cleanup_observes_already_exited_group(self):
        proc = Mock(pid=123)
        with patch.object(b2.os, "killpg", side_effect=ProcessLookupError):
            self.assertTrue(b2.cleanup(proc))
        proc.communicate.assert_called_once_with(timeout=5)

    def test_process_keeps_candidate_hooks_context(self):
        # Inspect the actual spawn arguments without invoking a vendor executable.
        proc = Mock(pid=123, returncode=0)
        output = self.root / "report.json"
        manifest = self.root / "evidence.json"
        manifest.write_text(json.dumps(self.evidence))
        def spawn(*args, **kwargs):
            self.assertEqual(kwargs["cwd"], self.root, "review must inherit candidate project hooks")
            self.assertTrue(kwargs["start_new_session"])
            (kwargs["stdout"]).write("\n".join(json.dumps(e) for e in self.events).encode())
            return proc
        with patch("shutil.which", return_value="synthetic-cli"), \
             patch.object(b2, "prepare", return_value=(["one.py"], "prompt")), \
             patch.object(b2, "_identity"), patch.object(b2.uuid, "uuid4", return_value=Mock(hex="fixture", __str__=Mock(return_value=SESSION))), \
             patch.object(b2.subprocess, "run", return_value=Mock(returncode=0, stdout='{"authMethod":"claude.ai"}')), \
             patch.object(b2.subprocess, "Popen", side_effect=spawn), \
             patch.object(b2.os, "killpg", side_effect=ProcessLookupError):
            ok, why = b2.run("brief", self.root, output, BASE, HEAD, manifest, "codex")
        self.assertTrue(ok, why)
        self.assertEqual(json.loads(output.read_text()), self.report)

    def fixture(self):
        repo = self.root / "candidate"
        repo.mkdir()
        def git(*args):
            return subprocess.run(["git", "-C", str(repo), *args], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git("init", "-q")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "B2 fixture")
        (repo / "one.py").write_bytes(b"old = 1\r\n")
        (repo / "deleted.py").write_text("complete old file\n")
        git("add", ".")
        git("commit", "-qm", "base")
        base = git("rev-parse", "HEAD")
        (repo / "one.py").write_bytes(b"new = 2\r\n")
        (repo / "deleted.py").unlink()
        git("add", ".")
        git("commit", "-qm", "head")
        return repo, base, git("rev-parse", "HEAD")

    def test_complete_committed_files_deletions_and_exact_test_bytes(self):
        repo, base, head = self.fixture()
        evidence = copy.deepcopy(self.evidence)
        evidence.update(base_sha=base, head_sha=head)
        capture = self.root / "capture"
        capture.mkdir()
        changed, prompt = b2.prepare(repo, capture, evidence, base, head, "brief", SESSION)
        self.assertEqual(sorted(changed), ["deleted.py", "one.py"])
        self.assertIn("no code fence", prompt)
        manifest = json.loads((capture / "inputs.json").read_text())
        sources = {(s["path"], s["revision"]): (capture / s["file"]).read_bytes()
                   for s in manifest["facts"]["sources"]}
        self.assertEqual(sources[("deleted.py", base)], b"complete old file\n")
        self.assertEqual(sources[("one.py", base)], b"old = 1\r\n")
        self.assertEqual(sources[("one.py", head)], b"new = 2\r\n")
        for item in manifest["files"]:
            data = (capture / item["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), item["sha256"])
            self.assertIn(json.dumps({"file": item["path"], "contents": data.decode("utf-8")}), prompt)

    def test_normal_entry_routes_b2_once_and_never_falls_back(self):
        repo, base, head = self.fixture()
        brief = self.root / "brief.md"
        brief.write_text("Review.\nFAILURE-PATH INVENTORY: not applicable - synthetic routing fixture\n")
        argv = ["independent_review.py", "--brief", str(brief), "--repo", str(repo),
                "--base", base, "--head", head, "--out", str(self.root / "result.json"),
                "--lane", "claude", "--b2-evidence", str(self.root / "manifest.json"),
                "--implementation-agent", "codex", "--skip-discovery", "synthetic routing fixture",
                "--skip-tests", "test fixture: the test step has its own suite (test_review_tests_first)"]
        fallback = Mock(side_effect=AssertionError("automatic fallback was called"))
        with patch.object(sys, "argv", argv), patch.object(legacy, "SCOPE_PATHS", []), \
             patch.object(legacy, "LANES", [("codex", fallback)]), \
             patch.object(b2, "run", return_value=(False, "synthetic no verdict")) as driver, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(legacy.main(), 2)
        driver.assert_called_once()
        fallback.assert_not_called()

    def test_normal_entry_requires_explicit_b2_configuration(self):
        with patch.object(sys, "argv", ["independent_review.py", "--lane", "claude"]), \
             patch.object(b2, "run") as driver, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                legacy.main()
        self.assertEqual(raised.exception.code, 2)
        driver.assert_not_called()

    def hook_progress_events(self, progress):
        start = {"type": "system", "subtype": "hook_started", "hook_id": "h1", "session_id": SESSION}
        done = {"type": "system", "subtype": "hook_response", "hook_id": "h1", "session_id": SESSION,
                "outcome": "success", "exit_code": 0, "stdout": "", "stderr": "", "output": ""}
        return [start, progress, done, *self.events]

    def progress(self):
        return {"type": "system", "subtype": "hook_progress", "hook_id": "h1", "session_id": SESSION,
                "stdout": "", "stderr": "", "output": ""}

    def test_hook_progress_refusal_never_yields_verdict(self):
        for field in ("stdout", "stderr", "output"):
            for payload in ({"decision": "block"}, {"continue": False},
                            {"hookSpecificOutput": {"permissionDecision": "deny"}},
                            {"hookSpecificOutput": {"permissionDecision": "ask"}}):
                with self.subTest(field=field, payload=payload):
                    progress = self.progress()
                    progress[field] = json.dumps(payload)
                    self.reject("hook", events=self.hook_progress_events(progress))

    def test_hook_progress_unreadable_output_never_yields_verdict(self):
        for field in ("stdout", "stderr", "output"):
            for value in (None, 7, "unstructured output", "[]"):
                with self.subTest(field=field, value=value):
                    progress = self.progress()
                    if value is None:
                        del progress[field]
                    else:
                        progress[field] = value
                    report, why = self.admit(events=self.hook_progress_events(progress))
                    self.assertIsNone(report, "B2 accepted unreadable hook progress")

    def test_inspected_safe_hook_progress_can_complete(self):
        progress = self.progress()
        progress["stdout"] = json.dumps({"continue": True})
        report, why = self.admit(events=self.hook_progress_events(progress))
        self.assertEqual(report, self.report, why)

    def test_hook_failure_or_missing_hook_completion(self):
        start = {"type": "system", "subtype": "hook_started", "hook_id": "h1", "session_id": SESSION}
        done = {"type": "system", "subtype": "hook_response", "hook_id": "h1", "session_id": SESSION,
                "outcome": "error", "exit_code": 2, "stdout": "", "stderr": "", "output": ""}
        self.reject("hook", events=[start, *self.events])
        self.reject("hook", events=[start, done, *self.events])
        done.update(outcome="success", exit_code=0)
        report, why = self.admit(events=[start, done, *self.events])
        self.assertIsNotNone(report, why)

    def test_missing_scope_or_checklist_refused(self):
        self.report["coverage"]["reviewed"] = []
        self.events[-1]["result"] = json.dumps(self.report)
        self.reject("coverage")

    def test_command_has_no_tools_and_no_personal_settings(self):
        argv = b2.command("synthetic-executable", SESSION)
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("--include-hook-events", argv)
        self.assertNotIn("Bash", argv)
        # Only the candidate's project settings load: the account's user and local
        # settings (and their hooks and plugins) never reach the reviewer (UNI-3950).
        self.assertEqual(argv.count("--setting-sources"), 1)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "project")
        # Candidate hooks are not switched off, and nothing bypasses permissions.
        for forbidden in ["--restricted", "--dangerously-skip-permissions", "--bare", "--safe-mode",
                          "--json-schema"]:
            self.assertNotIn(forbidden, argv)
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual(settings, {"disableClaudeAiConnectors": True})
        self.assertEqual(json.loads(argv[argv.index("--mcp-config") + 1]), {"mcpServers": {}})

    # --- UNI-3950: a real Claude Code stream, recorded 14/12/2026 -----------------
    # tests/fixtures/b2_real_stream_20261214.jsonl is that run with every hook record
    # and everything the user Stop hook caused removed (its feedback message, its
    # notification and the second turn it forced). Every other event is kept in order
    # with its exact type, subtype and fields; thinking text, the plugin log line and
    # init fields admission does not read are redacted for a public repository. The
    # result carries the reviewer's own first-turn text, which arrived in a fence.
    REAL = Path(__file__).resolve().parent / "fixtures" / "b2_real_stream_20261214.jsonl"
    REAL_BASE = "1e4874d59a9c00a93365258ac00fe4510482248b"
    REAL_HEAD = "f3c900b37ed8e9f36db4909bcc711c81dfbb86d2"
    REAL_CHANGED = ["scripts/test-manifest.txt", "skills/pr-release-gate/scripts/independent_review.py",
                    "skills/pr-release-gate/tests/test_review_no_report.py", "skills/shared-knowledge/SKILL.md",
                    "skills/shared-knowledge/scripts/sot_hook.py", "skills/shared-knowledge/tests/test_sot.py"]
    FENCE_OPEN, FENCE_CLOSE = "```json\n", "\n```"

    def real_events(self):
        return [json.loads(line) for line in self.REAL.read_text().splitlines()]

    def admit_real(self, events):
        evidence = copy.deepcopy(self.evidence)
        evidence.update(base_sha=self.REAL_BASE, head_sha=self.REAL_HEAD)
        session = events[0]["session_id"]
        stream = "\n".join(json.dumps(e) for e in events)
        # Freshness has its own controls; this replay is older than the review window.
        with patch.object(legacy, "_reviewed_at_problem", return_value="") as fresh:
            report, why = b2.admit(stream, 0, evidence, self.REAL_BASE, self.REAL_HEAD,
                                   session, "codex", self.REAL_CHANGED)
        return report, why, fresh

    def unfenced(self, events):
        events = copy.deepcopy(events)
        text = events[-2]["result"] if events[-1]["type"] != "result" else events[-1]["result"]
        self.assertTrue(text.startswith(self.FENCE_OPEN) and text.endswith(self.FENCE_CLOSE))
        bare = text[len(self.FENCE_OPEN):-len(self.FENCE_CLOSE)]
        for event in events:
            if event["type"] == "result":
                event["result"] = bare
        return events

    def test_real_stream_without_personal_hooks_is_admitted(self):
        events = self.unfenced(self.real_events())
        kinds = {(e["type"], e.get("subtype")) for e in events}
        for kind in [("system", "thinking_tokens"), ("system", "ui_log"),
                     ("system", "ui_invalidate"), ("rate_limit_event", None)]:
            self.assertIn(kind, kinds, "fixture lost a real informational event")
        self.assertNotEqual(events[-1]["type"], "result", "fixture lost the trailing ui_invalidate")
        report, why, fresh = self.admit_real(events)
        self.assertIsNotNone(report, why)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["head_sha"], self.REAL_HEAD)
        fresh.assert_called_once()

    def test_real_notification_event_is_informational_unless_it_reports_an_error(self):
        events = self.unfenced(self.real_events())
        note = {"type": "system", "subtype": "notification", "key": "turn-complete", "text": "done",
                "priority": "low", "session_id": events[0]["session_id"], "uuid": "n1",
                "written_at": "2026-12-14T08:05:45.176Z"}
        report, why, _ = self.admit_real([*events[:3], note, *events[3:]])
        self.assertIsNotNone(report, why)
        note["key"] = "stop-hook-error"  # line 86 of the real stream
        report, why, _ = self.admit_real([*events[:3], note, *events[3:]])
        self.assertIsNone(report, "B2 admitted a notification that reports a hook error")
        self.assertIn("error", why)

    def test_real_fenced_result_is_still_refused(self):
        report, why, _ = self.admit_real(self.real_events())
        self.assertIsNone(report, "B2 parsed a fenced report")
        self.assertIn("unreadable", why)

    def test_prose_result_is_still_refused(self):
        events = self.unfenced(self.real_events())
        for event in events:
            if event["type"] == "result":
                event["result"] = "Here is the report again.\n\n" + event["result"]
        report, why, _ = self.admit_real(events)
        self.assertIsNone(report, "B2 parsed a report wrapped in prose")

    def test_unknown_event_types_are_still_refused(self):
        events = self.unfenced(self.real_events())
        session = events[0]["session_id"]
        for unknown in [{"type": "system", "subtype": "future_record", "session_id": session},
                        {"type": "system", "session_id": session},
                        {"type": "rate_limit_event", "subtype": "x", "session_id": session},
                        {"type": "user", "session_id": session,
                         "message": {"role": "user", "content": [{"type": "text", "text": "Stop hook feedback"}]}}]:
            with self.subTest(unknown=unknown):
                report, why, _ = self.admit_real([*events[:2], unknown, *events[2:]])
                self.assertIsNone(report, "B2 admitted an unknown event")
                self.assertIn("unknown", why)

    def test_informational_event_with_an_extra_field_is_refused(self):
        events = self.unfenced(self.real_events())
        for index, event in enumerate(events):
            if (event["type"], event.get("subtype")) in b2.INFORMATIONAL_EVENTS:
                for extra in ({"decision": "block"}, {"tool_use": {"name": "Bash"}}):
                    with self.subTest(index=index, extra=extra):
                        changed = copy.deepcopy(events)
                        changed[index].update(extra)
                        report, why, _ = self.admit_real(changed)
                        self.assertIsNone(report, "B2 admitted an informational event carrying " + str(extra))
                        self.assertIn("unknown fields", why)

    def test_informational_event_from_another_session_is_refused(self):
        events = self.unfenced(self.real_events())
        index = next(i for i, e in enumerate(events) if e.get("subtype") == "thinking_tokens")
        events[index]["session_id"] = "other-session"
        report, why, _ = self.admit_real(events)
        self.assertIsNone(report)
        self.assertIn("session", why)

    def test_real_hook_outputs_are_still_refused(self):
        # Lines 14 and 83 of the real stream: plain-text SessionStart output and a
        # Stop hook "block". Either one, from any hook that does run, is no verdict.
        events = self.unfenced(self.real_events())
        session = events[0]["session_id"]
        for stdout in ["TRD session gate: plain text, not JSON\n",
                       json.dumps({"decision": "block", "reason": "Claim verifier (05)"})]:
            with self.subTest(stdout=stdout[:30]):
                start = {"type": "system", "subtype": "hook_started", "hook_id": "h1", "session_id": session}
                done = {"type": "system", "subtype": "hook_response", "hook_id": "h1", "session_id": session,
                        "outcome": "success", "exit_code": 0, "stdout": stdout, "stderr": "", "output": stdout}
                report, why, _ = self.admit_real([start, done, *events])
                self.assertIsNone(report, "B2 admitted a hook refusal or unreadable hook output")

    def test_lane_is_registered_subscription_only_and_explicit(self):
        row = lane_registry.lane("claude")
        self.assertIsNotNone(row, "B2 Claude lane not registered")
        self.assertEqual(row["cost_class"], "owned_subscription")
        self.assertFalse(lane_registry.uses_api_key(row))
        self.assertNotIn("claude", [name for name, fn in legacy.LANES], "B2 must not enter old shell/default chain")


if __name__ == "__main__":
    unittest.main(verbosity=2)
