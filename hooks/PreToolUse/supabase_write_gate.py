#!/usr/bin/env python3
"""Fail-closed gate on Supabase MCP writes.

WHY THIS EXISTS
    On 2026-07-28 an agent created `ClientPasswordResetToken` in RestoreAssist
    production through `apply_migration`: no branch, no PR, no independent review,
    no release receipt, and no code artifact on any machine. The estate's entire
    review sequence hangs off Bash and git, and `settings.json` proved it —
    `Bash` fires `pr_release_gate.py`, while `mcp__claude_ai_Supabase__apply_migration`
    fired nothing at all. The sequence was not violated; from the MCP's position
    there was no sequence to violate.

    Ten ACTIVE_HEALTHY projects are reachable this way, including RestoreAssist
    production, Unite-Group, ATO and ITR-Dimitri.

POSITIVE PROOF, NOT DETECTION
    This estate has watched detect-the-bad-thing lose repeatedly, so the gate does
    not hunt for dangerous tools. It permits an explicit set of read tools and
    denies everything else. A write tool Supabase ships next month is denied on
    arrival because it is absent from the allowlist, not because someone predicted
    its name.

    `execute_sql` is the one tool that is read AND write, so it gets a shape check:
    the statement must parse as a read. Anything that does not clearly read — or
    that cannot be parsed at all — is denied. Unparseable means denied, never
    allowed.

    THE LEADING KEYWORD IS NOT THE BEHAVIOUR (fixed 2026-08-29)
    That shape check originally classified by leading keyword, so PostgreSQL writes
    spelled as SELECT were permitted. An independent reviewer demonstrated four, and
    all four were reproduced against this live hook:
        SELECT 1 AS n INTO t     CREATES A TABLE
        SELECT nextval('s')      mutates a sequence
        SELECT setval('s', 1)    mutates a sequence
        SELECT lo_unlink(1)      deletes a large object
    Four checks now run before a statement is called a read: WRITE_ANYWHERE (which
    now includes `into`), STATEMENT_LEAD (because only the FIRST statement is anchored
    by the read check), VOLATILE_FUNCTION, and finally the read shape itself.

    AN OVER-BLOCKING GATE IS NOT A STRICT GATE (fixed 2026-08-30)
    Those four checks are word searches, so they also fired on words that were
    DATA. An independent enumeration measured `execute_sql` refusing 9 of 16
    benign reads: `WHERE body ILIKE '%moved into%'`, `WHERE action = 'do'`,
    `WHERE body = 'x; set y'`, a column named `copy`, `EXPLAIN ANALYZE`, a
    leading comment, a leading paren, and `SELECT ... FOR UPDATE`. A gate that
    refuses ordinary reads gets worked around, and then it protects nothing, so
    the classifier now runs over a LEXED statement (`_sql_scan_text`) with string
    literals emptied and comments removed. No rule was deleted to do it: `analyze`
    and `copy` moved to STATEMENT_LEAD, where they are still writes when they open
    a statement. Unlexable text blocks, as before.

    WHAT THIS STILL CANNOT SEE
    This is lexical, not a parser, so a volatile USER-DEFINED function is invisible:
    `SELECT my_helper()` reads as a read. Closing that needs the database to enforce
    it — a genuinely read-only role, or a READ ONLY transaction — which is the real
    fix and is deliberately not attempted here. Treat this as a narrower gate, not a
    closed one, and keep the DB-level role on the backlog.

EXIT CODES: 0 = permit, 2 = block (stderr is shown to the agent).
"""
from __future__ import annotations

# os and sys are imported BEFORE the guard because they are what the guard's own
# handler needs. The first version imported them inside its except block, so if
# `import os` was what failed, the fallback `import os as _os` failed too - unhandled,
# exit 1, fail-open, in the handler written to prevent exactly that. Found by
# independent review at b0f45e37. If these two cannot be imported the interpreter
# is not functioning and no in-process guard can help; everything else stays
# inside the try below.
import os
import sys

# IMPORTS INSIDE THE EXIT-CODE GUARANTEE. This gate claims it exits 0 or 2 and
# nothing else, including when a dependency fails to import - and until now that
# claim was false here: an ImportError at module scope exits 1, before any handler
# exists, and Claude Code treats a non-2 exit as a non-blocking error, so the tool
# runs. Found by independent review at 5666f45a, which was enforcing the claim my
# own review brief made. A module cannot wrap its own scope without reindenting
# every line, but the imports are what the claim named, and they can be.
try:
    import base64
    import json
    import re
    import shlex
    import stat
    import time
    from pathlib import Path
    from typing import NamedTuple
    sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "lib"))
    from tool_call import Call
except BaseException:  # noqa: BLE001 - a gate that cannot load has not consented
    try:
        sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "lib"))
        import hook_block_events as _load_events
        _load_events.record("supabase-write-gate", "gate-load-failed")
    except BaseException:  # noqa: BLE001 - the event is best effort; the refusal below is not
        pass
    try:
        sys.stderr.write("supabase-write-gate: BLOCKED - a dependency failed to import, "
                          "so the gate could not load. That is not consent.\n")
    except BaseException:
        pass
    os._exit(2)

try:  # one event per refusal (hooks/lib/hook_block_events.py); never part of a decision
    import hook_block_events as _events
except BaseException:  # noqa: BLE001
    _events = None

HOOK_ID = "supabase-write-gate"


def _record(reason_id: str) -> None:
    """Write one block event (constants only); never raises, never changes the decision."""
    try:
        if _events is not None:
            _events.record(HOOK_ID, reason_id)
    except BaseException:  # noqa: BLE001
        pass


def refuse(reason_id: str, text: str) -> int:
    """THE ONE WAY this gate refuses a call: log the block event, write the message, return 2.

    `reason_id` is a fixed constant of the call site, never text from the command. Every refusal
    in main() goes through here, directly or through block(); the test walks the code to prove it."""
    _record(reason_id)
    try:
        sys.stderr.write(text)
    except BaseException:  # noqa: BLE001 - a broken stderr must not turn a refusal into a crash
        pass
    return 2


class _Reason(str):
    """A refusal reason that carries the fixed id of the rule that produced it. It is the same
    text as before (a str), so every message is unchanged."""
    rid = "unclassified"


def why(reason_id: str, text: str) -> _Reason:
    reason = _Reason(text)
    reason.rid = reason_id
    return reason


def inner(prefix: str, reason: str) -> _Reason:
    """`prefix` + a nested reason, keeping the nested rule's id (the rule that actually refused)."""
    return why(getattr(reason, "rid", "unclassified"), f"{prefix}{reason}")

# Read-only Supabase MCP tools. Anything not named here is denied.
READ_TOOLS = frozenset({
    "list_projects", "get_project", "get_project_url", "get_cost", "confirm_cost",
    "list_organizations", "get_organization", "get_publishable_keys",
    "list_tables", "list_extensions", "list_migrations", "list_edge_functions",
    "get_edge_function", "get_advisors", "get_logs", "search_docs",
    "list_branches", "generate_typescript_types",
    # Added by UNI-3634, when the id-named connector came under this gate. The vendor's own
    # schemas (read 30/11/2026): query_logs is "a custom read-only ClickHouse SQL query" on the
    # log stream; the notebook pair list and show text. run_notebook runs SQL, so it is absent.
    "query_logs", "list_notebooks", "get_notebook",
})

# WHICH CALLS ARE OURS (UNI-3634). The word "supabase" in a tool name is one sign and was the
# only one. The desktop app names the connector by an id, so the call itself is read as well:
#   * an action that changes a database or its project, with the inputs only that action takes.
#     The inputs tell it from the same word on another service: GitHub's create_branch has no
#     project_id, GitLab's has `branch` and no `name`. Extra inputs never hide an action.
#     The first three need no inputs on purpose: a connector locked to one project sends no
#     project_id, so nothing tells it from another database's service. Refusing both is D4 in
#     hooks/control-register.json.
#   * any action at all on a Supabase project reference, 20 lowercase letters. This is what
#     refuses a write nobody has predicted: once a call is ours, READ_TOOLS decides.
WRITE_ACTIONS = {
    "apply_migration": (), "execute_sql": (), "deploy_edge_function": (),
    "create_branch": ("project_id", "name"),
    "delete_branch": ("branch_id",), "merge_branch": ("branch_id",),
    "reset_branch": ("branch_id",), "rebase_branch": ("branch_id",),
    "create_project": ("name", "region", "organization_id"),
    "create_notebook": ("project_id", "name"), "run_notebook": ("project_id", "notebook_id"),
    "delete_notebook": ("project_id", "notebook_id"),
}
PROJECT_REF = re.compile(r"[a-z]{20}")
SQL_KEYS = ("query", "sql")


def is_ours(call: Call) -> bool:
    if "supabase" in call.tool.lower():
        return True
    needs = WRITE_ACTIONS.get(call.action)
    if needs is not None and all(call.values(name) for name in needs):
        return True
    return any(isinstance(value, str) and PROJECT_REF.fullmatch(value)
               for value in call.values("project_id", "project_ref"))

# `execute_sql` may read. It must prove it.
# `[\s(]*` not `\s*`: `(SELECT 1)` is an ordinary read and was refused for not
# parsing as one. A leading COMMENT is handled upstream by _sql_scan_text, which
# removes it before this runs.
READ_STATEMENT = re.compile(
    r"\A[\s(]*(?:with\b.*?\bselect\b|select\b|explain\b|show\b|table\b|values\b)",
    re.IGNORECASE | re.DOTALL,
)
# Even inside a SELECT these mean the statement mutates or escapes read-only.
#
# `into` is the one that mattered. `SELECT 1 AS n INTO t` CREATES A TABLE without
# ever using the word CREATE, so a leading-keyword classifier reads it as a plain
# read and permits it. `INSERT INTO` is already refused by `insert`, so any `into`
# that survives to here is a SELECT INTO and is refused outright.
WRITE_ANYWHERE = re.compile(
    r"\b(?:insert|update|delete|drop|truncate|alter|create|grant|revoke|"
    r"comment\s+on|reindex|vacuum|merge|refresh|"
    r"call|do|set\s+role|set\s+session|security\s+definer|"
    r"security\s+label|import\s+foreign\s+schema|into|"
    r"pg_read_file|pg_read_binary_file|pg_ls_dir|pg_stat_file|"
    r"dblink|pg_terminate_backend|pg_cancel_backend)\b",
    re.IGNORECASE,
)

# READ_STATEMENT only anchors the FIRST statement, so `SELECT 1; LOCK TABLE t`
# gets past it. These are statement-leading keywords: harmless as a column name,
# a write when they open a statement. Anchored to start-or-semicolon so that a
# column called `load` or `end` does not become a false denial.
# The gap between the semicolon and the keyword may contain COMMENTS, not just
# whitespace. `SELECT 1; /* c */ CLUSTER users` slipped through a \s*-only anchor
# and CLUSTER rewrites the table. Tolerated here rather than stripping comments
# first, because stripping is unsafe: `SELECT '--'; DROP TABLE x` would lose the
# real statement along with the fake comment.
_GAP = r"(?:\s|/\*.*?\*/|--[^\n]*(?:\n|$))*"
# `analyze` and `copy` moved here from WRITE_ANYWHERE 2026-08-30. Both are writes
# only when they OPEN a statement: `ANALYZE users` and `COPY t FROM '/etc/passwd'`
# still block, while `EXPLAIN ANALYZE SELECT ...` (which executes a read) and a
# column literally named `copy` no longer do. Both were measured over-blocks.
STATEMENT_LEAD = re.compile(
    r"(?:\A|;)" + _GAP + r"(?:lock|notify|listen|unlisten|prepare|deallocate|discard|"
    r"checkpoint|load|cluster|savepoint|declare|close|fetch|move|analyze|copy|"
    r"begin|commit|rollback|end|start\s+transaction|set|reset)\b",
    re.IGNORECASE | re.DOTALL,
)

# PostgreSQL disagrees with English about what a SELECT does. Every function here
# mutates, escapes, or executes, and every one is reachable from a statement whose
# leading keyword is SELECT. Verified against the live gate on 2026-08-29:
# nextval, setval and lo_unlink were all PERMITTED before this list existed.
VOLATILE_FUNCTION = re.compile(
    r"\b(?:"
    r"nextval|setval|"
    r"lo_create|lo_unlink|lo_import|lo_export|lo_put|lo_open|lo_truncate|"
    r"lo_from_bytea|lowrite|loread|"
    r"pg_advisory_lock|pg_advisory_xact_lock|pg_advisory_unlock|"
    r"pg_reload_conf|pg_rotate_logfile|pg_switch_wal|pg_create_restore_point|"
    r"pg_logical_emit_message|pg_replication_origin_\w*|"
    r"pg_create_physical_replication_slot|pg_create_logical_replication_slot|"
    r"pg_drop_replication_slot|pg_promote|"
    r"pg_wal_replay_pause|pg_wal_replay_resume|"
    r"pg_stat_reset\w*|pg_stat_statements_reset|"
    r"pg_export_snapshot|pg_file_write|pg_file_rename|pg_file_unlink|"
    r"set_config|setseed|txid_current|pg_current_xact_id|"
    r"dblink_exec|dblink_connect|query_to_xml|"
    # Found while attacking the list rather than reading it: replication-slot
    # advance, catalog import and notify all mutate from a leading SELECT.
    r"pg_replication\w*|pg_import_system_collations|pg_notify|"
    r"pg_backup_start|pg_backup_stop|pg_alter_\w*|"
    # SHAPE, not a name list. Independent review closed lo_create and then found
    # lo_creat -- its pre-8.1 alias -- still permitted. Enumerating names loses to
    # aliases forever, so match the whole large-object family and the pg_ verbs
    # that act rather than report.
    r"lo_\w+|"
    r"pg_\w*(?:reset|drop|creat|start|stop|advance|copy|import|terminate|cancel|"
    r"reload|rotate|switch|promote|emit|advisory)\w*|"
    r"pg_logical_slot_\w+|pg_wal_replay_\w+|pg_export_snapshot|pg_file_\w+"
    r")\b",
    re.IGNORECASE,
)

# `SELECT ... FOR UPDATE` takes row locks; it does not write. Blanking the clause
# stops the WRITE_ANYWHERE `update` alternative from refusing an ordinary locking
# read. Nothing mutating is hidden by this: a write is `UPDATE <table> SET`, which
# opens its statement and is never preceded by FOR.
LOCKING_CLAUSE = re.compile(r"\bfor\s+(?:no\s+key\s+)?update\b", re.IGNORECASE)


