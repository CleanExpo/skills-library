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
import re
import signal
import subprocess
import tempfile
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone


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


# Deepest nesting of objects and arrays any decoded document may have (UNI-4049).
# Measured: real B2 reports nest 6 deep and real stream events 5, so 64 leaves ten times
# the headroom and stays far below the interpreter's recursion limit (about 1,000).
# Before this limit a 5,000-deep report was refused only because Python 3.11's decoder
# raised RecursionError; 3.12 and later decode it, so the refusal depended on the version.
MAX_JSON_DEPTH = 64
_JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[\[\]{}]', re.DOTALL)


def _depth_problem(text):
    # Counted before decoding, skipping string literals, so a refusal never rests on
    # RecursionError. Malformed text is left for json.loads to refuse.
    depth = 0
    for token in _JSON_TOKEN.finditer(text):
        mark = token.group()
        if mark in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return "JSON nested deeper than %d levels" % MAX_JSON_DEPTH
        elif mark in "]}":
            depth -= 1
    return None


def _json(text):
    # The one decoder for events, hook output and reports. Strict JSON only:
    # NaN, Infinity and numbers that overflow to infinity are refused, not decoded,
    # and so is nesting deeper than MAX_JSON_DEPTH.
    problem = _depth_problem(text)
    if problem:
        raise ValueError(problem)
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
            output = item["output"]
            if not isinstance(output, str) or not os.path.isabs(output) or "\0" in output:
                return "deterministic evidence output is not an absolute path"
            data = Path(output).read_bytes()
            if not data or hashlib.sha256(data).hexdigest() != item.get("sha256"):
                return "changed/empty deterministic evidence"
    except (KeyError, TypeError, AttributeError, OSError, ValueError):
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
# real runs on Claude Code 2.1.346, 14/12/2026. No field is accepted unread: usage
# and subagent telemetry have exact schemas whose tool and subagent counters must
# be zero, and every value that decides the outcome is required, never defaulted.
# A CLI release that adds or drops such a field makes B2 refuse until it is added
# here with a test: fail closed, never "accept what we do not know".
# ---------------------------------------------------------------------------

def _is_str(value):
    return isinstance(value, str)


# JSON's own whitespace. Anything else in a line or a hook stream is content and is
# decoded (and refused if it is not JSON), never stripped away as "blank".
_JSON_WHITESPACE = " \t\n\r"


def _is_blank(value):
    return value.strip(_JSON_WHITESPACE) == ""


def _is_text(value):
    """Text a reader can see: at least one character that is not a separator, a
    control or a format character (zero-width space, joiners, marks of direction)."""
    return isinstance(value, str) and any(unicodedata.category(c)[0] not in "ZC" for c in value)


def _is_count(value):
    return type(value) is int and value >= 0


def _is_amount(value):
    """A non-negative finite number: elapsed time, cost, utilisation, thresholds."""
    return type(value) in (int, float) and value >= 0


def _is_bool(value):
    return type(value) is bool


def _is_none(value):
    return value is None


def _eq(*allowed):
    """Exact values with exact types: _eq(0) refuses False, _eq(True) refuses 1 and "true"."""
    return lambda value: any(type(value) is type(a) and value == a for a in allowed)


def _empty_list(value):
    return type(value) is list and value == []


def _list_of(check):
    return lambda value: type(value) is list and all(check(v) for v in value)


def _map_of(check):
    return lambda value: isinstance(value, dict) and all(_is_str(k) and check(v) for k, v in value.items())


def _exact(fields):
    """A nested record whose every field is required."""
    return lambda value: _record_problem(value, fields, set(fields)) is None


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
_WINDOW = _schema({"status": _RATE_OK, "utilization": _is_amount, "resetsAt": _is_count,
                   "surpassedThreshold": _is_amount}, {"status"})
_RATE_INFO = _schema({
    "status": _RATE_OK, "resetsAt": _is_count, "rateLimitType": _is_str, "utilization": _is_amount,
    "overageStatus": _is_str, "overageDisabledReason": _is_str,
    # Subscription only: a run that is spending paid extra usage is no verdict.
    "isUsingOverage": _eq(False), "surpassedThreshold": _is_amount,
    "unifiedWindows": lambda v: isinstance(v, dict) and all(_is_str(k) and _WINDOW(w) for k, w in v.items()),
    "overageEnabled": _is_bool}, {"status", "isUsingOverage"})

