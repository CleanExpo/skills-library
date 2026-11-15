#!/usr/bin/env python3
"""Is this PR ready for the founder to press Merge? Read-only.

  python3 pr_merge_ready.py --repo owner/repo --pr N [--head SHA] [--wait SECONDS]

READY needs all of: PR open and not draft, head equals --head when given, every
check run, commit status and workflow run on the head finished green, CodeRabbit's
completed review of the exact head where the repository uses CodeRabbit, zero
unresolved review threads, and GitHub's mergeStateStatus CLEAN. A repo that requires
conversation resolution stays BLOCKED with every check green while one thread is
open; this is the check that catches it.

CodeRabbit (UNI-3419): it posts no status while it works. The head carries no
`CodeRabbit` status until the review ends, then one: state success, description
"Review completed". That status on the head is the only evidence accepted; a head
without it is not reviewed yet. A repository uses CodeRabbit when CodeRabbit wrote on
this pull request or on any of its RECENT most recent ones (it comments on each within
seconds of opening, drafts included). Where it wrote on none of them, READY does not
wait for it and the line says `coderabbit=not-detected`. A repository that removes
CodeRabbit therefore stays NOT_READY until RECENT pull requests have opened without
it; that is the intended direction of failure.

--wait polls every 30s while something is still pending (checks running, CodeRabbit
not finished on the head, merge state UNKNOWN). A hard blocker (failed check, open
thread, wrong head) stops at once. When the window ends with something still pending
the answer is NOT_READY and each missing thing is named.
Exit 0 READY, 1 NOT_READY, 2 could not read GitHub.
"""
import argparse
import json
import subprocess
import sys
import time
from datetime import datetime