def _sql_scan_text(sql: str) -> str | None:
    """`sql` with string literals emptied and comments removed, or None if it
    cannot be lexed.

    WHY (measured 2026-08-30). The four checks above are word searches over raw
    text, so a row of DATA tripped them: `WHERE body ILIKE '%moved into%'` hit
    `into`, and `WHERE body = 'x; set y'` hit the `;`-anchored statement check.
    Nine of sixteen benign reads were refused that way. An over-blocking gate is
    not a strict gate -- it is one that gets worked around, and a gate that is
    worked around protects nothing.

    ORDER MATTERS, and it is the opposite of the obvious one: literals are emptied
    FIRST, then comments are removed. Stripping comments first is what the previous
    author correctly refused to do, because `SELECT '--'; DROP TABLE x` would lose
    the real statement behind a fake comment. Once the literal is already empty the
    fake comment goes with it and the DROP is still there to be matched.

    None means the text could not be lexed -- an unterminated literal or block
    comment. That is returned instead of a best effort because an opening delimiter
    with no close would otherwise hide everything after it. Callers block on None.

    Dollar-quoted bodies ($$...$$) are deliberately NOT masked. Masking is the
    permissive action; leaving them as code only ever makes the matchers see more.
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            out.append(" ")
            i = n if j == -1 else j          # keep the newline as whitespace
            continue
        if sql.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):  # PostgreSQL block comments nest
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            if depth:
                return None
            out.append(" ")
            i = j
            continue
        if sql[i] == "'":
            j = i + 1
            while j < n:
                if sql[j] != "'":
                    j += 1
                elif j + 1 < n and sql[j + 1] == "'":
                    j += 2                   # '' is an escaped quote, not the end
                else:
                    break
            if j >= n:
                return None
            out.append("''")
            i = j + 1
            continue
        if sql[i] == '"':
            # A quoted IDENTIFIER, kept verbatim: an identifier is not executable, and
            # consuming it here stops an apostrophe inside a table name from reading as
            # the start of a string literal. Backslash escapes are deliberately not
            # honoured anywhere in this lexer -- mis-reading one ENDS a literal early,
            # which shows the matchers more text, never less.
            j = i + 1
            while j < n:
                if sql[j] != '"':
                    j += 1
                elif j + 1 < n and sql[j + 1] == '"':
                    j += 2
                else:
                    break
            if j >= n:
                return None
            out.append(sql[i:j + 1])
            i = j + 1
            continue
        out.append(sql[i])
        i += 1
    return LOCKING_CLAUSE.sub(" ", "".join(out))


# Founder break-glass. A file, not an env var, because an env var is trivially set
# by the agent it is meant to restrain. Format: one JSON object,
#   {"project_id": "<ref>", "expires_at": "<unix seconds>", "reason": "..."}
# An AGENT CREATING THIS FILE IS A VIOLATION, not a workaround. It is deliberately
# a path the founder writes by hand, and every use is logged below.
# Path.home() RAISES RuntimeError when it cannot resolve a home directory, and this runs
# at module scope -- outside the exit-code guard at the bottom of this file, which can
# only ever wrap main(). A raise here kills the process with exit 1 before any handler
# exists, and Claude Code treats a non-2 exit as non-blocking, so the write it was meant
# to gate would proceed. Found by independent review at 98be12ff, which noted the general
# module-scope hole; this is the one concrete thing up here that can actually fail.
#
# Resolved defensively rather than moved: these two constants are read all over the file,
# and a sentinel path that cannot exist makes the break-glass check fail CLOSED (no
# approval file found) rather than crash.
def _home() -> Path:
    try:
        return Path.home()
    except Exception:
        return Path("/nonexistent-home-supabase-write-gate")


BREAK_GLASS = _home() / ".claude" / ".supabase-write-approved.json"
AUDIT_LOG = _home() / ".claude" / "logs" / "supabase-write-gate.jsonl"


def audit(record: dict) -> None:
    try:
        AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        record["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with AUDIT_LOG.open("a") as handle:
            handle.write(json.dumps(record) + "\n")
    except OSError:
        pass  # a read-only disk must not turn a block into a permit


def break_glass_covers(target: str) -> bool:
    """True only for an unexpired, founder-written approval naming this exact target.

    `target` is a project_id for most tools, but the branch tools identify their
    subject with `branch_id` instead — delete_branch takes no project_id at all.
    Found on the gate's first real use: without this the grant compared against an
    empty string and could never match, making break-glass unusable for precisely
    the operations most likely to need it. The grant must still name ONE exact
    identifier; a wildcard is not accepted.
    """
    # The file IS the authority, so its OWNER is the authority. An agent runs as the
    # same UID as the founder and can write anything under $HOME, so "a path the founder
    # writes by hand" was documentation, not enforcement.
    #
    # Every check below is bound to ONE open descriptor. Checking st_uid on the path and
    # then reading the path again resolves the name TWICE, and that gap is exploitable:
    # the independent reviewer alternated a symlink between root-owned /etc/hosts and a
    # user-owned grant and got this function to return True within 10 attempts. O_NOFOLLOW
    # refuses a symlink at the final component; fstat then describes the exact bytes about
    # to be read, so there is no second resolution to race.
    # Founder grants with:
    #   sudo install -o root -m 644 grant.json ~/.claude/.supabase-write-approved.json
    # Both guarantees this function rests on are POSIX-only: O_NOFOLLOW refusing a
    # symlink at the final component, and st_uid == 0 proving a root-written grant.
    # Windows has neither, and os.O_NOFOLLOW does not exist there at all -- so this
    # raised AttributeError and every Supabase MCP write died in the top-level handler,
    # reporting "the gate raised an unexpected error" instead of its real reason.
    # Refusing is the answer rather than dropping the checks: a break-glass grant whose
    # provenance cannot be verified is exactly the grant that must not be honoured.
    # Measured 2026-08-30; the break-glass path was non-functional on this platform.
    if not hasattr(os, "O_NOFOLLOW"):
        audit({"decision": "REJECT_BREAK_GLASS",
               "reason": "this platform cannot verify grant ownership or refuse a "
                         "symlink (O_NOFOLLOW absent); break-glass is unavailable here",
               "target": target})
        return False
    fd = -1
    try:
        fd = os.open(BREAK_GLASS, os.O_RDONLY | os.O_NOFOLLOW)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            audit({"decision": "REJECT_BREAK_GLASS", "reason": "grant is not a regular file",
                   "target": target})
            return False
        if st.st_uid != 0:
            audit({"decision": "REJECT_BREAK_GLASS", "reason": "grant not root-owned",
                   "uid": st.st_uid, "target": target})
            return False
        if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            audit({"decision": "REJECT_BREAK_GLASS", "reason": "grant is group- or world-writable",
                   "mode": oct(st.st_mode), "target": target})
            return False
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1  # fdopen owns it now
            grant = json.loads(handle.read())
        approved = str(grant.get("project_id") or grant.get("branch_id") or "")
        if not approved or not target or approved != target:
            return False
        return float(grant.get("expires_at", 0)) > time.time()
    except (OSError, ValueError, json.JSONDecodeError):
        return False  # malformed, missing, or symlinked approval is no approval
    finally:
        if fd >= 0:
            os.close(fd)



# ----------------------------------------------------------------- Bash path
# Everything above protects ONE transport. The same write reaches the same ten
# projects through Bash, and nothing was checking that. Measured 2026-08-29:
#   execute_sql "DROP TABLE users"        exit 2   blocked
#   psql <prod-url> -c "DROP TABLE users" exit 0   PERMITTED
#   supabase db push --linked              exit 0   PERMITTED
# The 2026-07-28 incident happened over MCP, so the gate was built MCP-shaped.
# The outcome, not the transport, is what matters.
#
# Bash cannot be allowlisted the way the MCP tool names are, so this half is
# DETECTION, and detection is weaker by construction. It narrows a known path;
# it does not close the surface. The closure is credential-side: an agent that
# cannot hold a writable production DSN cannot spend one.
#
# Locality is the discriminator. Local development must keep working, so a
# provably-local target is permitted. A remote target -- or one whose host we
# cannot determine, such as an opaque $DB_URL -- is treated as production.

DB_URL = re.compile(r"postgres(?:ql)?://(?://)?([^/\s\"']*)", re.IGNORECASE)
# 0.0.0.0 deliberately NOT local: as a destination it is ambiguous and an
# independent reviewer flagged it. Fail closed on ambiguity.
LOCAL_HOST = re.compile(r"\A(?:localhost|127\.0\.0\.1|\[::1\]|::1)\Z", re.I)

# Enumerated from the PostgreSQL client set, not from the two that were demonstrated.
# `dropdb -h <prod> postgres` drops a database and was permitted.
SQL_CLIENTS = frozenset({"psql", "pgcli", "pg_restore", "dropdb", "createdb",
                         "reindexdb", "vacuumdb", "clusterdb", "createuser",
                         "dropuser", "pg_upgrade", "pgbench"})
READ_CLIENTS = frozenset({"pg_dump", "pg_dumpall", "pg_isready"})

# Supabase also answers writes over HTTPS. A third transport, found by review.
# Listing rest/graphql/storage was an allowlist of surfaces pretending to be a rule
# about a host. Auth (/auth/v1/admin/users creates a user), Edge Functions, realtime
# and analytics answer on the SAME host and were all outside it, so a POST that
# created a user was a clean pass. Matching the HOST and letting the method decide is
# the same positive-proof shape the rest of this file uses: a surface nobody
# anticipated fails closed instead of sailing through. Found by review 2026-08-29.
# The control plane is a DIFFERENT hostname. SUPABASE_REST covers the data
# plane (*.supabase.co/.in/.net); api.supabase.com is where a project is
# paused, restored or DELETED. Deleting one row was blocked while deleting
# the whole project exited 0. Confirmed 2026-08-29 by independent review.
SUPABASE_MGMT = re.compile(r"https?://api\.supabase\.com\b", re.IGNORECASE)
# `.com` added 2026-08-29: a project's data plane is *.supabase.co, so a write aimed at
# <ref>.supabase.com would not resolve today -- but the matcher listing three TLDs and
# not the most obvious fourth is the kind of gap that only looks harmless until Supabase
# changes a domain. Costs nothing; api.supabase.com is already covered above.
SUPABASE_REST = re.compile(r"https?://[\w.-]*supabase\.(?:co|in|net|com)\b",
                           re.IGNORECASE)
# wget spells it --method=POST. Matching only -X and --request meant every wget
# call to a Supabase surface read as method-unknown. Review 2026-08-29 round 2.
HTTP_EXPLICIT_METHOD = re.compile(r"(?:-X\s*|--request[\s=]|--method[\s=])([A-Za-z]+)", re.IGNORECASE)
# curl picks the method for you when -X is absent: -d/--data/--json send POST,
# -T/--upload-file sends PUT, -F/--form sends a multipart POST. Matching only an
# explicit -X permitted every implicit write -- `curl URL -d @body.json` was a
# clean pass. Longest spellings first so --data cannot shadow --data-binary.
HTTP_BODY_FLAG = re.compile(
    r"(?:^|\s)(?:--data-urlencode|--data-binary|--data-raw|--data-ascii|--data|"
    r"--form-string|--form|--upload-file|--json|--body-data|--body-file|--post-data|--post-file|-d|-F|-T)(?:[=\s]|$)")
# Positive proof, like READ_TOOLS: a verb nobody listed is treated as a write.
# HTTPie writes the verb as a bare argument: `http POST <url>`. No flag carries it,
# so HTTP_EXPLICIT_METHOD saw nothing and the body-flag fallback saw no curl flag
# either -- a POST to a Supabase surface was a clean pass. Review 2026-08-29 r3.
HTTPIE_METHOD = re.compile(r"(?:^|\s)https?\s+(?:--?\S+\s+)*([A-Za-z]+)\s+https?://",
                           re.IGNORECASE)
HTTP_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Skipped when locating the real command in a segment.
WRAPPERS = frozenset({"sudo", "env", "time", "nohup", "npx", "pnpm", "yarn", "npm",
                      "bunx", "dotenv", "doppler", "direnv", "command", "exec",
                      # `bun x supabase db push` left the segment command as "bun",
                      # so the supabase read-only allowlist was never consulted and
                      # a production migration was a clean pass. The scan-on below
                      # steps over the runner subcommand ("x", "dlx"). Review
                      # 2026-08-29.
                      "bun", "deno", "corepack",
                      # All found permitting a remote write by independent review.
                      "timeout", "nice", "ionice", "stdbuf", "xargs", "rlwrap",
                      "setsid", "script", "unbuffer"})
# Positive proof, same as READ_TOOLS: these CLI subcommands read. Anything else
# the tool can do is treated as a write, including subcommands added next month.
CLI_READ_SUBCOMMANDS = {
    "supabase": frozenset({"--help", "-h", "--version", "-v", "status", "list",
                           "inspect", "login", "logout", "docs"}),
    "prisma": frozenset({"generate", "validate", "format", "version", "--help", "-h"}),
    # The migration rule named prisma and supabase and stopped. Every tool below applies
    # schema to whatever DATABASE_URL points at, just as effectively, and every one of
    # them was permitted. Same positive-proof shape: only the READ subcommands listed
    # here are free; anything else the tool can do counts as a write, including
    # subcommands added next month.
    "drizzle-kit": frozenset({"--help", "-h", "--version", "check", "up"}),
    "knex": frozenset({"--help", "-h", "--version", "migrate:status",
                       "migrate:currentVersion", "migrate:list"}),
    "sequelize": frozenset({"--help", "-h", "--version", "db:migrate:status"}),
    "alembic": frozenset({"--help", "-h", "current", "history", "heads", "show",
                          "branches", "check"}),
    "flyway": frozenset({"--help", "-h", "info", "validate", "version"}),
    "liquibase": frozenset({"--help", "-h", "status", "history", "validate",
                            "diff", "snapshot"}),
    "dbmate": frozenset({"--help", "-h", "--version", "status"}),
    "goose": frozenset({"--help", "-h", "--version", "status", "version"}),
    "sqitch": frozenset({"--help", "-h", "status", "log", "plan", "show"}),
    "atlas": frozenset({"--help", "-h", "version", "schema inspect", "inspect"}),
    "typeorm": frozenset({"--help", "-h", "version", "migration:show"}),
    "node-pg-migrate": frozenset({"--help", "-h", "--version"}),
}
# A shell we cannot read into. `eval` expands a variable at run time, so the text this
# gate would need to classify does not exist until after the decision is made.
OPAQUE_EXECUTORS = frozenset({"eval", "source", ".",
                              # `... | at now` and `| batch` run the piped text later,
                              # off this session entirely, so the gate never sees it.
                              "at", "batch"})
# Runners whose -e / eval flag executes an inline program. `bun` and `deno` sit in
# WRAPPERS so that `bun x supabase db push` is stepped over, but that same membership
# meant `bun -e "await sql\`DROP TABLE users\`"` never reached CODE_INTERPRETERS.
INLINE_RUNNERS = {"bun": ("-e", "--eval", "-p", "--print"), "deno": ("eval", "-e", "--eval")}
# Runs its last argument as a command on another host; bash_reason reads that argument.
REMOTE_SHELLS = frozenset({"ssh"})
# A body that decodes text and then executes it cannot be classified: the string that
# would be matched does not exist until run time.
DECODE_THEN_EXECUTE = re.compile(
    r"(?:b64decode|b64_decode|base64\.decode|atob|frombase64string|"
    r"unhexlify|fromhex|codecs\.decode)",
    re.IGNORECASE)
EXECUTES = re.compile(r"(?:os\.system|subprocess\.|popen|\bexec\s*\(|\beval\s*\(|"
                      r"child_process|execSync|spawnSync|\bsystem\s*\(|\bspawn\s*\(|execFile|"
                      r"\bqx\s*[({/]|%x[({])", re.IGNORECASE)
# Command substitution inside a payload this gate is about to classify: the text is
# produced by another command at run time, so what finally runs is not what is read.
SUBSTITUTION = re.compile(r"\$\(|`[^`]+`")
SEPARATORS = frozenset({";", "|", "||", "&&", "&", "\n"})
# Shell grouping and control words that PRECEDE a command without being one.
# `(`, `{`, `then`, `do` each made _segment_command name the segment after them,
# which matched no known client, so the whole classification was skipped.
GROUPING = frozenset({"(", ")", "{", "}", "then", "do", "else", "elif",
                      "fi", "done", "!", "time", "if", "while", "until"})


def _words(text: str) -> list[str]:
    """shlex's words of comment-free text; ValueError when the quoting cannot be read."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""  # _split_unquoted_newlines is the one owner of comments
    return list(lexer)


def _shell_segments(command: str) -> list[list[str]]:
    """The segments of `command`, without what ended each one."""
    return [words for words, _ in _segment_pairs(command)]


def _segment_pairs(command: str, bare: bool = False) -> list[tuple[list[str], str]]:
    """(words, what ended them) for each segment. `bare` blanks every quoted or escaped
    character first, so that a word reads as itself only if it was written that way."""
    """Split a command into segments RESPECTING QUOTES.

    Splitting the raw text on `;` was wrong: a semicolon inside a quoted argument
    is data, not a separator. Prose passed as a single argument -- a commit
    message, a --focus string -- was being chopped into fake commands, and one
    that happened to read `sudo ... psql` was blocked as a database session.
    Tokenising first means only a SEPARATOR TOKEN can end a segment.
    """
    # Split on newlines FIRST. "\n" is listed in SEPARATORS, but shlex with
    # whitespace_split=True consumes a newline as ordinary whitespace and never emits
    # it as a token, so that entry was dead code and a whole multi-line script arrived
    # as ONE segment -- only its first statement was ever classified. A line break is
    # every bit as much a command separator as `;`.
    # Only recurse when the split ACTUALLY separated something. `-c "SELECT 1,<nl> 2"`
    # has no newline at quote depth zero, so the splitter returns the whole command
    # unchanged -- and recursing on an identical string is infinite. It was, and the
    # gate blocked on RecursionError, which is the fail-closed path doing its job but
    # is not an answer.
    # Join continued lines BEFORE anything reads a newline, and tokenise the joined text:
    # every reader below (the newline split and shlex) must see what the shell sees.
    command = _join_continued_lines(command)
    lines = _split_unquoted_newlines(command)  # comments are gone from every part
    if len(lines) > 1:
        out: list[tuple[list[str], str]] = []
        for line in lines:
            if not line.strip():
                continue
            got = _segment_pairs(line, bare)
            if not got and not _tokenisable(line):
                return []          # one undecidable line makes the whole script undecidable
            out.extend(got)
        return out
    try:
        tokens = _words(_blank_quoted(lines[0]) if bare else lines[0])
    except ValueError:
        # Undecidable. The comment here used to say "callers fail closed
        # elsewhere" -- they did not. bash_reason iterated the empty list and
        # returned None, which is PERMIT, so one unbalanced quote switched the
        # Bash half of this gate off entirely. bash_reason now checks
        # _tokenisable() before trusting an empty result.
        return []
    pairs: list[tuple[list[str], str]] = []
    current: list[str] = []
    for token in tokens:
        if token in SEPARATORS:
            if current:
                pairs.append((current, token))
            current = []
        else:
            current.append(token)
    if current:
        pairs.append((current, "\n"))  # the end of a line, or of the text
    return pairs