_ID = {"session_id": _is_str, "uuid": _is_str, "written_at": _is_str}

# Usage telemetry. A commandless review makes no server tool request and starts no
# subagent: those counters are required and must be exactly zero.
_CACHE = _exact({"ephemeral_1h_input_tokens": _is_count, "ephemeral_5m_input_tokens": _is_count})
_TOKENS = {"cache_creation": _CACHE, "cache_creation_input_tokens": _is_count,
           "cache_read_input_tokens": _is_count, "input_tokens": _is_count, "output_tokens": _is_count}
_MESSAGE_USAGE = _exact({**_TOKENS, "inference_geo": _is_str, "service_tier": _is_str, "speed": _is_str})
_RESULT_USAGE = _exact({
    **_TOKENS, "inference_geo": _is_str, "service_tier": _is_str, "speed": _is_str,
    "fallback_credit": _is_none,
    "iterations": lambda v: bool(v) and _list_of(_exact({**_TOKENS, "type": _eq("message")}))(v),
    "output_tokens_details": _exact({"thinking_tokens": _is_count}),
    "server_tool_use": _exact({"web_fetch_requests": _eq(0), "web_search_requests": _eq(0)})})
_MODEL_ENTRY = _exact({
    "cacheCreationEphemeral1hInputTokens": _is_count, "cacheCreationEphemeral5mInputTokens": _is_count,
    "cacheCreationInputTokens": _is_count, "cacheReadInputTokens": _is_count, "canonicalModel": _is_text,
    # The labels real subscription runs carry; any other basis or provider is no verdict.
    "contextWindow": _is_count, "costBasis": _eq("list"), "costUSD": _is_amount, "inputTokens": _is_count,
    "maxOutputTokens": _is_count, "outputTokens": _is_count, "provider": _eq("firstParty"),
    "thinkingTokens": _is_count, "webSearchRequests": _eq(0)})


def _MODEL_USAGE(value):
    """Every key a model name. Never empty in an admitted run: admission requires the
    answering model's own entry in both views (the agreement check after the schemas)."""
    return isinstance(value, dict) and all(_is_text(k) and _MODEL_ENTRY(v) for k, v in value.items())
_SUBAGENT_STATS = _exact({
    "by_type": lambda v: v == {} and isinstance(v, dict), "completed": _eq(0), "failed": _eq(0),
    "killed": _exact({"parent": _eq(0), "system": _eq(0), "user": _eq(0)}), "max_depth": _eq(0),
    "refused": _exact({"budget": _eq(0), "concurrency_limit": _eq(0), "depth_limit": _eq(0)}),
    "requested": _exact({"background": _eq(0), "foreground": _eq(0), "unset": _eq(0)}),
    "spawned": _eq(0), "spawned_by_subagents": _eq(0), "started_in_background": _eq(0)})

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

# The lane has no tools, so no tool or permission hook can legitimately run. Only the
# session hooks observed in real runs are admitted; PreToolUse, PostToolUse,
# PostToolUseFailure, PermissionRequest and every other event are no verdict.
COMMANDLESS_HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "Stop")
_HOOK = {**_ID, "type": _eq("system"), "hook_id": _is_text, "hook_name": _is_text,
         "hook_event": _eq(*COMMANDLESS_HOOK_EVENTS)}


def _hook_name_problem(event):
    """The CLI names a hook "<event>" or "<event>:<matcher>" (observed: "Stop",
    "SessionStart:startup"). A name for another event is a contradiction."""
    name, kind = event["hook_name"], event["hook_event"]
    return None if name == kind or name.startswith(kind + ":") else "hook name contradicts its event"
_HOOK_REQUIRED = {"type", "subtype", "session_id", "hook_id", "hook_name", "hook_event"}
_HOOK_STREAMS = {"stdout": _is_str, "stderr": _is_str, "output": _is_str}


