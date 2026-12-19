#!/usr/bin/env python3
"""estate-watch shared parts: constants, the process runner, GitHub reads, redaction.

estate-watch: three read-only estate reports for Phill and Mission Control.

    python3 estate_watch.py red-mains      # ~/session-handoffs/RED-MAINS.md
    python3 estate_watch.py key-health     # ~/session-handoffs/KEY-HEALTH.md
    python3 estate_watch.py decisions      # ~/session-handoffs/DECISIONS.md
    python3 estate_watch.py all            # all three, in that order

Read-only: every GitHub call is a GET through `gh api` or `gh run view --log-failed`.
Secret hygiene: secret VALUES are never requested (the secrets endpoint returns names only),
workflow log text is scanned in memory and only the NAME of a matched pattern and the run id
are kept, and CLI probes keep only a derived state (ok / dead / unknown). Free text written by
others is never copied: a command's error becomes a known reason (why()), and a handoff or queue
line becomes a count and a file name. What is copied is names GitHub already shows to anyone who
can read the repository (repository, branch, check, workflow and secret names, PR titles) and our
own seed file. Links are built here from a repository name and an id, never copied; redact() runs over those as a second layer, not as the control.

A source that cannot be read is reported as UNAVAILABLE with its reason, never as an empty
success. Every external command goes through RUN so the tests can stub it.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

OWNER = "CleanExpo"
HOME = os.path.expanduser("~")
OUT_DIR = os.path.join(HOME, "session-handoffs")
STATE_DIR = os.path.join(OUT_DIR, "estate-watch")
QUEUE_STATUS = os.path.join(OUT_DIR, "queue", "STATUS.md")
RED_HOURS = 24
HISTORY_RUNS = 200          # bound for the since-when walk over a workflow's runs
HISTORY_COMMITS = 500       # bound for the since-when walk over commits (non-Actions checks)
ANNOTATION_JOBS = 3         # failing jobs per run whose annotations are read
MAX_DECISIONS = 7
PR_CAP = 25
WORKERS = 6
TIMEOUT = 60

RED = {"failure", "timed_out", "startup_failure", "action_required"}
STATUS_RED = {"failure", "error"}
DECISIVE = RED | {"success"}     # skipped, neutral and cancelled runs prove nothing either way
# How a job that never started looks on GitHub. Observed 18/12/2026 on CleanExpo/ATO check
# run 151075672616: "The job was not started because an Actions budget is preventing further
# use." The second and third phrasings are the older spending-limit wording.
BUDGET = re.compile(r"Actions budget is preventing further use|spending limit needs to be"
                    r" increased|recent account payments have failed", re.I)
# Log patterns: only the KEY of a match is ever stored, never the line.
LOG_PATTERNS = [
    ("http_401", re.compile(r"\bHTTP(?: Error)?[ /:]*(?:1\.[01] )?401\b|\b401 Unauthorized\b"
                            r"|status(?:Code)?[\"']?\s*[:=]\s*401\b", re.I)),
    ("http_403", re.compile(r"\bHTTP(?: Error)?[ /:]*(?:1\.[01] )?403\b|\b403 Forbidden\b"
                            r"|status(?:Code)?[\"']?\s*[:=]\s*403\b", re.I)),
    ("bad_credentials", re.compile(r"Bad credentials|invalid api key|invalid token"
                                   r"|token (?:is )?(?:invalid|expired)", re.I)),
    ("secret_not_set", re.compile(r"\b(?:secret|token|key)\b[^\n]{0,60}\b(?:is )?not set\b"
                                  r"|\bnot set\b[^\n]{0,30}\b(?:secret|token)\b", re.I)),
    ("input_not_supplied", re.compile(r"Input required and not supplied")),
    ("not_logged_in", re.compile(r"not logged in|please run [`'\"]?\w+ login", re.I)),
]
AUTH_PATTERNS = {"http_401", "http_403", "bad_credentials", "not_logged_in"}
MISSING_PATTERNS = {"secret_not_set", "input_not_supplied"}
SECRET_REF = re.compile(r"(?<![\w.])secrets\.([A-Za-z_][A-Za-z0-9_]*)")  # not steps.secrets.x
SECRET = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_-]{10,}"
    r"|xox[abpr]-[A-Za-z0-9-]{10,}|Bearer\s+\S+|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}|\bsbp_[A-Za-z0-9]{10,}"
    r"|\b[A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|API_KEY|_KEY)[A-Z0-9_]*="
    r"(?:\\?\"[^\"\\]*\\?\"|'[^']*'|[^\s\"',&]+))")
# credentials carried in a URL: user:password@host, and query values such as ?token=...
URL_CRED = re.compile(r"(?i)(://)[^/\s:@\"']+:[^/\s@\"']+@"
                      r"|([?&](?:access_token|token|key|api_key|sig|signature|password|secret|code)=)"
                      r"[^&\s\"'#]+")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def redact(s: Any) -> str:
    s = URL_CRED.sub(lambda m: (m.group(1) + "[redacted]@") if m.group(1)
                     else m.group(2) + "[redacted]", str(s or ""))
    return EMAIL.sub("[email]", SECRET.sub("[redacted]", s))


# A command's error text can hold anything, so it is never copied: only these reasons are named.
REASONS = [(re.compile(rx, re.I), name) for rx, name in (
    (r"repository is empty", "repository is empty"),
    (r"Branch not found", "Branch not found"), (r"rate limit", "rate limit"),
    (r"timed out", "timed out"), (r"command not found", "command not found"),
    (r"Bad credentials|not logged in|gh auth login", "not logged in"),
    (r"could not resolve|connection (?:refused|reset)|network is unreachable", "network"))]


def why(err: Any) -> str:
    """Why a command failed, built only from known phrases and an HTTP status. Never its own words."""
    text = str(err or "")
    http = re.search(r"\bHTTP (\d{3})\b", text)
    found = (["HTTP " + http.group(1)] if http else []) + [name for rx, name in REASONS if rx.search(text)]
    return ", ".join(found) or "reason not shown"


def clean(o: Any) -> Any:
    """A copy of some data that is ready for a state file: every string redacted on its own, before it
    becomes JSON, so that masking can never eat a quote and leave a file nobody can read."""
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, dt.datetime):
        return o.isoformat()
    return redact(o) if isinstance(o, str) else o


def enc(s: Any) -> str:
    """One name, safe inside a path or a query."""
    return quote(str(s), safe="")


def link(full: str, kind: str, ident: Any) -> str:
    """A github.com page for an id we read. A link found in a reply may hold anything, so none is copied."""
    return "https://github.com/%s/%s/%s" % (full, kind, enc(ident))


def cell(s: Any, n: int = 120) -> str:
    s = redact(" ".join(str(s or "").split())).replace("|", "/")
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------- process runner

def _run(cmd: List[str], timeout: float = TIMEOUT) -> Tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", "command not found: " + cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "timed out after %ss" % timeout


RUN: Callable[..., Tuple[int, str, str]] = _run
NOW: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)


class Unavailable(Exception):
    pass


def api(path: str) -> Any:
    rc, out, err = RUN(["gh", "api", "-H", "Accept: application/vnd.github+json", path])
    if rc != 0:
        raise Unavailable("gh api %s: exit %s: %s" % (path.split("?")[0], rc, why(err)))
    try:
        return json.loads(out or "null")
    except ValueError:
        raise Unavailable("gh api %s: unparseable reply" % path.split("?")[0])


SHAPE_ERRORS = (AttributeError, IndexError, KeyError, TypeError, ValueError)


def guarded(fn: Callable[..., Dict[str, Any]], repo: Dict[str, Any], *args: Any) -> Dict[str, Any]:
    """One repository's report. A reply of an unexpected shape costs that repository, never the others."""
    try:
        return fn(repo, *args)
    except SHAPE_ERRORS as e:
        return {"repo": repo["full_name"], "branch": repo.get("default_branch") or "main", "failing": [],
                "rows": [], "checks": 0, "error": "unexpected reply shape: %s" % e.__class__.__name__}