GREEN = {"success", "skipped", "neutral"}
RECENT = 20  # the repository's latest pull requests, read to tell "uses CodeRabbit" from "not installed"
QUERY = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
pullRequests(last:%d,orderBy:{field:CREATED_AT,direction:ASC}){nodes{number
comments(first:20){nodes{author{login}}}}}
pullRequest(number:$n){state isDraft mergeStateStatus headRefOid
comments(first:20){nodes{author{login}}}
timelineItems(last:1,itemTypes:[READY_FOR_REVIEW_EVENT]){nodes{... on ReadyForReviewEvent{createdAt}}}
reviewThreads(first:100){pageInfo{hasNextPage} nodes{isResolved path line
comments(first:1){nodes{author{login} body}}}}
reviews(last:50){nodes{author{login}}}}}}""" % RECENT


class ReadError(Exception):
    pass


def gh(args):
    p = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        raise ReadError(f"gh {' '.join(args[:2])} exit {p.returncode}: {p.stderr.strip()[:300]}")
    return json.loads(p.stdout)


def fetch(repo, pr):
    owner, name = repo.split("/", 1)
    data = gh(["api", "graphql", "-f", f"query={QUERY}", "-f", f"owner={owner}",
               "-f", f"name={name}", "-F", f"n={pr}"])
    p = (data.get("data") or {}).get("repository", {}).get("pullRequest")
    if not p:
        raise ReadError(f"PR {repo}#{pr} not readable: {json.dumps(data)[:300]}")
    # No default: an answer without the recent pull requests cannot say "CodeRabbit is not used here".
    p["recentPullRequests"] = data["data"]["repository"]["pullRequests"]["nodes"]
    return (p, *read_checks(repo, p["headRefOid"]))


def read_checks(repo, sha, call=None):
    """Read every check run, commit status and workflow run on one exact SHA.

    The one place a head's checks are read (pr_merge_ready and ci_wait both call it).
    `call` runs one `gh` argument list and returns parsed JSON; default `gh`.
    A partial page raises ReadError: an unread check is not a passed check."""
    call = call or gh
    runs = page(call(["api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100"]), "check_runs", sha)
    status = call(["api", f"repos/{repo}/commits/{sha}/status?per_page=100"])
    statuses = page(status, "statuses", sha)
    if status.get("state") not in ("success", "pending", "failure", "error"):
        raise ReadError(f"combined status on {sha[:8]} has no known state: {json.dumps(status.get('state'))}")
    if status["state"] in ("failure", "error") and not any(s.get("state") in ("failure", "error")
                                                           for s in statuses):
        raise ReadError(f"combined status on {sha[:8]} is {status['state']} but no status failed; not trusted")
    wf = page(call(["api", f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100"]), "workflow_runs", sha)
    by_suite = {w["check_suite_id"]: {"id": w["workflow_id"], "created_at": w["created_at"]} for w in wf}
    for r in runs:
        r["workflow"] = by_suite.get((r.get("check_suite") or {}).get("id"))
    return runs, statuses, wf


def page(answer, key, sha):
    """The one strict reader for a GitHub list page. Green needs positive evidence, so an answer that is
    not exactly {total_count: int, <key>: list} with the count matching the list raises ReadError: a
    missing key is never an empty list, and a partial page is never the whole set."""
    if not isinstance(answer, dict) or not isinstance(answer.get(key), list) or "total_count" not in answer:
        raise ReadError(f"{key} answer for {sha[:8]} is not the expected shape: {json.dumps(answer)[:200]}")
    if answer["total_count"] != len(answer[key]):
        raise ReadError(f"{key} on {sha[:8]}: total_count {answer['total_count']} but {len(answer[key])} read; "
                        "not all were read")
    return answer[key]


def superseded(r, runs):
    """A finished non-green Actions check run is superseded when the same check name from the same
    workflow has a later-TRIGGERED run on this head that finished green (a label-gated workflow
    re-run by the `labeled` event). Trigger time, not completion time: a rerun of the old run keeps
    its original payload and trigger. Runs without a known workflow are never superseded."""
    w = r.get("workflow")
    if not w:
        return False
    return any(o is not r and o.get("workflow") and o["name"] == r["name"]
               and o["workflow"]["id"] == w["id"] and o["workflow"]["created_at"] > w["created_at"]
               and o["status"] == "completed" and o["conclusion"] in GREEN
               for o in runs)


def check_blockers(runs, statuses, workflow_runs):
    """Return (hard, pending) for a head's check runs, commit statuses and workflow runs.

    The one rule for which check counts as green (pr_merge_ready and ci_wait both call it).
    A workflow run that finished non-green blocks even when every check run under it is green:
    a workflow that fails at startup leaves no failed check run behind. It is superseded only
    by a later-triggered run of the same workflow on this head that finished green."""
    hard, pending = [], []
    for w in workflow_runs:
        name = w.get("name") or f"workflow {w.get('workflow_id')}"
        if w.get("status") != "completed":
            pending.append(f"workflow run {w.get('status')}: {name}")
        elif w.get("conclusion") not in GREEN and not any(
                o is not w and o.get("workflow_id") == w.get("workflow_id")
                and o.get("created_at", "") > w.get("created_at", "")
                and o.get("status") == "completed" and o.get("conclusion") in GREEN
                for o in workflow_runs):
            hard.append(f"workflow run {w.get('conclusion')}: {name}")
    for r in runs:
        if r["status"] != "completed":
            pending.append(f"check running: {r['name']}")
        elif r["conclusion"] not in GREEN and not superseded(r, runs):
            hard.append(f"check {r['conclusion']}: {r['name']}")
    for s in statuses:
        if s["state"] == "pending":
            pending.append(f"status pending: {s['context']}")
        elif s["state"] != "success":
            hard.append(f"status {s['state']}: {s['context']}")
    return hard, pending


def by_coderabbit(node):
    return "coderabbit" in (((node or {}).get("author") or {}).get("login") or "")


def uses_coderabbit(p, statuses):
    """True when CodeRabbit is at work in this repository: a CodeRabbit status on this head, a
    CodeRabbit review or comment on this pull request, or a CodeRabbit comment on any of the
    repository's most recent pull requests. The recent ones are what tells a pull request
    CodeRabbit has not reached yet apart from a repository where it is not installed."""
    if any(s["context"] == "CodeRabbit" for s in statuses):
        return True
    written = p["reviews"]["nodes"] + p["comments"]["nodes"]
    for other in p["recentPullRequests"]:
        written += other["comments"]["nodes"]
    return any(by_coderabbit(n) for n in written)


def stamp(text):
    """A GitHub timestamp as a datetime. Any other shape raises ValueError: unreadable, not a guess."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")