def _hook_answer(event):
    """A session hook's JSON answer: an explicit approval and context for its own event only."""
    return ({"continue": _eq(True), "suppressOutput": _is_bool, "systemMessage": _is_str,
             "decision": _eq("approve"), "reason": _is_str,
             "hookSpecificOutput": _schema({"hookEventName": _eq(event), "additionalContext": _is_str},
                                           {"hookEventName"})},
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
    "model": _is_text, "usage": _MESSAGE_USAGE}, {"id", "type", "role", "content", "stop_reason", "model"})

NATIVE_EVENTS = {
    ("system", "hook_started"): (
        {**_HOOK, "subtype": _eq("hook_started")}, _HOOK_REQUIRED),
    ("system", "hook_progress"): (
        {**_HOOK, **_HOOK_STREAMS, "subtype": _eq("hook_progress")},
        _HOOK_REQUIRED | set(_HOOK_STREAMS)),
    ("system", "hook_response"): (
        {**_HOOK, **_HOOK_STREAMS, "subtype": _eq("hook_response"), "outcome": _eq("success"),
         "exit_code": _eq(0)},
        _HOOK_REQUIRED | set(_HOOK_STREAMS) | {"outcome", "exit_code"}),
    ("system", "init"): (
        {**_ID, "type": _eq("system"), "subtype": _eq("init"),
         "tools": _empty_list, "mcp_servers": _empty_list,
         "permissionMode": _eq(*SAFE_PERMISSION_MODES), "apiKeySource": _eq("none"),
         # Inventories, typed. Nothing listed here can act: the tool list is empty.
         "skills": _empty_list, "slash_commands": _empty_list,
         "agents": _list_of(_is_str), "capabilities": _list_of(_is_str),
         "additional_directories": _list_of(_is_str), "memory_paths": _map_of(_is_str),
         "plugins": _list_of(_schema({"name": _is_str, "path": _is_str, "source": _is_str,
                                      "version": _is_str}, {"name", "path", "source"})),
         **{name: _is_str for name in ("claude_code_version", "cwd", "fast_mode_disabled_reason",
                                       "fast_mode_state", "messaging_socket_path", "model",
                                       "original_cwd", "output_style", "view_mode")},
         **{name: _is_bool for name in ("analytics_disabled", "per_turn_effort_active",
                                        "product_feedback_disabled", "sandbox_enabled",
                                        "served_by_anthropic", "ultrathink_available",
                                        "ultrathink_typed_raises")}},
        {"type", "subtype", "session_id", "tools", "mcp_servers", "permissionMode", "apiKeySource",
         "skills", "slash_commands"}),
    ("assistant", None): (
        {**_ID, "type": _eq("assistant"), "message": _MESSAGE, "parent_tool_use_id": _is_none,
         "request_id": _is_text, "timestamp": _is_str, "thinking_display": lambda v: v is None or _is_str(v),
         "thinking_duration_ms": _is_amount},
        {"type", "session_id", "message", "parent_tool_use_id", "request_id"}),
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
         "total_cost_usd": _is_amount, "usage": _RESULT_USAGE, "modelUsage": _MODEL_USAGE,
         "model_usage_since_last_result": _MODEL_USAGE, "subagent_stats": _SUBAGENT_STATS},
        # Every value that decides the outcome is required: absent is no verdict, never zero.
        {"type", "subtype", "session_id", "is_error", "result", "permission_denials", "stop_reason",
         "terminal_reason", "api_error_status", "result_index", "num_turns", "queued_turn_count",
         "safety_stops", "usage", "modelUsage", "model_usage_since_last_result", "subagent_stats"}),
}

# How a schema refusal is named, per record kind.
_LABEL = {("system", "init"): "native init (tools, MCP, permission mode, auth)",
          ("assistant", None): "assistant record (identity, content, refusal, stop)",
          ("result", "success"): "native completion (turn, denial, error)"}


def _hook_output_problem(event):
    # Progress can carry output before the completion record. One reader for
    # both stages prevents a later empty success from hiding an earlier denial.
    # Only JSON whitespace is silence; any other output is decoded and must be an
    # answer: an approval or context for its own event, never an empty or
    # metadata-only object.
    for field in ("stdout", "stderr", "output"):
        value = event[field]
        if not _is_blank(value):
            answer = _json(value)
            problem = _record_problem(answer, *_hook_answer(event["hook_event"]))
            if problem is None and not ("continue" in answer or "decision" in answer
                                        or "additionalContext" in answer.get("hookSpecificOutput", {})):
                problem = "no approval or context"
            if problem:
                return "hook output is not an explicit approval (permission, decision, continue): " + problem
    return None


