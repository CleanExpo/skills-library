"""Explicit, file-fed B2 lane. Native controls remain required before release use.

No report file supplied by the model/builder is trusted as a run observation.
The driver owns capture, process exit, input hashes and event admission. Unit
fixtures prove these predicates only, never the native producer's completeness.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import uuid


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _constant(name):
    raise ValueError("non-standard JSON constant " + name)


def _float(text):
    value = float(text)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("JSON number out of range: " + text)  # e.g. 1e400
    return value


def _json(text):
    # The one decoder for events, hook output and reports. Strict JSON only:
    # NaN, Infinity and numbers that overflow to infinity are refused, not decoded.
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_float)


def evidence_problem(evidence, base, head):
    if not isinstance(evidence, dict) or not evidence.get("tests"):
        return "missing deterministic evidence"
    if evidence.get("base_sha") != base or evidence.get("head_sha") != head:
        return "evidence SHA mismatch"
    try:
        for item in evidence["tests"]:
            if (type(item.get("exit_code")) is not int or item["exit_code"] != 0
                    or not isinstance(item.get("argv"), list) or not item["argv"]
                    or not all(isinstance(v, str) and v for v in item["argv"])):
                return "invalid deterministic evidence command/exit"
            data = Path(item["output"]).read_bytes()
            if not data or hashlib.sha256(data).hexdigest() != item.get("sha256"):
                return "changed/empty deterministic evidence"
    except (KeyError, TypeError, AttributeError, OSError):
        return "unreadable deterministic evidence"
    return None


# ---------------------------------------------------------------------------
# Native record schemas (UNI-3950, design change after verdict round 1).
#
# Every record admission reads is checked against one allow-list schema: each
# field is named, each value has a predicate, the fields admission relies on are
# required, and nested records are checked the same way down to the bottom. A
# field the schema does not name, a value of the wrong type (False for 0, "false"
# for false, a missing field read through a default) or a record type that is not
# listed is no verdict. The field sets are the ones the installed CLI wrote in
# real runs on Claude Code 2.1.346, 14/12/2026; fields marked _any are named
# telemetry (usage, timings, inventories) whose content decides nothing. A CLI
# release that adds a field makes B2 refuse until the field is added here with a
# test: fail closed, never "accept what we do not know".
# ---------------------------------------------------------------------------

def _is_str(value):
    return isinstance(value, str)


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _is_count(value):
    return type(value) is int and value >= 0


def _is_number(value):
    return type(value) in (int, float)


def _is_bool(value):
    return type(value) is bool


def _is_none(value):
    return value is None


def _any(value):
    return True  # named telemetry; the strict decoder already refused non-finite numbers


def _eq(*allowed):
    """Exact values with exact types: _eq(0) refuses False, _eq(True) refuses 1 and "true"."""
    return lambda value: any(type(value) is type(a) and value == a for a in allowed)


def _empty_list(value):
    return type(value) is list and value == []


def _record_problem(record, fields, required):
    """The one schema check: known fields, typed values, required fields present."""
    if not isinstance(record, dict):
        return "not an object"
    unknown = set(record) - set(fields)
    if unknown:
        return "unknown fields " + ",".join(sorted(map(str, unknown)))
    missing = set(required) - set(record)
    if missing:
        return "missing " + ",".join(sorted(missing))
    for name, value in record.items():
        if not fields[name](value):
            return "bad value for " + name
    return None


def _schema(fields, required):
    return lambda value: _record_problem(value, fields, required) is None


_RATE_OK = _eq("allowed", "allowed_warning")
_WINDOW = _schema({"status": _RATE_OK, "utilization": _is_number, "resetsAt": _is_count,
                   "surpassedThreshold": _is_number}, {"status"})
_RATE_INFO = _schema({
    "status": _RATE_OK, "resetsAt": _is_count, "rateLimitType": _is_str, "utilization": _is_number,
    "overageStatus": _is_str, "overageDisabledReason": _is_str,
    # Subscription only: a run that is spending paid extra usage is no verdict.
    "isUsingOverage": _eq(False), "surpassedThreshold": _is_number,
    "unifiedWindows": lambda v: isinstance(v, dict) and all(_is_str(k) and _WINDOW(w) for k, w in v.items()),
    "overageEnabled": _is_bool}, {"status", "isUsingOverage"})

_ID = {"session_id": _is_str, "uuid": _is_str, "written_at": _is_str}

# Content-free records the CLI writes into the stream. Admitted and then set aside,
# so "the result is the last event" reads the remaining events only (the CLI writes
# a ui_invalidate after the result). Notifications are not here: the only one ever
# observed reported a hook error.
INFORMATIONAL_EVENTS = {
    ("system", "thinking_tokens"): (
        {**_ID, "type": _eq("system"), "subtype": _eq("thinking_tokens"),
         "estimated_tokens": _is_count, "estimated_tokens_delta": _is_count},
        {"type", "subtype", "session_id", "uuid", "estimated_tokens", "estimated_tokens_delta"}),
    ("system", "ui_log"): (
        {**_ID, "type": _eq("system"), "subtype": _eq("ui_log"), "plugin": _is_str, "text": _is_str},
        {"type", "subtype", "session_id", "uuid", "plugin", "text"}),
    ("system", "ui_invalidate"): (
        {**_ID, "type": _eq("system"), "subtype": _eq("ui_invalidate"), "event": _eq("ui.render"),
         "prompts_screened": _is_bool},
        {"type", "subtype", "session_id", "uuid", "event", "prompts_screened"}),
    ("rate_limit_event", None): (
        {**_ID, "type": _eq("rate_limit_event"), "rate_limit_info": _RATE_INFO},
        {"type", "session_id", "uuid", "rate_limit_info"}),
}

# Modes observed on a real B2 run ("default" with project settings only, "auto"
# under the account's own settings). bypassPermissions, any other mode, or none,
# is no verdict.
SAFE_PERMISSION_MODES = ("default", "auto", "plan")

_HOOK = {**_ID, "type": _eq("system"), "hook_id": _is_text, "hook_name": _is_str, "hook_event": _is_str}
_HOOK_STREAMS = {"stdout": _is_str, "stderr": _is_str, "output": _is_str}
_HOOK_DECISION = _schema({"behavior": _eq("allow")}, {"behavior"})
# A hook's JSON answer is admitted only as an explicit approval: no block, no stop,
# no deny/ask, no unknown key, at progress and completion alike.
HOOK_OUTPUT = ({"continue": _eq(True), "suppressOutput": _is_bool, "systemMessage": _is_str,
                "decision": _eq("approve"), "reason": _is_str,
                "hookSpecificOutput": _schema({
                    "hookEventName": _is_str, "additionalContext": _is_str,
                    "permissionDecision": _eq("allow"), "permissionDecisionReason": _is_str,
                    "decision": _HOOK_DECISION}, set())},
               set())

_BLOCK = {"text": _schema({"type": _eq("text"), "text": _is_str}, {"type", "text"}),
          "thinking": _schema({"type": _eq("thinking"), "thinking": _is_str, "signature": _is_str},
                              {"type", "thinking"}),
          "redacted_thinking": _schema({"type": _eq("redacted_thinking"), "data": _is_str}, {"type", "data"})}


def _blocks(value):
    return (type(value) is list and bool(value)
            and all(isinstance(b, dict) and b.get("type") in _BLOCK and _BLOCK[b["type"]](b) for b in value))


_MESSAGE = _schema({
    "id": _is_text, "type": _eq("message"), "role": _eq("assistant"), "content": _blocks,
    # Partial stream records carry no stop reason; a finished one may say end_turn.
    # tool_use, max_tokens, refusal or anything else is no verdict.
    "stop_reason": lambda v: v is None or _eq("end_turn")(v),
    "stop_sequence": _is_none, "stop_details": _is_none, "container": _is_none,
    "context_management": _is_none, "diagnostics": _is_none, "input_transformations": _empty_list,
    "model": _is_str, "usage": _any}, {"id", "type", "role", "content", "stop_reason"})

NATIVE_EVENTS = {
    ("system", "hook_started"): (
        {**_HOOK, "subtype": _eq("hook_started")}, {"type", "subtype", "session_id", "hook_id"}),
    ("system", "hook_progress"): (
        {**_HOOK, **_HOOK_STREAMS, "subtype": _eq("hook_progress")},
        {"type", "subtype", "session_id", "hook_id", "stdout", "stderr", "output"}),
    ("system", "hook_response"): (
        {**_HOOK, **_HOOK_STREAMS, "subtype": _eq("hook_response"), "outcome": _eq("success"),
         "exit_code": _eq(0)},
        {"type", "subtype", "session_id", "hook_id", "stdout", "stderr", "output", "outcome", "exit_code"}),
    ("system", "init"): (
        {**_ID, "type": _eq("system"), "subtype": _eq("init"),
         "tools": _empty_list, "mcp_servers": _empty_list,
         "permissionMode": _eq(*SAFE_PERMISSION_MODES), "apiKeySource": _eq("none"),
         **{name: _any for name in (
             "additional_directories", "agents", "analytics_disabled", "capabilities",
             "claude_code_version", "cwd", "fast_mode_disabled_reason", "fast_mode_state",
             "memory_paths", "messaging_socket_path", "model", "original_cwd", "output_style",
             "per_turn_effort_active", "plugins", "product_feedback_disabled", "sandbox_enabled",
             "served_by_anthropic", "skills", "slash_commands", "ultrathink_available",
             "ultrathink_typed_raises", "view_mode")}},
        {"type", "subtype", "session_id", "tools", "mcp_servers", "permissionMode", "apiKeySource"}),
    ("assistant", None): (
        {**_ID, "type": _eq("assistant"), "message": _MESSAGE, "parent_tool_use_id": _is_none,
         "request_id": _is_str, "timestamp": _is_str, "thinking_display": lambda v: v is None or _is_str(v),
         "thinking_duration_ms": _is_number},
        {"type", "session_id", "message", "parent_tool_use_id"}),
    ("result", "success"): (
        {**_ID, "type": _eq("result"), "subtype": _eq("success"), "is_error": _eq(False),
         "result": _is_str, "permission_denials": _empty_list,
         # One prompt, answered in one completed turn: nothing stopped, truncated,
         # deferred, retried or errored it, whatever text survived.
         "stop_reason": _eq("end_turn"), "terminal_reason": _eq("completed"),
         "api_error_status": _is_none, "result_index": _eq(0), "num_turns": _eq(1),
         "queued_turn_count": _eq(0), "safety_stops": _eq(0),
         "credential_expires_at": _is_str, "fast_mode_disabled_reason": _is_str, "fast_mode_state": _is_str,
         "duration_ms": _is_count, "duration_api_ms": _is_count, "first_content_frame_ms": _is_count,
         "time_to_request_ms": _is_count, "ttft_ms": _is_count, "ttft_stream_ms": _is_count,
         "total_cost_usd": _is_number, "usage": _any, "modelUsage": _any,
         "model_usage_since_last_result": _any, "subagent_stats": _any},
        {"type", "subtype", "session_id", "is_error", "result", "permission_denials", "stop_reason",
         "terminal_reason", "api_error_status", "result_index", "num_turns"}),
}

# How a schema refusal is named, per record kind.
_LABEL = {("system", "init"): "native init (tools, MCP, permission mode, auth)",
          ("assistant", None): "assistant record (identity, content, refusal, stop)",
          ("result", "success"): "native completion (turn, denial, error)"}


def _hook_output_problem(event):
    # Progress can carry output before the completion record. One reader for
    # both stages prevents a later empty success from hiding an earlier denial.
    for field in ("stdout", "stderr", "output"):
        value = event[field]
        if value.strip():
            problem = _record_problem(_json(value), *HOOK_OUTPUT)
            if problem:
                return "hook output is not an explicit approval (permission, decision, continue): " + problem
    return None


def _checklist_problem(report, legacy):
    """Commandless reviewer: exact ids and verdicts, execution items N/A, real text."""
    items = report.get("checklist")
    if type(items) is not list:
        return "checklist missing"
    for item in items:
        if not isinstance(item, dict) or item.get("id") not in legacy.CHECKLIST_IDS:
            return "checklist item id is not an exact known id"
        cid = item["id"]
        allowed = ("PASS", "N/A") if cid in legacy.DESK_CHECKLIST_ITEMS else ("N/A",)
        if "mutants" in item or item.get("verdict") not in allowed or not _is_str(item.get("verdict")):
            return ("commandless mutation execution claim" if cid == "mutation-control"
                    else "commandless execution claim or inexact verdict: " + cid)
        if not _is_text(item.get("evidence")):
            return "checklist evidence is not text: " + cid
        if item["verdict"] == "N/A" and not _is_text(item.get("reason")):
            return "checklist N/A reason is not text: " + cid
    return None


def admit(stream, exit_code, evidence, base, head, session, primary, changed):
    """Accept only a complete own-run stream. Returns (report or None, reason)."""
    import independent_review as legacy
    if type(exit_code) is not int or exit_code != 0:
        return None, "review process did not exit successfully"
    if primary != "codex":
        return None, "B2 requires a different implementation vendor (Codex)"
    problem = evidence_problem(evidence, base, head)
    if problem:
        return None, problem
    try:
        events = []
        # JSON Lines are framed on LF alone (a CR before it is JSON whitespace). str.splitlines
        # would also break on U+2028, U+2029 or U+0085 inside a JSON string, splitting a record.
        for event in (_json(line) for line in stream.split("\n") if line.strip()):
            if not isinstance(event, dict) or event.get("session_id") != session:
                return None, "native event session mismatch"
            key = (event.get("type"), event.get("subtype"))
            if key in INFORMATIONAL_EVENTS:
                problem = _record_problem(event, *INFORMATIONAL_EVENTS[key])
                if problem:
                    return None, "informational event does not match its schema: " + problem
                continue
            if key not in NATIVE_EVENTS:
                return None, "refused or unknown native event"
            problem = _record_problem(event, *NATIVE_EVENTS[key])
            if problem:
                label = _LABEL.get(key, "hook record" if key[1] and key[1].startswith("hook_") else "native record")
                return None, label + " does not match its schema: " + problem
            events.append(event)
        # Every record is schema-checked above; below is order and agreement only.
        init, result, assistant = False, None, False
        current_id, current_text = None, None
        pending = set()
        for index, event in enumerate(events):
            kind, sub = event["type"], event.get("subtype")
            if sub in ("hook_started", "hook_progress", "hook_response"):
                hook = event["hook_id"]
                if sub == "hook_started":
                    if hook in pending:
                        return None, "duplicate hook start"
                    pending.add(hook)
                    continue
                if hook not in pending:
                    return None, "hook response/progress without start"
                problem = _hook_output_problem(event)
                if problem:
                    return None, problem
                if sub == "hook_response":
                    pending.remove(hook)
            elif sub == "init":
                if init or assistant:
                    return None, "native init repeated or after assistant output"
                init = True
            elif kind == "assistant":
                if not init or result:
                    return None, "assistant event unavailable or outside own init"
                message = event["message"]
                # Each new message starts empty: a later message with no text
                # leaves nothing to compare, never an earlier message's text.
                if message["id"] != current_id:
                    current_id, current_text = message["id"], None
                for block in message["content"]:
                    if block["type"] == "text":
                        current_text = (current_text or "") + block["text"]
                assistant = True
            else:  # the result
                if result is not None or index != len(events) - 1 or not init or not assistant or pending:
                    return None, "missing/duplicate native completion or unfinished hook"
                if current_text is None or event["result"] != current_text:
                    return None, "final reviewer text missing or differs from the result"
                result = event
        if result is None or pending:
            return None, "native completion/hook evidence missing"
        report = _json(result["result"])
        if not isinstance(report, dict):
            return None, "report is not an object"
        if report.get("base_sha") != base or report.get("head_sha") != head:
            return None, "report SHA mismatch"
        if report.get("implementation_agent") != primary or report.get("reviewer_agent") != "claude":
            return None, "report vendor/implementation mismatch"
        if report.get("reviewer_session_id") != session:
            return None, "report session mismatch"
        if report.get("mode", "verdict") != "verdict":
            return None, "B2 requires verdict mode"
        if report.get("verdict") not in ("PASS", "FAIL") or not _is_str(report.get("verdict")):
            return None, "invalid verdict"
        if report["verdict"] == "FAIL":
            if not report.get("blocking_findings"):
                return None, "FAIL without findings is no verdict"
        else:
            if report.get("blocking_findings") != []:
                return None, "PASS with missing/nonempty findings"
            problem = _checklist_problem(report, legacy)
            if problem:
                return None, problem
            ok, why = legacy._check_schema2_pass(report)
            if not ok:
                return None, why
            why = legacy._reviewed_at_problem(report.get("reviewed_at"))
            if why:
                return None, why
        coverage = report.get("coverage", {})
        if (not isinstance(coverage, dict) or coverage.get("not_reviewed") != []
                or not isinstance(coverage.get("reviewed"), list)
                or sorted(coverage["reviewed"]) != sorted(changed)):
            return None, "B2 coverage must include every changed file exactly once"
        return report, "complete exact-SHA B2 report"
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None, "unreadable/unknown native event or report evidence"


def command(exe, session):
    # The reviewer loads the candidate's project settings and hooks only. The
    # account's personal (user) and local settings, with their hooks and plugins,
    # are not the candidate's and are not loaded: on 14/12/2026 they wrote
    # non-JSON hook output and a Stop-hook "block" that forced a prose rewrite of a
    # finished review (UNI-3950). Managed policy settings still apply. No
    # permission bypass, and hook events are still captured and admitted.
    return [exe, "-p", "--output-format", "stream-json", "--verbose",
            "--include-hook-events", "--session-id", session, "--tools", "",
            "--disallowedTools", "mcp__*", "--strict-mcp-config",
            "--mcp-config", '{"mcpServers":{}}', "--setting-sources", "project",
            "--settings", '{"disableClaudeAiConnectors":true}', "--disable-slash-commands"]


def _git(root, *args):
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if proc.returncode:
        raise ValueError("candidate Git inspection failed")
    return proc.stdout


def _identity(root, head):
    if _git(root, "rev-parse", "HEAD").decode().strip() != head or _git(root, "status", "--porcelain"):
        raise ValueError("candidate HEAD drift or dirty worktree")


def prepare(root, run_dir, evidence, base, head, brief, session):
    _identity(root, head)
    problem = evidence_problem(evidence, base, head)
    if problem:
        raise ValueError(problem)
    changed = _git(root, "diff", "--no-renames", "--name-only", "-z", base, head).decode().split("\0")[:-1]
    if not changed:
        raise ValueError("no changed files")
    files = {"diff.patch": _git(root, "diff", "--no-renames", "--binary", "--full-index", base, head).decode("utf-8")}
    source_map = []
    for index, path in enumerate(changed):
        # Both complete revisions, including deleted files. No working-tree
        # symlink is followed. Unreadable/non-text inputs refuse, never truncate.
        for label, revision in (("base", base), ("head", head)):
            if _git(root, "ls-tree", "-z", revision, "--", path):
                name = f"source-{index}-{label}.txt"
                files[name] = _git(root, "show", f"{revision}:{path}").decode("utf-8")
                source_map.append({"file": name, "path": path, "revision": revision})
    for index, item in enumerate(evidence["tests"]):
        captured = Path(item["output"]).read_bytes()
        if hashlib.sha256(captured).hexdigest() != item["sha256"]:
            raise ValueError("captured deterministic evidence changed")
        files[f"test-{index}.txt"] = captured.decode("utf-8")
    facts = {"base_sha": base, "head_sha": head, "reviewer_agent": "claude", "implementation_agent": "codex",
             "reviewer_session_id": session, "changed": changed, "sources": source_map, "test_results": evidence}
    manifest = {"facts": facts, "files": []}
    for name, data in files.items():
        (run_dir / name).write_bytes(data.encode("utf-8"))
        manifest["files"].append({"path": name, "sha256": hashlib.sha256(data.encode()).hexdigest()})
    (run_dir / "inputs.json").write_text(json.dumps(manifest, indent=2))
    prompt = (brief + "\n\nB2 RUN FACTS OVERRIDE ANY OTHER IDENTITIES: " + json.dumps(facts)
              + "\nYou have no tools. Read every supplied file. Return ONE schema2 reviewer-report JSON object as final text. "
              "Do not write files or run commands. Assess the supplied deterministic results; do not claim you executed them. "
              "Keep all checklist items; execution items not personally performed must be N/A with reasons. "
              "Any refusal means no verdict, never a repaired report. "
              "Your final message is parsed with json.loads and nothing else: it must begin with { and end "
              "with }, with no code fence, no heading and no text before or after the object.\n")
    for name, data in files.items():
        prompt += "\n" + json.dumps({"file": name, "contents": data}) + "\n"
    if len(prompt.encode()) > 2_000_000:
        raise ValueError("complete input exceeds bounded context; no truncation allowed")
    (run_dir / "prompt.txt").write_text(prompt)
    return changed, prompt


def cleanup(proc):
    """Always reap; a group observed alive makes the attempt inconclusive."""
    group_gone = False
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        group_gone = True
    if not group_gone:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # Child exited after the probe. Still reap it below.
    proc.communicate(timeout=5)
    return group_gone


def run(brief, root, out, base, head, evidence_path, primary):
    """One attempt, no fallback/repair. Caller must establish account authority first."""
    import shutil
    exe = shutil.which("claude")
    if primary != "codex" or not exe:
        return False, "B2 different vendor executable unavailable"
    out = Path(out)
    if out.exists():
        return False, "B2 output already exists"
    run_dir = out.parent / (out.name + ".b2-" + uuid.uuid4().hex)
    run_dir.mkdir(mode=0o700)
    session = str(uuid.uuid4())
    env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
    try:
        evidence = _json(Path(evidence_path).read_text())
        changed, prompt = prepare(root, run_dir, evidence, base, head, brief, session)
        # No resolver, key, login or settings mutation. Refuse non-subscription auth.
        auth = subprocess.run([exe, "auth", "status"], env=env, capture_output=True, text=True, timeout=15)
        if auth.returncode or _json(auth.stdout).get("authMethod") != "claude.ai":
            return False, "B2 subscription authentication unproven"
        with (run_dir / "events.jsonl").open("wb") as stdout, (run_dir / "stderr.txt").open("wb") as stderr:
            proc = subprocess.Popen(command(exe, session), cwd=root, env=env, stdin=subprocess.PIPE,
                                    stdout=stdout, stderr=stderr, start_new_session=True)
            timeout, group_gone = False, False
            try:
                proc.communicate(input=prompt.encode(), timeout=1200)
            except subprocess.TimeoutExpired:
                timeout = True
            finally:
                group_gone = cleanup(proc)
            (run_dir / "process.json").write_text(json.dumps({"exit_code": proc.returncode, "timeout": timeout,
                                                              "group_gone_before_cleanup": group_gone}))
        if timeout or not group_gone:
            return False, "B2 process deadline/descendant cleanup: no verdict"
        _identity(root, head)
        if (run_dir / "stderr.txt").read_bytes().strip():
            return False, "B2 stderr requires disposition: no verdict"
        report, why = admit((run_dir / "events.jsonl").read_text(), proc.returncode, evidence,
                            base, head, session, primary, changed)
        if report is None:
            return False, why
        # The driver writes only the actual reviewer-authored object, never edits a verdict.
        # Serialised strictly, written and closed in the private run folder, then published
        # with a hard link, which refuses an existing destination. A failed serialise, write
        # or close leaves nothing at the output path, and nothing there is ever replaced.
        data = json.dumps(report, indent=2, allow_nan=False)
        staged = run_dir / "report.json"
        with staged.open("x") as target:
            target.write(data)
        os.link(staged, out)
        return True, why
    except (ValueError, TypeError, AttributeError, OSError, RecursionError, subprocess.TimeoutExpired) as exc:
        return False, "B2 no verdict: " + type(exc).__name__