# A heredoc body is DATA, not commands -- unless an interpreter is consuming it.
# Found by live fire: this gate blocked its own commit because the commit message
# quoted `psql ... -c "DROP TABLE"` as evidence. A guard that cannot tell an
# example from an instruction gets switched off, and then it protects nothing.
# [^\n]* after the marker: a redirection or pipe may follow it on the same line
# (`cat <<'EOF' > notes.md`), and requiring an immediate newline missed those.
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1[^\n]*\n(.*?)^\s*\2\s*$",
                     re.DOTALL | re.MULTILINE)
# Three classes, because a heredoc body is not one kind of thing.
# powershell and cmd are the nesting shells on the machine this gate runs on, and
# neither was inspected: `powershell -Command "supabase db push"` was a clean pass.
SHELL_INTERPRETERS = frozenset({"bash", "sh", "zsh", "dash", "ksh",
                                "powershell", "pwsh", "cmd"})
CODE_INTERPRETERS = frozenset({"python", "python3", "node", "ruby", "perl", "php"})

# A SHELL GIVEN -n RUNS NOTHING (board 1PCT-SUPABASE-WRITE-GATE-BLOCKS-HANDOFF-LOOP-IN-
# SKILLS-LIBRARY, 13/11/2026). `bash -n file` reads the file for syntax and executes no
# command: POSIX `set -n`, bash's help "Read commands but do not execute them", and on this
# Mac bash, sh, zsh, dash and ksh each printed nothing for `-n -c 'echo RAN'`. The full check
# read the operand as a script that runs, so scripts/handoff-loop.sh, which lints itself
# (`bash -n scripts/handoff-loop.sh`) and estate-sync.sh (`zsh -n ...`), spent the depth
# budget on files that never execute and was refused. Third block of that script recorded
# in this file, one kind: a word read as run when it is not. An ALLOW-LIST, not a parser:
# every option before the operand must be exactly `-n`; any other option (-i, -c, -x, +n,
# --, a cluster like -nx) or `-n` after the operand keeps the full check.
# THE OUTER SHELL STILL EXPANDS THE WORDS (Codex review of 56903117, P1): in
# `bash -n script <(npx supabase db push)` the calling shell runs the substitution before
# bash starts, so "-n runs nothing" is only true of the segment when NO word of it can run
# a command while it is expanded. Allow-list again: no `$` at all (covers $( ), ${ } and
# ${x@P}, which runs a substitution stored in an earlier, innocent-looking assignment), no
# backtick, no <( or >( anywhere in the segment, prefix assignments included.
_NOEXEC_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_EXPANDS_A_COMMAND = re.compile(r"[$`]|[<>]\(")


def _shell_runs_nothing(name: str, tokens: list[str], seg_tokens: list[str]) -> bool:
    """True only for `<posix shell> -n [-n ...] <operand> ...` whose words expand nothing."""
    if name not in _NOEXEC_SHELLS:
        return False
    if any(_EXPANDS_A_COMMAND.search(word) for word in seg_tokens):
        return False
    saw_n = False
    for token in tokens:
        if token == "-n":
            saw_n = True
            continue
        if token.startswith(("-", "+")):
            return False
        return saw_n
    return False


def full_check_unwraps() -> frozenset[str]:
    """Every program whose argument bash_reason reads as another command or program.

    The early pass (names_database_surface) must never skip a payload one of these
    carries. The parity test builds its cases FROM this set, so a program added to
    any of these tables is tested against the early pass without a second list.
    """
    return (OPAQUE_EXECUTORS | SHELL_INTERPRETERS | CODE_INTERPRETERS
            | frozenset(INLINE_RUNNERS) | REMOTE_SHELLS)


# Commands that consume a heredoc as DATA and will not execute it.
DATA_CONSUMERS = frozenset({"cat", "tee", "git", "mail", "sendmail", "base64", "gzip",
                            "wc", "head", "tail", "sort", "uniq", "grep", "jq", "less",
                            "more", "diff", "patch", "md5", "shasum", "hexdump"})

# A driver reaches a database without ever spelling a URL:
# psycopg2.connect(host='10.1.2.3'). Detected by shape for foreign code only.
FOREIGN_DB_HINT = re.compile(
    r"psycopg2|asyncpg|pg8000|sqlalchemy|create_engine|\.connect\s*\(|"
    r"postgres(?:ql)?://", re.IGNORECASE)
LOCAL_MARKER = re.compile(r"localhost|127\.0\.0\.1|::1", re.IGNORECASE)
# A driver names its target as a keyword argument rather than a URL, so the local
# shortcut below has to read the actual host instead of trusting that the word
# "localhost" appearing somewhere means the call is local. Printing that word was
# enough to hide a connect to production. Found by review 2026-08-29.
HOST_KWARG = re.compile(r"\bhost\s*=\s*['\"]([\w.-]+)['\"]", re.IGNORECASE)

# Used ONLY on foreign-language bodies. Deliberately much tighter than
# WRITE_ANYWHERE: Python is full of words like `create` and `do`, so the loose
# list would block half the estate's scripts. Found by live fire -- shell-parsing
# a Python body treated `PROD = "postgres..."` as a command named PROD.
# `UPDATE "User" SET`, `UPDATE public.users SET`, `UPDATE "public"."User" SET`
# and the shell-escaped \" spelling were all invisible to `update \w+ set`.
_SQL_IDENT = r'(?:\\?"[^"]+\\?"|[\w$]+)(?:\s*\.\s*(?:\\?"[^"]+\\?"|[\w$]+))*'
SQL_WRITE_STATEMENT = re.compile(
    r"\b(?:insert\s+into|update\s+(?:only\s+)?" + _SQL_IDENT + r"\s+set|"
    r"delete\s+from|truncate\b|"
    r"drop\s+(?:table|schema|database|index|view)|"
    r"create\s+(?:table|schema|index|view|database)|alter\s+table|"
    r"grant\s+\w|revoke\s+\w|select\s+[^;]{0,200}?\binto\b)",
    re.IGNORECASE,
)


def split_heredocs(command: str) -> tuple[str | None, list[str]]:
    """Separate a command into shell text and foreign-language bodies.

    The text is None when an unquoted heredoc holds a `case` substitution, whose end cannot
    be found: the caller refuses. Leaving it "to be parsed" refused only while every case in
    a substitution did.

    - A shell interpreter owns it  -> the body IS shell, leave it to be parsed.
    - Another language owns it     -> return it separately for a content check;
                                      shell parsing would produce nonsense.
    - Anything else (cat, tee, a
      commit message)              -> the body is DATA, blank it.
    """
    foreign: list[str] = []
    unbounded = False

    def replace(match: re.Match) -> str:
        nonlocal unbounded
        line_start = command.rfind("\n", 0, match.start()) + 1
        marker_end = command.find("\n", match.start())
        line_tail = command[match.start():marker_end if marker_end != -1 else len(command)]

        # `cat <<'EOF' | bash` -- the OWNER is cat, so the body was blanked as data,
        # but the shell pipes it straight into bash and it executes. Whatever the
        # line pipes into decides the body's nature, not just what precedes `<<`.
        def _owner(text: str) -> str:
            segs = _shell_segments(text)
            return _segment_command(segs[-1])[0] if segs else ""

        owners = [_owner(command[line_start:match.start()])]
        for piped in line_tail.split("|")[1:]:
            owners.append(_owner(piped))

        body = match.group(3)
        if any(o in SHELL_INTERPRETERS for o in owners):
            return match.group(0)
        # With an unquoted delimiter (`<<EOF`) the shell runs every $( ) and backtick in
        # the body BEFORE the owner reads it, whoever the owner is: `cat <<EOF` with
        # `$(npx supabase db push)` in it runs the write (UNI-3385). A blanked or foreign
        # body keeps those substitutions, one per line, for _walk to read; the rest of it
        # stays out of shell parsing. A quoted delimiter (`<<'EOF'`) expands nothing.
        kept = ""
        if not match.group(1):
            inner = _substitutions(body, heredoc=True)
            if inner is None:
                unbounded = unbounded or bool(_CASE_WORD.search(body))
                return match.group(0)  # cannot bound it: leave it to be parsed
            kept = "".join(f"$({text})\n" for text in inner)
        if any(o in CODE_INTERPRETERS for o in owners):
            foreign.append(body)
            return match.group(0).replace(body, kept)
        # POSITIVE PROOF, matching this file's doctrine: blank the body only for a
        # consumer KNOWN not to execute it. Blanking was the permissive action and
        # it was the default, so `psql url -c "SELECT 1" <<EOF DROP TABLE ... EOF`
        # had its DROP erased and the leftover -c SELECT read as clean. An owner we
        # cannot name (an SQL client, or `$BASH`) keeps its body and is parsed.
        if all(o in DATA_CONSUMERS for o in owners if o):
            return match.group(0).replace(body, kept)
        return match.group(0)

    try:
        text = HEREDOC.sub(replace, command)
    except Exception:  # noqa: BLE001
        return command, []  # never let tidying decide the verdict
    return (None if unbounded else text), foreign


# os.path.basename("psql.exe") is "psql.exe", which is in no client set, so every
# Windows-spelled client walked past SQL_CLIENTS on the platform this gate runs on.
# Case is folded too: the sets are lowercase and Windows command names are not.
_WINDOWS_SUFFIXES = (".exe", ".cmd", ".bat", ".com", ".ps1")


def _cmd_name(token: str) -> str:
    name = os.path.basename(token).lower()
    for suffix in _WINDOWS_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _inline_flag(name: str, word: str) -> bool:
    flags = INLINE_RUNNERS.get(name, ())
    return word in flags or (word.startswith("--") and "=" in word and word.split("=", 1)[0] in flags)


def _runs_inline_program(name: str, words: list[str]) -> bool:
    """True when this bun or deno call takes a program as text, after any leading options.

    A first plain word is a subcommand or file (`bun x supabase`, `bun run build`), so the
    program it names is classified as itself.
    """
    for word in words:
        if _inline_flag(name, word):
            return True
        if not word.startswith("-"):
            return False
    return False


def _inline_programs(name: str, words: list[str]) -> list[str]:
    """ONE READER of inline bun and deno programs, for both passes (K6, threads on #185).

    Every word after the flag counts, because options may sit before the program
    (`deno eval --ts '...'`) and a word that is not the program contains no write.
    """
    if not _runs_inline_program(name, words):
        return []
    for index, word in enumerate(words):
        if _inline_flag(name, word):
            attached = [word.split("=", 1)[1]] if word.startswith("--") and "=" in word else []
            return attached + words[index + 1:]
    return []


def _inline_program_writes(body: str) -> bool:
    """ONE predicate for both passes: a surface word is not needed to refuse an inline write."""
    return _foreign_body_writes(body) or bool(SQL_WRITE_STATEMENT.search(body))


def _segment_command(tokens: list[str]) -> tuple[str, list[str]]:
    """Return (command basename, remaining tokens) for one shell segment.

    A wrapper may carry its OWN options before the real command:
    `sudo -u postgres psql ...` stripped `sudo`, stopped on `-u`, and reported the
    command as "-u", so psql was never identified and the write was permitted.
    When a wrapper was stripped, scan on for the first token naming a known client.
    """
    tokens = _runnable(_strip_wrappers(tokens))
    if not tokens:
        return "", []
    name = _cmd_name(tokens[0])
    rest = tokens[1:]
    if _rescans(name, rest):
        for index, token in enumerate(tokens):
            base = _cmd_name(token)
            if _is_the_program(base, tokens[index + 1:]):
                return base, tokens[index + 1:]
    return name, rest


def _segment_programs(tokens: list[str]) -> frozenset[str]:
    """EVERY program this segment may run, under the same rule _segment_command uses.

    _segment_command gives ONE name, the first known one after a wrapper, which is what the
    full check needs. A program set missing from that rescan list was invisible behind a
    wrapper (Codex review of a53e5419: `env -i base64 -d | bash` named the segment "-i"),
    and adding a set to the list could hide another (in `sudo -u base64 bash` the user name
    would win over bash). So the early pass asks this instead.

    THE SAME RULE AT EVERY WORD (Codex review of c8b17482, K7: `docker run --rm alpine echo
    base64 | bash` counted base64, which echo only prints). Walk the words in order; each one
    may be a program; move past it only while it could run the words after it (_rescans, and
    not a printer). So the walk stops at the first program that reads or prints its words:
    `env -i base64 -d` counts base64, `docker run img echo base64` does not.
    """
    return frozenset(map(_cmd_name, _program_words(_runnable(_strip_wrappers(tokens)))))


def _program_words(tokens: list[str], past_option_values: bool = False) -> list[str]:
    """THE walk over the words that may be the program, in order.

    `past_option_values`: a data reader's name that follows an option is that option's value
    (`sudo -u git ./hook.sh`), so the walk for script files goes on past it. After `--` the
    next word is the program, so the walk stops there as usual.
    """
    words: list[str] = []
    for index, token in enumerate(tokens):
        words.append(token)
        name = _cmd_name(token)
        before = tokens[index - 1] if index else ""
        if past_option_values and before.startswith("-") and before != "--":
            continue
        if not _rescans(name, tokens[index + 1:]) or name in _PRINTERS:
            break
    return words


# TWO READINGS ARE LOOSER THAN "every word may count", and both are ALLOW-LISTS: a word is
# marked as data only when the whole shape around it is the proven one. Anything else keeps
# the stricter reading. Both were first written as "drop the word unless ..." and each time a
# shape nobody listed became a pass: `find . -name prisma -exec ./write.sh`, that list piped
# into `xargs`, `'[['; -e $2` (probes and the Codex review of 4541eb84, 03/12/2026).
class _Pattern(str):
    """A `find` test's pattern in a find proven to run nothing and to hand its list on to
    nothing: the program walk leaves it out."""


class _Operand(str):
    """A positional parameter inside one closed `[[ ... ]]`: not an encoded command."""


# `find`'s name and path tests take a PATTERN. `-name prisma` prunes a folder; it runs nothing,
# and reading it as the program refused the estate runner (03/12/2026).
_FIND_PATTERN_TESTS = frozenset({"-name", "-iname", "-path", "-ipath", "-wholename",
                                 "-iwholename", "-regex", "-iregex", "-lname", "-ilname"})
# All else the proven find may carry: tests, operators and printing to stdout. Nothing that
# runs, deletes or writes a file of its own (-exec, -ok, -delete, -fprint, -printf).
_FIND_ONLY_LOOKS = _FIND_PATTERN_TESTS | frozenset({
    "-type", "-maxdepth", "-mindepth", "-prune", "-print", "-print0", "-o", "-or", "-a",
    "-and", "-not", "-depth", "-xdev", "-mount", "-follow", "-newer", "-mtime", "-mmin",
    "-ctime", "-atime", "-size", "-empty", "-perm", "-user", "-group", "-quit",
    "-L", "-H", "-P", "-E", "-x"})
_FIND_AMOUNT = re.compile(r"-\d+[a-zA-Z]?")  # `-mtime -5`, `-size -10k`
# Where the list may go: /dev/null, or a name that ends in a written-out extension. A device
# (`//dev/stdout`, /proc/self/fd/1) or a bare variable could hand the list back to a pipe.
_LIST_FILE = re.compile(r"/dev/null|(?!/*(?:dev|proc)/).*[^/.]\.[A-Za-z][A-Za-z0-9]{0,7}")
# A quoted or escaped `>`, `[[`, `]]` or `find` reads like the real one once the quotes are gone,
# and the ways to write one have no end (`'[['`, `''[[`, `[\[`). So no list of them: the words
# that make a loosened shape must be the same with every quoted character blanked out.
def _blank_quoted(line: str) -> str:
    """`line` (comment-free) with quotes, escapes and everything they protect turned into `_`."""
    out: list[str] = []
    quote = ""  # "'", '"' or "$'"
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
        elif quote:
            if char == "\\" and quote != "'":
                escaped = True
            elif char == quote[-1]:
                quote = ""
        elif char in "'\"":
            quote = "$'" if char == "'" and line[:index].endswith("$") else char
        elif char == "\\":
            escaped = True
        else:
            out.append(char)
            continue
        out.append("_")
    return "".join(out)


def _written_bare(command: str, pairs: list[tuple[list[str], str]]) -> list[list[str]] | None:
    """For each segment, its words as written bare; None when the two readings do not line up."""
    blank = _segment_pairs(command, bare=True)
    if [(len(words), ended) for words, ended in blank] != [(len(w), e) for w, e in pairs]:
        return None
    return [words for words, _ in blank]