# A reviewer clock may run a little ahead of this machine's; a timestamp further in the
# future would stay "fresh" past the 24-hour limit.
REVIEWED_AT_FUTURE_TOLERANCE = timedelta(minutes=5)


def _finding_problem(finding, severities):
    import accept_verdict
    if not isinstance(finding, dict) or finding.get("severity") not in severities:
        return "finding severity is not one of " + "/".join(severities)
    if not all(_is_text(finding.get(f)) for f in accept_verdict.REQUIRED_FINDING_FIELDS):
        return "finding lacks " + "/".join(accept_verdict.REQUIRED_FINDING_FIELDS)
    if not all(any(_is_text(finding.get(n)) for n in pair)
               for pair in accept_verdict.REQUIRED_FINDING_ALTERNATIVES):
        return "finding lacks a reproduction or a fix"
    return None


def _report_problem(report, legacy):
    """Everything a B2 report must satisfy whatever its verdict."""
    if report.get("schema") != 2 or type(report.get("schema")) is not int:
        return "B2 requires a schema 2 report"
    if "mutants" in report:
        return "commandless mutation execution claim"
    why = legacy._reviewed_at_problem(report.get("reviewed_at"))
    if why:
        return why
    reviewed = datetime.fromisoformat(report["reviewed_at"].replace("Z", "+00:00"))
    if reviewed - datetime.now(timezone.utc) > REVIEWED_AT_FUTURE_TOLERANCE:
        return "reviewed_at is in the future"
    blocking = report.get("blocking_findings")
    if type(blocking) is not list:
        return "blocking_findings missing"
    if report["verdict"] == "FAIL" and not blocking:
        return "FAIL without findings is no verdict"
    for finding in blocking:
        problem = _finding_problem(finding, ("P0", "P1"))
        if problem:
            return "blocking " + problem
    warnings = report.get("warnings", [])
    if type(warnings) is not list:
        return "warnings is not a list"
    for finding in warnings:
        # A P0/P1 belongs in blocking_findings: as a warning it contradicts the verdict.
        if not isinstance(finding, dict) or finding.get("severity") not in ("P2", "P3"):
            return "a warning is not P2/P3"
    return _checklist_problem(report, legacy)


def _checklist_problem(report, legacy):
    """Commandless reviewer: exact ids and verdicts, execution items N/A, real text."""
    items = report.get("checklist")
    if type(items) is not list:
        return "checklist missing"
    # The checklist is read as a whole: every known id exactly once, so two answers for
    # one item can never be settled by list order.
    ids = [item.get("id") if isinstance(item, dict) else None for item in items]
    if sorted(map(str, ids)) != sorted(legacy.CHECKLIST_IDS) or len(set(ids)) != len(ids):
        return "checklist must answer every known id exactly once"
    for item in items:
        cid = item["id"]
        # The recorder's vocabulary (one owner) for desk items; nothing that needs
        # execution can be anything but N/A for a reviewer that has no tools.
        import accept_verdict
        allowed = (accept_verdict.gate.CHECKLIST_VERDICTS if cid in legacy.DESK_CHECKLIST_ITEMS
                   else ("N/A",))
        if "mutants" in item or item.get("verdict") not in allowed or not _is_str(item.get("verdict")):
            return ("commandless mutation execution claim" if cid == "mutation-control"
                    else "commandless execution claim or inexact verdict: " + cid)
        if not _is_text(item.get("evidence")):
            return "checklist evidence is not text: " + cid
        if item["verdict"] == "N/A" and not _is_text(item.get("reason")):
            return "checklist N/A reason is not text: " + cid
    return None


