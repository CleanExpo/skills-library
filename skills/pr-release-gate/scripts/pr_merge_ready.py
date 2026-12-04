#!/usr/bin/env python3
"""Is this PR ready for the founder to press Merge? Read-only.

  python3 pr_merge_ready.py --repo owner/repo --pr N [--head SHA] [--wait SECONDS]

READY needs all of: PR open and not draft, head equals --head when given, every
check run, commit status and workflow run on the head finished green, the independent
release receipt on the exact head, zero unresolved review threads, and GitHub's
mergeStateStatus CLEAN, or UNSTABLE only when the sole non-green checks come from
the Cursor GitHub app. A repo that requires conversation resolution stays BLOCKED
with every check green while one thread is open; this is the check that catches it.

The independent review is attested on the exact head by the `nexus/release-receipt`
status that `pr_release_gate.py publish` writes. The latest such status counts only
when it is state success, was created by the gate publisher, and fully matches
receipt_autopublish.RECEIPT_DESCRIPTION. That single owner derives reviewer identities
from enabled subscription CLI review lanes in lane_registry.py. The actual reviewer
is retained; this reader does not create or admit a review. B2 admission and the B5
bootstrap ruling remain separate prerequisites. Unknown and disabled reviewers fail
closed. CodeRabbit is not a review lane (founder, 16/11/2026).

The status list endpoint is read because the combined-status answer does not say who
created a status. No receipt is pending; a foreign creator or invalid shape is hard.
CodeRabbit statuses and Cursor GitHub-app check runs remain ignored by the shared CI
reader. Open review threads still block regardless of author.

--wait polls every 30s while something is still pending (checks running, receipt
not published on the head, merge state UNKNOWN). A hard blocker (failed check, open
thread, wrong head) stops at once. When the window ends with something still pending
the answer is NOT_READY and each missing thing is named.
Exit 0 READY, 1 NOT_READY, 2 could not read GitHub.

A program that reports on many PRs (pr_shepherd.py) calls verdict(), which returns the
rule's answer as one word. It must not rebuild "ready" from check summaries of its own:
on 28/11/2026 the shepherd's own copy called two PRs with open threads merge-ready.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time

from receipt_autopublish import CONTEXT as RECEIPT_CONTEXT, RECEIPT_DESCRIPTION, publisher_id, whole_list

READ_TIMEOUT = 60  # seconds for one gh call; a call that never answers is a failed read
GREEN = {"success", "skipped", "neutral"}
IGNORED_STATUSES = {"CodeRabbit"}  # founder, 16/11/2026: stop using CodeRabbit
IGNORED_CHECK_APPS = {"cursor"}  # founder, 18/11/2026: Cursor GitHub app is not a lane we use; its checks never finish.
DRAFT = "PR is a draft"
# The merge states GitHub gives a draft that has nothing else wrong (measured 28/11/2026:
# BLOCKED; DIRTY when it conflicts with main). An allow-list: a state not named here is not ready.
DRAFT_MERGE_STATES = {"BLOCKED", "DRAFT", "CLEAN"}
QUERY = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
pullRequest(number:$n){state isDraft mergeStateStatus headRefOid
reviewThreads(first:100){pageInfo{hasNextPage} nodes{isResolved path line
comments(first:1){nodes{author{login} body}}}}}}}"""


class ReadError(Exception):
    pass


# What a failed or wrong-shape read of GitHub raises (e.g. "repository": null, a missing
# field). It is unreadable: never a crash, never a guess, and never ready or not ready.
UNREADABLE = (ReadError, RuntimeError, ValueError, KeyError, TypeError, AttributeError)


def run_limited(argv, timeout):
    """subprocess.run with a limit that also ends the child's own children: one of them still
    holding the pipe would otherwise keep the read waiting for ever."""
    group = hasattr(os, "killpg")
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", start_new_session=group)
    try:
        out, err = p.communicate(timeout=timeout)
    except BaseException:  # the time limit, or the caller being stopped
        try:
            os.killpg(p.pid, signal.SIGKILL) if group else p.kill()
        except OSError:
            pass
        try:
            p.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            pass
        raise
    return subprocess.CompletedProcess(argv, p.returncode, out, err)


