#!/usr/bin/env python3
"""Wait for GitHub CI on one exact SHA without spending the account's shared API allowance.

  python3 ci_wait.py --repo owner/repo --sha <40-hex> --require NAME [--require NAME ...]
                     [--interval 300] [--timeout 3600]

Use this instead of `gh run watch` (which reads every few seconds) or a hand-made poll loop.
Every session on the account shares one GitHub REST allowance (5000 an hour for core). On
12/11/2026 several sessions watching CI ran it to zero; each `gh run watch` then exited 1
with "API rate limit exceeded (HTTP 403)" while the run itself was only queued, so an exit
code read alone reported a red check that never ran.

What it does, in order, on every read:
  1. Reads the remaining allowance (`gh api rate_limit`, which itself costs nothing). Below
     RESERVE it sleeps to the reset instead of calling; a reset past --timeout is UNKNOWN.
  2. Reads every check run, commit status and workflow run on the SHA through
     pr_merge_ready.read_checks, and judges them through pr_merge_ready.check_blockers, so
     "which check counts as green" has one owner.
  3. Waits --interval seconds, never less than FLOOR (a shorter request is raised to it).

Verdicts (one line on stdout, reasons indented under it):
  CI_WAIT_GREEN    exit 0  every --require name finished success, and every check run, status and
                           workflow run listed finished green
  CI_WAIT_FAILED   exit 1  a check run, status or workflow run finished unsuccessfully
  CI_WAIT_UNKNOWN  exit 3  a rate-limit refusal (HTTP 403/429), any other failed or partial read,
                           a required check not seen or still running at --timeout, a required check
                           that finished without success (neutral, skipped), or anything still
                           running at --timeout. Never a failure, never a pass: read again later.
  CI_WAIT_FOUNDER_STEP exit 4  nothing failed and nothing is running, but a check the repository
                           declares in .github/pr-release-gate-founder-steps.json (default branch, read
                           once per run) finished `failure` as designed: a named step only the
                           founder can take, e.g. applying a migration. Never a pass. While other
                           checks still run the verdict stays PENDING, so the wait goes on.
  CI_WAIT_JOB_NOT_STARTED exit 5  FAILED, and GitHub refused to start at least one of the red jobs for
                           account billing. The FIRST line of output says so. Never a pass; re-running
                           does not help (pr_merge_ready.never_started_report, UNI-3706).
--require is mandatory: green without it would only mean "everything listed so far", and a robot's
check run can finish before the workflow the caller waits for has registered.
  exit 2                   bad arguments
The floor is per process: it cannot stop another session polling. The allowance read is
what protects the shared limit.
"""
import argparse
import json
import re
import subprocess
import sys
import time

# check_blockers is re-exported on purpose: tests pin that ci_wait and pr_merge_ready share one rule.
from pr_merge_ready import (UNREADABLE, gh_run, make_call, GH_TIMEOUT, strict_json, ReadError, check_blockers, classify_checks, founder_check_runs, job_replacement_unfinished,  # noqa: F401
                            http_status, read_checks, read_founder_markers, read_founder_steps, PIN_READS,
                            MARKER_PAGES, EXIT_BILLING, NEVER_STARTED_JOBS, never_started_candidates, never_started_report)

FLOOR = 300           # seconds between reads, at least
RESERVE = 200         # leave this much of the hourly allowance for other sessions
RESET_SLACK = 5       # seconds after GitHub's reset time before reading again
MIN_ALLOWANCE_WAIT = 60  # shortest wait for the allowance, even when the reset time has passed
SHA_RE = re.compile(r"[0-9a-f]{40}")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def allowance(call):
    core = call(["api", "rate_limit"])["resources"]["core"]
    return int(core["remaining"]), int(core["reset"])