def _list_goes_into_a_file(words: list[str], bare: list[str]) -> bool:
    """True when every word of a find only looks, and its stdout goes into a plain file."""
    into_file = False
    for index, word in enumerate(words):
        if _is_punctuation(word):
            if word in ("(", ")"):
                continue
            target = words[index + 1] if index + 1 < len(words) else ""
            if word not in (">", ">>") or bare[index] != word or not _LIST_FILE.fullmatch(target):
                return False
            before = words[index - 1]
            into_file = into_file or before == "1" or not before.isdigit()
        elif (word.startswith("-") and word not in _FIND_ONLY_LOOKS
                and not _FIND_AMOUNT.fullmatch(word)):
            return False
    return into_file


def _mark_find_patterns(pairs: list[tuple[list[str], str]], bare: list[list[str]]) -> None:
    """Mark the patterns of each find that stands alone, is not piped and lists into a file.

    The redirect is what keeps an enclosing `( )`, `{ }`, loop or function from passing the
    list on; a pipe is refused as well, because zsh sends a redirected list down it too.
    """
    for (words, ended), written in zip(pairs, bare):
        if written[0] != "find" or words[1:2] == [")"] or ended == "|":
            continue  # not a find standing alone, or `find)` is a `case` pattern
        if not _list_goes_into_a_file(words, written):
            continue
        for index in range(1, len(words)):
            if words[index - 1] in _FIND_PATTERN_TESTS and not words[index].startswith("-"):
                words[index] = _Pattern(words[index])


def _runnable(words: list[str]) -> list[str]:
    return [word for word in words if not isinstance(word, _Pattern)]


# A SCRIPT RUN BEHIND A WRAPPER OR A PREFIX IS READ LIKE A BARE ONE (03/12/2026). The reader
# looked up the segment's FIRST word, so `env X=1 ./write.sh`, `X=1 ./write.sh`,
# `timeout 5 ./write.sh` and `if ./write.sh` ran a script nobody read.
#
# Programs the gate already judges by name keep that judgement and are not read as files: a
# full path to an interpreter is often a shim script, and the rule for the interpreter is the
# stronger one.
_JUDGED_BY_NAME = (SQL_CLIENTS | READ_CLIENTS | SHELL_INTERPRETERS | CODE_INTERPRETERS
                   | frozenset(INLINE_RUNNERS))


def _is_punctuation(token: str) -> bool:
    return bool(token) and set(token) <= set("();<>|&")


# Programs that run an operand after their own (`lockf <file> <command>` is how this estate
# holds a heavy lock). Used only to find script files; the name rules do not change.
_RUNS_AN_OPERAND = frozenset({"flock", "lockf", "caffeinate"})


def _direct_run_words(tokens: list[str]) -> dict[str, bool]:
    """{word: is it in the program's own place} for each word the shell may run as a file.

    Assignments and shell keywords have a fixed grammar, so the next word is the program.
    A wrapper's own options and operands do not (`timeout 5`, `sudo -u x`, `doppler run --`),
    and neither does a redirection or a `$( )` written in front: there every word that may be
    the program is a candidate, by the same walk the program names use. A candidate that is
    only found by that walk counts when it could run on its own (see _scripts_run).
    """
    words: dict[str, bool] = {}
    starts = [tokens]
    rest = _strip_wrappers(tokens)
    prefix = tokens[:len(tokens) - len(rest)]
    if rest and (_cmd_name(rest[0]) not in DATA_CONSUMERS | _PRINTERS or "(" in prefix):
        # What follows a `)` is a new command place: `X=$(date) ./w.sh`, `(true);./w.sh`.
        starts += [tokens[i + 1:] for i, token in enumerate(tokens)
                   if _is_punctuation(token) and ")" in token]
    for number, part in enumerate(starts):
        if not part:
            continue
        own = number == 0
        words[part[0]] = words.get(part[0], False) or own
        rest = _strip_wrappers(part)
        if not rest:
            continue
        words[rest[0]] = words.get(rest[0], False) or own
        unsure = (any(_cmd_name(t) in WRAPPERS for t in part[:len(part) - len(rest)])
                  or _cmd_name(rest[0]) in _RUNS_AN_OPERAND
                  or rest[0].startswith(("-", "<", ">")) or rest[0].isdigit())
        if unsure:
            for word in _program_words(_runnable(rest), past_option_values=True):
                words.setdefault(word, False)
    return words


def _has_shebang(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"#!"
    except (OSError, ValueError):
        return False


def _scripts_run(tokens: list[str], here: tuple[str, ...]) -> list[tuple[str, str]]:
    """(path, 'shell' | 'code') for each script file this segment may run directly."""
    found: dict[str, str] = {}
    for word, own_place in _direct_run_words(tokens).items():
        if _cmd_name(word) in _JUDGED_BY_NAME:
            continue
        path = _resolve_local_path(word, here)
        kind = _script_kind(path) if path else None
        if not kind:
            continue
        # `npx eslint lib/db.ts` names a source file; without a #! line it cannot run itself.
        if not own_place and kind == "code" and not _has_shebang(path):
            continue
        found[path] = kind
    return list(found.items())


def _script_reason(path: str, kind: str, depth: int, here: tuple[str, ...]) -> str | None:
    """Why running this script file is refused, or None. Reading it can only add a refusal."""
    body, unread = _named_script_body(path, depth)
    if unread:
        return unread
    nested = (bash_reason(body, depth + 1, here) if kind == "shell" else
              (why("program-script-write", "a program reaches a database and contains a write statement")
               if _foreign_body_writes(body) else None))
    return inner(f"in {path}: ", nested) if nested else None


def _ends_case_arm(token: str) -> bool:
    return _is_punctuation(token) and (";;" in token or ";&" in token)


def _case_arm_commands(tokens: list[str]) -> list[list[str]]:
    """The words after each `)` of a segment, up to the next arm end: read IN ADDITION to the
    segment, for every segment from the first `case` on.

    `;;` does not end a segment, and an arm on its own line begins with its pattern, so a
    pattern named like a data reader (`cat) psql ...`) or an earlier arm (`a) bash -n x ;; b)
    psql ...`) hid the command that runs. NO pattern grammar is modelled: a first version
    looked for arm starts and missed `(cat) psql ...` on its own line. An extra reading of
    words that are not a command can only add a refusal.
    """
    arms: list[list[str]] = []
    for index, token in enumerate(tokens):
        if _is_punctuation(token) and ")" in token:
            end = next((i for i in range(index + 1, len(tokens)) if _ends_case_arm(tokens[i])),
                       len(tokens))
            if tokens[index + 1:end]:
                arms.append(tokens[index + 1:end])
    return arms


# echo and printf only print their words (`echo base64 | bash` runs no decoder: Codex review of
# 4715bdaa, K7). They are NOT added to DATA_CONSUMERS, because the full check skips every rule for
# a DATA_CONSUMERS segment, and `echo $(psql -h <remote> -c "DROP ...")` would then skip it.
_PRINTERS = frozenset({"echo", "printf"})


def _strip_wrappers(tokens: list[str]) -> list[str]:
    """The segment's words with leading assignments, wrappers and grouping words removed."""
    tokens = list(tokens)
    while tokens:
        head = tokens[0]
        if "=" in head and not head.startswith("-") and "/" not in head.split("=")[0]:
            tokens = tokens[1:]          # VAR=value prefix
            continue
        if _cmd_name(head) in WRAPPERS:
            # ...unless this runner is about to execute an inline program. `bun` and
            # `deno` are wrappers so that `bun x supabase db push` is stepped over, and
            # that same membership stripped `bun` off `bun -e "<program>"` and left the
            # segment named "-e", which is no known client. Keep the name here so the
            # INLINE_RUNNERS branch below can read the program.
            if _runs_inline_program(_cmd_name(head), tokens[1:]):
                break
            tokens = tokens[1:]
            continue
        # Shell grouping and control words are not commands. `(supabase db push)`
        # named the segment "(" , which is in no client set, so every check below
        # was skipped and the write was permitted -- one character switched this
        # half of the gate off. Same for `{ ...; }`, `if ...; then ...`, `for ...;
        # do ...`. Stripping them lets the known-client scan run.
        if head in GROUPING:
            tokens = tokens[1:]
            continue
        break
    return tokens


# The programs _segment_command looks for past a wrapper (the full check's one name).
_KNOWN_PROGRAMS = SQL_CLIENTS | READ_CLIENTS | SHELL_INTERPRETERS | CODE_INTERPRETERS \
    | frozenset(CLI_READ_SUBCOMMANDS)


def _is_the_program(name: str, rest: list[str]) -> bool:
    """THE one rule for "this word is the program; the words after it are its arguments".

    _segment_command (the full check's one name) and _segment_programs (the early pass's
    program set) both reach it, only through here and _rescans. It had two copies before:
    PR 187 added the bun/deno inline-program rule to _segment_command's copy only, and the
    early pass then counted deno's positional `base64` as a decoder (Codex review of
    754f5ef6, K7). A new rule for what counts as the program belongs here and nowhere else;
    test_both_walks_stop_at_the_same_program fails if the two walks disagree.
    """
    return name in _KNOWN_PROGRAMS or _runs_inline_program(name, rest)


def _rescans(name: str, rest: list[str]) -> bool:
    """THE rule for looking past the head word; _segment_command and _segment_programs share it.

    The rescan used to require `saw_wrapper or name.startswith("-")`, meaning it ran
    only when a name already on the enumerated WRAPPERS list had been stripped. So any
    runner NOT on that list hid the client behind it: 12 of 12 tried permitted the same
    `psql -h <remote> -c "DROP TABLE users"` -- docker, winpty, uvx, pipx, uv, conda,
    kubectl, su, strace, chroot, just, task. docker, winpty, uvx, kubectl, chroot and
    strace are all installed on this box, so `docker run --rm postgres psql -h <prod>
    -c "DROP TABLE users"` was a working remote DROP the gate waved through. Adding
    more names cannot fix an enumeration bug; the rescan is unconditional now.

    It is bounded to a COMMAND POSITION so prose does not start gating work: a client
    name counts only as the first token or immediately after a token that ends a
    command. `echo "psql is the client"` and `grep -rn psql docs/` stay free, and both
    are negative controls in the suite.
    Not rescanned when the leading command CONSUMES its arguments as text rather than
    executing them -- grep, cat, echo, jq and the rest of DATA_CONSUMERS. `grep -rn
    psql docs/` names a client without running one. Quoted prose is already safe for a
    different reason: shlex keeps `echo "psql is the client"` as ONE token, which
    matches no client name. Both are negative controls in the suite.
    """
    return not _is_the_program(name, rest) and name not in DATA_CONSUMERS


def _target_is_local(segment: str, tokens: list[str]) -> bool:
    """True only when the target host is PROVABLY local. Unknown means remote."""
    # EVERY host from EVERY source. Returning on the URL alone meant
    # `psql <local-url> -h <prod> -c <write>` read as local, and libpq lets the
    # CLI flag override the URL, so it connected remotely and was permitted.
    hosts = []
    for match in DB_URL.finditer(segment):
        authority = match.group(1)
        hosts.append(authority.rsplit("@", 1)[-1].split(":")[0])
    # EVERY host, not the first. psql honours the LAST -h, so returning on the
    # first made `psql -h localhost -h prod.host` read as local and permitted a
    # write to production. Any non-local host now makes the whole command remote.
    for index, token in enumerate(tokens):
        if token in ("-h", "--host") and index + 1 < len(tokens):
            hosts.append(tokens[index + 1])
        elif token.startswith("--host="):
            hosts.append(token.split("=", 1)[1])
    if hosts:
        return all(LOCAL_HOST.match(h) for h in hosts)
    return False  # no host we can read -> assume production


# A bundled short option carrying c: -lc, -ec, -euc, -Bc. Both sh and python take
# the NEXT argument as the payload whatever else is bundled with the c, so matching a
# standalone -c only meant `bash -lc \'psql -h prod -c "DROP ..."\'` was never
# inspected -- the most ordinary spelling there is. Requires letters only after the
# single dash, so --command and --config cannot match here.
_BUNDLED_C = re.compile(r"\A-[A-Za-z]*c[A-Za-z]*\Z")


# PowerShell takes -Command (and -c); cmd takes /c or /k. None were recognised, so a
# command nested inside them was never inspected. Review 2026-08-29 round 2.
_COMMAND_FLAGS = frozenset({"-c", "--command", "-command", "/c", "/k", "-file", "-f"})


def _inline_sqls(tokens: list[str]) -> list[str]:
    """EVERY inline payload, not just the first.

    psql accepts repeated -c and mixes them with -f: `psql url -c "SELECT 1"
    -c "DROP TABLE users"` runs both. This used to return on the first match, so a
    harmless leading read acted as a shield for everything after it. Returning the
    whole list lets the caller classify each one; a single write anywhere in the
    invocation is still a write.
    """
    found: list[str] = []
    for index, token in enumerate(tokens):
        if token.lower() in ("/c", "/k") and index + 1 < len(tokens):
            # cmd runs the REST of the line: `cmd /c powershell -e <b64>` runs
            # powershell with its arguments, not the single word "powershell".
            rest = tokens[index + 1:]
            found.append(rest[0] if len(rest) == 1 else shlex.join(rest))
            break
        if (token.lower() in _COMMAND_FLAGS or _BUNDLED_C.match(token)) \
                and index + 1 < len(tokens):
            found.append(tokens[index + 1])
        elif token.startswith("--command="):
            found.append(token.split("=", 1)[1])
    # PowerShell's -EncodedCommand is NOT read here: callers pass partial word lists, so
    # this function cannot know which program runs. _encoded_payloads owns that.
    return found


# The programs that read -EncodedCommand. Only these decode base64 into a command.
POWERSHELLS = frozenset({"powershell", "pwsh"})


_PS_DASHES = "-\u2013\u2014\u2015"


def _ps_switch(token: str) -> tuple[str, str | None] | None:
    """(lower-case switch name, value attached with a colon), or None if not a switch.

    ONE READER of a PowerShell switch (security review threads on #185). PowerShell takes a
    dash, a typographic dash, a doubled dash or a slash, and `name:value` as one word.
    """
    if not token or (token[0] not in _PS_DASHES and token[0] != "/"):
        return None
    body = token[1:]
    if token[0] in _PS_DASHES and body[:1] and body[0] in _PS_DASHES:
        body = body[1:]
    name, colon, value = body.partition(":")
    return name.lower(), (value or None) if colon else None


def _is_ps_encoded_flag(token: str) -> bool:
    """True when PowerShell reads this word as -EncodedCommand.

    PowerShell accepts any unambiguous prefix of a parameter name and documents -e and
    -ec as aliases, so -e, -en, -enc, -encoded and -encodedc all mean -EncodedCommand.
    Three hand lists of spellings drifted apart (K6 in the grill 18 kind table).
    """
    switch = _ps_switch(token)
    return bool(switch and switch[0]) and (
        switch[0] == "ec" or "encodedcommand".startswith(switch[0]))


def _is_ps_text_flag(token: str) -> bool:
    """True when PowerShell reads this word as -Command or -File, in any spelling."""
    switch = _ps_switch(token)
    return bool(switch and switch[0]) and (
        "command".startswith(switch[0]) or "file".startswith(switch[0]))


def _ps_switch_values(words: list[str], wanted) -> list[str]:
    found: list[str] = []
    for index, token in enumerate(words):
        if wanted(token):
            attached = _ps_switch(token)[1]
            if attached:
                found.append(attached)
            elif index + 1 < len(words):
                found.append(words[index + 1])
    return found


def _powershell_words(tokens: list[str]) -> tuple[bool, list[str]]:
    """(is a named PowerShell program, the words PowerShell reads as its own arguments)."""
    name, rest = _segment_command(tokens)
    if name in POWERSHELLS:
        return True, rest
    if tokens and _is_ps_encoded_flag(tokens[0]):
        return False, list(tokens)
    return False, []


def _encoded_payloads(tokens: list[str]) -> list[str]:
    """Decoded text of every -EncodedCommand payload PowerShell would run in ONE segment.

    ONE OWNER for "this base64 is a command", and it does not identify the program by
    itself: _segment_command does, the same owner every other rule uses (it strips
    wrappers such as sudo, and leaves the arguments of grep and other DATA_CONSUMERS
    inert). Decoding happens only when that program is powershell / pwsh, or when the
    segment starts with the flag (the PowerShell tool is itself the interpreter, so it
    can send `-e <b64>` alone). Codex reviews of 7251fea9 and 678ca8bc: `grep -e <b64>`
    and `grep powershell -e <b64>` were refused because a loose word match stood in for
    program identity (kind K7, data read as a command).
    """
    named, words = _powershell_words(tokens)
    found = [text for text in map(_decode_ps_b64, _ps_switch_values(words, _is_ps_encoded_flag))
             if text is not None]
    if named:
        found += _ps_switch_values(words, _is_ps_text_flag)
    return found


def _encoded_unreadable(tokens: list[str]) -> bool:
    """True when PowerShell is given an encoded command this gate cannot decode."""
    named, words = _powershell_words(tokens)
    values = _ps_switch_values(words, _is_ps_encoded_flag)
    if not named:
        values = [value for value in values if not isinstance(value, _Operand)]
    return any(_decode_ps_b64(value) is None for value in values)


_POSITIONAL = re.compile(r"\$(?:\d|\{\d+\})")


def _mark_test_operands(pairs: list[tuple[list[str], str]], bare: list[list[str]]) -> None:
    """Mark the positional parameters of each `[[ ... ]]` that really is one test.

    `[[ -n x && -e "$2" ]]` splits at `&&` and leaves `-e $2`: a file test on a positional
    parameter, not an encoded command (03/12/2026: it refused the estate runner). Proven
    only from a `[[` that starts a command to its `]]`, joined by nothing but `&&` or `||`.
    """
    opened: int | None = None
    for number, (words, ended) in enumerate(pairs):
        written = bare[number]
        first = next((i for i, w in enumerate(words) if w not in GROUPING), None)
        if opened is None and first is not None and written[first] == "[[":
            opened = number
        if opened is None:
            continue
        if "]]" in written:
            for position in range(opened, number + 1):
                inside = pairs[position][0]
                stop = written.index("]]") if position == number else len(inside)
                for index in range(stop):
                    if _POSITIONAL.fullmatch(inside[index]):
                        inside[index] = _Operand(inside[index])
            opened = None
        elif ended not in ("&&", "||"):
            opened = None


def _decode_ps_b64(payload: str) -> str | None:
    try:
        # .NET ignores whitespace inside base64; a stricter reader here hid the payload.
        raw = base64.b64decode("".join(payload.split()), validate=True)
    except Exception:  # noqa: BLE001 — any malformed payload is simply not base64
        return None
    for encoding in ("utf-16-le", "utf-8"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if text.isprintable() or any(ch in text for ch in "\t\r\n"):
            return text
    return None


def _inline_sql(tokens: list[str]) -> str | None:
    payloads = _inline_sqls(tokens)
    return payloads[0] if payloads else None


def _foreign_body_writes(body: str) -> bool:
    """True when foreign-language code both reaches a database and writes.

    Shape-based, because a driver call names a host rather than a URL. A body that
    names only a local target is left alone so local development keeps working.
    A program that runs commands and hands a migration tool a write subcommand
    (`execSync("npx prisma migrate deploy")`) is the same write by another route.
    """
    if _program_runs_migration(body):
        return True
    if not FOREIGN_DB_HINT.search(body) or not SQL_WRITE_STATEMENT.search(body):
        return False
    if LOCAL_MARKER.search(body) and not DB_URL.search(body):
        # Only take the shortcut when every host the body actually NAMES is local.
        # `print('localhost'); connect(host='db.udooys.supabase.co')` used to take it.
        named = HOST_KWARG.findall(body)
        if not named or all(LOCAL_HOST.match(h) for h in named):
            return False
    return not (DB_URL.search(body) and _target_is_local(body, []))


# _http_call_writes reads curl grammar: -X, -d, -T. A request issued from inline
# Python, Node or Ruby carries its verb in the CODE, so the same write scored as a
# read and sailed through -- `python -c 'requests.post(<supabase rest url>)'`
# exited 0 while the identical bare curl exited 2.
FOREIGN_HTTP_WRITE = re.compile(
    r"\.(?:post|put|patch|delete|request)\s*\(|"
    r"method\s*[:=]\s*[\"']\s*(?:POST|PUT|PATCH|DELETE)\s*[\"']|"
    # The verb was only counted as a literal in a `method:` field, so binding it to a
    # variable first hid it: `const m='DELETE'; fetch(url,{method:m})` was permitted
    # while the inline spelling blocked, and `requests.request('DELETE', url)` slipped
    # past `.delete(`. A write verb quoted ANYWHERE in a body that already names a
    # database URL is a write; `_http_call_writes` supplies that URL precondition, so
    # this cannot fire on prose that merely contains the word.
    r"[\"'](?:POST|PUT|PATCH|DELETE)[\"']",
    re.IGNORECASE,
)


def _http_call_writes(segment: str) -> bool:
    """True when an HTTP call to Supabase changes state.

    An explicit -X WINS, so `-X GET ... -d q=1` stays a read and daily work keeps
    running. With no -X, a body flag means curl chose POST (or PUT for -T) and the
    call writes. A verb that is not a known read is a write, so a spelling nobody
    anticipated fails closed instead of sailing through.
    """
    explicit = HTTP_EXPLICIT_METHOD.search(segment) or HTTPIE_METHOD.search(segment)
    if explicit:
        return explicit.group(1).upper() not in HTTP_READ_METHODS
    return bool(HTTP_BODY_FLAG.search(segment))


def _join_continued_lines(command: str) -> str:
    """Remove each unquoted backslash-newline, as the shell does before it splits words.

    17/11/2026 (RA-8388): `git add -- \\<newline>  "scripts/ci/x.sh"` was refused. shlex
    keeps an escaped newline as a token of its own, "\\n" is in SEPARATORS, so every
    continued word became its own command and a file being ADDED was read as a script
    being RUN. The one-line spelling of the same command passed. A backslash-newline is
    not a separator and not data: POSIX removes it outright (XCU 2.2.1).

    What is deliberately NOT joined, because the shell does not join it either:
    - inside single quotes, where a backslash is an ordinary character;
    - inside a comment: a comment ends at its newline whatever its last character is, so
      joining there would pull the NEXT line into the comment and hide a command;
    - after an escaped backslash (`\\\\<newline>`): that is a backslash, then a real newline.
    Inside double quotes the pair is left as it is: it sits inside one argument, never
    between commands, and the readers below already treat a quoted newline as data.

    NAMED LIMIT: a multi-line array literal (`X=(<newline> a<newline> b<newline>)`) is
    still split at its newlines, so a script file named as an element on its own line is
    read as a command. The spelling this gate reads correctly is the one-line array or a
    continued `git add`. Joining it here is not safe: this reader also serves PowerShell,
    where parentheses run what they hold.
    """
    if "\\\n" not in command:
        return command
    out: list[str] = []
    quote: str | None = None
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote == "'":
            out.append(ch)
            if ch == "'":
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            if quote is None and command[i + 1] == "\n":
                i += 2                      # the continuation: gone, as in the shell
                continue
            out.append(command[i:i + 2])    # an escaped character, kept as written
            i += 2
            continue
        if quote == '"':
            out.append(ch)
            if ch == '"':
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (i == 0 or command[i - 1] in _COMMENT_AFTER):
            end = command.find("\n", i)     # a comment: copied whole, up to its newline
            end = n if end == -1 else end
            out.append(command[i:end])
            i = end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_unquoted_newlines(command: str) -> list[str]:
    """Split on newlines that are SEPARATORS, leaving newlines that are DATA alone.

    Splitting raw text on every newline fixed one bug and opened another: a quoted
    multi-line payload -- `psql url -c "-- c<newline>DROP TABLE users"` -- was torn in
    half, each half was untokenisable, `_shell_segments` returned [], and `bash_reason`
    read an empty segment list as "nothing to object to" = PERMIT. So the whole Bash
    half switched off on any multi-line -c. Found by an independent over-block audit,
    reproduced before this fix.

    A newline inside a quote is part of an argument. Only a newline at quote depth zero
    ends a command. Backslash-escaped quotes are honoured so an escaped quote inside a
    literal does not flip the state; inside '...' a backslash is an ordinary character,
    and inside $'...' it escapes again.

    ONE OWNER FOR COMMENTS (03/12/2026): the parts come back without them, and the shlex
    readers have their own comment rule switched off. Two other rules stood here before,
    and neither was the shell's. This reader saw none, so the apostrophe in `# the
    clone's list` opened a quote and glued the lines after it into one command, hiding a
    write behind `grep`. shlex took ANY `#` as a comment, so `ls a#b; <write>` and
    `echo $#; <write>` lost the write. A comment starts only where a word starts.
    """
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = dollar = comment = False
    word_start = True
    for ch in command:
        if comment:
            if ch != "\n":
                continue
            comment = False
        starts, word_start = word_start, False
        after_dollar, dollar = dollar, False
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and quote != "'":
            buf.append(ch)
            escaped = True
            continue
        if quote:
            buf.append(ch)
            if ch == quote[-1]:
                quote = None
            continue
        if ch == "#" and starts:
            comment = True
            continue
        if ch in ("'", '"'):
            quote = "$'" if ch == "'" and after_dollar else ch
            buf.append(ch)
            continue
        dollar = ch == "$" and not after_dollar  # `$$'a'` is the PID, then a plain quote
        word_start = ch in _COMMENT_AFTER
        if ch == "\n":
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf))
    return parts


