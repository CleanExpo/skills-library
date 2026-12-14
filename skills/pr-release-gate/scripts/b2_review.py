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


def _json(text):
    # Strict JSON only: NaN, Infinity and -Infinity are refused, not decoded.
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)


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


def _is_str(value):
    return isinstance(value, str)


def _is_count(value):
    return type(value) is int and value >= 0


def _is_number(value):
    return type(value) in (int, float) and value == value and abs(value) != float("inf")


def _is_bool(value):
    return type(value) is bool


_RATE_OK = ("allowed", "allowed_warning")
_WINDOW = {"status": lambda v: v in _RATE_OK, "utilization": _is_number,
           "resetsAt": _is_count, "surpassedThreshold": _is_number}


def _windows_ok(value):
    return isinstance(value, dict) and all(
        _is_str(name) and _record_problem(window, _WINDOW, {"status"}) is None
        for name, window in value.items())


_RATE_INFO = {"status": lambda v: v in _RATE_OK, "resetsAt": _is_count, "rateLimitType": _is_str,
              "utilization": _is_number, "overageStatus": _is_str, "overageDisabledReason": _is_str,
              # Subscription only: a run that is spending paid extra usage is no verdict.
              "isUsingOverage": lambda v: v is False, "surpassedThreshold": _is_number,
              "unifiedWindows": _windows_ok, "overageEnabled": _is_bool}


def _record_problem(record, fields, required):
    """One schema check for every nested record: known fields, typed values, required present."""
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


_COMMON = {"type": _is_str, "subtype": _is_str, "session_id": _is_str, "uuid": _is_str,
           "written_at": _is_str}

# Content-free records the current CLI writes into the stream, admitted by exact
# (type, subtype) and only when the whole record matches its schema: every field
# known and typed, nested records checked to the bottom, required fields present.
# Observed in real runs on Claude Code 2.1.346, 14/12/2026 (UNI-3950). A record
# that gains a field, carries an object where a value belongs, reports a refused
# or paid rate limit, or is any other type is refused as unknown. Notifications
# are not here: the only one observed reported a hook error. Never widen this to
# "any system event".
INFORMATIONAL_EVENTS = {
    ("system", "thinking_tokens"): (
        {**_COMMON, "estimated_tokens": _is_count, "estimated_tokens_delta": _is_count},
        {"type", "subtype", "session_id", "uuid", "estimated_tokens", "estimated_tokens_delta"}),
    ("system", "ui_log"): (
        {**_COMMON, "plugin": _is_str, "text": _is_str},
        {"type", "subtype", "session_id", "uuid", "plugin", "text"}),
    ("system", "ui_invalidate"): (
        {**_COMMON, "event": lambda v: v == "ui.render", "prompts_screened": _is_bool},
        {"type", "subtype", "session_id", "uuid", "event", "prompts_screened"}),
    ("rate_limit_event", None): (
        {**{k: v for k, v in _COMMON.items() if k != "subtype"},
         "rate_limit_info": lambda v: _record_problem(v, _RATE_INFO, {"status", "isUsingOverage"}) is None},
        {"type", "session_id", "uuid", "rate_limit_info"}),
}


def _informational_problem(event):
    """None: not an informational record. "": an admitted one. Else the refusal."""
    spec = INFORMATIONAL_EVENTS.get((event.get("type"), event.get("subtype")))
    if spec is None:
        return None
    problem = _record_problem(event, *spec)
    return "" if problem is None else "informational event does not match its schema: " + problem


# Modes observed on a real B2 run ("default" with project settings only, "auto"
# under the account's own settings). Anything else, bypassPermissions above all,
# or a missing mode, is no verdict.
SAFE_PERMISSION_MODES = ("default", "auto", "plan")


