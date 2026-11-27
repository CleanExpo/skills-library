#!/usr/bin/env python3
"""prod-lockout-check hold for fix/lms-admin-db-role-only.

That branch makes LMS admin and review moderation DB-role only. Anyone who is admin today only
through an email list loses it on merge, and on CARSI opening the PR merges it. So before the PR
opens, every staff address must resolve to effective_role 'admin' and is_active in PRODUCTION,
computed exactly as resolveSessionRole does (SQL from thr_55s2prqnib's DONE: a role row outranks
the lms_users.role column; admin > instructor > student).

Read-only is enforced three ways, and the role probe runs FIRST:
  1. libpq PGOPTIONS sets default_transaction_read_only=on for the session, and the script sets it
     again and opens BEGIN TRANSACTION READ ONLY;
  2. the connecting role is probed before the lockout query: superuser/createrole/createdb/
     bypassrls/replication, CREATE on the database or any schema, any INSERT/UPDATE/DELETE/TRUNCATE
     (table or column level) on any user relation, UPDATE/USAGE on any sequence, or membership of
     pg_write_all_data -> REFUSED, and the lockout query never runs;
  3. the only statements sent are the fixed SELECTs below. Staff addresses are validated against a
     strict pattern (no quote can reach the SQL).

The connection string comes from CARSI_PROD_DB_READONLY_URL (env, else the estate secret
resolver). It is split into PG* variables for psql so it never appears on argv or in a log;
psql output is scrubbed of the password before any of it is returned.

check(staff) -> (status, detail), status in PASS | FAIL | BLOCKED | REFUSED.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

URL_SHAPE = "postgresql://user:pass@host:port/db?sslmode=require"
# The only libpq sslmodes that refuse a clear-text connection. "prefer" (libpq's default) and "allow"
# fall back to plaintext without a word, and "disable" never encrypts (review finding, 28/11/2026).
ENCRYPTED_SSLMODES = ("require", "verify-ca", "verify-full")
# Plaintext never leaves the machine on these, so the PGlite test fixture may use sslmode=disable.
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+$")
ENV_NAME = "CARSI_PROD_DB_READONLY_URL"
PSQL = os.environ.get("CONVEYOR_PSQL", "psql")

PREAMBLE = """SET default_transaction_read_only = on;
SET statement_timeout = '20s';
BEGIN TRANSACTION READ ONLY;
"""

PROBE_SQL = PREAMBLE + r"""SELECT current_setting('transaction_read_only'),
  r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolbypassrls, r.rolreplication,
  has_database_privilege(current_database(), 'CREATE'),
  EXISTS (SELECT 1 FROM pg_namespace n
          WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
            AND has_schema_privilege(n.oid, 'CREATE')),
  EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
            AND n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
            AND (has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
                 OR has_any_column_privilege(c.oid, 'INSERT, UPDATE'))),
  EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          WHERE c.relkind = 'S' AND n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
            AND CASE WHEN c.relkind = 'S' THEN has_sequence_privilege(c.oid, 'UPDATE, USAGE') ELSE false END),
  EXISTS (SELECT 1 FROM pg_roles g WHERE g.rolname = 'pg_write_all_data'
            AND pg_has_role(current_user, g.oid, 'MEMBER'))
FROM pg_roles r WHERE r.rolname = current_user;
COMMIT;
"""
PROBE_COLS = ("transaction_read_only", "superuser", "createrole", "createdb", "bypassrls", "replication",
              "database_create", "schema_create", "table_write", "sequence_write", "pg_write_all_data")

LOCKOUT_SQL = PREAMBLE + """WITH staff(email) AS (
  VALUES {values}
)
SELECT s.email,
       u.id IS NOT NULL AS has_lms_account,
       coalesce(u.is_active, false) AS is_active,
       CASE
         WHEN u.id IS NULL THEN 'NO ACCOUNT'
         WHEN bool_or(lower(r.name) = 'admin') THEN 'admin'
         WHEN bool_or(lower(r.name) = 'instructor') THEN 'instructor'
         WHEN bool_or(lower(r.name) = 'student') THEN 'student'
         WHEN lower(trim(u.role)) IN ('admin', 'instructor', 'student') THEN lower(trim(u.role))
         ELSE 'student'
       END AS effective_role
