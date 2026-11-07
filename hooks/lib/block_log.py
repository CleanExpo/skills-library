"""One block-log format for every blocking hook (grill 18 scope change, 07/11/2026).

Why: 1,143 logged blocks existed on 07/11/2026 and nobody had read them together. The
database gate's log showed 573 blocks in 27 days, about 69% of them "cannot read the
command", and only one was the database write tool the gate was built for. The secrets
gate's log has no timestamps; the release-gate hook kept no log at all. No log stored the
command, so whether any block stopped real harm was UNPROVEN.

How: a hook does not change its own logic. Its entry point calls

    sys.exit(run_logged("hook-name", main))

and this module captures the payload, runs `main` unchanged, and when the hook refused
(exit 2, or a JSON `permissionDecision: deny`) appends one line to the shared log:

    {"ts", "hook", "rule", "tool", "digest", "head", "session"}

- rule: the hook's first refusal line, with its "<name> BLOCKED:" prefix removed and the
  variable parts (backticked words, quoted text, numbers, paths) replaced, so a week of
  blocks groups by rule. scripts/control-block-report.py reads it.
- digest: sha256 of the whole command (or tool input), so repeats are countable without
  storing the command.
- head: the first 80 characters with credential-shaped text replaced. Nothing else of the
  command is stored.
- session: the payload's session_id.

Logging never changes a decision: any error here is reported on stderr after the hook has
already decided, and the hook's exit code and output pass through untouched.

The log path is ~/.claude/logs/control-blocks.jsonl, written only for a payload that names
an existing `transcript_path`: every real Claude Code hook call carries one, and the hooks'
own test payloads do not. Without that, a test run would count as a real block, which is how
the secrets gate's log came to hold test refusals. CONTROL_BLOCK_LOG names another file and
then every refusal is written there; tests use it to check a copy, never the real file. Neither
is a security hole: the log is a measurement, not a control, and no decision depends on it.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path

LOG_ENV = "CONTROL_BLOCK_LOG"
DEFAULT_LOG = Path.home() / ".claude" / "logs" / "control-blocks.jsonl"
HEAD_CHARS = 80

# Credential shapes, replaced by name. The value itself is never written anywhere.
_SECRETS = [(re.compile(p), name) for p, name in (
    (r"sk-ant-[0-9A-Za-z\-_]{20,}", "anthropic-key"),
    (r"\bgh[pousr]_[0-9A-Za-z]{20,}", "github-token"),
    (r"\bgithub_pat_[0-9A-Za-z_]{20,}", "github-token"),
    (r"\blin_api_[0-9A-Za-z]{20,}", "linear-key"),
    (r"\bAKIA[0-9A-Z]{16}\b", "aws-key-id"),
    (r"\b(?:sk|rk|pk)_(?:live|test)_[0-9A-Za-z]{10,}", "stripe-key"),
    (r"\bsk-[A-Za-z0-9\-_]{20,}", "api-key"),
    (r"\bxox[abprs]-[0-9A-Za-z-]{10,}", "slack-token"),
    (r"\b\d{8,10}:AA[0-9A-Za-z_-]{20,}", "telegram-token"),
    (r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", "jwt"),
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "private-key"),
    (r"(?i)\bbearer\s+[0-9A-Za-z\-._~+/=]{12,}", "bearer-token"),
    # the user part of a URL: scheme://USER:PASSWORD@host. It runs to the LAST @ before the
    # host, because a password may itself hold @ (review of cd4450a2: `x@Secret@host` kept
    # "Secret" when the pattern stopped at the first @).
    (r"(?<=://)[^/\s]+(?=@[^/\s@]*(?:[/\s?#]|$))", "url-credentials"),
    # NAME=value where NAME looks secret: TOKEN=..., DB_PASSWORD=..., --password=...
    (r"(?i)\b[\w-]*(?:pass(?:word|wd)?|secret|token|api[_-]?key|private[_-]?key|credential)s?"
     r"(?:\s*[=:]\s*|\s+)(?!\[)('[^']*'|\"[^\"]*\"|[^\s;&|]+)", "named-secret"),
)]
# Any long opaque run of letters AND digits is treated as a secret too: the patterns above
# cannot name every vendor, and a head line is not worth a leak.
_OPAQUE = re.compile(r"(?<![\w/.-])(?=[\w+/=-]*\d)(?=[\w+/=-]*[A-Za-z])[\w+/=-]{24,}")


def redact(text: str) -> str:
    out = text
    for rx, name in _SECRETS:
        if name == "named-secret":
            out = rx.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + f"[{name}]", out)
        else:
            out = rx.sub(f"[{name}]", out)
    return _OPAQUE.sub("[opaque]", out)


_PREFIX = re.compile(r"^\s*[\w .:-]{0,40}?\bBLOCKED\b\s*[:-]\s*", re.I)
_VARIABLE = [
    (re.compile(r"`[^`]*`"), "<x>"),
    (re.compile(r"'[^']*'|\"[^\"]*\""), "<s>"),
    (re.compile(r"(?:[A-Za-z]:)?(?:[\\/][\w .~-]+){2,}"), "<path>"),
    (re.compile(r"\b\d+(?:\.\d+)?\b"), "<n>"),
    (re.compile(r"\s+"), " "),
]


def rule_from_reason(reason: str) -> str:
    """A stable rule id from a hook's refusal text: variable parts replaced, 120 chars max."""
    line = next((ln for ln in (reason or "").splitlines() if ln.strip()), "")
    line = _PREFIX.sub("", line)
    for rx, repl in _VARIABLE:
        line = rx.sub(repl, line)
    return line.strip()[:120] or "(no reason given)"