def required_gaps(runs, statuses, workflow_runs, required):
    """Return (pending, unproven) for the checks the caller waits for, by check-run name or status context.

    "Everything listed is green" is not evidence: a robot's check run can finish neutral seconds after a
    push, before the workflow the caller waits for has registered. So each required name needs its own
    positive evidence, a check run that finished `success` or a status in state `success`. Not seen yet,
    seen still running, or cancelled while a newer run of its workflow is unfinished, is pending. Seen, finished, with no success (neutral, skipped, or a failure
    that check_blockers counts as superseded) proves nothing and is unproven at once."""
    pending, unproven = [], []
    for name in required:
        mine = [r for r in runs if r["name"] == name]
        theirs = [s for s in statuses if s["context"] == name]
        if any(r["status"] == "completed" and r["conclusion"] == "success" for r in mine) or \
                any(s["state"] == "success" for s in theirs):
            continue
        if not mine and not theirs:
            pending.append(f"required check not seen yet: {name}")
        elif any(r["status"] != "completed" for r in mine) or any(s["state"] == "pending" for s in theirs):
            pending.append(f"required check still running: {name}")
        elif any(job_replacement_unfinished(r, workflow_runs) for r in mine):
            pending.append(f"required check cancelled, newer workflow run unfinished: {name}")
        else:
            seen = sorted({r["conclusion"] for r in mine} | {s["state"] for s in theirs})
            unproven.append(f"required check {name} finished {'/'.join(map(str, seen))}, not success")
    return pending, unproven


def judge(runs, statuses, workflow_runs, required, founder_steps=frozenset()):
    """Return ("GREEN" | "FAILED" | "UNKNOWN" | "PENDING" | "FOUNDER_STEP", reasons).

    FOUNDER_STEP: nothing failed and nothing is still running, but a check the repository declares
    as a founder step (pr_merge_ready.read_founder_steps) finished red as designed. Never GREEN.
    Checked last, so a real failure is still FAILED and a running check is still PENDING."""
    required = list(required)
    hard, pending, founder, unread = classify_checks(runs, statuses, workflow_runs, founder_steps)
    if hard:  # a proven failure decides on its own; an unread marker beside it is only listed
        return "FAILED", (hard + [f"founder-step marker unread (also red): {u}" for u in unread]
                          + [f"founder step (also red): {f}" for f in founder])
    if unread:
        return "UNKNOWN", unread + [f"founder step (also red): {f}" for f in founder]
    req_pending, _ = required_gaps(runs, statuses, workflow_runs, required)
    # A required name is let off its proof only when every finished non-success run of that name is
    # an ACTIVE founder step (founder_check_runs): a same-named neutral check, a skipped rerun, or a
    # red that a later run superseded proves nothing and stays unproven. Exact names, never text.
    active = {id(r) for r in founder_check_runs(runs, workflow_runs, founder_steps)}

    def excused(name):
        done = [r for r in runs if r.get("name") == name and r.get("status") == "completed"
                and r.get("conclusion") != "success"]
        theirs = [s for s in statuses if s.get("context") == name]
        return bool(done) and not theirs and all(id(r) in active for r in done)
    _, unproven = required_gaps(runs, statuses, workflow_runs, [n for n in required if not excused(n)])
    if unproven:
        return "UNKNOWN", unproven + [f"founder step (also red): {f}" for f in founder]
    pending += req_pending
    if not runs:
        pending.append("no check runs on this SHA yet")
    if pending:
        return "PENDING", pending + [f"founder step (waiting on the founder): {f}" for f in founder]
    if founder:
        return "FOUNDER_STEP", founder
    return "GREEN", []


