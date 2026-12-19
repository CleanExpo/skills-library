"""estate-watch: red-main watch (RED-MAINS.md). See estate_watch.py for the command line."""
from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

import ew_common as c
from ew_common import *  # noqa: F401,F403  constants and helpers shared by every report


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
                 % (full, wid, enc(branch)), "workflow_runs", max_pages=HISTORY_RUNS // 100)
    runs = [r for r in runs if not str(r.get("event", "")).startswith("pull_request")
            and r.get("status") == "completed"]
    runs.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    red_since, failures = None, 0
    for r in runs:
        if r.get("conclusion") == "success":
            return {"red_since": red_since, "last_green": parse_ts(r.get("created_at")),
                    "failures": failures, "bounded": False}
        if r.get("conclusion") not in DECISIVE:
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
        full, sha, enc(name))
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
    commits = paged("repos/%s/commits?sha=%s" % (full, enc(branch)), None,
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
        b = api("repos/%s/branches/%s" % (full, enc(branch)))
        sha = b["commit"]["sha"]
        res["sha"] = sha
        res["head_date"] = b["commit"]["commit"]["committer"]["date"]
        crs = paged("repos/%s/commits/%s/check-runs?filter=latest" % (full, sha), "check_runs", 10, whole=True)
        status = api("repos/%s/commits/%s/status" % (full, sha)) or {}
        runs = paged("repos/%s/actions/runs?branch=%s&exclude_pull_requests=true" % (full, enc(branch)),
                     "workflow_runs", 2)
    except Unavailable as e:
        if "Branch not found" in str(e) and "/branches/" in str(e):
            res["empty"] = True       # empty repository: the default branch does not exist
            return res
        res["error"] = str(e)
        return res
    except (KeyError, TypeError) as e:
        res["error"] = "unexpected reply shape: %s" % e.__class__.__name__
        return res
    by_suite = {r.get("check_suite_id"): r for r in runs}
    latest: Dict[Any, Dict[str, Any]] = {}
    for r in sorted(runs, key=lambda r: r.get("created_at") or "", reverse=True):
        if str(r.get("event", "")).startswith("pull_request") or r.get("status") != "completed" \
                or r.get("conclusion") not in DECISIVE:
            continue
        latest.setdefault(r.get("workflow_id"), r)
    try:
        wfs = paged("repos/%s/actions/workflows" % full, "workflows", 3, whole=True)
    except Unavailable as e:
        wfs = []
        res["gaps"] = res.get("gaps", []) + ["workflow list unreadable: %s" % cell(e, 100)]
    for w in wfs:
        if w.get("state") != "active" or w.get("id") in latest:
            continue
        try:
            one = api("repos/%s/actions/workflows/%s/runs?branch=%s&status=completed"
                      "&exclude_pull_requests=true&per_page=30" % (full, w["id"], enc(branch)))
        except Unavailable:
            res["gaps"] = res.get("gaps", []) + ["runs of workflow %s unreadable" % w.get("id")]
            continue
        for r in one.get("workflow_runs") or []:
            if not str(r.get("event", "")).startswith("pull_request") and r.get("conclusion") in DECISIVE:
                latest[w["id"]] = r
                by_suite.setdefault(r.get("check_suite_id"), r)
                break
    seen_workflows = set()
    # only a result counts: a repository whose every check was skipped has proven nothing
    res["checks"] = len(latest) + sum(1 for x in crs if x.get("conclusion") in DECISIVE) + sum(
        1 for x in status.get("statuses") or [] if x.get("state") in STATUS_RED | {"success"})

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
                               "url": link(full, "commit", sha), "kind_hint": "check"})
    for wid, jobs in actions_red.items():
        run = jobs[0]["_run"]
        seen_workflows.add(wid)
        res["failing"].append({"name": run.get("name"), "source": "actions", "workflow_id": wid,
                               "trigger": run.get("event"), "run_id": run.get("id"),
                               "url": link(full, "actions/runs", run.get("id")),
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
            unread = False
        except Unavailable:
            jobs, unread = [], True
        res["failing"].append({"name": run.get("name"), "source": "actions", "workflow_id": wid,
                               "trigger": run.get("event"), "run_id": run.get("id"),
                               "url": link(full, "actions/runs", run.get("id")), "jobs": jobs,
                               "job_count": len(jobs), "jobs_unread": unread,
                               "kind_hint": "workflow", "off_head": run.get("head_sha") != sha,
                               "seen_at": run.get("created_at")})
    # 3. commit statuses on HEAD
    for s in status.get("statuses") or []:
        if s.get("state") in STATUS_RED:
            res["failing"].append({"name": s.get("context"), "source": "status",
                                   "trigger": "status", "url": link(full, "commit", sha),
                                   "seen_at": s.get("updated_at") or s.get("created_at"),
                                   "kind_hint": "status"})
    # classify and date every failure
    for f in res["failing"]:
        jobs = f.get("jobs") or ([f["check_run_id"]] if f.get("check_run_id") else [])
        blocked = budget_blocked(full, jobs) if jobs else None
        f["kind"] = ("budget" if blocked else "real" if blocked is False
                     else "real (annotations unreadable)" if jobs or f.get("jobs_unread") else "real")
        try:
            if f["kind_hint"] == "workflow":
                h = workflow_history(full, f["workflow_id"], branch)
            else:
                h = commit_history(full, branch, f["name"],
                                   "status" if f["kind_hint"] == "status" else "check")
        except Unavailable as e:
            h = {"red_since": None, "last_green": None, "bounded": True, "error": str(e)}
        except SHAPE_ERRORS as e:          # this check's history only; the failure itself stands
            h = {"red_since": None, "last_green": None, "bounded": True,
                 "error": "unexpected reply shape: %s" % e.__class__.__name__}
        f.update(h)
        if f.get("red_since") is None and f.get("seen_at"):
            # the walk found nothing (e.g. a pull_request run on HEAD): the failure itself is
            # the only dated evidence, so it is a lower bound
            f["red_since"], f["bounded"] = parse_ts(f["seen_at"]), False
            f["lower_bound"] = True
    return res


def red_mains(repos: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    started = c.NOW()
    try:
        repos = repos if repos is not None else list_repos()
    except Unavailable as e:
        return {"generated": started.isoformat(), "error": str(e), "repos": []}
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = list(ex.map(lambda r: guarded(scan_repo, r), repos))
    return {"generated": started.isoformat(), "error": None, "repos": results}


def red_over(f: Dict[str, Any], hours: int = RED_HOURS) -> bool:
    t = f.get("red_since")
    if t is None:
        return bool(f.get("bounded"))   # red for longer than the walk could see
    return (c.NOW() - t).total_seconds() > hours * 3600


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
            got = json.load(fh)
        return got if isinstance(got, dict) else {}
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
                fmt_ts(c.NOW()), r["branch"], (r.get("sha") or "")[:7], "\n".join(lines)),
            "budget_only": budget_only,
        })
    return drafts


