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
- head: at most 80 characters that show the command's shape, built from an ALLOW-LIST: shell
  operators, named flags, and words from a fixed public list (command names, git/gh subcommands)
  only in command position (the program and the subcommands straight after it). Every other word
  is written as `_`. Nothing else of the command is stored.
  Why an allow-list: two review rounds found credential shapes a redaction pattern missed
  (a password holding @ or %40, an `Authorization: Basic` value, a cut that split a URL from its
  @). A secret can reach the head only if it is one of the listed public words.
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

# The only words a head may contain. Public vocabulary, never a value: a secret reaches the head
# only if it is one of these words. Matched case-insensitively.
_WORDS = frozenset("""
git gh push pull fetch commit status log diff add checkout switch branch merge rebase reset show
clone remote worktree tag stash config origin main master pr create ready view list api auth token
run workflow issue release hook
psql pg_dump pg_restore pg_dumpall supabase prisma drizzle-kit mysql sqlite3 db migration migrate
deploy sql query execute select insert update delete drop alter truncate grant revoke table from
into where values set
python python3 py node npm npx pnpm yarn bun bash sh zsh pwsh powershell cmd eval iex
invoke-expression exec source cd pushd ls cat echo printf tee curl wget ssh scp rm mv cp mkdir find
grep sed awk xargs env sudo
""".split())
# Long flags shown by name; any other long flag is written as --_ .
_FLAGS = frozenset("""
--force --force-with-lease --no-verify --set-upstream --draft --base --head --title --body --file
--command --db-url --linked --local --password --host --user --username --dbname --coverage
--mirror --all --tags --delete --admin --squash --auto --repo --yes --dry-run
""".split())
_OPERATORS = frozenset({"&&", "||", "|", ";", "&", "<", ">"})
_TOKEN = re.compile(r"&&|\|\||[|;&<>]|[^\s|;&<>]+")
_QUOTES = "\"'`()$"
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=.*")


def safe_head(command: str) -> str:
    """The command's shape in at most HEAD_CHARS characters, from the allow-list above only.

    A listed word is kept only in COMMAND POSITION: the program after an operator (or at the
    start), and the words straight after it, until the first flag or unlisted word. After that,
    every word is `_` (review of db611864: `Authorization: Bearer token` kept `token`, a listed
    word used as a value). NAMED LIMIT K3: a credential that is itself a listed command word,
    written straight after a listed command (`psql push`), is still shown as that word."""
    out: list[str] = []
    chain = True  # True while the words so far are a program and its subcommands
    for tok in _TOKEN.findall(command[:4000]):
        if tok in _OPERATORS:
            word, chain = tok, True
        else:
            bare = tok.strip(_QUOTES)
            if bare.startswith("--"):
                word = bare.split("=", 1)[0] if bare.split("=", 1)[0].lower() in _FLAGS else "--_"
                chain = False
            elif len(bare) >= 2 and bare[0] == "-" and bare[1].isalpha():
                word, chain = bare[:2], False
            elif chain and bare.lower() in _WORDS:
                word = bare
            elif chain and _ASSIGNMENT.fullmatch(bare) and (not out or out[-1] in _OPERATORS
                                                            or out[-1] == "_"):
                word = "_"  # NAME=value before the program: blank, and the program may follow
            else:
                word, chain = "_", False
        if not (word == "_" and out and out[-1] == "_"):
            out.append(word)
    return " ".join(out)[:HEAD_CHARS]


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
        "head": safe_head(command),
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
