#!/usr/bin/env python3
"""estate-watch: three read-only estate reports for Phill and Mission Control.

    python3 estate_watch.py red-mains      # ~/session-handoffs/RED-MAINS.md
    python3 estate_watch.py key-health     # ~/session-handoffs/KEY-HEALTH.md
    python3 estate_watch.py decisions      # ~/session-handoffs/DECISIONS.md
    python3 estate_watch.py all            # all three, in that order

Read-only: every GitHub call is a GET through `gh api` or `gh run view --log-failed`.
Secret hygiene: secret VALUES are never requested (the secrets endpoint returns names only),
workflow log text is scanned in memory and only the NAME of a matched pattern and the run id
are kept, CLI probes keep only a derived state (ok / dead / unknown), and every piece of
third-party text that reaches a report passes through redact().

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
    r"|\b[A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|API_KEY|_KEY)[A-Z0-9_]*=\S+)")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def redact(s: Any) -> str:
    return EMAIL.sub("[email]", SECRET.sub("[redacted]", str(s or "")))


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
        raise Unavailable("gh api %s: exit %s: %s" % (path.split("?")[0], rc, cell(err, 160)))
    try:
        return json.loads(out or "null")
    except ValueError:
        raise Unavailable("gh api %s: unparseable reply" % path.split("?")[0])


def paged(path: str, key: Optional[str], max_pages: int = 10) -> List[Any]:
    sep = "&" if "?" in path else "?"
    items: List[Any] = []
    for page in range(1, max_pages + 1):
        data = api("%s%sper_page=100&page=%d" % (path, sep, page))
        batch = data.get(key, []) if key else data
        items.extend(batch or [])
        if not batch or len(batch) < 100:
            break
    return items


def parse_ts(s: Optional[str]) -> Optional[dt.datetime]:
    if not s:
        return None
    return dt.datetime.strptime(s.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z")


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
    out = [r for r in repos if (r.get("owner") or {}).get("login") == owner]
    if not out:
        raise Unavailable("no repositories owned by %s visible to this gh login" % owner)
    return [r for r in out if not r.get("archived") and not r.get("disabled")]


# ---------------------------------------------------------------- red-main watch

def budget_blocked(full: str, check_run_ids: List[int]) -> Optional[bool]:
    """True when an annotation says the job never started for budget; None when unreadable."""
    seen_any = False
    for cid in check_run_ids[:ANNOTATION_JOBS]:
        try:
            notes = api("repos/%s/check-runs/%s/annotations" % (full, cid)) or []
        except Unavailable:
            continue
        seen_any = True
        if any(BUDGET.search(n.get("message") or "") for n in notes):
            return True
    return False if seen_any else None


def workflow_history(full: str, wid: int, branch: str) -> Dict[str, Any]:
    """Walk a workflow's runs on the branch back to its last success (bounded)."""
    runs = paged("repos/%s/actions/workflows/%s/runs?branch=%s&exclude_pull_requests=true"
                 % (full, wid, branch), "workflow_runs", max_pages=HISTORY_RUNS // 100)
    runs = [r for r in runs if not str(r.get("event", "")).startswith("pull_request")
            and r.get("status") == "completed"]
    runs.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    red_since, failures = None, 0
    for r in runs:
        if r.get("conclusion") in ("success", "neutral", "skipped"):
            return {"red_since": red_since, "last_green": parse_ts(r.get("created_at")),
                    "failures": failures, "bounded": False}
        if r.get("conclusion") == "cancelled":
            continue
        failures += 1
        red_since = parse_ts(r.get("created_at"))
    return {"red_since": red_since, "last_green": None, "failures": failures,
            "bounded": True, "checked": len(runs)}


def commit_state(full: str, sha: str, name: str, kind: str) -> Optional[str]:
    """'green', 'red' or None (the check did not report on this commit)."""
    if kind == "status":
        st = [x for x in api("repos/%s/commits/%s/statuses?per_page=100" % (full, sha)) or []
              if x.get("context") == name]
        state = st[0].get("state") if st else None
        return "green" if state == "success" else "red" if state in STATUS_RED else None
    q = "repos/%s/commits/%s/check-runs?per_page=100&check_name=%s" % (
        full, sha, name.replace(" ", "%20"))
    crs = api(q).get("check_runs", [])
    if any(x.get("conclusion") == "success" for x in crs):
        return "green"
    return "red" if any(x.get("conclusion") in RED for x in crs) else None


def commit_history(full: str, branch: str, name: str, kind: str) -> Dict[str, Any]:
    """When was a non-Actions check or status last green on the branch? (bounded)

    Galloping search over the last HISTORY_COMMITS commits (offsets 0,1,2,4,8,...) finds a
    green commit in O(log n) reads, then a binary search finds the first red commit after it.
    Assumes the check stayed red once it went red, which is what "red since" means; a commit
    where the check did not report is skipped towards older commits.
    """
    commits = paged("repos/%s/commits?sha=%s" % (full, branch), None,
                    max_pages=max(1, HISTORY_COMMITS // 100))
    when = lambda i: parse_ts(((commits[i].get("commit") or {}).get("committer") or {})
                              .get("date"))
    cache: Dict[int, Optional[str]] = {}

    def at(i: int) -> Tuple[int, Optional[str]]:
        for j in range(i, min(i + 3, len(commits))):   # skip commits the check ignored
            if j not in cache:
                cache[j] = commit_state(full, commits[j]["sha"], name, kind)
            if cache[j] is not None:
                return j, cache[j]
        return i, None

    red_i, green_i, step = None, None, 0
    while step < len(commits):
        j, st = at(step)
        if st == "green":
            green_i = j
            break
        if st == "red":
            red_i = j
        step = 1 if step == 0 else step * 2
    if green_i is None:
        return {"red_since": when(red_i) if red_i is not None else None, "last_green": None,
                "bounded": True, "checked": len(commits), "reads": len(cache), "sampled": True}
    lo, hi = (red_i if red_i is not None else -1), green_i   # lo red (or HEAD side), hi green
    while hi - lo > 1:
        mid = (lo + hi) // 2
        j, st = at(mid)
        if st == "red" and j < hi:
            lo = j
        elif st == "green" or j >= hi:
            hi = mid if j >= hi else j     # nothing reported in mid..hi-1: first red is at or above lo+1
        else:
            break                          # unreadable window; lo is a safe lower bound
    return {"red_since": when(lo) if lo >= 0 else None, "last_green": when(hi),
            "bounded": False, "reads": len(cache)}


def scan_repo(repo: Dict[str, Any]) -> Dict[str, Any]:
    full, branch = repo["full_name"], repo.get("default_branch") or "main"
    res: Dict[str, Any] = {"repo": full, "branch": branch, "private": bool(repo.get("private")),
                           "failing": [], "error": None, "checks": 0}
    try:
        b = api("repos/%s/branches/%s" % (full, branch))
        sha = b["commit"]["sha"]
        res["sha"] = sha
        res["head_date"] = b["commit"]["commit"]["committer"]["date"]
        crs = paged("repos/%s/commits/%s/check-runs?filter=latest" % (full, sha), "check_runs", 5)
        status = api("repos/%s/commits/%s/status" % (full, sha)) or {}
        runs = paged("repos/%s/actions/runs?branch=%s&exclude_pull_requests=true" % (full, branch),
                     "workflow_runs", 2)
    except Unavailable as e:
        if "Branch not found" in str(e) and "/branches/" in str(e):
            res["empty"] = True       # empty repository: the default branch does not exist
            return res
        res["error"] = str(e)
        return res
    except (KeyError, TypeError) as e:
        res["error"] = "unexpected reply shape: %s" % e
        return res
    by_suite = {r.get("check_suite_id"): r for r in runs}
    latest: Dict[Any, Dict[str, Any]] = {}
    for r in sorted(runs, key=lambda r: r.get("created_at") or "", reverse=True):
        if str(r.get("event", "")).startswith("pull_request") or r.get("status") != "completed":
            continue
        latest.setdefault(r.get("workflow_id"), r)
    try:
        wfs = paged("repos/%s/actions/workflows" % full, "workflows", 3)
    except Unavailable:
        wfs = []
    for w in wfs:
        if w.get("state") != "active" or w.get("id") in latest:
            continue
        try:
            one = api("repos/%s/actions/workflows/%s/runs?branch=%s&status=completed"
                      "&exclude_pull_requests=true&per_page=5" % (full, w["id"], branch))
        except Unavailable:
            continue
        for r in one.get("workflow_runs") or []:
            if not str(r.get("event", "")).startswith("pull_request"):
                latest[w["id"]] = r
                by_suite.setdefault(r.get("check_suite_id"), r)
                break
    seen_workflows = set()
    res["checks"] = len(crs) + len(status.get("statuses") or []) + len(latest)

    # 1. check runs on HEAD: Actions jobs and third-party apps (Supabase, Vercel, ...)
    actions_red: Dict[Any, List[Dict[str, Any]]] = {}
    for c in crs:
        if c.get("conclusion") not in RED:
            continue
        slug = (c.get("app") or {}).get("slug") or "unknown-app"
        suite = (c.get("check_suite") or {}).get("id")
        run = by_suite.get(suite)
        if slug == "github-actions" and run is None:
            try:
                found = api("repos/%s/actions/runs?check_suite_id=%s" % (full, suite))
                run = (found.get("workflow_runs") or [None])[0]
            except Unavailable:
                run = None
        if slug == "github-actions" and run is not None:
            actions_red.setdefault(run.get("workflow_id"), []).append(dict(c, _run=run))
            continue
        res["failing"].append({"name": c.get("name"), "source": "app:" + slug,
                               "trigger": "push", "check_run_id": c.get("id"),
                               "seen_at": c.get("completed_at"),
                               "url": c.get("html_url"), "kind_hint": "check"})
    for wid, jobs in actions_red.items():
        run = jobs[0]["_run"]
        seen_workflows.add(wid)
        res["failing"].append({"name": run.get("name"), "source": "actions", "workflow_id": wid,
                               "trigger": run.get("event"), "run_id": run.get("id"),
                               "url": run.get("html_url"),
                               "jobs": [j.get("id") for j in jobs], "kind_hint": "workflow",
                               "seen_at": run.get("created_at")})
        res["failing"][-1]["job_count"] = len(jobs)
    # 2. latest completed run of every workflow on the branch (catches schedules that ran on
    #    an older commit and so are not attached to HEAD)
    for wid, run in latest.items():
        if wid in seen_workflows or run.get("conclusion") not in RED:
            continue
        try:
            jobs = [j.get("id") for j in api("repos/%s/check-suites/%s/check-runs?per_page=100"
                                             % (full, run.get("check_suite_id"))).get(
                "check_runs", []) if j.get("conclusion") in RED]
        except Unavailable:
            jobs = []
        res["failing"].append({"name": run.get("name"), "source": "actions", "workflow_id": wid,
                               "trigger": run.get("event"), "run_id": run.get("id"),
                               "url": run.get("html_url"), "jobs": jobs, "job_count": len(jobs),
                               "kind_hint": "workflow", "off_head": run.get("head_sha") != sha,
                               "seen_at": run.get("created_at")})
    # 3. commit statuses on HEAD
    for s in status.get("statuses") or []:
        if s.get("state") in STATUS_RED:
            res["failing"].append({"name": s.get("context"), "source": "status",
                                   "trigger": "status", "url": s.get("target_url"),
                                   "seen_at": s.get("updated_at") or s.get("created_at"),
                                   "kind_hint": "status"})
    # classify and date every failure
    for f in res["failing"]:
        jobs = f.get("jobs") or ([f["check_run_id"]] if f.get("check_run_id") else [])
        blocked = budget_blocked(full, jobs) if jobs else None
        f["kind"] = ("budget" if blocked else "real" if blocked is False
                     else "real (annotations unreadable)" if jobs else "real")
        try:
            if f["kind_hint"] == "workflow":
                h = workflow_history(full, f["workflow_id"], branch)
            else:
                h = commit_history(full, branch, f["name"],
                                   "status" if f["kind_hint"] == "status" else "check")
        except Unavailable as e:
            h = {"red_since": None, "last_green": None, "bounded": True, "error": str(e)}
        f.update(h)
        if f.get("red_since") is None and f.get("seen_at"):
            # the walk found nothing (e.g. a pull_request run on HEAD): the failure itself is
            # the only dated evidence, so it is a lower bound
            f["red_since"], f["bounded"] = parse_ts(f["seen_at"]), False
            f["lower_bound"] = True
    return res


def red_mains(repos: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    started = NOW()
    try:
        repos = repos if repos is not None else list_repos()
    except Unavailable as e:
        return {"generated": started.isoformat(), "error": str(e), "repos": []}
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = list(ex.map(scan_repo, repos))
    return {"generated": started.isoformat(), "error": None, "repos": results}


def red_over(f: Dict[str, Any], hours: int = RED_HOURS) -> bool:
    t = f.get("red_since")
    if t is None:
        return bool(f.get("bounded"))   # red for longer than the walk could see
    return (NOW() - t).total_seconds() > hours * 3600


def since_text(f: Dict[str, Any]) -> str:
    if f.get("error"):
        return "UNAVAILABLE (%s)" % cell(f["error"], 60)
    if f.get("red_since") is None:
        return "unknown"
    s = "%s (%s)" % (fmt_ts(f["red_since"]), age(f["red_since"]))
    if f.get("lower_bound"):
        s = "at least since " + s
    if f.get("bounded"):
        if f.get("sampled"):
            s = "before " + s + ", no green in %s commits sampled of the last %s" % (
                f.get("reads", "?"), f.get("checked", "?"))
        else:
            s = "before " + s + ", no green in the last %s runs" % f.get("checked", "?")
    return s


def load_ledger() -> Dict[str, str]:
    p = os.path.join(STATE_DIR, "linear-ledger.json")
    try:
        with open(p) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def ticket_drafts(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One draft per default branch red for over 24h, keyed by repo for dedupe."""
    drafts = []
    for r in data.get("repos", []):
        old = [f for f in r["failing"] if red_over(f)]
        if not old:
            continue
        lines = ["- %s (%s, %s): red since %s. %s" % (
            cell(f["name"]), f["kind"], f["trigger"], since_text(f), f.get("url") or "")
            for f in old]
        budget_only = all(f["kind"] == "budget" for f in old)
        drafts.append({
            "key": "red-main:%s" % r["repo"],
            "repo": r["repo"],
            "title": "%s: default branch %s red for over 24h (%d check%s%s)" % (
                r["repo"].split("/")[1], r["branch"], len(old), "" if len(old) == 1 else "s",
                ", Actions budget" if budget_only else ""),
            "body": "Found by estate-watch red-main watch at %s AEST on %s@%s.\n\n%s\n" % (
                fmt_ts(NOW()), r["branch"], (r.get("sha") or "")[:7], "\n".join(lines)),
            "budget_only": budget_only,
        })
    return drafts


def last_ran(f: Dict[str, Any]) -> str:
    """A red result whose last run is over 14 days old is flagged: it may have stopped running."""
    t = parse_ts(f.get("seen_at")) if isinstance(f.get("seen_at"), str) else None
    if t and (NOW() - t).days > 14:
        return ", last ran %s ago" % age(t)
    return ""


def render_red_mains(data: Dict[str, Any], ledger: Dict[str, str]) -> str:
    out = ["# Red default branches", "",
           "Generated %s AEST by estate-watch red-main watch (read-only). "
           "Source: GitHub check runs, commit statuses and workflow runs on each default "
           "branch." % fmt_ts(NOW()), ""]
    if data.get("error"):
        out += ["UNAVAILABLE: %s" % cell(data["error"], 300), "",
                "No repository was scanned, so nothing below is a clean result."]
        return "\n".join(out) + "\n"
    repos = data["repos"]
    empty = [r for r in repos if r.get("empty")]
    repos = [r for r in repos if not r.get("empty")]
    bad = [r for r in repos if r["error"]]
    red = [r for r in repos if not r["error"] and r["failing"]]
    none = [r for r in repos if not r["error"] and not r["failing"] and r["checks"] == 0]
    green = [r for r in repos if not r["error"] and not r["failing"] and r["checks"] > 0]
    budget_only = [r for r in red if all(f["kind"] == "budget" for f in r["failing"])]
    out += ["Scanned %d repositories (%d more are empty): %d red (%d only because jobs never started: Actions "
            "budget), %d green, %d with no checks at all, %d UNAVAILABLE." % (
                len(repos), len(empty), len(red), len(budget_only), len(green), len(none), len(bad)), ""]
    for title, over in (("Red for over 24 hours", True), ("Red for under 24 hours", False)):
        rows = [(r, f) for r in red for f in r["failing"] if red_over(f) == over]
        out += ["## %s (%d checks)" % (title, len(rows)), ""]
        if not rows:
            out += ["None.", ""]
            continue
        out += ["| Repo | Branch @ HEAD | Check | Kind | Trigger | Red since | Evidence | Ticket |",
                "|---|---|---|---|---|---|---|---|"]
        for r, f in rows:
            out.append("| %s | %s @ %s | %s | %s | %s | %s | %s | %s |" % (
                r["repo"].split("/")[1], r["branch"], (r.get("sha") or "")[:7], cell(f["name"], 60)
                + (" (%d jobs)" % f["job_count"] if f.get("job_count", 0) > 1 else ""),
                "never started: Actions budget" if f["kind"] == "budget" else f["kind"],
                {"schedule": "scheduled", "dynamic": "Dependabot update"}.get(
                    f["trigger"], f["trigger"]) +
                (" (older commit)" if f.get("off_head") else "") + last_ran(f),
                since_text(f), f.get("url") or "-",
                ledger.get("red-main:%s" % r["repo"], "draft only" if over else "-")))
        out.append("")
    out += ["## UNAVAILABLE (%d)" % len(bad), ""]
    out += ["- %s: %s" % (r["repo"], cell(r["error"], 200)) for r in bad] or ["None."]
    out += ["", "## Green (%d)" % len(green), "", ", ".join(r["repo"].split("/")[1] for r in green)
            or "None.", "", "## No checks on HEAD and no workflow runs (%d)" % len(none), "",
            "Not evidence of health: nothing ran.", "",
            ", ".join(r["repo"].split("/")[1] for r in none) or "None.", "",
            "## Empty repositories, no default branch yet (%d)" % len(empty), "",
            ", ".join(r["repo"].split("/")[1] for r in empty) or "None.", ""]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- key health

def scan_logs(text: str) -> List[str]:
    """Pattern NAMES found in a log. The text itself is never returned or stored."""
    return sorted({k for k, rx in LOG_PATTERNS if rx.search(text or "")})


def names_in_log(text: str, candidates: List[str]) -> List[str]:
    """Which of the known secret NAMES appear in the log. Names only, never values."""
    return sorted({n for n in candidates if re.search(r"\b%s\b" % re.escape(n), text or "")})


def workflow_files(full: str, branch: str) -> List[Dict[str, Any]]:
    try:
        listing = api("repos/%s/contents/.github/workflows?ref=%s" % (full, branch))
    except Unavailable as e:
        if "404" in str(e) or "Not Found" in str(e):
            return []
        raise
    files = []
    for item in listing or []:
        if not str(item.get("name", "")).endswith((".yml", ".yaml")):
            continue
        body = api("repos/%s/contents/%s?ref=%s" % (full, item["path"], branch))
        text = base64.b64decode(body.get("content") or "").decode("utf-8", "replace")
        files.append({"path": item["path"], "text": text})
    return files


def parse_workflow(text: str) -> Dict[str, Any]:
    refs = sorted({m for m in SECRET_REF.findall(text) if m != "GITHUB_TOKEN"})
    scheduled = bool(re.search(r"^\s*schedule\s*:", text, re.M)) and "cron" in text
    name = re.search(r"^name\s*:\s*['\"]?(.+?)['\"]?\s*$", text, re.M)
    return {"secrets": refs, "scheduled": scheduled, "name": name.group(1) if name else None}


def repo_secret_names(full: str) -> Tuple[Optional[set], Optional[str]]:
    try:
        names = {s["name"] for s in paged("repos/%s/actions/secrets" % full, "secrets", 3)}
        envs = [e for e in api("repos/%s/environments?per_page=100" % full).get("environments", [])
                or [] if "-pr-" not in e.get("name", "")][:10]
        for env in envs:
            try:
                names |= {s["name"] for s in paged("repos/%s/environments/%s/secrets" % (
                    full, env["name"].replace(" ", "%20")), "secrets", 2)}
            except Unavailable:
                pass
        return names, None
    except Unavailable as e:
        return None, str(e)


def activity(full: str, branch: str, file: str) -> str:
    """'disabled', 'idle' (no run in 30 days), 'green', 'red' or 'unknown' for one workflow file."""
    try:
        w = api("repos/%s/actions/workflows/%s" % (full, file))
        if w.get("state") != "active":
            return "disabled"
        runs = api("repos/%s/actions/workflows/%s/runs?branch=%s&per_page=1&exclude_pull_requests=true"
                   % (full, file, branch)).get("workflow_runs") or []
    except Unavailable as e:
        # 404: GitHub has no such workflow registered (a fork whose Actions were never
        # enabled, or a file Actions does not load), so it never runs
        return "disabled" if "404" in str(e) else "unknown"
    if not runs or (NOW() - parse_ts(runs[0]["created_at"])).days > 30:
        return "idle"
    return "green" if runs[0].get("conclusion") in ("success", "neutral", "skipped") else "red"


def key_health_repo(repo: Dict[str, Any], red: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    full, branch = repo["full_name"], repo.get("default_branch") or "main"
    res: Dict[str, Any] = {"repo": full, "rows": [], "error": None}
    try:
        wfs = workflow_files(full, branch)
    except Unavailable as e:
        res["error"] = str(e)
        return res
    needed: Dict[str, List[Tuple[str, str]]] = {}   # key -> [(file, workflow name)]
    for w in wfs:
        p = parse_workflow(w["text"])
        if not p["scheduled"]:
            continue
        for s in p["secrets"]:
            needed.setdefault(s, []).append((os.path.basename(w["path"]),
                                             p["name"] or w["path"]))
    if not needed:
        return res
    present, err = repo_secret_names(full)
    # Red workflows on the default branch, by name. Logs are read only for real failures.
    red_wf = {f.get("name"): f for f in (red or {}).get("failing", [])
              if f.get("source") == "actions"}
    evidence: Dict[str, Tuple[List[str], List[str], Any]] = {}
    for name, f in red_wf.items():
        if f.get("kind") == "budget" or not f.get("run_id"):
            continue
        rc, out, _ = RUN(["gh", "run", "view", str(f["run_id"]), "-R", full, "--log-failed"],
                         timeout=120)
        if rc != 0:
            evidence[name] = ([], [], "%s (log UNAVAILABLE)" % f["run_id"])
            continue
        pats = scan_logs(out)
        hit = names_in_log(out, list(needed))
        out = ""  # drop the log text now; nothing below may use it
        evidence[name] = (pats, hit, f["run_id"])
    for key, uses in sorted(needed.items()):
        wnames = {w for _, w in uses}
        state, ev, who = "unknown", "-", None
        if present is None:
            ev = "UNAVAILABLE secret list: %s" % cell(err, 80)
        elif key not in present:
            state, ev = "missing", "not a repo or environment secret"
            for n in {w for _, w in uses}:
                pats = evidence.get(n, ([], [], None))
                if set(pats[0]) & MISSING_PATTERNS:
                    ev += "; run %s: %s" % (pats[2], ",".join(sorted(set(pats[0]) & MISSING_PATTERNS)))
                    break
            acts = {activity(full, branch, f) for f, _ in uses}
            if "red" in acts or "unknown" in acts:
                pass
            elif acts <= {"disabled", "idle"}:
                who = "nobody: workflow disabled or not run in 30 days"
            elif acts <= {"green", "disabled", "idle"}:
                who = "nobody: optional, the workflow passes without it"
        else:
            red_here = [n for n in wnames if n in red_wf]
            if not red_here:
                state, ev = "ok", "present; its scheduled workflows are not red on %s" % branch
            elif all(red_wf[n].get("kind") == "budget" for n in red_here):
                ev = "present; workflow never started (Actions budget), so untested"
            else:
                ev = "present; workflow red, log names no auth failure for it"
                for n in red_here:
                    pats, hit, run_id = evidence.get(n, ([], [], red_wf[n].get("run_id")))
                    # the key IS listed, so a "not set" pattern belongs to another input;
                    # only an authentication failure can point at this key
                    auth = sorted(set(pats) & AUTH_PATTERNS)
                    if not auth:
                        other = sorted(set(pats) & MISSING_PATTERNS)
                        if other:
                            ev = "present; run %s fails on another input (%s)" % (
                                run_id, ",".join(other))
                        continue
                    sole = len([k for k, u in needed.items() if n in {w for _, w in u}]) == 1
                    if key in hit or sole:
                        state = "dead"
                        ev = "run %s: %s%s" % (run_id, ",".join(auth),
                                               "" if key in hit else " (only secret it uses)")
                        break
                    ev = "present; run %s shows %s but does not name it" % (run_id, ",".join(auth))
        res["rows"].append({"key": key, "where": "%s (%s)" % (full.split("/")[1], ", ".join(
            sorted({f for f, _ in uses}))), "state": state, "evidence": ev,
            "who": who or "Phill (secret entry)" if state in ("missing", "dead") else
            "estate-watch" if state == "unknown" else "-"})
    return res


def probe_clis() -> List[Dict[str, str]]:
    """Login state of local CLIs. Only a derived state is kept; output is discarded."""
    rows = []

    def row(key, cmd, ok_rx, how):
        rc, out, err = RUN(cmd, timeout=20)
        text = (out or "") + (err or "")
        if rc == 127:
            state = "missing"
        elif rc == 0 and re.search(ok_rx, text):
            state = "ok"
        elif rc == 124:
            state = "unknown"
        else:
            state = "dead"
        rows.append({"key": key, "where": "this Mac", "state": state,
                     "evidence": "`%s` exit %s" % (how, rc),
                     "who": "Phill (re-login)" if state == "dead" else "-"})

    row("gh CLI login", ["gh", "auth", "status", "--hostname", "github.com"],
        r"Logged in to github\.com", "gh auth status")
    row("Vercel CLI login", ["vercel", "whoami"], r"\S", "vercel whoami")
    row("1Password CLI account", ["op", "account", "list"], r"\S", "op account list (no item reads)")
    row("Codex login (ChatGPT)", ["codex", "login", "status"], r"Logged in", "codex login status")
    row("Claude Code login", [os.path.join(HOME, ".local", "bin", "claude"), "auth", "status"],
        r'"loggedIn":\s*true', "claude auth status")
    rows.append({"key": "Supabase CLI login", "where": "this Mac", "state": "unknown",
                 "evidence": "not probed: the supabase-write-gate hook refuses the supabase CLI "
                             "in agent shells; a read-only probe is not yet on its allow-list",
                 "who": "estate-watch"})
    return rows


def key_health(red: Optional[Dict[str, Any]] = None,
               repos: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    try:
        repos = repos if repos is not None else list_repos()
    except Unavailable as e:
        return {"error": str(e), "rows": [], "cli": probe_clis()}
    by_repo = {r["repo"]: r for r in (red or {}).get("repos", [])}
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        res = list(ex.map(lambda r: key_health_repo(r, by_repo.get(r["full_name"])), repos))
    rows = [x for r in res for x in r["rows"]]
    return {"error": None, "rows": rows, "cli": probe_clis(),
            "unavailable": [(r["repo"], r["error"]) for r in res if r["error"]]}


def render_key_health(kh: Dict[str, Any]) -> str:
    order = {"dead": 0, "missing": 1, "unknown": 2, "ok": 3}
    out = ["# Key health", "",
           "Generated %s AEST by estate-watch key health (read-only). Secret NAMES only: the "
           "GitHub secrets endpoint returns names, never values, and log text is scanned in "
           "memory with only the pattern name and run id kept." % fmt_ts(NOW()), ""]
    if kh.get("error"):
        out += ["UNAVAILABLE: %s" % cell(kh["error"], 300), ""]
    rows = sorted(kh.get("cli", []) + kh.get("rows", []),
                  key=lambda r: (not str(r.get("who", "")).startswith("Phill"),
                                 order.get(r["state"], 9), r["where"], r["key"]))
    counts = {s: sum(1 for r in rows if r["state"] == s) for s in order}
    yours = sum(1 for r in rows if str(r.get("who", "")).startswith("Phill"))
    out += ["%d dead, %d missing, %d unknown, %d ok (scheduled workflows' secrets plus local "
            "CLI logins). %d need Phill; they are listed first." % (
                counts["dead"], counts["missing"], counts["unknown"], counts["ok"], yours),
            "", "| Key | Where it is needed | State | Evidence | Who fixes |", "|---|---|---|---|---|"]
    for r in rows:
        out.append("| %s | %s | %s | %s | %s |" % (cell(r["key"], 50), cell(r["where"], 90),
                                                 r["state"], cell(r["evidence"], 110), r["who"]))
    un = kh.get("unavailable") or []
    out += ["", "## UNAVAILABLE (%d)" % len(un), ""]
    out += ["- %s: %s" % (repo, cell(e, 160)) for repo, e in un] or ["None."]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- decision card

def pr_waiting(owner: str = OWNER) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    rc, out, err = RUN(["gh", "search", "prs", "--owner", owner, "--state", "open",
                        "--draft=false", "--json", "number,repository,title,url", "--limit", "100"])
    if rc != 0:
        return [], "gh search prs: exit %s: %s" % (rc, cell(err, 120))
    found = []
    for p in json.loads(out or "[]")[:PR_CAP]:
        repo = (p.get("repository") or {}).get("nameWithOwner")
        rc, o, _ = RUN(["gh", "pr", "view", str(p["number"]), "-R", repo, "--json",
                        "statusCheckRollup,isDraft,state,mergeable"])
        if rc != 0:
            continue
        v = json.loads(o or "{}")
        roll = v.get("statusCheckRollup") or []
        res = [(c.get("conclusion") or c.get("state") or "").upper() for c in roll]
        if v.get("isDraft") or v.get("state") != "OPEN" or not res:
            continue
        if v.get("mergeable") != "MERGEABLE":
            continue
        if all(x in ("SUCCESS", "NEUTRAL", "SKIPPED") for x in res):
            found.append({"repo": repo, "number": p["number"], "title": p.get("title"),
                          "url": p.get("url"), "mergeable": v.get("mergeable")})
    return found, None


def queue_waiting(path: str = QUEUE_STATUS) -> List[str]:
    try:
        with open(path, errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    out = []
    for ln in lines[-30:]:
        m = re.search(r"waiting on Phill:\s*([^|]+)", ln, re.I)
        if m and m.group(1).strip().lower() not in ("nothing", "nothing stated", "none", ""):
            out.append(m.group(1).strip())
    return out


def handoff_waiting(folder: str = OUT_DIR, days: int = 3) -> List[str]:
    out = []
    cutoff = NOW().timestamp() - days * 86400
    try:
        names = [n for n in os.listdir(folder) if n.startswith("handoff-") and n.endswith(".md")]
    except OSError:
        return []
    for n in sorted(names, reverse=True):
        p = os.path.join(folder, n)
        if os.path.getmtime(p) < cutoff:
            continue
        with open(p, errors="replace") as fh:
            text = fh.read()
        m = re.search(r"^#+\s*Waiting on Phill\s*$(.*?)(?=^#+\s|\Z)", text, re.M | re.S | re.I)
        if m:
            out += [re.sub(r"^\s*(?:\d+\.|-)\s*", "", x).strip() for x in m.group(1).splitlines()
                    if re.match(r"^\s*(?:\d+\.|-)\s+\S", x)]
    return out


def resolved(item: Dict[str, Any], red: Dict[str, Any], kh: Dict[str, Any]) -> Optional[bool]:
    """True when the item's own condition shows it was answered. None when it cannot be read."""
    r = item.get("resolve") or {}
    t = r.get("type")
    if t == "pr_closed":
        rc, out, _ = RUN(["gh", "pr", "view", str(r["number"]), "-R", r["repo"], "--json", "state"])
        if rc != 0:
            return None
        return json.loads(out or "{}").get("state") in ("MERGED", "CLOSED")
    if t == "check_green":
        repo = next((x for x in red.get("repos", []) if x["repo"] == r["repo"]), None)
        if repo is None or repo.get("error"):
            return None
        return not any(f["name"] == r["check"] for f in repo["failing"])
    if t == "no_budget_blocks":
        if not red.get("repos"):
            return None
        return not any(f["kind"] == "budget" for x in red["repos"] for f in x["failing"])
    if t == "keys_ok":
        rows = [x for x in kh.get("rows", []) if x["where"].startswith(r["repo"].split("/")[1] + " ")]
        if not rows:
            return None
        return all(x["state"] == "ok" for x in rows if x["key"] in r.get("keys", [x["key"]]))
    if t == "expires":
        return NOW() > parse_ts(r["at"])
    return False


def build_decisions(seed: List[Dict[str, Any]], red: Dict[str, Any], kh: Dict[str, Any],
                    prs: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    items, dropped = [], []
    for s in seed:
        state = resolved(s, red, kh)
        if state is True:
            dropped.append("%s (answered: %s)" % (s["id"], s.get("resolve", {}).get("type")))
            continue
        items.append(dict(s, unreadable=state is None))
    seeded_prs = {(i.get("resolve") or {}).get("number") for i in items}
    for p in prs:
        if p["number"] in seeded_prs:
            continue
        items.append({"id": "pr-%s-%s" % (p["repo"].split("/")[1], p["number"]),
                      "priority": 50,
                      "question": "Merge %s #%s, \"%s\"?" % (p["repo"].split("/")[1], p["number"],
                                                          cell(p["title"], 70)),
                      "recommendation": "Yes: every check on its head is green and it is not a draft.",
                      "evidence": p["url"], "on_yes": "You merge it; I watch main after the merge."})
    dead = [r for r in kh.get("rows", []) if r["state"] in ("dead", "missing")
            and str(r.get("who", "")).startswith("Phill")]
    covered = " ".join(json.dumps(i.get("resolve", {})) for i in items)
    for r in dead:
        repo = r["where"].split(" ")[0]
        if repo in covered:
            continue
        covered += " " + repo
        n = sum(1 for x in dead if x["where"].split(" ")[0] == repo)
        items.append({"id": "keys-%s" % repo, "priority": 40,
                      "question": "Shall I hand you a ready-to-run command to enter the %d %s key%s "
                                  "for %s?" % (n, "dead or missing", "" if n == 1 else "s", repo),
                      "recommendation": "Yes: its scheduled checks cannot pass without them.",
                      "evidence": "~/session-handoffs/KEY-HEALTH.md",
                      "on_yes": "I prepare one masked-input command per key; you run it."})
    items.sort(key=lambda i: (-int(i.get("priority", 0)), i["id"]))
    if len(items) > MAX_DECISIONS:
        rest = items[MAX_DECISIONS:]
        dropped.append("%d more not shown (lowest priority): %s" % (
            len(rest), ", ".join(i["id"] for i in rest)))
    return items[:MAX_DECISIONS], dropped


def render_decisions(items, dropped, notes, sources_unavailable) -> str:
    out = ["# Decisions for Phill", "",
           "Generated %s AEST by estate-watch. At most %d, each one yes or no. Items drop off by "
           "themselves when the evidence shows they are answered." % (fmt_ts(NOW()), MAX_DECISIONS), ""]
    if not items:
        out += ["Nothing needs your decision today.", ""]
    for n, i in enumerate(items, 1):
        out += ["%d. %s" % (n, i["question"]),
                "   - Recommendation: %s" % i["recommendation"],
                "   - Evidence: %s" % i["evidence"],
                "   - On yes: %s" % i["on_yes"]]
        if i.get("unreadable"):
            out.append("   - Note: could not re-check whether this is already answered.")
        out.append("")
    if dropped:
        out += ["Not on the card: %s." % "; ".join(dropped), ""]
    if notes:
        out += ["## Also noted in queue status and handoffs (not decisions)", ""]
        out += ["- %s" % cell(x, 160) for x in notes[:5]] + [""]
    if sources_unavailable:
        out += ["UNAVAILABLE sources: %s" % "; ".join(cell(x, 120) for x in sources_unavailable), ""]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- files

def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _json_default(o):
    if isinstance(o, dt.datetime):
        return o.isoformat()
    raise TypeError(type(o))


def _revive(data):
    for r in data.get("repos", []):
        for f in r.get("failing", []):
            for k in ("red_since", "last_green"):
                if isinstance(f.get(k), str):
                    f[k] = dt.datetime.fromisoformat(f[k])
    return data


def load_json(name: str) -> Dict[str, Any]:
    try:
        with open(os.path.join(STATE_DIR, name)) as fh:
            return _revive(json.load(fh))
    except (OSError, ValueError):
        return {}


def cmd_red_mains() -> Dict[str, Any]:
    data = red_mains()
    write(os.path.join(STATE_DIR, "red-mains.json"), json.dumps(data, default=_json_default, indent=1))
    drafts = ticket_drafts(data) if not data.get("error") else []
    ledger = load_ledger()
    write(os.path.join(STATE_DIR, "linear-drafts.json"), json.dumps(
        [dict(d, ticket=ledger.get(d["key"])) for d in drafts], indent=1))
    write(os.path.join(OUT_DIR, "RED-MAINS.md"), render_red_mains(data, ledger))
    return data


def cmd_key_health(red: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    red = red if red is not None else load_json("red-mains.json")
    kh = key_health(red)
    write(os.path.join(STATE_DIR, "key-health.json"), json.dumps(kh, indent=1))
    write(os.path.join(OUT_DIR, "KEY-HEALTH.md"), render_key_health(kh))
    return kh


def covered_note(note: str, seed: List[Dict[str, Any]]) -> bool:
    """A handoff or queue line that a seeded item already covers (seed 'covers' phrases)."""
    low = note.lower()
    return any(c.lower() in low for i in seed for c in i.get("covers", []))


def cmd_decisions(red=None, kh=None) -> None:
    red = red if red is not None else load_json("red-mains.json")
    kh = kh if kh is not None else load_json("key-health.json")
    try:
        with open(os.path.join(STATE_DIR, "decisions-seed.json")) as fh:
            seed = json.load(fh)
    except (OSError, ValueError):
        seed = []
    prs, err = pr_waiting()
    unavailable = [err] if err else []
    if not red.get("repos"):
        unavailable.append("red-mains data missing or unreadable")
    items, dropped = build_decisions(seed, red, kh, prs)
    notes = [n for n in queue_waiting() + handoff_waiting() if not covered_note(n, seed)]
    write(os.path.join(OUT_DIR, "DECISIONS.md"), render_decisions(items, dropped, notes, unavailable))


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=["red-mains", "key-health", "decisions", "all"])
    a = ap.parse_args(argv)
    if a.command == "red-mains":
        d = cmd_red_mains()
        return 1 if d.get("error") else 0
    if a.command == "key-health":
        cmd_key_health()
        return 0
    if a.command == "decisions":
        cmd_decisions()
        return 0
    red = cmd_red_mains()
    kh = cmd_key_health(red)
    cmd_decisions(red, kh)
    print("estate-watch: wrote RED-MAINS.md, KEY-HEALTH.md, DECISIONS.md in %s" % OUT_DIR)
    return 1 if red.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