def last_ran(f: Dict[str, Any]) -> str:
    """A red result whose last run is over 14 days old is flagged: it may have stopped running."""
    t = parse_ts(f.get("seen_at")) if isinstance(f.get("seen_at"), str) else None
    if t and (c.NOW() - t).days > 14:
        return ", last ran %s ago" % age(t)
    return ""


def render_red_mains(data: Dict[str, Any], ledger: Dict[str, str]) -> str:
    out = ["# Red default branches", "",
           "Generated %s AEST by estate-watch red-main watch (read-only). "
           "Source: GitHub check runs, commit statuses and workflow runs on each default "
           "branch." % fmt_ts(c.NOW()), ""]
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
    green = [r for r in repos if not r["error"] and not r["failing"] and r["checks"] > 0
             and not r.get("gaps")]
    partial = [r for r in repos if not r["error"] and not r["failing"] and r.get("gaps")]
    budget_only = [r for r in red if all(f["kind"] == "budget" for f in r["failing"])]
    out += ["Scanned %d repositories (%d more are empty): %d red (%d only because jobs never started: Actions "
            "budget), %d green, %d with no result at all, %d UNAVAILABLE." % (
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
    if partial:
        out += ["", "Not called green because part of the read failed:"]
        out += ["- %s: %s" % (r["repo"], "; ".join(r["gaps"][:3])) for r in partial]
    out += ["", "## Green (%d)" % len(green), "", ", ".join(r["repo"].split("/")[1] for r in green)
            or "None.", "", "## No check or workflow run that passed or failed (%d)" % len(none), "",
            "Not evidence of health: nothing ran, or everything was skipped.", "",
            ", ".join(r["repo"].split("/")[1] for r in none) or "None.", "",
            "## Empty repositories, no default branch yet (%d)" % len(empty), "",
            ", ".join(r["repo"].split("/")[1] for r in empty) or "None.", ""]
    return "\n".join(out) + "\n"