_COMMENT_AFTER = " \t\n;&|()<>"  # a `#` after one of these, unquoted, starts a comment


# ---------------------------------------------------------------------------------------
# ONLY DATABASE COMMANDS ARE THIS GATE'S BUSINESS (grill 18, 07/11/2026).
#
# The shell half used to judge EVERY Bash command and refuse what it could not read. Its
# own audit log held 573 blocks, 269 of them "cannot read the command" and 50 "built by
# substitution" - almost all on commands with no database in them, such as a WSL loop of
# `gh api rate_limit` calls and a probe script on a /mnt/c path. Meanwhile the same command
# ran unchecked through the PowerShell tool, because only the Bash matcher was registered.
# So the gate over-blocked and still had a gap, and each round added a rule.
#
# The rule now: a shell command (Bash or PowerShell, one rule) is checked only when it, or
# a script file it names, NAMES A DATABASE SURFACE - a PostgreSQL client, the supabase CLI
# or a migration tool, a *.supabase.* or api.supabase.com host, a postgres URL, or a
# database driver. Such a command gets the full check below, unchanged, including its
# fail-closed refusals. Everything else is left to Claude Code's own permission system and
# the auto-mode classifier, which read every command with a model.
#
# NAMED LIMIT: a database reached with no surface named anywhere this gate can read - a
# connection string only in an environment variable passed to an unknown program, or a
# script it cannot find at all (a path inside WSL's own filesystem) - is not seen here.
# A script it finds but cannot read whole (over the size cap) counts as a database
# surface and gets the full check (independent review of 34a601ae). The lock that
# closes both is a read-only database login, so the database itself refuses the write:
# see ~/.claude/skills/supabase-write-gate/references/read-only-db-login.md.
#
# NAMED LIMIT K1 (07/11/2026, repeated-finding rule): the early pass reads shell text, and no
# reader of shell text is the shell. Review round 2 on cd4450a2 found three more spellings that
# name a database client only after the shell runs: `ps$''ql` (ANSI-C quotes), PowerShell
# `& ('ps'+'ql')` (string joining) and `command cd sub && bash write.sh` (cd spelled another
# way). These are NOT patched one by one and are NOT tested for again. The lock that sees every
# spelling is the read-only database login above; until Phill creates it per project, this
# gate refuses the plain spellings only. Recorded in hooks/control-register.json.
#
# The surface list is BUILT FROM the client sets this file already keeps, so it cannot
# drift from what the full check knows how to classify.
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
_SURFACE_WORDS = sorted(SQL_CLIENTS | READ_CLIENTS | frozenset(CLI_READ_SUBCOMMANDS),
                        key=len, reverse=True)
DB_SURFACE = re.compile(
    r"(?<![\w-])(?:" + "|".join(re.escape(w) for w in _SURFACE_WORDS) + r")(?![\w-])"
    + "|" + DB_URL.pattern + "|" + SUPABASE_REST.pattern + "|" + SUPABASE_MGMT.pattern
    + "|" + FOREIGN_DB_HINT.pattern,
    re.IGNORECASE)
# Files whose contents are commands. Shell-family bodies are classified as shell; the code
# family is classified as foreign code, the same way an inline -c body is.
_SHELL_SCRIPT_SUFFIXES = (".sh", ".bash", ".zsh", ".ksh", ".ps1", ".psm1", ".cmd", ".bat")
_CODE_SCRIPT_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php")
_SCRIPT_MAX_BYTES = 1_000_000


def _resolve_local_path(token: str, bases: tuple[str, ...] = ()) -> str | None:
    """An existing file for this token, trying the spellings other shells use for it.

    git-bash writes C:\\x as /c/x and WSL writes it as /mnt/c/x; Windows Python can open
    neither. The /mnt form was patched once by hand on this PC (a .bak file records it) and
    came back, because the fix never reached the repo. One resolver, used everywhere.
    `bases` are directories the command `cd`s into first: `cd sub && bash write.sh` runs
    sub/write.sh (independent review of 34a601ae).
    """
    token = token.strip().strip("\"'")
    if not token or token.startswith("-") or len(token) > 1024:
        return None
    # Last cd is the shell's cwd. Trying the pre-cd path first let a harmless
    # file in the starting directory hide the script that actually runs
    # (`cd sub && python migrate.py` with a decoy migrate.py in cwd).
    abs_token = os.path.isabs(token) or (len(token) > 1 and token[1] == ":")
    candidates: list[str] = []
    if not abs_token and bases:
        candidates.append(os.path.join(bases[-1], token))
    candidates += [token, os.path.expanduser(token)]
    if not abs_token:
        candidates += [os.path.join(base, token) for base in bases[:-1]]
    for pattern in (r"^/mnt/([A-Za-z])/(.*)$", r"^/([A-Za-z])/(.*)$"):
        match = re.match(pattern, token)
        if match:
            candidates.append(match.group(1).upper() + ":/" + match.group(2))
    for candidate in candidates:
        try:
            if Path(candidate).is_file():
                return candidate
        except (OSError, ValueError):
            continue
    return None


def _script_kind(path: str) -> str | None:
    """'shell', 'code' or None. A file with no known suffix counts by its #! line."""
    lower = path.lower()
    if lower.endswith(_SHELL_SCRIPT_SUFFIXES):
        return "shell"
    if lower.endswith(_CODE_SCRIPT_SUFFIXES):
        return "code"
    try:
        with open(path, "rb") as handle:
            first = handle.readline(200)
    except (OSError, ValueError):
        return None
    if not first.startswith(b"#!"):
        return None
    return "code" if re.search(rb"python|node|ruby|perl|php|deno|bun", first) else "shell"


def _read_script(path: str) -> str | None:
    try:
        if Path(path).stat().st_size > _SCRIPT_MAX_BYTES:
            return None
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None


def _named_script_body(path: str, depth: int) -> tuple[str | None, str | None]:
    """Body of an invoked script, or a reason it cannot be classified.

    Unreadable (oversize, IO) and depth exhaustion are the same kind: this gate
    cannot see what will run, so it must not permit (security review of 59ad0e9).
    """
    if depth >= 3:
        return None, why("nested-too-deep-script", f"in {path}: nested deeper than this gate reads, so a write "
                         "inside cannot be classified")
    body = _read_script(path)
    if body is None:
        return None, why("script-unreadable", f"in {path}: a named script this gate cannot read "
                         f"(unreadable or larger than {_SCRIPT_MAX_BYTES} bytes)")
    return body, None


# THE CD TARGET IS A WORD FROM _shell_segments, NEVER RE-READ TEXT (UNI-3383). This used to
# re-join the segment's words with spaces and run a regex over the result. The quotes were
# gone by then, so `cd '<a b>/sub' && ./write.sh` moved into `<a`, write.sh resolved nowhere,
# and a migration push was allowed only because the folder name had a space. A quoted
# argument holding `; cd <dir>` read as a cd too. The shlex words are the one reader: the
# segment's first word is the cd, one option word (`-P`, `-Path`) may follow, then the target.
_CD_WORDS = frozenset({"cd", "pushd", "set-location", "sl"})
_CD_OPTION = re.compile(r"-\w+")


def _cd_target(tokens: list[str]) -> str | None:
    """The folder this segment changes into, read from its shell words; None if no cd."""
    if len(tokens) < 2 or tokens[0].lower() not in _CD_WORDS:
        return None
    args = tokens[1:]
    if len(args) > 1 and _CD_OPTION.fullmatch(args[0]):
        args = args[1:]
    return args[0]