def admit(stream, exit_code, evidence, base, head, session, primary, changed, workdir=None):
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
        for event in (_json(line) for line in stream.split("\n") if not _is_blank(line)):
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
        current_request, turn_ended, closed, models = None, False, set(), set()
        pending, used = {}, set()
        for index, event in enumerate(events):
            kind, sub = event["type"], event.get("subtype")
            if sub in ("hook_started", "hook_progress", "hook_response"):
                hook = event["hook_id"]
                identity = (event["hook_event"], event["hook_name"])
                problem = _hook_name_problem(event)
                if problem:
                    return None, problem
                if sub == "hook_started":
                    if hook in used:
                        return None, "duplicate hook start"
                    used.add(hook)
                    pending[hook] = identity
                    continue
                if pending.get(hook) != identity:
                    return None, "hook response/progress without a matching start"
                problem = _hook_output_problem(event)
                if problem:
                    return None, problem
                if sub == "hook_response":
                    del pending[hook]
            elif sub == "init":
                if init or assistant:
                    return None, "native init repeated or after assistant output"
                # The run the driver started is the one in its empty review folder.
                if workdir is not None and (
                        not _is_str(event.get("cwd"))
                        or os.path.realpath(event["cwd"]) != os.path.realpath(workdir)):
                    return None, "native init did not run in the empty review folder"
                init = True
            elif kind == "assistant":
                if not init or result:
                    return None, "assistant event unavailable or outside own init"
                message = event["message"]
                # The run is one turn. Once any assistant record ends it, nothing more
                # comes from the assistant, in this message or any other; only hook
                # completions, informational records and the result may follow.
                if turn_ended:
                    return None, "assistant record after the turn ended"
                # One message is one contiguous run of records from one request, and a
                # message id never comes back after another. Each new message starts
                # empty: a later message with no text leaves nothing to compare.
                if message["id"] == current_id:
                    if event["request_id"] != current_request:
                        return None, "assistant message fragment from another request"
                else:
                    if message["id"] in closed:
                        return None, "assistant message id reopened"
                    closed.add(current_id)
                    current_id, current_text = message["id"], None
                    current_request = event["request_id"]
                turn_ended = message["stop_reason"] == "end_turn"
                models.add(message["model"])
                for block in message["content"]:
                    if block["type"] == "text":
                        current_text = (current_text or "") + block["text"]
                assistant = True
            else:  # the result
                if result is not None or index != len(events) - 1 or not init or not assistant or pending:
                    return None, "missing/duplicate native completion or unfinished hook"
                if current_text is None or event["result"] != current_text:
                    return None, "final reviewer text missing or differs from the result"
                # Both usage views account for the same models, including every model that answered.
                if (set(event["modelUsage"]) != set(event["model_usage_since_last_result"])
                        or not models <= set(event["modelUsage"])):
                    return None, "native completion usage does not account for the answering model"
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
        # Checked for PASS and FAIL alike, before the verdict is read: a malformed FAIL
        # would still spend one of the change's review rounds.
        problem = _report_problem(report, legacy)
        if problem:
            return None, problem
        if report["verdict"] == "PASS":
            if report.get("blocking_findings") != []:
                return None, "PASS with missing/nonempty findings"
            ok, why = legacy._check_schema2_pass(report)
            if not ok:
                return None, why
        coverage = report.get("coverage", {})
        if (not isinstance(coverage, dict) or coverage.get("not_reviewed") != []
                or not isinstance(coverage.get("reviewed"), list)
                or not _same_paths(coverage["reviewed"], changed)):
            return None, "B2 coverage must include every changed file exactly once"
        return report, "complete exact-SHA B2 report"
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None, "unreadable/unknown native event or report evidence"


# Files the CLI loads as instructions from the folders above its working folder
# (code.claude.com/docs/en/memory). CLAUDE_CODE_DISABLE_CLAUDE_MDS stops the CLAUDE.md
# ones; a run refuses to start below any of them regardless.
INSTRUCTION_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/CLAUDE.md")


def reviewer_env():
    """The whole environment the CLI gets, for the auth probe and the review alike."""
    env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "TMPDIR")
           if k in os.environ}
    # No CLAUDE.md of any kind reaches the reviewer: user, project, parent-folder or auto
    # memory. Documented: "Set to `1` to prevent loading any CLAUDE.md memory files"
    # (code.claude.com/docs/en/env-vars). A CLAUDE.md in a parent of the empty folder was
    # loaded as project instructions (live probe, PR 438 thread, 15/12/2026).
    env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
    return env