def paged(path: str, key: Optional[str], max_pages: int = 10, whole: bool = False) -> List[Any]:
    """Up to max_pages of a listing. whole=True: refuse a list that goes on, because it proves no absence."""
    sep = "&" if "?" in path else "?"
    items: List[Any] = []
    for page in range(1, max_pages + 1):
        data = api("%s%sper_page=100&page=%d" % (path, sep, page))
        batch = (data.get(key) if isinstance(data, dict) else data) if key else data
        if key and not isinstance(data, dict) or not isinstance(batch or [], list) \
                or not all(isinstance(x, dict) for x in batch or []):
            raise Unavailable("gh api %s: unexpected reply shape" % path.split("?")[0])
        items.extend(batch or [])
        if not batch or len(batch) < 100:
            return items
    if whole:
        raise Unavailable("gh api %s: longer than %d pages" % (path.split("?")[0], max_pages))
    return items


def parse_ts(s: Optional[str]) -> Optional[dt.datetime]:
    if not s:
        return None
    s = re.sub(r"\.\d+(?=Z|[+-]\d\d:?\d\d$)", "", s)       # drop fractional seconds
    return dt.datetime.strptime(s.replace("Z", "+0000").replace("+00:00", "+0000"),
                                "%Y-%m-%dT%H:%M:%S%z")


def fmt_ts(t: Optional[dt.datetime]) -> str:
    if not t:
        return "unknown"
    aest = dt.timezone(dt.timedelta(hours=10))
    return t.astimezone(aest).strftime("%d %b %Y %H:%M")


def age(t: Optional[dt.datetime]) -> str:
    if not t:
        return "unknown"
    h = (NOW() - t).total_seconds() / 3600
    return "%dh" % h if h < 48 else "%dd" % (h // 24)


# ---------------------------------------------------------------- repositories

def list_repos(owner: str = OWNER) -> List[Dict[str, Any]]:
    # /users/{u}/repos lists PUBLIC repositories only (docs.github.com REST "List repositories
    # for a user"); CleanExpo is a personal account, so the authenticated /user/repos with
    # affiliation=owner is the only listing that includes its private repositories.
    repos = paged("user/repos?affiliation=owner&sort=full_name", None)
    out = [r for r in repos if isinstance(r.get("owner"), dict) and r["owner"].get("login") == owner
           and isinstance(r.get("full_name"), str)]
    if not out:
        raise Unavailable("no repositories owned by %s visible to this gh login" % owner)
    return [r for r in out if not r.get("archived") and not r.get("disabled")]