def wait(repo, sha, required, interval, timeout, run, sleep, now):
    """Return (verdict, reasons, counts); verdict is GREEN, FAILED, FOUNDER_STEP, UNKNOWN or JOB_NOT_STARTED
    (then reasons[0] is the first line to print)."""
    call = make_call(run)
    required = list(required)
    deadline = now() + timeout
    founder_steps = None  # read once per run, from the default branch, after the first allowance check
    while True:
        try:
            remaining, reset = allowance(call)
        except UNREADABLE as e:
            return "UNKNOWN", [f"could not read the remaining allowance: {e}"], None
        # Marker reads come on top of the usual poll: the workflow pin (PIN_READS) and up to
        # MARKER_PAGES pages for each of (at most) two candidates per declared step, so a poll
        # never spends into the reserve to read them.
        marker_reads = (PIN_READS + MARKER_PAGES) * 2 * len(founder_steps or ())
        if remaining < RESERVE + marker_reads:
            # Never a zero-second sleep: a reset time already past (clock skew, stale answer) waits
            # MIN_ALLOWANCE_WAIT, so the loop always moves toward the deadline.
            pause = max(reset + RESET_SLACK - now(), MIN_ALLOWANCE_WAIT)
            if now() + pause > deadline:
                return "UNKNOWN", [f"API allowance {remaining} left, resets at epoch {reset}; waiting for it "
                                   f"would pass the {timeout}s timeout"], None
            sleep(pause)
            continue
        if founder_steps is None:
            try:
                founder_steps = read_founder_steps(repo, call)
            except UNREADABLE as e:
                return "UNKNOWN", [f"could not read the founder-step declaration: {e}"], None
            if founder_steps:
                continue  # the allowance was judged before the marker cost was known; judge it again
        try:
            runs, statuses, workflow_runs = read_checks(repo, sha, call)
            read_founder_markers(repo, runs, workflow_runs, founder_steps, call, sha=sha)
            verdict, reasons = judge(runs, statuses, workflow_runs, required, founder_steps)
        except UNREADABLE as e:
            return "UNKNOWN", [f"could not read the checks: {e}"], None
        counts = (len(runs), len(statuses), len(workflow_runs))
        if verdict == "FAILED":  # the answer stands; these reads only say whether GitHub started the red jobs
            wanted = 2 * min(NEVER_STARTED_JOBS, len(never_started_candidates(runs)))
            try:  # read again: the reads above, and other sessions, have spent since this poll began
                spare = allowance(call)[0] - RESERVE if wanted else 0
            except UNREADABLE:
                spare = -1
            if spare < wanted:
                return verdict, reasons + ["not looked at, the API allowance is low or could not be read: "
                                           "whether GitHub started these jobs"], counts
            first, notes = never_started_report(runs, sha, lambda path: call(["api", f"repos/{repo}/{path}"]))
            return ("JOB_NOT_STARTED", [first, *reasons, *notes], counts) if first else (verdict, reasons + notes, counts)
        if verdict != "PENDING":
            return verdict, reasons, counts
        if now() + interval > deadline:
            return "UNKNOWN", [f"still pending at the {timeout}s timeout"] + reasons, counts
        sleep(interval)


def main(argv=None, run=gh_run, sleep=time.sleep, now=time.time):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True, help="owner/repo")
    ap.add_argument("--sha", required=True, help="the exact 40-character commit SHA")
    ap.add_argument("--require", required=True, action="append", metavar="NAME",
                    help="a check-run name or status context that must finish success (repeat for each; "
                         "pass the repository's required checks)")
    ap.add_argument("--interval", type=int, default=FLOOR, help=f"seconds between reads (at least {FLOOR})")
    ap.add_argument("--timeout", type=int, default=3600, help="seconds before giving up as UNKNOWN")
    a = ap.parse_args(argv)
    if not REPO_RE.fullmatch(a.repo):
        ap.error("--repo must be owner/repo")
    if not SHA_RE.fullmatch(a.sha):
        ap.error("--sha must be the full 40-character lowercase commit SHA")
    if a.timeout < 0:
        ap.error("--timeout must not be negative")
    if any(not n.strip() for n in a.require):
        ap.error("--require needs a check name")
    interval = a.interval
    if interval < FLOOR:
        interval = FLOOR
    verdict, reasons, counts = wait(a.repo, a.sha, a.require, interval, a.timeout, run, sleep, now)
    tail = f" checks={counts[0]} statuses={counts[1]} workflow_runs={counts[2]}" if counts else ""
    if verdict == "JOB_NOT_STARTED":
        print(reasons.pop(0))  # the first line of output, before the CI_WAIT_ line
    print(f"CI_WAIT_{verdict} {a.repo} sha={a.sha[:12]}{tail}")
    for r in reasons:
        print(f"  - {r}")
    if a.interval < FLOOR:
        print(f"note: --interval {a.interval}s raised to the {FLOOR}s floor")
    return {"GREEN": 0, "FAILED": 1, "FOUNDER_STEP": 4, "JOB_NOT_STARTED": EXIT_BILLING}.get(verdict, 3)


if __name__ == "__main__":
    sys.exit(main())