def command(exe, session):
    # Project settings only, and run() starts the process in an empty folder outside
    # any Git tree, so there is no project: neither the account's personal and local
    # settings (on 14/12/2026 their hooks wrote non-JSON output and a Stop-hook
    # "block" forced a prose rewrite of a finished review) nor the candidate's own
    # .claude settings, hooks, CLAUDE.md or AGENTS.md shape the reviewer; every
    # candidate file reaches it only as supplied input. Managed policy settings still
    # apply. No permission bypass, and hook events are still captured and admitted.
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


def _same_paths(reviewed, changed):
    """The coverage list names each changed path exactly once, compared by repo_paths."""
    import verify_reviewer_citations
    paths = verify_reviewer_citations.repo_paths
    try:
        return sorted(map(paths.path_key, reviewed)) == sorted(map(paths.path_key, changed))
    except ValueError:
        return False


def _tree(root, revision):
    """Every entry of a revision by its literal path: (type, object id).

    The one way B2 finds a file. NUL-delimited and never a pathspec: a name such as
    `:spec.py` read as pathspec magic matched nothing, so the file went to review with
    no source copy and still got a PASS (review 15/12/2026, P1)."""
    entries = {}
    for entry in _git(root, "ls-tree", "-r", "-z", "--full-tree", revision).split(b"\0")[:-1]:
        meta, path = entry.split(b"\t", 1)
        _, kind, oid = meta.decode().split(" ")
        entries[path.decode("utf-8")] = (kind, oid)
    return entries


def _identity(root, head):
    if _git(root, "rev-parse", "HEAD").decode().strip() != head or _git(root, "status", "--porcelain"):
        raise ValueError("candidate HEAD drift or dirty worktree")