def _cd_targets(tokens: list[str], depth: int = 0) -> list[str] | None:
    """Every folder this segment moves the shell into, in order; None when it cannot tell.

    `eval` (and PowerShell iex, which _powershell_as_posix spells eval) runs its words as
    shell text in THIS shell, so `eval "cd sub"; ./write.sh` runs sub/write.sh. eval joins
    its words with spaces itself, so that text is read by _shell_segments, the same reader.

    Past the depth cap it returns None, never []: an empty list said "no cd" for an eval
    it had not read, so four nested evals hid a cd and the script ran from the wrong
    folder (review of 5c4e6516). The caller marks the segment unread, which refuses.
    """
    target = _cd_target(tokens)
    if target is not None:
        return [target]
    if tokens and tokens[0] == "eval":
        if depth >= 3:
            return None
        out: list[str] = []
        for seg in _shell_segments(" ".join(tokens[1:])):
            inner = _cd_targets(seg, depth + 1)
            if inner is None:
                return None
            out.extend(inner)
        return out
    return []


# THE EARLY PASS MAY FIRE ONLY WHEN THE GATE IS SURE (independent review of 34a601ae).
# names_database_surface() lets a command skip the full check, so a wrong "no" is a hole.
# The review found three: `p"sql"` and `npx s"upabase"` (the shell removes the quotes, the
# regex did not), PowerShell `ps`ql` (PowerShell removes the backtick), and scripts the
# pass could not read (no suffix and no #! line, over the size cap, or relative to a `cd`).
# Each is the same kind as the release hook's: the text was read, not the command the
# shell runs. So the surface test reads the command as the shell will run it, a file it
# cannot read counts as a possible database, and PowerShell is translated once, by
# _powershell_as_posix, for both this pass and the full check.
# Security review of bb6ec299: the pass also has to run the payload decoders the full
# check already has (-EncodedCommand UTF-16LE, decode-then-execute inline programs).
# Opaque wrappers with no decoder (`eval "$(cat …)"`) stay a non-database pass.
_SHELL_GLUE = re.compile(r"[\"'\\`]|\$\(\s*\)")
_MAX_NAMED_FILES = 20

# DECODE-THEN-EXECUTE IS ONE KIND, WHATEVER DOES THE DECODING (adoption review of 59ad0e9).
# 59ad0e9 gave the early pass the python/node decoders only, so `echo <b64> | base64 -d | bash`,
# `eval "$(... | base64 -d)"` and PowerShell `[Convert]::FromBase64String(...) | iex` skipped a
# full check that refuses them (a stdin-fed shell, eval, iex). One predicate owns the kind: text
# is decoded (a code decoder or a shell decoder) and something runs text (a code executor, a
# shell, eval/source/iex). It only sends the command to the full check; it never refuses alone.
# A SHELL DECODER AND A SHELL RUNNER ARE PROGRAMS, NAMED BY _walk (post-merge Codex reviews of
# cdd35fa3 and 4715bdaa). Searching the raw text for them was a second owner of program identity
# and failed both ways: K6, a spelling it did not know (`base64 -di`, `base64.exe`, `xxd.exe`), and
# K7, a word that was only data (`echo base64 | bash`). Now the shell half reads only the program
# of each segment _walk gives (_segment_command -> _cmd_name: path, .exe/.cmd/.bat and case already
# handled), including segments inside $( ), <( ) and backtick substitutions. No option is read.
# The code half (a decoder call inside an inline program's text) stays a text search: that text
# is a program body, not shell structure.
SHELL_DECODERS = frozenset({"base64", "base32", "basenc", "openssl", "xxd", "uudecode"})
_TEXT_RUNNERS = SHELL_INTERPRETERS | OPAQUE_EXECUTORS | {"iex", "invoke-expression"}
_RUNS_TEXT = re.compile(
    r"(?<![\w.-])(?:bash|sh|zsh|dash|ksh|pwsh|powershell|cmd|eval|source|iex|"
    r"invoke-expression)(?![\w.-])|(?:^|[;&|(]\s*)\.\s", re.IGNORECASE)


def decodes_then_runs(command: str) -> bool:
    """True when an inline program's text decodes something and something runs text."""
    return bool(DECODE_THEN_EXECUTE.search(command)
                and (EXECUTES.search(command) or _RUNS_TEXT.search(command)))


# UNI-3385. A command substitution runs BEFORE the command whose word it sits in, so its body
# is a command in its own right. It was read only by accident: unquoted, shlex split `$(` into
# separate words and a wrapper rescan sometimes walked on into the body's program. Behind a
# data reader (`cat <(npx supabase db push)`), a shell or interpreter branch that stops early
# (`bash ok.sh $(...)`), or double quotes (`ls "$(...)"`), nothing read it, and 10 of 16
# spellings of a write passed. Now this is THE reader of substitutions: _walk gives every body
# to the same rules as any other segment, at the same depth, so no branch can stop before it.
# A body is classified, never refused for existing: a harmless "$(git rev-parse HEAD)" passes.
_MAX_SUBSTITUTION_NESTING = 8
# `case x in a) ...` closes a parenthesis the shell does not count, so the matcher below ends
# the body early. Where the `$(`, `<(` or `>(` is UNQUOTED that is safe: the text after the
# early end is lexed in the same unquoted state the substitution itself has, it is already
# part of the command's own words, and _case_arm_commands reads every arm. Inside quotes, a
# heredoc body or backticks none of that holds, so such a body stays unreadable (03/12/2026:
# the blanket refusal also refused the unquoted form, and with it the estate runner).
_CASE_WORD = re.compile(r"(?:^|[\s;&|(])case\s")


def _skip_backticks(text: str, i: int) -> int | None:
    """Index of the backtick closing the one at text[i], or None when it is unterminated."""
    j = i + 1
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == "`":
            return j
        j += 1
    return None


_PUNCTUATION = "();<>|&"  # what shlex(punctuation_chars=True) groups into one token
_HEREDOC_MARK = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1")


def _skip_heredoc_bodies(text: str, i: int, delimiters: list[str]) -> int | None:
    """Index just past the heredoc bodies that start at text[i], or None if one never ends."""
    for delimiter in delimiters:
        while True:
            end = text.find("\n", i)
            line = text[i:] if end < 0 else text[i:end]
            i = len(text) if end < 0 else end + 1
            if line.strip() == delimiter:
                break
            if end < 0:
                return None
    return i


def _substitutions(text: str, heredoc: bool = False) -> list[str] | None:
    """The command text of every substitution the shell runs when it reads `text`."""
    groups = _substitutions_by_segment(text, heredoc)
    return None if groups is None else [body for group in groups for body in group]


def _substitutions_by_segment(text: str, heredoc: bool = False) -> list[list[str]] | None:
    """Every substitution the shell runs when it reads `text`, grouped by segment.

    $( ) and backticks run unquoted and inside double quotes; <( ) and >( ) run unquoted;
    nothing runs inside single quotes or a comment. In an unquoted-delimiter heredoc body
    (`heredoc`), quote characters are data and only $( ) and backticks run. Outermost bodies
    only: _walk reads each body in turn. None when one is unterminated or cannot be bounded.

    The groups follow _shell_segments' split (a separator token or a line break outside
    quotes, empty segments dropped), so _walk can read each body in the folder of the
    segment it sits in. A count that differs from _shell_segments' is _walk's to handle.
    """
    scanned = _lex(text, 0, heredoc=heredoc, nested=False)
    return None if scanned is None else scanned[0]


def _lex(text: str, i: int, heredoc: bool = False,
         nested: bool = False) -> tuple[list[list[str]], int] | None:
    """THE lexer for substitutions (UNI-3385): one owner of quotes, escapes, comments,
    heredoc bodies, arithmetic and parentheses, for finding bodies AND for ending them.

    Codex review of d72344fb found a body ended by a `)` inside a comment, which the shell
    ignores, so the write on the next line was never read; a `)` in a `case` pattern did the
    same. Both came from a second scanner that ended bodies with rules of its own. Now the
    scan that finds a body is the scan that ends it.

    nested=False: scan a whole command; returns (groups, len(text)).
    nested=True: text[i] is the first character of a $( ), <( ) or >( ) body; returns
    ([], index of its closing parenthesis), or None when it is never closed.
    """
    groups: list[list[str]] = [[]]
    content = False  # the current segment has a word in it
    quote = None
    depth = 1
    pending: list[str] = []  # heredoc delimiters whose bodies start at the next line break

    def new_segment() -> None:
        nonlocal content
        if content:
            groups.append([])
        content = False

    def found(body: str) -> bool:
        """Record a body; an UNQUOTED one splits the outer text for shlex too, so count it."""
        if nested:
            return True
        groups[-1].append(body)
        if heredoc or quote is not None:
            return True
        inner = _lex(body, 0)
        if inner is None:
            return False
        for _ in range(len(inner[0]) - 1):
            groups.append([])
        return True

    while i < len(text):
        char = text[i]
        if quote == "'":
            if char == "'":
                quote = None
            i += 1
            continue
        if char == "\\":
            content = True
            i += 2
            continue
        if not heredoc and quote is None:
            if char == "\n":
                new_segment()
                i += 1
                if pending:
                    # A heredoc body is data to this scan: its parentheses close nothing. Its
                    # substitutions are read when _walk splits this body's heredocs.
                    after = _skip_heredoc_bodies(text, i, pending)
                    if after is None:
                        return None
                    i, pending = after, []
                continue
            if char == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
                end = text.find("\n", i)  # a comment: nothing in it runs or closes
                i = len(text) if end < 0 else end
                continue
            if nested:
                mark = _HEREDOC_MARK.match(text, i) if not text.startswith("<<<", i) else None
                if mark:
                    pending.append(mark.group(2))
                    i = mark.end()
                    continue
                if char == "(":
                    depth += 1
                    i += 1
                    continue
                if char == ")":
                    depth -= 1
                    if depth == 0:
                        return [], i
                    i += 1
                    continue
            elif char in _PUNCTUATION and not (char in "<>" and text.startswith("(", i + 1)):
                # One shlex token. It stops before a <( or >( so that no process
                # substitution is ever stepped over; a token split differently from shlex
                # only makes the segment count disagree, and _walk then reads every body
                # in every folder.
                end = i
                while (end < len(text) and text[end] in _PUNCTUATION
                       and not (text[end] in "<>" and text.startswith("(", end + 1))):
                    end += 1
                if text[i:end] in SEPARATORS:
                    new_segment()
                else:
                    content = True
                i = end
                continue
        if not char.isspace():
            content = True
        if not heredoc and quote is None and text.startswith("$'", i):
            end = i + 2  # ANSI-C quoting: a single-quoted string with backslash escapes
            while end < len(text) and text[end] != "'":
                end += 2 if text[end] == "\\" else 1
            if end >= len(text):
                return None
            i = end + 1
            continue
        if not heredoc and char == "'" and quote is None:
            quote = "'"
        elif not heredoc and char == '"':
            quote = None if quote == '"' else '"'
        elif char == "`":
            end = _skip_backticks(text, i)
            if end is None or _CASE_WORD.search(text[i + 1:end]):
                return None
            if not found(re.sub(r"\\([`$\\])", r"\1", text[i + 1:end])):
                return None
            i = end
        elif text.startswith("$((", i):
            # Arithmetic is not a command, but a $( ) inside it is still found. Nested, its
            # two parentheses are counted so its `))` closes them and not the body.
            if nested and quote is None:
                depth += 2
            i += 3
            continue
        elif text.startswith("$(", i) or (not heredoc and quote is None and char in "<>"
                                           and text.startswith("(", i + 1)):
            inner = _lex(text, i + 2, nested=True)
            if inner is None:
                return None
            end = inner[1]
            if (heredoc or quote is not None) and _CASE_WORD.search(text[i + 2:end]):
                return None  # the end of this body cannot be found (see _CASE_WORD)
            if not found(text[i + 2:end]):
                return None
            i = end
        i += 1
    if nested:
        return None
    if not content:
        groups.pop()  # a trailing separator or blank line ends no segment
    return groups, i


def _program_names(segments: list) -> set[str]:
    """Every program _walk says these segments may run; it already walked every substitution."""
    names: set[str] = set()
    for seg in segments:
        names |= seg.programs
    return names


def shell_decoder_feeds_runner(segments: list) -> bool:
    """True when a shell decoder program and a program that runs text share this command."""
    names = _program_names(segments)
    return bool(names & SHELL_DECODERS) and bool(names & _TEXT_RUNNERS)


def _decode_ps_backticks(command: str) -> str:
    """Remove PowerShell's backtick escape, which a single-quoted string does not have."""
    out: list[str] = []
    quote = None
    index = 0
    while index < len(command):
        char = command[index]
        if char == "`" and quote != "'" and index + 1 < len(command):
            out.append(command[index + 1])
            index += 2
            continue
        if char in "'\"":
            quote = None if quote == char else (quote or char)
        out.append(char)
        index += 1
    return "".join(out)


def _powershell_as_posix(command: str) -> str:
    """A PowerShell command as the POSIX reader below must see it.

    The backtick is PowerShell's escape (`ps`ql` runs psql), Invoke-Expression and iex run
    their text the way eval does, and a backslash is a path separator, not an escape.
    """
    command = _decode_ps_backticks(command)
    command = re.sub(r"(?<![\w-])(?:Invoke-Expression|iex)(?![\w-])", "eval", command,
                     flags=re.IGNORECASE)
    return command.replace("\\", "\\\\")


class _Segment(NamedTuple):
    tokens: list[str]       # the words, as the shell splits them
    text: str               # " ".join(tokens)
    here: tuple[str, ...]   # the cd stack when THIS segment runs: earlier cds only
    name: str               # the program, from _segment_command
    rest: list[str]         # its arguments
    files: list[str]        # every word naming an existing local file, resolved at `here`
    payloads: list[str]     # inline (-c, /c, --command=) and PowerShell-encoded payloads
    unread: bool            # PowerShell was given an encoded command that cannot be decoded
    programs: frozenset[str] = frozenset()  # every program it may run (_segment_programs)


def _walk(command: str, bases: tuple[str, ...] = (),
          _nesting: int = 0) -> tuple[list[_Segment] | None, list[str]]:
    """THE reader of shell structure for BOTH passes.

    K6 (the early pass and the full check disagree) hit four times on grill 18: encoded
    payloads, cd bases, -e / -en, and a LATER cd resolving an earlier script (codex review
    of 2808e67b: `bash write.sh && cd sub` passed). Each time the early pass had its own
    reader of programs, paths or folders. Now neither pass reads shell text itself:
    bash_reason and names_database_surface both take segments from here, in execution
    order, with the folder each one runs in. Returns (None, bodies) when the text cannot
    be tokenised; the second item is the foreign-language heredoc bodies.
    """
    command, foreign = split_heredocs(command)
    if command is None or not _tokenisable(command):
        return None, foreign
    groups = _substitutions_by_segment(command)
    if groups is None or (any(groups) and _nesting >= _MAX_SUBSTITUTION_NESTING):
        return None, foreign
    cwd = list(bases)
    armed = list(bases)  # cwd, also following a cd written in a `case` arm
    segments: list[_Segment] = []
    arms: list[_Segment] = []  # extra readings of a `case`, judged as well as the segments
    in_case = False
    pairs = _segment_pairs(command)
    bare = _written_bare(command, pairs)
    if bare is not None:
        _mark_test_operands(pairs, bare)
        if not _nesting:  # inside a substitution a find's list becomes part of a command
            _mark_find_patterns(pairs, bare)
    for seg_tokens, _ in pairs:
        if not seg_tokens:
            continue
        targets = _cd_targets(seg_tokens)
        too_deep = targets is None
        _follow(cwd, targets or [])
        _follow(armed, targets or [])
        here = tuple(cwd)
        segments.append(_segment(seg_tokens, here, too_deep))
        in_case = in_case or "case" in seg_tokens
        if not in_case:
            continue
        # Only one arm runs, so a cd in an arm never moves `cwd`: the later segments are read
        # in both places, which can only add a refusal.
        for arm in _case_arm_commands(seg_tokens):
            moves = _cd_targets(arm)
            _follow(armed, moves or [])
            arms.append(_segment(arm, tuple(armed), moves is None))
        if armed != cwd:
            arms.append(_segment(seg_tokens, tuple(armed), False))
    # Every substitution body is a command of its own, read at the same depth as the command
    # around it (UNI-3385), in the folder of the segment it sits in. When the text-level
    # grouping does not line up with the segments, each body is read in every folder the
    # command visits: an extra folder can only add a refusal, never hide a write. A cd inside
    # a body runs in a subshell, so it never moves the folder of the segments after it.
    # The bodies come FIRST in the list, because the shell runs them before the command.
    every = list(dict.fromkeys([tuple(bases)] + [seg.here for seg in segments]))
    # Placement is trusted only when the counts agree AND each body's first word is in the
    # segment it was placed in; counts that agree by coincidence fall back to every folder.
    if len(groups) == len(segments) and all(
            not body.split() or body.split()[0] in seg.text
            for group, seg in zip(groups, segments) for body in group):
        placed = [(body, [seg.here]) for group, seg in zip(groups, segments) for body in group]
    else:
        placed = [(body, every) for group in groups for body in group]
    first: list[_Segment] = []
    for body, folders in placed:
        for here in folders:
            inner, more = _walk(body, here, _nesting + 1)
            foreign.extend(more)
            if inner is None:
                return None, foreign
            first.extend(inner)
    return first + segments + arms, foreign