def _hook_output_problem(event):
    # Progress can carry output before the completion record. One reader for
    # both stages prevents a later empty success from hiding an earlier denial.
    for field in ("stdout", "stderr", "output"):
        value = event.get(field)
        if not isinstance(value, str):
            return "hook output evidence missing"
        if value.strip():
            payload = _json(value)
            if (not isinstance(payload, dict) or payload.get("decision", "approve") != "approve"
                    or payload.get("continue") is False):
                return "hook refusal/unknown output"
            specific = payload.get("hookSpecificOutput", {})
            if not isinstance(specific, dict) or specific.get("permissionDecision", "allow") != "allow":
                return "hook permission refusal"
            # PermissionRequest hooks answer with {"decision": {"behavior": ...}}.
            if "decision" in specific and (not isinstance(specific["decision"], dict)
                                           or specific["decision"].get("behavior") != "allow"):
                return "hook permission refusal"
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
        for event in (_json(line) for line in stream.splitlines() if line.strip()):
            if not isinstance(event, dict) or event.get("session_id") != session:
                return None, "native event session mismatch"
            problem = _informational_problem(event)
            if problem:
                return None, problem
            if problem is None:
                events.append(event)
        # Admitted informational records are set aside above; every rule below,
        # including "the result is the last event", reads only the remaining ones.
        init, result, assistant = False, None, False
        final_id, final_text = None, None
        pending = set()
        for index, event in enumerate(events):
            if not isinstance(event, dict) or event.get("session_id") != session:
                return None, "native event session mismatch"
            kind, sub = event.get("type"), event.get("subtype")
            if kind == "system" and sub in ("hook_started", "hook_progress", "hook_response"):
                hook = event.get("hook_id")
                if not isinstance(hook, str) or not hook:
                    return None, "hook identity missing"
                if sub == "hook_started":
                    if hook in pending:
                        return None, "duplicate hook start"
                    pending.add(hook)
                elif hook not in pending:
                    return None, "hook response/progress without start"
                if sub in ("hook_progress", "hook_response"):
                    problem = _hook_output_problem(event)
                    if problem:
                        return None, problem
                if sub == "hook_response":
                    if event.get("outcome") != "success" or type(event.get("exit_code")) is not int or event["exit_code"] != 0:
                        return None, "hook refused/failed or exit evidence missing"
                    pending.remove(hook)
            elif kind == "system" and sub == "init":
                if init or assistant or event.get("tools") != [] or event.get("mcp_servers") != []:
                    return None, "native init tools/MCP evidence is not explicitly empty"
                if event.get("permissionMode") not in SAFE_PERMISSION_MODES:
                    return None, "native init permission mode missing or not a safe mode"
                init = True
            elif kind == "assistant":
                if not init or result or event.get("error") or event.get("aborted") or event.get("parent_tool_use_id"):
                    return None, "assistant event unavailable or outside own init"
                if "subtype" in event:
                    return None, "unknown assistant event subtype"
                message = event.get("message", {})
                if not isinstance(message, dict) or message.get("stop_reason") == "refusal" or message.get("refusal"):
                    return None, "model refusal"
                if message.get("role") != "assistant" or not _is_str(message.get("id")) or not message["id"]:
                    return None, "assistant message identity missing"
                blocks = message.get("content")
                if not isinstance(blocks, list) or not blocks:
                    return None, "missing assistant content"
                if any(not isinstance(b, dict) or b.get("type") not in ("text", "thinking", "redacted_thinking") for b in blocks):
                    return None, "tool/refusal/unknown assistant content"
                for block in blocks:
                    if block["type"] == "text":
                        if not _is_str(block.get("text")):
                            return None, "assistant text missing"
                        if final_id != message["id"]:
                            final_id, final_text = message["id"], ""
                        final_text += block["text"]
                assistant = True
            elif kind == "result":
                if result is not None or index != len(events) - 1 or not init or not assistant or pending:
                    return None, "missing/duplicate native completion or unfinished hook"
                if event.get("subtype") != "success" or event.get("is_error") is not False:
                    return None, "native completion was not successful"
                if event.get("permission_denials") != []:
                    return None, "native denial list missing or nonempty"
                if event.get("stop_reason") == "refusal" or event.get("errors") or event.get("deferred_tool_use"):
                    return None, "native refusal/error/deferred action"
                # The one prompt was answered in one completed turn: nothing stopped,
                # truncated, deferred or errored it, whatever text survived.
                if (event.get("stop_reason") != "end_turn" or event.get("terminal_reason") != "completed"
                        or event.get("api_error_status") is not None or event.get("result_index", 0) != 0
                        or type(event.get("num_turns")) is not int or event["num_turns"] != 1):
                    return None, "native turn did not complete normally"
                if final_text is None or event.get("result") != final_text:
                    return None, "final reviewer text missing or differs from the result"
                result = event
            else:
                return None, "refused or unknown native event"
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
        if report.get("verdict") not in ("PASS", "FAIL"):
            return None, "invalid verdict"
        if report["verdict"] == "FAIL":
            if not report.get("blocking_findings"):
                return None, "FAIL without findings is no verdict"
        else:
            if report.get("blocking_findings") != []:
                return None, "PASS with missing/nonempty findings"
            ok, why = legacy._check_schema2_pass(report)
            if not ok:
                return None, why
            # This run's verified tool inventory is empty. Never infer personal
            # execution capability from a vendor name in the legacy validator:
            # every item that needs execution is N/A, and no item carries mutants.
            for item in report["checklist"]:
                cid = str(item.get("id", "")).strip()
                if "mutants" in item or (cid not in legacy.DESK_CHECKLIST_ITEMS
                                         and item.get("verdict") != "N/A"):
                    return None, "commandless mutation execution claim" if cid == "mutation-control" \
                        else "commandless execution claim: " + cid
                if not _is_str(item.get("evidence")) or not item["evidence"].strip():
                    return None, "checklist evidence is not text: " + cid
                if item.get("verdict") == "N/A" and (not _is_str(item.get("reason")) or not item["reason"].strip()):
                    return None, "checklist N/A reason is not text: " + cid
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
    (run_dir / "inputs.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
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
        evidence = _json(Path(evidence_path).read_text(encoding="utf-8"))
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
                                                              "group_gone_before_cleanup": group_gone}), encoding="utf-8")
        if timeout or not group_gone:
            return False, "B2 process deadline/descendant cleanup: no verdict"
        _identity(root, head)
        if (run_dir / "stderr.txt").read_bytes().strip():
            return False, "B2 stderr requires disposition: no verdict"
        report, why = admit((run_dir / "events.jsonl").read_text(encoding="utf-8"), proc.returncode, evidence,
                            base, head, session, primary, changed)
        if report is None:
            return False, why
        # The driver writes only the actual reviewer-authored object, never edits a verdict.
        with out.open("x", encoding="utf-8") as target:
            json.dump(report, target, indent=2)
        return True, why
    except (ValueError, TypeError, AttributeError, OSError, RecursionError, subprocess.TimeoutExpired) as exc:
        return False, "B2 no verdict: " + type(exc).__name__