def coderabbit_blockers(p, statuses):
    """Return (hard, pending) for CodeRabbit's review of this exact head.

    The one rule for "CodeRabbit reviewed this head": a `CodeRabbit` status on it, state success,
    description starting "Review completed". CodeRabbit "does not re-review already reviewed
    commits" (its own words, skills-library #224), so that status counts whenever it was posted:
    a pull request set to draft and marked ready again on the same head gets no second one.
    Anything else is not a review:
      - no CodeRabbit status on the head: not finished (or not started), pending;
      - a success status that says something else ("Review skipped: draft pull request",
        "Review rate limited") posted before the pull request was last marked ready: it describes
        the draft, CodeRabbit has not answered for the ready pull request yet, pending;
      - the same posted after that (or on a pull request that was never a draft): CodeRabbit's
        answer is that it did not review, hard.
    A pending or failed CodeRabbit status is reported by check_blockers like any other status."""
    if not uses_coderabbit(p, statuses):
        return [], []
    hard, pending = [], []
    sha = p["headRefOid"][:8]
    mine = [s for s in statuses if s["context"] == "CodeRabbit"]
    if not mine:
        pending.append(f"CodeRabbit has not reviewed head {sha}: no CodeRabbit status on it yet "
                       "(it posts \"Review completed\" when the review ends)")
    readied = [n["createdAt"] for n in p["timelineItems"]["nodes"]]
    for s in mine:
        desc = s.get("description") or ""
        if s["state"] != "success" or desc.startswith("Review completed"):
            continue
        if readied and stamp(s["updated_at"]) < stamp(readied[-1]):
            pending.append(f"CodeRabbit has not reviewed head {sha} since the pull request was marked ready: "
                           f"its status is from before that ({desc or 'no description'})")
        else:
            hard.append(f"CodeRabbit did not review head {sha}: {desc or 'no description'}")
    return hard, pending


def evaluate(p, runs, statuses, want_head=None, *, workflow_runs):
    """Return (hard, pending): two lists of blocker strings. READY when both are empty.
    workflow_runs has no default: a caller that forgets it would skip the failed-workflow rule."""
    hard, pending = [], []
    sha = p["headRefOid"]
    if p["state"] != "OPEN":
        hard.append(f"PR state is {p['state']}")
    if p["isDraft"]:
        hard.append("PR is a draft")
    if want_head and sha != want_head:
        hard.append(f"head is {sha[:8]}, expected {want_head[:8]}")
    check_hard, check_pending = check_blockers(runs, statuses, workflow_runs)
    hard += check_hard
    pending += check_pending
    rabbit_hard, rabbit_pending = coderabbit_blockers(p, statuses)
    hard += rabbit_hard
    pending += rabbit_pending
    threads = p["reviewThreads"]
    if threads["pageInfo"]["hasNextPage"]:
        hard.append("more than 100 review threads; not all were read")
    for t in threads["nodes"]:
        if not t["isResolved"]:
            c = (t["comments"]["nodes"] or [{}])[0]
            who = (c.get("author") or {}).get("login", "?")
            first = (c.get("body") or "").strip().splitlines()[:3]
            hard.append(f"open thread {t['path']}:{t['line']} by {who}: {' '.join(first)[:160]}")
    ms = p["mergeStateStatus"]
    if ms == "UNKNOWN":
        pending.append("mergeStateStatus UNKNOWN (GitHub still computing)")
    elif ms != "CLEAN" and not hard and not pending:
        hard.append(f"mergeStateStatus {ms}")
    return hard, pending


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--head")
    ap.add_argument("--wait", type=int, default=0)
    a = ap.parse_args()
    deadline = time.time() + a.wait
    while True:
        try:
            p, runs, statuses, workflow_runs = fetch(a.repo, a.pr)
            hard, pending = evaluate(p, runs, statuses, a.head, workflow_runs=workflow_runs)
            rabbit = ("reviewed" if uses_coderabbit(p, statuses)
                      else f"not-detected(0 of {len(p['recentPullRequests'])} recent pull requests)")
        except (ReadError, ValueError, KeyError, TypeError, AttributeError) as e:
            # An answer of the wrong shape (e.g. "repository": null, a missing field, a timestamp that
            # does not parse) is unreadable, never a crash and never a guess; judging it is inside the try.
            print(f"PR_MERGE_UNREADABLE {a.repo}#{a.pr}: {type(e).__name__}: {e}")
            return 2
        if hard or not pending or time.time() >= deadline:
            break
        time.sleep(30)
    head = p["headRefOid"][:8]
    if not hard and not pending:
        print(f"PR_MERGE_READY {a.repo}#{a.pr} head={head} checks={len(runs)} statuses={len(statuses)} "
              f"coderabbit={rabbit} threads_open=0 mergeState={p['mergeStateStatus']}")
        return 0
    print(f"PR_MERGE_NOT_READY {a.repo}#{a.pr} head={head} mergeState={p['mergeStateStatus']}")
    for b in hard + pending:
        print(f"  - {b}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