def _follow(stack: list[str], targets: list[str]) -> None:
    """Move a cd stack into each target in order."""
    for target in targets:
        if os.path.isabs(target) or (len(target) > 1 and target[1] == ":") or not stack:
            stack.append(target)
        else:
            stack.append(os.path.join(stack[-1], target))


def _segment(tokens: list[str], here: tuple[str, ...], too_deep: bool) -> _Segment:
    """One run of words as both passes see it."""
    name, rest = _segment_command(tokens)
    files = [path for path in (_resolve_local_path(t, here) for t in tokens) if path]
    payloads = _inline_sqls(tokens) + _encoded_payloads(tokens)
    return _Segment(tokens, " ".join(tokens), here, name, rest, files, payloads,
                    _encoded_unreadable(tokens) or too_deep,
                    _segment_programs(tokens) | {name})


def names_database_surface(command: str, depth: int = 0,
                           bases: tuple[str, ...] = ()) -> bool:
    """True when this command, or a file it names, names (or may name) a database surface.

    Reads no shell structure itself: programs, folders, files and payloads come from
    _walk, the reader bash_reason uses. Its one question per segment is "does this, or
    what it runs, name a database surface?"
    """
    if DB_SURFACE.search(command) or DB_SURFACE.search(_SHELL_GLUE.sub("", command)):
        return True
    # bash_reason already refuses an inline program that decodes text and then
    # executes it. A wrong "no" here skips that check, so the same shape must
    # count as a surface (security review of bb6ec299).
    if decodes_then_runs(command):
        return True
    if depth >= 3:
        return True  # cannot prove absence; let the full check refuse
    segments, _ = _walk(command, bases)
    if segments is None:
        return True  # the full check refuses what it cannot tokenise; never skip it
    if shell_decoder_feeds_runner(segments):
        return True  # decoded text reaches a shell, eval or iex: what runs is hidden
    named = 0
    for seg in segments:
        if seg.unread or any(map(_inline_program_writes, _inline_programs(seg.name, seg.rest))):
            return True  # the full check refuses both; never skip it
        for path in seg.files:
            named += 1
            if named > _MAX_NAMED_FILES:
                return True  # more files than this pass reads: let the full check decide
            # Any named file is read, not only one with a script suffix or a #! line. One
            # this pass cannot read whole is a possible database, never a proven absence.
            body = _read_script(path)
            if body is None or names_database_surface(body, depth + 1, seg.here):
                return True
        for payload in seg.payloads:
            if names_database_surface(payload, depth + 1, seg.here):
                return True
    return False


def _tokenisable(command: str) -> bool:
    """False when shlex cannot split this command at all.

    Distinguishes "nothing to object to" from "could not read it". Those
    produced the identical empty segment list, and the gate treated both as
    permission.
    """
    try:
        _words("\n".join(_split_unquoted_newlines(command)))
        return True
    except ValueError:
        return False


# RA-8946 (09/12/2026): the one sanctioned migration path. A walk needs a migrated local
# database, and every migration command was refused because the text cannot prove where it
# lands: RestoreAssist's prisma.config.ts prefers DIRECT_URL from .env over an inline
# DATABASE_URL, so `DATABASE_URL=<loopback> prisma migrate deploy` can still migrate
# production, and a loopback port can be a tunnel. That stays refused. The launcher below
# starts its own container on 127.0.0.1, proves it is still that container, and runs one
# allow-listed migration under sandbox-exec confined to that port. It is recognised only at
# its installed path beside this hook, run by a trusted interpreter as
# `<absolute python3> -I -S <absolute or ~ path to the launcher>`: -I ignores PYTHON* variables
# and the current folder, -S skips site (sitecustomize), so no code of the caller's runs before
# the launcher confines its child (Codex discovery round 1, RA-8946). A copy anywhere else, or
# a bare `python3` found on PATH, is an ordinary script. The command around it is an
# allow-list, not a list of known tricks: every other segment must be a plain `cd` to a
# literal folder (_launcher_alone), so no variable, function, alias or sourced file defined
# in the same command can change what the launcher's words run.
LAUNCHER_PARTS = ("skills", "supabase-write-gate", "scripts", "throwaway_db.py")
TRUSTED_PYTHONS = ("/usr/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3")
ENV_SPLIT_FLAGS = ("-S", "--split-string")