FROM staff s
LEFT JOIN lms_users u ON lower(u.email) = s.email
LEFT JOIN lms_user_roles ur ON ur.user_id = u.id
LEFT JOIN lms_roles r ON r.id = ur.role_id
GROUP BY s.email, u.id, u.is_active, u.role
ORDER BY s.email;
COMMIT;
"""


def _from_env_file():
    """CARSI_PROD_DB_READONLY_URL from the conveyor's private .env (written by the Cloudroom secret
    prompt). Read only here, inside the hold; the value is never printed or logged."""
    state = Path(os.environ.get("CONVEYOR_STATE", str(Path.home() / ".local/state/carsi-conveyor")))
    f = state / ".env"
    if not f.is_file():
        return None
    for line in f.read_text().splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if line.startswith(ENV_NAME + "="):
            v = line.split("=", 1)[1].strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            return v or None
    return None


def resolve_url():
    url = os.environ.get(ENV_NAME) or _from_env_file()
    if url:
        return url
    if os.environ.get("CONVEYOR_NO_SECRET_RESOLVER"):
        return None
    try:
        sys.path.insert(0, str(Path.home() / ".claude/skills/pr-release-gate/scripts"))
        from independent_review import resolve_secret  # never prints the value
        return resolve_secret(ENV_NAME)
    except Exception:  # noqa: BLE001 - an unresolvable secret is BLOCKED, never a pass
        return None


def pg_env(url):
    u = urlparse(url)
    if u.scheme not in ("postgres", "postgresql") or not u.hostname or not u.username:
        raise ValueError(f"secret malformed: expected {URL_SHAPE} (the stored {ENV_NAME} has "
                         f"{len(url)} characters and no {'scheme' if u.scheme not in ('postgres', 'postgresql') else 'host or user'})")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG") and k != ENV_NAME}
    env.update({"PGHOST": u.hostname or "", "PGPORT": str(u.port or 5432),
                "PGUSER": unquote(u.username or ""), "PGPASSWORD": unquote(u.password or ""),
                "PGDATABASE": unquote((u.path or "/").lstrip("/")) or "postgres",
                "PGOPTIONS": "-c default_transaction_read_only=on -c statement_timeout=20000",
                "PGCONNECT_TIMEOUT": "15", "PGGSSENCMODE": "disable", "PGAPPNAME": "carsi-conveyor-readonly"})
    qs = parse_qs(u.query)
    sslmode = (qs.get("sslmode") or [""])[0]
    if u.hostname not in LOOPBACK_HOSTS and sslmode not in ENCRYPTED_SSLMODES:
        raise ValueError(f"secret refused: sslmode={sslmode or '(missing)'} would let libpq talk to {u.hostname} "
                         f"unencrypted; the {ENV_NAME} URL must carry sslmode=require, verify-ca or verify-full "
                         f"(expected {URL_SHAPE}). Only a loopback host may skip it, for test fixtures.")
    for key, var in (("sslmode", "PGSSLMODE"), ("sslrootcert", "PGSSLROOTCERT")):
        if qs.get(key):
            env[var] = qs[key][0]
    return env, unquote(u.password or "")


def run_sql(env, sql, secret):
    cp = subprocess.run([PSQL, "-X", "-q", "-A", "-t", "-F", "|", "-v", "ON_ERROR_STOP=1", "-f", "-"],
                        input=sql, env=env, capture_output=True, text=True, timeout=90)
    out, err = cp.stdout, cp.stderr
    if secret:
        out, err = out.replace(secret, "***"), err.replace(secret, "***")
    return cp.returncode, out, err


def staff_list(staff):
    raw = staff if staff is not None else os.environ.get("CARSI_STAFF_EMAILS", "")
    if isinstance(raw, str):
        raw = [s for s in re.split(r"[,\s]+", raw) if s]
    return [s.strip().lower() for s in raw]


def check(staff=None):
    emails = staff_list(staff)
    if not emails:
        return "BLOCKED", ("no staff list: set it with conveyor set fix/lms-admin-db-role-only staff "
                           "'[\"phill.m@carsi.com.au\", ...every production ADMIN_EMAIL/ADMIN_PANEL_EMAILS value]'")
    bad = [e for e in emails if not EMAIL_RE.match(e)]
    if bad:
        return "BLOCKED", f"invalid staff address(es): {bad}"
    url = resolve_url()
    if not url:
        return "BLOCKED", (f"{ENV_NAME} is not set (env or estate secret store). The founder provides a READ-ONLY "
                           "production connection string; the conveyor will not run the lockout query without it.")
    try:
        env, secret = pg_env(url)
    except ValueError as exc:
        return "BLOCKED", str(exc)
    rc, out, err = run_sql(env, PROBE_SQL, secret)
    if rc != 0:
        return "BLOCKED", f"role probe failed (psql exit {rc}): {err.strip()[-300:]}"
    rows = [ln for ln in out.strip().splitlines() if ln.strip()]
    if len(rows) != 1:
        return "BLOCKED", f"role probe returned {len(rows)} rows"
    vals = rows[0].split("|")
    if len(vals) != len(PROBE_COLS):
        return "BLOCKED", "role probe returned an unexpected shape"
    probe = dict(zip(PROBE_COLS, vals))
    if probe["transaction_read_only"] != "on":
        return "REFUSED", "the session is not read-only (transaction_read_only is not on)"
    writes = [k for k in PROBE_COLS[1:] if probe[k] == "t"]
    if writes:
        return "REFUSED", ("the connecting role can write (" + ", ".join(writes) + "); refusing to run anything. "
                           "Provide a SELECT-only role.")
    values = ", ".join(f"('{e}')" for e in emails)
    rc, out, err = run_sql(env, LOCKOUT_SQL.format(values=values), secret)
    if rc != 0:
        return "BLOCKED", f"lockout query failed (psql exit {rc}): {err.strip()[-300:]}"
    results = []
    for ln in out.strip().splitlines():
        if not ln.strip():
            continue
        email, has_acct, active, role = ln.split("|")
        results.append((email, has_acct == "t", active == "t", role))
    if sorted(r[0] for r in results) != sorted(emails):
        return "BLOCKED", "lockout query did not return exactly one row per staff address"
    per = "; ".join(f"{e} {'PASS' if (role == 'admin' and a) else 'FAIL'} (effective_role={role}, active={a}, account={h})"
                    for e, h, a, role in results)
    failing = [e for e, h, a, role in results if not (role == "admin" and a)]
    summary = f"{len(results)} staff address(es) checked read-only: {per}"
    if failing:
        return "FAIL", summary + f". Would lose admin on merge: {', '.join(failing)}"
    return "PASS", summary


if __name__ == "__main__":
    st, detail = check(sys.argv[1:] or None)
    print(st, detail)
    sys.exit(0 if st == "PASS" else 1)