def _command_of(payload: dict) -> str:
    ti = payload.get("tool_input")
    if isinstance(ti, dict) and isinstance(ti.get("command"), str):
        return ti["command"]
    try:
        return json.dumps(ti, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(ti)


def entry(hook: str, payload: object, reason: str, rule: str | None = None,
          raw: str = "") -> dict:
    """One log line. A payload that is not a JSON object is logged by its own raw text."""
    if isinstance(payload, dict):
        command = _command_of(payload)
    else:
        payload, command = {}, raw
    return {
        "ts": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "hook": hook,
        "rule": rule or rule_from_reason(reason),
        "tool": str(payload.get("tool_name") or payload.get("tool") or ""),
        "digest": hashlib.sha256(command.encode("utf-8", "replace")).hexdigest(),
        # Redact before cutting: a cut inside a URL could split it from its own @.
        "head": redact(command[:20_000])[:HEAD_CHARS],
        "session": str(payload.get("session_id") or ""),
    }


def log_path(payload: object) -> Path | None:
    """Where this refusal is written, or None when it is not from a real session."""
    raw = os.environ.get(LOG_ENV)
    if raw:
        return Path(raw)
    transcript = payload.get("transcript_path") if isinstance(payload, dict) else None
    if isinstance(transcript, str) and transcript and Path(transcript).is_file():
        return DEFAULT_LOG
    return None


def append(record: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _denied_json(stdout_text: str) -> str | None:
    """The reason of a JSON `permissionDecision: deny` on stdout, else None."""
    for chunk in (stdout_text.strip(), *stdout_text.strip().splitlines()):
        try:
            data = json.loads(chunk)
        except (ValueError, TypeError):
            continue
        out = data.get("hookSpecificOutput") if isinstance(data, dict) else None
        if isinstance(out, dict) and out.get("permissionDecision") == "deny":
            return str(out.get("permissionDecisionReason") or "denied")
    return None


class _Tee:
    """Writes go to the real stream and a copy. Everything else (fileno, buffer, encoding,
    isatty) is the real stream's, so a hook using them behaves as it did unwrapped."""

    def __init__(self, real, copy):
        self.real, self.copy = real, copy

    def write(self, s):
        with contextlib.suppress(Exception):
            self.copy.write(s)
        return self.real.write(s)

    def __getattr__(self, name):
        return getattr(self.real, name)


def run_logged(hook: str, main) -> int:
    """Run a hook's `main()` unchanged; log one line when it refused. Returns its exit code."""
    real_in = sys.stdin
    try:
        data = real_in.buffer.read() if hasattr(real_in, "buffer") else real_in.read().encode("utf-8")
        raw = data.decode("utf-8", "replace")
        # Same bytes, same encoding: a hook reading text, or bytes through .buffer, sees what
        # it would have seen without this wrapper.
        sys.stdin = io.TextIOWrapper(io.BytesIO(data), encoding=getattr(real_in, "encoding", None)
                                     or "utf-8", errors=getattr(real_in, "errors", None) or "strict")
    except Exception:  # noqa: BLE001 - the log never stands between a hook and its decision
        return main()
    err, out = io.StringIO(), io.StringIO()
    real_err, real_out = sys.stderr, sys.stdout
    sys.stderr, sys.stdout = _Tee(real_err, err), _Tee(real_out, out)
    try:
        try:
            code = main()
        except SystemExit as exc:
            code = exc.code
    finally:
        sys.stderr, sys.stdout = real_err, real_out
    code = 0 if code is None else code
    try:
        reason = _denied_json(out.getvalue())
        if code == 2 or reason is not None:
            try:
                payload = json.loads(raw)
            except (ValueError, TypeError):
                payload = None
            path = log_path(payload)
            if path is not None:
                append(entry(hook, payload, reason or err.getvalue(), raw=raw), path)
    except Exception as exc:  # noqa: BLE001 - logging never changes the decision
        with contextlib.suppress(Exception):
            real_err.write(f"[block log not written: {type(exc).__name__}: {exc}]\n")
    return code if isinstance(code, int) else 1