def gh(args):
    try:
        p = run_limited(["gh", *args], READ_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ReadError(f"gh {' '.join(args[:2])} did not answer in {READ_TIMEOUT:g} s and was stopped") from None
    if p.returncode != 0:
        raise ReadError(f"gh {' '.join(args[:2])} exit {p.returncode}: {p.stderr.strip()[:300]}")
    return json.loads(p.stdout)


def fetch(repo, pr, publisher=None):
    """`publisher` is the receipt publisher's account id. Default: the account this machine's
    gh is logged in as (the one `publish` posts as). The tier2-auto-merge workflow runs on
    GITHUB_TOKEN, which cannot call /user, so it passes the id of the account listed in the
    base branch's .github/receipt-publishers.txt instead."""
    owner, name = repo.split("/", 1)
    data = gh(["api", "graphql", "-f", f"query={QUERY}", "-f", f"owner={owner}",
               "-f", f"name={name}", "-F", f"n={pr}"])
    p = (data.get("data") or {}).get("repository", {}).get("pullRequest")
    if not p:
        raise ReadError(f"PR {repo}#{pr} not readable: {json.dumps(data)[:300]}")
    sha = p["headRefOid"]
    # Newest first. The list (unlike the combined status) carries each status's creator.
    listed = whole_list(gh, f"repos/{repo}/commits/{sha}/statuses?per_page=100", ReadError)
    p["receiptStatuses"] = [s for s in listed if s.get("context") == RECEIPT_CONTEXT]
    p["publisherId"] = publisher_id() if publisher is None else publisher
    return (p, *read_checks(repo, sha))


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
    with_workflows(runs, wf)
    return runs, statuses, wf


def with_workflows(runs, workflow_runs):
    """Say on each check run which workflow it came from, so a superseded one can be told."""
    by_suite = {w["check_suite_id"]: {"id": w["workflow_id"], "created_at": w["created_at"]} for w in workflow_runs}
    for r in runs:
        r["workflow"] = by_suite.get((r.get("check_suite") or {}).get("id"))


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


def pages(call, url, key, sha):
    """Every page of a counted GitHub list ({total_count, <key>}); `url` ends ?per_page=100.
    A count that moves, a page that ends the list early or an item answered twice raises
    ReadError, and the whole is then judged by page()."""
    def read(number):
        answer = call(["api", url if number == 1 else f"{url}&page={number}"])
        if not isinstance(answer, dict) or not isinstance(answer.get(key), list) \
                or not isinstance(answer.get("total_count"), int):
            raise ReadError(f"{key} answer for {sha[:8]} is not the expected shape: {json.dumps(answer)[:200]}")
        return answer["total_count"], answer[key]
    total, found = read(1)
    found, number = list(found), 1
    while len(found) < total:
        number += 1
        counted, more = read(number)
        if counted != total:
            raise ReadError(f"{key} on {sha[:8]}: total_count moved from {total} to {counted} while it was read")
        if not more or number > 50:
            break
        found += more
    ids = [x["id"] for x in found if isinstance(x, dict) and "id" in x]
    if len(ids) != len(set(ids)):
        raise ReadError(f"{key} on {sha[:8]}: an item was answered twice; not all were read")
    return page({"total_count": total, key: found}, key, sha)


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


def has_non_green_ignored_check(runs):
    """Whether an ignored app's unfinished or non-green check explains UNSTABLE."""
    return any((r.get("app") or {}).get("slug") in IGNORED_CHECK_APPS
               and (r.get("status") != "completed" or r.get("conclusion") not in GREEN)
               for r in runs)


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
        if (r.get("app") or {}).get("slug") in IGNORED_CHECK_APPS:
            continue
        if r["status"] != "completed":
            pending.append(f"check running: {r['name']}")
        elif r["conclusion"] not in GREEN and not superseded(r, runs):
            hard.append(f"check {r['conclusion']}: {r['name']}")
    for s in statuses:
        if s["context"] in IGNORED_STATUSES:
            continue
        if s["state"] == "pending":
            pending.append(f"status pending: {s['context']}")
        elif s["state"] != "success":
            hard.append(f"status {s['state']}: {s['context']}")
    return hard, pending


def codex_blockers(p, statuses):
    """Judge the exact-head receipt with the publisher's shared registry-derived shape.

    Legacy function name retained for existing clients. Only the latest status counts;
    exact publisher, success state and full description remain mandatory. evaluate()
    also requires the listed and combined reads to agree before readiness is possible.
    """
    hard, pending = [], []
    sha = p["headRefOid"][:8]
    receipts = p["receiptStatuses"]
    if not receipts:
        pending.append(f"no independent release receipt on head {sha} yet "
                       f"(`pr_release_gate.py publish` writes the {RECEIPT_CONTEXT} status)")
        return hard, pending
    latest = receipts[0]
    state = latest.get("state")
    if state == "pending":
        pending.append(f"release receipt on head {sha} is pending")
        return hard, pending
    if state != "success":
        hard.append(f"release receipt on head {sha} is {state or 'in no known state'}")
        return hard, pending
    desc = str(latest.get("description") or "")
    creator = latest.get("creator") or {}
    if creator.get("id") != p["publisherId"]:
        hard.append(f"release receipt on head {sha} was not created by the gate publisher "
                    f"(created by {creator.get('login') or 'unknown'})")
    if not RECEIPT_DESCRIPTION.fullmatch(desc):
        hard.append(f"release receipt on head {sha} is not a registered subscription review PASS: {desc or 'no description'}")
    return hard, pending


def evaluate(p, runs, statuses, want_head=None, *, workflow_runs):
    """Return (hard, pending): two lists of blocker strings. READY when both are empty.
    workflow_runs has no default: a caller that forgets it would skip the failed-workflow rule."""
    hard, pending = [], []
    sha = p["headRefOid"]
    if p["state"] != "OPEN":
        hard.append(f"PR state is {p['state']}")
    if p["isDraft"]:
        hard.append(DRAFT)
    if want_head and sha != want_head:
        hard.append(f"head is {sha[:8]}, expected {want_head[:8]}")
    # The receipt is read twice from GitHub, at two moments: the status list (with creators,
    # judged by codex_blockers) and the combined status. Any disagreement between the two, in
    # either direction, means the receipt changed between the reads: pending, read again. Only
    # two reads that agree are judged (Codex reviews of 47820c31 and 975364f3, kind K2).
    in_combined = [(s.get("state"), s.get("description")) for s in statuses if s["context"] == RECEIPT_CONTEXT]
    in_list = [(r.get("state"), r.get("description")) for r in p["receiptStatuses"][:1]]
    if in_combined != in_list:
        pending.append(f"release receipt on head {sha[:8]} changed between reads "
                       f"(status list {in_list or 'none'}, combined {in_combined or 'none'}); reading again")
    others = [s for s in statuses if s["context"] != RECEIPT_CONTEXT]
    check_hard, check_pending = check_blockers(runs, others, workflow_runs)
    hard += check_hard
    pending += check_pending
    codex_hard, codex_pending = codex_blockers(p, statuses)
    hard += codex_hard
    pending += codex_pending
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
        if not (ms == "UNSTABLE" and has_non_green_ignored_check(runs)):
            hard.append(f"mergeStateStatus {ms}")
    return hard, pending


def verdict(repo, pr, want_head=None, read=None):
    """Return (state, head, blockers): one read of the rule, as one word, for a caller that
    reports on many PRs. The only place that word is worked out, so no caller keeps its own copy.
    `read` is a fetch() answer the caller already holds, judged instead of reading again.

      "ready"       evaluate() found nothing wrong: ready for the founder to press Merge.
      "draft_only"  being a draft is the ONLY thing evaluate() found, and the merge state is
                    one a draft with nothing else wrong has. Not ready: "Ready for review" is
                    the founder's click (no agent marks a PR ready), then the rule runs again.
      "not_ready"   anything else; blockers says why.
      "unreadable"  GitHub could not be read, or answered in the wrong shape. head is None
                    and blockers holds the one reason. Never ready and never not ready.

    evaluate() does not judge the merge state once something else blocks, so for a draft it
    is judged here: a draft that conflicts with main is not "only a draft"."""
    try:
        p, runs, statuses, workflow_runs = fetch(repo, pr) if read is None else read
        hard, pending = evaluate(p, runs, statuses, want_head, workflow_runs=workflow_runs)
        head, merge_state = p["headRefOid"], p["mergeStateStatus"]
    except UNREADABLE as e:
        return "unreadable", None, [f"{type(e).__name__}: {e}"]
    if not hard and not pending:
        return "ready", head, []
    if hard == [DRAFT] and not pending:
        if merge_state in DRAFT_MERGE_STATES:
            return "draft_only", head, [DRAFT]
        return "not_ready", head, [DRAFT, f"mergeStateStatus {merge_state}"]
    return "not_ready", head, hard + pending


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
        except UNREADABLE as e:  # judging the answer is inside the try: a wrong shape is unreadable
            print(f"PR_MERGE_UNREADABLE {a.repo}#{a.pr}: {type(e).__name__}: {e}")
            return 2
        if hard or not pending or time.time() >= deadline:
            break
        time.sleep(30)
    head = p["headRefOid"][:8]
    if not hard and not pending:
        print(f"PR_MERGE_READY {a.repo}#{a.pr} head={head} checks={len(runs)} statuses={len(statuses)} "
              f"review=codex threads_open=0 mergeState={p['mergeStateStatus']}")
        return 0
    print(f"PR_MERGE_NOT_READY {a.repo}#{a.pr} head={head} mergeState={p['mergeStateStatus']}")
    for b in hard + pending:
        print(f"  - {b}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