def _launcher() -> str:
    """The launcher's real path, anchored to this hook's own real location."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    return os.path.realpath(os.path.join(root, *LAUNCHER_PARTS))


def _plain_cd(seg_tokens: list[str]) -> bool:
    """True for `cd` or `cd <literal folder>`: nothing it names is computed or run."""
    words = list(seg_tokens)
    return (bool(words) and words[0] == "cd" and len(words) <= 2
            and not any(ch in word for word in words[1:] for ch in "$`*?[{~"))


def _launcher_alone(segments: list) -> bool:
    """True when the command is the launcher and nothing else but plain `cd`s."""
    return (any(_runs_launcher(seg.tokens) for seg in segments)
            and all(_runs_launcher(seg.tokens) or _plain_cd(seg.tokens) for seg in segments))


def _env_split_payload(seg_tokens: list[str]) -> str | None:
    """The command string `env -S '<command>'` runs, or None. The wrapper reader drops `env`
    and names the segment after its flag, so the string was never read as a command."""
    words = list(seg_tokens)
    for index, word in enumerate(words):
        if _cmd_name(word) != "env":
            continue
        rest = words[index + 1:]
        for at, flag in enumerate(rest):
            if flag in ENV_SPLIT_FLAGS:
                return " ".join([rest[at + 1], shlex.join(rest[at + 2:])]) if at + 1 < len(rest) else ""
            if flag.startswith("--split-string="):
                return " ".join([flag.split("=", 1)[1], shlex.join(rest[at + 1:])])
            if flag.startswith("-S"):
                return " ".join([flag[2:], shlex.join(rest[at + 1:])])
            if not flag.startswith("-") and "=" not in flag:
                break
    return None


# Each code interpreter's own inline-program flags. Kept apart from _COMMAND_FLAGS because
# `-e` means something else to psql (echo); `node -e '...'` was never read before RA-8946.
INTERPRETER_PROGRAM_FLAGS = {"node": ("-e", "--eval", "-p", "--print"), "ruby": ("-e",),
                             "perl": ("-e", "-E"), "php": ("-r",)}


STRING_LITERAL = re.compile(r"\"([^\"\n]*)\"|'([^'\n]*)'")
LIST_LITERAL = re.compile(r"\[([^\[\]\n]*)\]")
QUOTED_WORD = re.compile(r"[\"']([^\"'\s]+)[\"']")
PACKAGE_RUNNERS = frozenset({"npx", "pnpm", "pnpx", "yarn", "npm", "bunx", "bun"})


def _interpreter_programs(name: str, words: list[str]) -> list[str]:
    """The inline programs a code interpreter is given by its own flags."""
    flags = INTERPRETER_PROGRAM_FLAGS.get(name, ())
    found = [words[i + 1] for i, word in enumerate(words[:-1]) if word in flags]
    return found + [word.split("=", 1)[1] for word in words
                    if word.startswith("--") and word.split("=", 1)[0] in flags and "=" in word]


CALLEE = re.compile(r"[\w.$]+\s*$")


def _is_subscript(body: str, bracket: int) -> bool:
    """`x[...]`: a `[` straight after a name, a closing bracket or a quote indexes, it lists nothing.

    A dictionary lookup keyed by a tool name was read as a one-word command list (10/12/2026).
    A list after a keyword such as return keeps its space before the bracket, so it still lists.
    """
    return bracket > 0 and (body[bracket - 1].isalnum() or body[bracket - 1] in "_)]\"'`")


def _bare_word_is_command(body: str, start: int, end: int) -> bool:
    """Whether a one-word string literal stands where a command's first word stands.

    A word with nothing after it inside its own quotes is a command only as an element of a
    list (after an opening bracket or a comma), or as the first argument of a call that runs
    commands. Anywhere else it is a name: a path part, a mapping key, a compared or printed
    value (10/12/2026: the folder name in pr_release_gate.py refused every run of it). A list
    element still counts, because the list may be extended later with the real arguments or
    span several lines, and so does a command-running call given the bare tool name.
    """
    after = body[end:].lstrip()
    if after.startswith(":") and not after.startswith("::"):
        return False  # a mapping key
    before = body[:start].rstrip()
    if not before:
        return False
    if before[-1] == ",":
        return True
    if before[-1] == "[":
        return not _is_subscript(body, len(before) - 1)
    if before[-1] == "(":
        callee = CALLEE.search(before[:-1])
        return bool(callee and EXECUTES.search(callee.group(0).strip() + "("))
    return False


def _program_runs_migration(body: str) -> bool:
    """True when program text runs commands and hands a migration tool a write subcommand.

    Only command-shaped text counts: a one-line string literal, or a list of string
    literals, whose first word is a migration tool or a package runner. Prose and paths
    that mention a tool (a docstring saying "supabase links") are not commands. The same
    reader as a direct call (_cli_reads, via _forwarded_tool_write) then decides. Text that
    runs no command is left to the database-write rules.
    """
    if not EXECUTES.search(body):
        return False
    lists = [m for m in LIST_LITERAL.finditer(body) if not _is_subscript(body, m.start())]
    argvs = [QUOTED_WORD.findall(m.group(1)) for m in lists]
    for m in STRING_LITERAL.finditer(body):
        raw = m.group(1) if m.group(1) is not None else m.group(2)
        if raw.split() == [raw]:
            if any(lst.start() < m.start() < lst.end() for lst in lists):
                continue  # one word of a one-line list: the whole list above is the argv
            if not _bare_word_is_command(body, m.start(), m.end()):
                continue  # a tool's name used as a name: a path part, a key, a compared value
        argvs.append(raw.split())
    starts = set(CLI_READ_SUBCOMMANDS) | PACKAGE_RUNNERS
    return any(_forwarded_tool_write(argv) is not None
               for argv in argvs if argv and _cmd_name(argv[0]) in starts)


def _runs_launcher(seg_tokens: list[str]) -> bool:
    """True when this segment is exactly `<trusted python3> -I -S <LAUNCHER> ...`."""
    words = list(seg_tokens)
    if len(words) < 4 or words[0] not in TRUSTED_PYTHONS or words[1:3] != ["-I", "-S"]:
        return False
    path = os.path.expanduser(words[3])
    if not os.path.isabs(path):
        return False
    try:
        launcher = _launcher()
        return (os.path.isfile(words[0]) and os.path.isfile(launcher)
                and os.path.realpath(path) == launcher)
    except (OSError, ValueError):
        return False


def _cli_reads(tool: str, args: list[str]) -> bool:
    """True when `tool args` is a read: THE one reader of a migration tool's subcommand.

    The subcommand is read where the tool reads it, at the front, never anywhere in argv:
    `prisma db push --schema generate` had `generate` (a file name) stand for the command
    and passed as a read (Codex discovery round 1, RA-8946). A read word counts only as the
    first argument, as the first two joined (`schema inspect`), or as the second after a
    plain noun (`supabase projects list`). An option first counts only if it is itself a
    read (`--help`, `--version`). Anything else is a write, including a shape nobody listed.
    """
    read_set = CLI_READ_SUBCOMMANDS[tool]
    if not args:
        return False
    if args[0].startswith("-"):
        return args[0] in read_set
    if args[0] in read_set or " ".join(args[:2]) in read_set:
        return True
    return len(args) >= 2 and not args[1].startswith("-") and args[1] in read_set


def _forwarded_tool_write(words: list[str]) -> str | None:
    """Why handing a migration tool's write subcommand to a script is refused, or None.

    `python3 run.py npx prisma migrate deploy` was judged by run.py's body alone, so a script
    that runs its arguments migrated whatever it was given. A decoy copy of the launcher is
    exactly that script. The same reader as a direct call (_cli_reads) decides.
    """
    for index, word in enumerate(words):
        tool = _cmd_name(word)
        if tool not in CLI_READ_SUBCOMMANDS:
            continue
        after = words[index + 1:]
        if not _cli_reads(tool, after):
            return why("forwarded-migration", f"a script is handed `{tool} {' '.join(after[:2])}`".rstrip()
                       + ", which is not a known read-only subcommand; only the throwaway-database "
                       "launcher (skills/supabase-write-gate/scripts/throwaway_db.py) may run a migration")
    return None


def bash_reason(command: str, depth: int = 0, bases: tuple[str, ...] = ()) -> str | None:
    """The reason this Bash command must be blocked, or None to permit."""
    # Split heredocs BEFORE the tokenisability check: a quoted data body (commit
    # message, `cat <<'EOF'`) may hold an apostrophe that shlex reads as an unbalanced
    # quote. Bodies kept by split_heredocs (psql, shells, interpreters) are still
    # present, so a still-untokenisable command fails closed.
    segments, foreign_bodies = _walk(command, bases)
    if segments is None:
        return why("untokenisable", "the command cannot be tokenised (unbalanced quoting, a trailing escape, "
                   "or a `case` inside a quoted, heredoc or backtick substitution), so this "
                   "gate cannot tell a read from a write -- refusing rather than guessing")
    for body in foreign_bodies:
        if _foreign_body_writes(body):
            return why("inline-program-writes", "an inline program reaches a database and contains a write "
                       "statement")
    # Segments, folders and programs come from _walk, the reader the early pass uses too.
    launcher_alone = depth == 0 and _launcher_alone(segments)
    for seg in segments:
        seg_tokens, segment, here = seg.tokens, seg.text, seg.here
        # Supabase answers writes over HTTPS too. A GET is a read; anything else,
        # or an RPC call carrying a body, changes state.
        if SUPABASE_REST.search(segment) and (
                _http_call_writes(segment)
                or FOREIGN_HTTP_WRITE.search(segment)
                or re.search(r"/rest/v1/rpc/", segment, re.IGNORECASE)):
            return why("rest-api-write", "an HTTP call writes to a Supabase project through the REST API")
        if SUPABASE_MGMT.search(segment) and (
                _http_call_writes(segment) or FOREIGN_HTTP_WRITE.search(segment)):
            return why("management-api-write", "an HTTP call changes a Supabase project through the "
                       "Management API")
        name, tokens = seg.name, seg.rest
        # The PowerShell *tool* can send `-EncodedCommand <b64>` with no `powershell`
        # word: the tool already is the interpreter, so no branch below would read
        # the payload (security review of bb6ec299). _encoded_payloads counts a flag
        # only where PowerShell reads it, so `grep -e` / `psql -e` are not mistaken
        # for one. No `continue`:
        # the rest of the segment is still classified -- `psql -e -h prod -c DROP`
        # must reach the psql rules below.
        if seg.unread:
            return why("unreadable-segment", "part of this command cannot be read by this gate (an encoded PowerShell "
                       "command, or eval nested deeper than it reads), so a read cannot be told "
                       "from a write")
        encoded = _encoded_payloads(seg_tokens)
        if encoded:
            if depth >= 3:
                return why("nested-too-deep-encoded", "nested deeper than this gate reads, so a write inside "
                           "an encoded payload cannot be classified")
            for payload in encoded:
                nested = bash_reason(payload, depth + 1, here)
                if nested:
                    return nested
        # A script run directly (`./deploy.sh`, `env X=1 ./deploy.sh`, `& C:\x\deploy.ps1`)
        # is its contents, read FIRST: its arguments cannot hide it (`./write.sh python3`),
        # and a clean read grants nothing -- every rule below still applies, so
        # `./node_modules/.bin/prisma migrate deploy` is still judged by its subcommand.
        # The sanctioned launcher enforces its own target (see _launcher). It is exempt only
        # when the rest of the command is plain `cd`s (_launcher_alone), which are judged below.
        if launcher_alone and _runs_launcher(seg_tokens):
            continue
        split = _env_split_payload(seg_tokens)
        if split is not None:
            if depth >= 3:
                return why("nested-too-deep-payload", "nested deeper than this gate reads, so a write in an "
                           "inline payload cannot be classified")
            nested = bash_reason(split, depth + 1, here)
            if nested:
                return nested
        direct = _scripts_run(seg_tokens, here)
        for path, kind in direct:
            refusal = _script_reason(path, kind, depth, here)
            if refusal:
                return refusal
        if direct and name not in CLI_READ_SUBCOMMANDS:
            forwarded = _forwarded_tool_write(tokens)
            if forwarded:
                return forwarded
        if not name:
            continue
        if name in READ_CLIENTS:
            continue
        # A DSN in the ARGV of a tool that cannot open a session is DATA, not a
        # session. `git commit -m "stop logging postgresql://user@host/db"` was
        # refused as "a non-local database session this gate cannot inspect (no -c
        # statement)". The heredoc spelling of the same message was already fixed
        # by DATA_CONSUMERS; the -m spelling reached the generic DSN rule below.
        # Reusing that same set keeps one definition of "will not execute what it
        # is given". A client these pipe INTO is its own segment and is still
        # classified -- `cat dump.sql | psql <remote>` still blocks.
        if name in DATA_CONSUMERS:
            continue
        # A migration tool is never judged by a URL in its command (RA-8946): it may read
        # its target from a config file or .env, which wins over the inline one, so
        # `DATABASE_URL=<loopback> prisma migrate deploy` read as local and could migrate
        # production through DIRECT_URL. It falls through to its read-only allow-list.
        if name in SQL_CLIENTS or (DB_URL.search(segment) and name not in WRAPPERS
                                   and name not in CLI_READ_SUBCOMMANDS):
            if name not in SQL_CLIENTS and not DB_URL.search(segment):
                continue
            if _target_is_local(segment, tokens):
                continue
            if name == "pg_restore":
                return why("pg-restore", "pg_restore writes to a non-local database")
            # An SQL client also reads statements from STDIN. `psql url -c "SELECT 1"
            # <<EOF DROP TABLE users EOF` passed because -c held a read and the
            # heredoc body was never classified -- psql runs both.
            if "<<" in segment:
                return why("client-fed-stdin", f"`{name}` is fed statements on stdin that this gate cannot "
                           "classify")
            statements = _inline_sqls(tokens)
            if not statements:
                return why("client-no-statement", f"`{name}` opens a non-local database session this gate cannot "
                           "inspect (no -c statement)")
            # EVERY payload, not just the first. A leading `-c "SELECT 1"` used to
            # shield every later -c/--command/-f in the same invocation.
            for sql in statements:
                scan = _sql_scan_text(sql)
                if (scan is None or WRITE_ANYWHERE.search(scan)
                        or STATEMENT_LEAD.search(scan) or VOLATILE_FUNCTION.search(scan)
                        or not READ_STATEMENT.match(scan)):
                    return why("client-write-statement", f"`{name} -c` runs a statement that does not parse as a read")
            continue
        # `bash -c "psql ... DROP ..."` hid the client inside a single quoted token.
        # The payload IS a command, so classify it as one.
        if name in OPAQUE_EXECUTORS:
            # `CMD='psql ... DROP ...'; eval "$CMD"` — the string this gate would have to
            # read is built at run time and does not exist yet at decision time.
            return why("opaque-executor", f"`{name}` runs text this gate cannot read before it executes")
        if name in REMOTE_SHELLS:
            # The command runs on another host, but the payload IS readable: it is the
            # last argument. Classify it rather than shrug -- `ssh box 'psql ... DROP'`
            # reaches the same database this gate is protecting.
            remote = [t for t in tokens if not t.startswith("-")]
            if len(remote) >= 2:
                if depth >= 3:
                    return why("nested-too-deep-ssh", "over ssh: nested deeper than this gate reads, so a "
                               "write in the remote command cannot be classified")
                nested = bash_reason(remote[-1], depth + 1, here)
                if nested:
                    return inner("over ssh: ", nested)
            continue
        if name in INLINE_RUNNERS:
            if any(map(_inline_program_writes, _inline_programs(name, tokens))):
                return why("inline-runner-write", f"`{name}` runs an inline program containing a write statement")
            continue
        if name in SHELL_INTERPRETERS:
            if _shell_runs_nothing(name, tokens, seg_tokens):
                continue  # syntax check only: nothing in the operand executes
            # Every argument, whether or not a script resolves: `bash -c '"$@"' _ npx prisma
            # migrate deploy` and a script this gate cannot find both run what they are given.
            forwarded = _forwarded_tool_write(tokens)
            if forwarded:
                return forwarded
            # _encoded_payloads needs the whole segment to know PowerShell runs it.
            payloads = _inline_sqls(tokens) + _encoded_payloads([name, *tokens])
            for payload in payloads:
                if SUBSTITUTION.search(payload):
                    return why("shell-substitution-payload", f"`{name}` is given a command built by substitution; what "
                               "runs is not what this gate can read")
            if not payloads:
                # A shell with nothing inspectable in argv is being fed from stdin, a
                # pipe, or a file. `bash -c '...'` was read because the payload sat in
                # argv; `echo '...' | bash` puts the identical payload where this gate
                # cannot see it.
                #
                # A NAMED SCRIPT FILE is the exception, and getting this wrong broke the
                # estate's own gate runner: blocking `bash scripts/handoff-loop.sh`
                # outright made this gate refuse ordinary work within minutes of being
                # written, which is how a guard stops being read. The file is on disk, so
                # it is readable -- classify its CONTENTS instead of refusing. Only when
                # there is no readable file to look at is the input genuinely undecidable.
                # 12/10/2026: git-bash spells drive paths `/c/Users/...` and `~/...`, which
                # Windows Python cannot open, so an existing script read as "no readable file".
                # 07/11/2026: WSL spells them /mnt/c/...; _resolve_local_path owns all three.
                # Only the FIRST operand is the script; later operands are its arguments.
                # 15/10/2026: `bash "$R" D:/repo brief.md ...` took brief.md (an argument)
                # for the script, failed to tokenise its markdown, and blocked a release.
                first = next((t for t in tokens if not t.startswith("-")), None)
                script = _resolve_local_path(first, here) if first is not None else None
                if script is not None:
                    body, unread = _named_script_body(script, depth)
                    if unread:
                        return unread
                    nested = bash_reason(body, depth + 1, here)
                    if nested:
                        return inner(f"in {script}: ", nested)
                    continue
                if depth == 0:
                    return why("shell-stdin-unreadable", f"`{name}` is fed a command this gate cannot read "
                               "(stdin or pipe, with no readable script file named)")
                # Inside a script we are already reading, an unreadable inner shell is
                # not a reason to refuse the OUTER command. Applying this recursively
                # blocked `bash scripts/handoff-loop.sh` -- the repo's own gate runner --
                # because a script it calls invokes zsh. A real database write inside the
                # script is still caught by every rule below; what is dropped here is the
                # blanket refusal, which at depth is an assertion about a shell this
                # command may never even reach.
                continue
            for payload in payloads:
                # `powershell -File deploy.ps1` names a FILE, not a command: read it.
                # Classifying the path as a command found nothing, so a write inside
                # the script was permitted (found by the grill 18 tests).
                script = _resolve_local_path(payload, here)
                if script is not None:
                    body, unread = _named_script_body(script, depth)
                    if unread:
                        return unread
                    nested = bash_reason(body, depth + 1, here)
                elif depth >= 3:
                    return why("nested-too-deep-payload", "nested deeper than this gate reads, so a write in an "
                               "inline payload cannot be classified")
                else:
                    nested = bash_reason(payload, depth + 1, here)
                if nested:
                    return nested
            continue
        # A driver never spells a URL: psycopg2.connect(host='10.1.2.3').
        if name in CODE_INTERPRETERS:
            first = next((t for t in tokens if not t.startswith("-")), None)
            programs = _inline_sqls(tokens) + _interpreter_programs(name, tokens)
            script = _resolve_local_path(first, here) if first and not programs else None
            if script is not None:
                body, unread = _named_script_body(script, depth)
                if unread:
                    return unread
                if _foreign_body_writes(body):
                    return why("interpreter-script-write", f"in {script}: a program reaches a database and contains "
                               "a write statement")
            # Every argument, whether or not the script resolves: `python3 -m mod ...`,
            # `python3 -c '...' ...` and a script this gate cannot find all receive them.
            forwarded = _forwarded_tool_write(tokens)
            if forwarded:
                return forwarded
            for payload in programs:
                if DECODE_THEN_EXECUTE.search(payload) and EXECUTES.search(payload):
                    return why("decode-then-execute", "an inline program decodes text and then executes it; what "
                               "runs is not what this gate can read")
                if _foreign_body_writes(payload):
                    return why("interpreter-inline-write", "an inline program reaches a database and contains a write "
                               "statement")
            continue

        if name in CLI_READ_SUBCOMMANDS:
            if not _cli_reads(name, tokens):
                return why("non-readonly-subcommand", f"`{name} {' '.join(tokens[:2])}`".rstrip() +
                           " is not a known read-only subcommand")
            continue
    return None

def block(reason: str, tool: str, project: str) -> int:
    audit({"decision": "BLOCK", "tool": tool, "project_id": project, "reason": reason})
    return refuse(
        getattr(reason, "rid", "unclassified"),
        f"Supabase write gate BLOCKED: {reason}\n"
        f"  tool: {tool}\n"
        f"  project: {project or '(unspecified)'}\n\n"
        "Schema and data changes to a Supabase project go through the repo: a Prisma\n"
        "migration, on a branch, in a PR, with an independent review bound to the exact\n"
        "SHA and a PR_RELEASE_GATE_PASS receipt. That path leaves an artifact; this one\n"
        "does not. See ~/.claude/skills/supabase-write-gate/SKILL.md\n"
    )


def sql_refusal(query: str) -> str | None:
    """Why this execute_sql statement is refused, or None when it is a read."""
    if not query.strip():
        return why("sql-empty", "execute_sql with an empty statement")
    # Every check below reads the LEXED statement, never the raw text: a keyword
    # sitting in a string literal is a row of data, not a construct.
    scan = _sql_scan_text(query)
    if scan is None:
        return why("sql-unlexable", "execute_sql statement cannot be lexed (an unterminated string "
                   "literal or block comment), so a read cannot be told from a write")
    if WRITE_ANYWHERE.search(scan):
        return why("sql-write-construct", "execute_sql statement contains a mutating or privileged construct")
    if STATEMENT_LEAD.search(scan):
        return why("sql-statement-lead", "execute_sql opens a non-read statement; only the FIRST statement is "
                   "anchored by the read check, so a later one is checked here")
    if VOLATILE_FUNCTION.search(scan):
        return why("sql-volatile-function", "execute_sql calls a volatile or data-modifying function; a leading "
                   "SELECT does not make the statement a read")
    if not READ_STATEMENT.match(scan):
        return why("sql-not-a-read", "execute_sql statement does not parse as a read")
    return None


def command_refusal(tool: str, command: str) -> str | None:
    posix = _powershell_as_posix(command)
    seen = {"Bash": [command], "PowerShell": [posix]}.get(tool, [*dict.fromkeys((command, posix))])
    # No database named: Claude Code's permissions and classifier decide.
    named = names_database_surface(command) or any(map(names_database_surface, seen))
    return next(filter(None, map(bash_reason, seen)), None) if named else None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return refuse("malformed-payload", "Supabase write gate BLOCKED: malformed hook payload\n")

    if _events is not None:
        _events.note_payload(payload)
    call = Call(payload)
    tool = call.tool

    # Bash reaches the same databases as the MCP tools and was never checked.
    # Registered on the Bash matcher in settings.json alongside the MCP one, so a
    # single policy covers both transports and writes one audit trail.
    # Registered on the PowerShell matcher too (grill 18): one rule for both shell tools.
    # Every tool that carries a command, whatever it is called, is read the same way (UNI-3634).
    commands = call.commands()
    if commands or tool in SHELL_TOOLS:
        try:
            # PowerShell has no backslash escape (its escape is the backtick), so
            # `-File C:\x\deploy.ps1` names a real path. The POSIX lexer below would eat
            # those backslashes; _powershell_as_posix doubles them and decodes backticks
            # and iex, once, for both the surface pass and the full check.
            # A tool that does not say which shell it uses is read both ways.
            reason = next(filter(None, (command_refusal(tool, text) for text in commands)), None)
        except Exception as exc:  # noqa: BLE001
            # Deliberately NOT the blanket fail-closed used below. This branch sees
            # every shell command in the session, so a bug here that exits 2 blocks the
            # terminal itself -- a self-inflicted outage worse than the risk it guards.
            # Fail closed only when the command is database-adjacent, and never
            # silently: a check that could not run must say so. Same surface definition
            # as the pre-check (DB_SURFACE), so the two cannot disagree.
            try:
                db_adjacent = any(map(DB_SURFACE.search, commands))
            except Exception:  # noqa: BLE001
                db_adjacent = True
            audit({"decision": "GATE_ERROR", "tool": tool, "error": repr(exc),
                   "db_adjacent": db_adjacent})
            message = ("Supabase write gate DID NOT RUN on this shell command "
                       f"({type(exc).__name__}). "
                       + ("Blocking because it touches a database.\n" if db_adjacent
                          else "Permitting: it does not reference a database.\n"))
            if db_adjacent:
                return refuse("gate-error-db-adjacent", message)
            sys.stderr.write(message)
            return 0
        if reason:
            return block(reason, tool, "(direct database access)")
        if tool in SHELL_TOOLS:
            return 0

    if not is_ours(call):
        return 0

    # Branch tools identify their subject with branch_id and carry no project_id.
    # A call that names two different projects is covered by no approval for one of them.
    names = list(dict.fromkeys(str(value) for value in (any(call.values("project_id")) and call.values("project_id")
                                             or call.values("branch_id"))
                               if value))
    project = " + ".join(names)

    if call.action in READ_TOOLS:
        return 0

    if call.action == "execute_sql":
        # Each key that can hold a statement is judged alone: none may hide behind another.
        for query in [str(value) for value in call.values(*SQL_KEYS) if value] or [""]:
            reason = sql_refusal(query)
            if reason:
                return block(reason, tool, project)
        return 0

    if break_glass_covers(project):
        audit({"decision": "PERMIT_BREAK_GLASS", "tool": tool, "project_id": project})
        sys.stderr.write(
            f"Supabase write gate: PERMITTED under founder break-glass for {project}. "
            "This is logged.\n"
        )
        return 0

    bare = tool.rsplit("__", 1)[-1]
    return block(why("non-read-tool", f"`{bare}` is not a read-only Supabase tool"), tool, project)


# ONE GUARD FOR THE CLASS. Claude Code blocks a PreToolUse call on exit 2 and treats
# every other non-zero exit as a NON-BLOCKING error, so the tool runs. An uncaught
# traceback in a gate is therefore not a crash, it is a silent approval.
#
# Ported from hooks/phone/pretooluse_gate.py, where this shape was closed over three
# review rounds. Independent review at a664be4a found it still open here, and it was
# reproduced before being fixed: this gate exited 1 on a JSON list payload.
# Three properties, all load-bearing:
#
#   * main() is called INSIDE the guard, so anything it raises is caught;
#   * the explaining print is itself wrapped, because printing to a broken stderr raised
#     out of the handler whose whole job is catching exceptions, and exited 1;
#   * the exit goes through os._exit, because sys.exit runs interpreter shutdown and a
#     stream that fails to flush there changes the status to 120 - non-2 by another route.
try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    import os as _bl_os
    sys.path.append(_bl_os.path.join(_bl_os.path.dirname(_bl_os.path.realpath(__file__)), '..', 'lib'))
    from block_log import run_logged
except ImportError:  # not installed beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


def _main_recorded() -> int:
    """main, plus a catch-all: a refusal that wrote no event is still counted."""
    _before = _events.events_recorded() if _events is not None else 0
    _result = main()
    if _result != 0 and _events is not None and _events.events_recorded() == _before:
        _record("unclassified-refusal")
    return _result


if __name__ == "__main__":
    if _events is not None:
        _events.guard_streams()  # no write from here on can raise, so none can change the decision
    # One run, one event: gate-crashed is recorded only when this run recorded nothing yet
    # (review of 6f72ff10: a refusal followed by a crash was counted twice).
    _run_before = _events.events_recorded() if _events is not None else 0
    try:
        _code = run_logged("supabase_write_gate", _main_recorded)
    except BaseException as _exc:  # noqa: BLE001 - deliberate, see above
        _code = _exc.code if isinstance(_exc, SystemExit) else None
        if _code != 0 and (_events is None or _events.events_recorded() == _run_before):
            _record("gate-crashed")
        try:
            sys.stderr.write(
                "supabase-write-gate: BLOCKED - the gate failed to run ("
                + type(_exc).__name__ + ": " + str(_exc) + "). A gate that could not run "
                "has not granted consent.\n")
        except BaseException:
            pass  # a gate that cannot explain itself still has to block
    _status = 0 if _code == 0 else 2
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.flush()
        except BaseException:
            pass
    os._exit(_status)