def prepare(root, run_dir, evidence, base, head, brief, session):
    _identity(root, head)
    problem = evidence_problem(evidence, base, head)
    if problem:
        raise ValueError(problem)
    import verify_reviewer_citations
    paths = verify_reviewer_citations.repo_paths
    changed = paths.nul_paths(_git(root, *paths.git_diff("--no-renames", "--name-only", "-z", base, head)))
    if not changed:
        raise ValueError("no changed files")
    # The candidate's own .gitattributes must not shape the patch: `* -diff` turned every
    # file into a binary patch, so no blocking finding could ever anchor (review
    # 15/12/2026). --text shows every file as text (a file that is not UTF-8 is refused
    # below, as its source copy always was); no textconv, no external diff.
    diff_text = _git(root, *paths.git_diff("--no-renames", "--no-ext-diff", "--text", "--no-textconv",
                                           "--src-prefix=a/", "--dst-prefix=b/",
                                           "--binary", "--full-index", base, head)).decode("utf-8")
    # The NUL-delimited list is the authority on which paths changed; the patch must
    # name exactly those, or a citation could anchor under the wrong file.
    if set(verify_reviewer_citations.diff_index(diff_text)) != set(changed):
        raise ValueError("diff.patch names different paths from the changed list")
    files = {"diff.patch": diff_text}
    source_map = []
    trees = [(label, revision, _tree(root, revision)) for label, revision in (("base", base), ("head", head))]
    for index, path in enumerate(changed):
        # Both complete revisions, including deleted files. No working-tree
        # symlink is followed. Unreadable/non-text inputs refuse, never truncate.
        found = False
        for label, revision, tree in trees:
            if path not in tree:
                continue
            kind, oid = tree[path]
            if kind != "blob":
                raise ValueError(f"changed path is not a file at {label}")
            name = f"source-{index}-{label}.txt"
            files[name] = _git(root, "cat-file", "blob", oid).decode("utf-8")
            source_map.append({"file": name, "path": path, "revision": revision})
            found = True
        if not found:
            raise ValueError("changed path has no source copy at either revision")
    for index, item in enumerate(evidence["tests"]):
        captured = Path(item["output"]).read_bytes()
        if hashlib.sha256(captured).hexdigest() != item["sha256"]:
            raise ValueError("captured deterministic evidence changed")
        files[f"test-{index}.txt"] = captured.decode("utf-8")
    facts = {"base_sha": base, "head_sha": head, "reviewer_agent": "claude", "implementation_agent": "codex",
             "reviewer_session_id": session, "changed": changed, "sources": source_map, "test_results": evidence,
             # The reviewer has no clock: left to itself it dates the review from the
             # local calendar day, hours away from UTC. The driver supplies the instant.
             "reviewed_at": datetime.now(timezone.utc).isoformat()}
    manifest = {"facts": facts, "files": []}
    # Admission holds each finding to these fields (one owner, accept_verdict); the
    # reviewer is told them here, so a real finding is never refused for a field it
    # was not asked for.
    import accept_verdict
    import independent_review
    finding_rule = ("Every finding needs non-empty " + ", ".join(accept_verdict.REQUIRED_FINDING_FIELDS)
                    + "; " + "; ".join("and at least one of " + " or ".join(pair)
                                       for pair in accept_verdict.REQUIRED_FINDING_ALTERNATIVES) + ". "
                    + "Every checklist verdict is one of "
                    + ", ".join(sorted(accept_verdict.gate.CHECKLIST_VERDICTS))
                    + "; a defect goes in blocking_findings or warnings (P2), never in a checklist verdict. "
                    + "Every blocking finding carries " + verify_reviewer_citations.QUOTED_FIELD
                    + ": one whole line of that file copied from diff.patch, without its leading "
                    "+ or - marker. ")
    for name, data in files.items():
        (run_dir / name).write_bytes(data.encode("utf-8"))
        manifest["files"].append({"path": name, "sha256": hashlib.sha256(data.encode()).hexdigest()})
    (run_dir / "inputs.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    prompt = (brief + "\n\nB2 RUN FACTS OVERRIDE ANY OTHER IDENTITIES: " + json.dumps(facts)
              + "\nYou have no tools. Read every supplied file. Return ONE schema2 reviewer-report JSON object as final text. "
              "Do not write files or run commands. Assess the supplied deterministic results; do not claim you executed them. "
              "Keep all checklist items; execution items not personally performed must be N/A with reasons. "
              "Any refusal means no verdict, never a repaired report. "
              "You have no clock: set reviewed_at to the run facts' reviewed_at exactly. "
              + finding_rule +
              "Your final message is parsed with json.loads and nothing else: it must begin with { and end "
              "with }, with no code fence, no heading and no text before or after the object.\n\n"
              + independent_review.what_blocks_rule())
    for name, data in files.items():
        prompt += "\n" + json.dumps({"file": name, "contents": data}) + "\n"
    if len(prompt.encode()) > 2_000_000:
        raise ValueError("complete input exceeds bounded context; no truncation allowed")
    (run_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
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


def recorder_problem(run_dir, root, head):
    """The first reason the shared recorder or the citation check refuses the private
    report.json, or None. Both are the owners of their rules; B2 only calls them."""
    import accept_verdict
    import verify_reviewer_citations
    problems = accept_verdict.check(str(run_dir / "report.json"), str(run_dir / "events.jsonl"),
                                    head, str(root))
    if problems:
        return problems[0]
    report = json.loads(verify_reviewer_citations.read_exact(run_dir / "report.json"))
    missing = verify_reviewer_citations.unanchored(report, verify_reviewer_citations.read_exact(run_dir / "diff.patch"))
    if missing:
        index, _, path, why = missing[0]
        return f"blocking finding #{index} ({path}) is unanchored: {why}"
    return None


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
    try:
        run_dir.mkdir(mode=0o700)
    except OSError as exc:
        return False, "B2 output folder missing or unwritable: " + type(exc).__name__
    session = str(uuid.uuid4())
    workdir = None
    env = reviewer_env()
    private = None
    try:
        evidence = _json(Path(evidence_path).read_bytes().decode("utf-8"))
        changed, prompt = prepare(root, run_dir, evidence, base, head, brief, session)
        # No resolver, key, login or settings mutation. Refuse non-subscription auth.
        auth = subprocess.run([exe, "auth", "status"], env=env, capture_output=True, text=True, timeout=15)
        if auth.returncode or _json(auth.stdout).get("authMethod") != "claude.ai":
            return False, "B2 subscription authentication unproven"
        # An empty folder of its own, outside the candidate and outside any Git tree:
        # started in the candidate, the CLI would load its .claude settings, hooks,
        # CLAUDE.md and AGENTS.md, so candidate content could steer its own review.
        # The folder sits inside a fresh 0700 parent this run made, so nothing else can
        # write beside it, and the run refuses when any folder above it already holds an
        # instruction file the CLI would load: the candidate's own tests run as this user
        # before the lane and can write to the shared temp folder.
        private = Path(tempfile.mkdtemp(prefix="b2-review-")).resolve()
        workdir = private / "review"
        workdir.mkdir(mode=0o700)
        if any((folder / ".git").exists() for folder in (workdir, *workdir.parents)):
            return False, "B2 review folder is inside a Git tree: no verdict"
        if any((folder / name).exists() for folder in workdir.parents for name in INSTRUCTION_FILES):
            return False, "B2 review folder has an instruction file above it: no verdict"
        with (run_dir / "events.jsonl").open("wb") as stdout, (run_dir / "stderr.txt").open("wb") as stderr:
            proc = subprocess.Popen(command(exe, session), cwd=workdir, env=env, stdin=subprocess.PIPE,
                                    stdout=stdout, stderr=stderr, start_new_session=True)
            timeout, group_gone = False, False
            try:
                proc.communicate(input=prompt.encode(), timeout=1200)
            except subprocess.TimeoutExpired:
                timeout = True
            finally:
                group_gone = cleanup(proc)
            (run_dir / "process.json").write_text(json.dumps({"exit_code": proc.returncode, "timeout": timeout,
                                                              "group_gone_before_cleanup": group_gone}),
                                              encoding="utf-8")
        if timeout or not group_gone:
            return False, "B2 process deadline/descendant cleanup: no verdict"
        # A reviewer with no tools writes nothing; anything left there means no verdict.
        try:
            workdir.rmdir()
        except OSError:
            return False, "B2 reviewer left files in its empty folder: no verdict"
        _identity(root, head)
        if (run_dir / "stderr.txt").read_bytes().strip():
            return False, "B2 stderr requires disposition: no verdict"
        # Bytes as the CLI wrote them: no newline translation, strict UTF-8.
        report, why = admit((run_dir / "events.jsonl").read_bytes().decode("utf-8"), proc.returncode, evidence,
                            base, head, session, primary, changed, workdir=workdir)
        if report is None:
            return False, why
        # The driver writes only the actual reviewer-authored object, never edits a verdict.
        # Serialised strictly and written twice in the private run folder: report.json is
        # kept as the reviewer's own bytes; the second copy is published with a hard link,
        # which refuses an existing destination, and its private name is then dropped, so
        # the runner stamping the published file can never change the private record. A
        # failed serialise, write or close leaves nothing at the output path, and nothing
        # there is ever replaced.
        data = json.dumps(report, indent=2, allow_nan=False)
        with (run_dir / "report.json").open("x", encoding="utf-8") as target:
            target.write(data)
        # Nothing is published that the shared recorder would refuse: its own checks
        # (accept_verdict) and the citation check, called, never copied.
        problem = recorder_problem(run_dir, root, head)
        if problem:
            return False, "B2 report the shared recorder refuses: " + problem
        with (run_dir / "publish.json").open("x", encoding="utf-8") as target:
            target.write(data)
        os.link(run_dir / "publish.json", out)
        # The link is the commit point: from here the report is published, and the lane
        # must say so, so the runner stamps and records it. Dropping the private second
        # name is housekeeping; failing at it never turns a published report into
        # "no verdict" (the stray name holds the same bytes as the published file).
        try:
            (run_dir / "publish.json").unlink()
        except OSError:
            pass
        return True, why
    except (ValueError, TypeError, AttributeError, OSError, RecursionError, subprocess.TimeoutExpired) as exc:
        return False, "B2 no verdict: " + type(exc).__name__
    finally:
        # On every path the review folder goes if it is empty. A folder the reviewer
        # wrote into stays for inspection; that run is already "no verdict".
        for folder in (workdir, private):
            if folder is not None:
                try:
                    folder.rmdir()
                except OSError:
                    pass
