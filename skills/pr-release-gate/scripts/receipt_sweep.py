#!/usr/bin/env python3
"""Give every pull request that cannot get its release receipt an owner on this Mac.

WHY (18/12/2026, queue job 03): about 60 open PRs sat without `nexus/release-receipt` and
nothing was going to change that. Two holes, both "work stops being anyone's job":

  1. RestoreAssist posts its receipt from CI (nexus-release-receipt.yml) with the shared Codex
     login. When Codex is out of quota the job posts `failure "Codex exited 1"`, which looks
     like a review verdict, and it only runs again on a new push. After the quota resets no
     one re-runs it, so 46 PRs stayed red for a review that never happened.
  2. Unite-Group and skills-library receipts are earned on a Mac and posted by
     receipt_autopublish.py. A PR built in a cloud chat has no worktree or receipt on any
     machine. autopublish lists it in RECEIPT-STALLS.md with "Owner: the lane that built it",
     and that lane no longer exists.

This script turns each such PR into a line in ONE queue job on this Mac
(~/session-handoffs/queue), so the owner is the Mac queue, held until a review lane is back
(NOT-BEFORE). It never reviews, issues, publishes, pushes, readies or merges, and it never
weakens the receipt: a re-run CI review still has to PASS, and a Mac review still goes
through pr_release_gate.py.

Kinds (read from the receipt status on the PR's exact head SHA):
  review-did-not-run  failure whose description says the reviewer process exited ("Codex
                      exited N"): the lane never gave a verdict. Fix: re-run that CI run.
  blocked             the review ran and found P0/P1 ("BLOCK ..."). Owner: whoever fixes the
                      PR; listed, never re-run (a re-run would only spend quota).
  no-receipt          no receipt status at all on the head. Fix: a Mac review on that head.
  other               any other non-success state, shown with its description.

Commands:
  report                          read-only table (or --json)
  queue --not-before ISO|next-morning
                                  write or refresh one job file; skipped when nothing changed
                                  since the last one written or run, or while it is claimed
  rerun --max N                   re-run the failed receipt run for up to N review-did-not-run
                                  PRs, in merge order; skips any whose latest run is not
                                  finished. Run it only after checking the lane has quota.

Merge order: a PR stacked on another PR's branch comes after it; --first names PRs whose
stacks go first (founder, 18/12/2026: payments stack, then #2905), then by PR number.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

CONTEXT = "nexus/release-receipt"
CI_WORKFLOW = "nexus-release-receipt.yml"
DEFAULT_REPOS = ["CleanExpo/RestoreAssist", "CleanExpo/Unite-Group", "CleanExpo/skills-library"]
# Hands-off (founder lock 13/11/2026); same floor as receipt_autopublish.EXCLUDED_REPOS.
EXCLUDED = frozenset({"cleanexpo/ccw-crm"})
QUEUE_DIR = Path.home() / "session-handoffs/queue"
JOB_NAME = "30-receipt-sweep.md"
DID_NOT_RUN = re.compile(r"\b(codex|cursor|reviewer)\s+exited\s+\d+", re.I)
PR_LIMIT = 500


def gh_json(*args: str):
    cp = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=180)
    if cp.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])}: {cp.stderr.strip()[:200]}")
    return json.loads(cp.stdout or "null")


def requires_receipt(repo: str) -> bool:
    """True only when main's classic protection or a ruleset names the receipt. Unreadable raises."""
    found: set[str] = set()
    try:
        d = gh_json("api", f"repos/{repo}/branches/main/protection/required_status_checks")
        found |= set(d.get("contexts") or []) | {c.get("context") for c in d.get("checks") or []}
    except RuntimeError as exc:
        if "Branch not protected" not in str(exc) and "404" not in str(exc):
            raise
    for rule in gh_json("api", f"repos/{repo}/rules/branches/main") or []:
        if rule.get("type") == "required_status_checks":
            found |= {c.get("context") for c in rule["parameters"]["required_status_checks"]}
    return CONTEXT in found


def receipt_status(pr: dict) -> tuple[str, str]:
    """The receipt on the PR's head, read from the statusCheckRollup that came with the PR list
    (GitHub keeps the newest status per context there): one API call per repo, not one per PR,
    because every session on the account shares one hourly allowance (ci_wait.py).
    (state lower-cased, description); ("absent", "") if none. A missing rollup raises."""
    rollup = pr.get("statusCheckRollup")
    if not isinstance(rollup, list):
        raise RuntimeError(f"#{pr.get('number')}: no statusCheckRollup; receipt state unknown")
    for s in rollup:
        if isinstance(s, dict) and s.get("context") == CONTEXT:
            return (s.get("state") or "unknown").lower(), s.get("description") or ""
    return "absent", ""


def kind_of(state: str, desc: str) -> str | None:
    """None when the head already has a success receipt."""
    if state == "success":
        return None
    if state == "absent":
        return "no-receipt"
    if desc.startswith("BLOCK"):
        return "blocked"
    if state in ("failure", "error") and DID_NOT_RUN.search(desc):
        return "review-did-not-run"
    return "other"


def collect(repos: list[str]) -> list[dict]:
    rows = []
    for repo in repos:
        if repo.lower() in EXCLUDED or not requires_receipt(repo):
            continue
        prs = gh_json("pr", "list", "--repo", repo, "--state", "open", "--limit", str(PR_LIMIT),
                      "--json", "number,title,headRefName,headRefOid,baseRefName,isDraft,statusCheckRollup")
        if len(prs) >= PR_LIMIT:
            raise RuntimeError(f"{repo}: open PR list reached {PR_LIMIT}; may be incomplete")
        for pr in prs:
            state, desc = receipt_status(pr)
            kind = kind_of(state, desc)
            if kind:
                rows.append({"repo": repo, "number": pr["number"], "title": pr["title"],
                             "branch": pr["headRefName"], "base": pr["baseRefName"],
                             "head": pr["headRefOid"], "draft": pr["isDraft"],
                             "state": state, "desc": desc[:140], "kind": kind})
    return rows


def merge_order(rows: list[dict], first: list[int] | None = None) -> list[dict]:
    """Parents before children (base == another listed PR's head branch, same repo); stacks
    whose root holds a --first PR go first, in --first order; then by number. Cycles cannot
    hang it: each row is emitted once."""
    first = first or []
    by_branch = {(r["repo"], r["branch"]): r for r in rows}
    children: dict[int, list[dict]] = {}
    roots = []
    for r in rows:
        parent = by_branch.get((r["repo"], r["base"]))
        if parent is not None and parent is not r:
            children.setdefault(id(parent), []).append(r)
        else:
            roots.append(r)

    def members(root):
        out, stack, seen = [], [root], set()
        while stack:
            n = stack.pop()
            if id(n) in seen:
                continue
            seen.add(id(n))
            out.append(n)
            stack.extend(children.get(id(n), []))
        return out

    def rank(root):
        nums = {m["number"] for m in members(root)}
        hits = [i for i, n in enumerate(first) if n in nums]
        return (min(hits) if hits else len(first), root["repo"], root["number"])

    ordered, seen = [], set()

    def emit(n):
        if id(n) in seen:
            return
        seen.add(id(n))
        ordered.append(n)
        for c in sorted(children.get(id(n), []), key=lambda c: c["number"]):
            emit(c)

    for root in sorted(roots, key=rank):
        emit(root)
    for r in rows:  # anything only reachable through a cycle
        emit(r)
    return ordered


def digest(rows: list[dict]) -> str:
    key = sorted(f"{r['repo']}#{r['number']}@{r['head']}:{r['kind']}" for r in rows)
    return hashlib.sha256("\n".join(key).encode()).hexdigest()[:16]


def job_text(rows: list[dict], not_before: str, dig: str) -> str:
    table = ["| # | PR | head | kind | receipt now |", "|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        table.append(f"| {i} | {r['repo'].split('/')[1]} #{r['number']} | {r['head'][:8]} | {r['kind']} "
                     f"| {r['state']}: {r['desc'][:70].replace('|', '/')} |")
    return "\n".join([
        f"NOT-BEFORE: {not_before}",
        f"SWEEP-SET: {dig}",
        "Job: receipt sweep (written by skills/pr-release-gate/scripts/receipt_sweep.py). Draft PRs only; "
        "never merge, ready, force-push or use PR_RELEASE_GATE_HUMAN_OVERRIDE; never weaken the receipt check.",
        "",
        "These open PRs have no release receipt on their exact head. This Mac owns getting them one.",
        "",
        "1. Check the review lane has quota first (lane_registry.py, then the lane's own status). If it is out, "
        "stop and report; do not re-run anything.",
        f"2. review-did-not-run: `python3 \"{Path(__file__).resolve()}\" rerun --max 3`, "
        "wait for those runs to finish, check quota again, repeat. Small batches: the stall began when the quota ran out.",
        "3. no-receipt: in merge order, check out the exact head in a worktree under "
        "/Volumes/Mini Mini 2T Storage/worktrees/<repo>/pr-<n>, run the local checks and the independent review "
        "as skills/pr-release-gate/SKILL.md says, issue the receipt; receipt_autopublish.py posts it. "
        "This includes RestoreAssist: its CI review runs only for PRs into main (open/push/reopen), so a "
        "stacked RestoreAssist PR gets its receipt from this Mac review (as #2939 did) or after it is re-targeted "
        "to main and pushed.",
        "0. Before step 2 the first time: `rerun --dry-run --max 1`. If it prints 'no ... run on this head' for a "
        "PR whose receipt says 'Codex exited', the run lookup by head SHA does not match pull_request_target "
        "runs: fix that first (UNVERIFIED on 18/12; GitHub API was exhausted).",
        "4. blocked: not a receipt problem. List them for their owner; do not re-run.",
        "5. Re-check each PR's head first: if it moved, the row is stale; run `receipt_sweep.py report`.",
        "",
        *table, "",
    ])


def next_morning(now: datetime | None = None) -> str:
    """The next 06:05 local time, with its offset: after the 05:30 daily run, before the day starts."""
    now = now or datetime.now().astimezone()
    at = now.replace(hour=6, minute=5, second=0, microsecond=0)
    if at <= now:
        at += timedelta(days=1)
    return at.isoformat()


def claimed(queue: Path, name: str) -> bool:
    for c in (queue / "claims").glob("*.claim"):
        try:
            if f"job={name}" in c.read_text(errors="replace").split():
                return True
        except OSError:
            continue
    return False


def already_handled(queue: Path, dig: str) -> bool:
    """The same set is already queued, or a run of it already finished (no loop on a stuck set)."""
    needle = f"SWEEP-SET: {dig}"
    for f in [queue / JOB_NAME, *sorted((queue / "done").glob(f"*{JOB_NAME}"))]:
        try:
            if f.is_file() and needle in f.read_text(errors="replace"):
                return True
        except OSError:
            continue
    return False


def write_job(rows: list[dict], queue: Path, not_before: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?[+-]\d{2}:\d{2}", not_before):
        raise ValueError("--not-before needs ISO-8601 with an explicit offset, e.g. 2026-12-22T09:05:00+10:00")
    if not rows:
        return "nothing to queue"
    if not queue.is_dir():
        raise RuntimeError(f"queue dir {queue} missing")
    if claimed(queue, JOB_NAME):
        return "skipped: the sweep job is running now"
    dig = digest(rows)
    if already_handled(queue, dig):
        return f"skipped: set {dig} already queued or run"
    tmp = queue / f".{JOB_NAME}.tmp"
    tmp.write_text(job_text(rows, not_before, dig), encoding="utf-8")
    tmp.replace(queue / JOB_NAME)
    return f"queued {len(rows)} PR(s) as {JOB_NAME} (set {dig})"


def latest_receipt_run(repo: str, sha: str) -> dict | None:
    runs = gh_json("run", "list", "--repo", repo, "--workflow", CI_WORKFLOW, "--commit", sha,
                   "--limit", "1", "--json", "databaseId,status,conclusion")
    return runs[0] if runs else None


def rerun(rows: list[dict], max_n: int, dry: bool = False) -> list[str]:
    done: list[str] = []
    for r in rows:
        if len(done) >= max_n:
            break
        if r["kind"] != "review-did-not-run":
            continue
        run = latest_receipt_run(r["repo"], r["head"])
        tag = f"{r['repo']} #{r['number']} {r['head'][:8]}"
        if run is None:
            print(f"SKIP {tag}: no {CI_WORKFLOW} run on this head")
            continue
        if run.get("status") != "completed" or run.get("conclusion") != "failure":
            print(f"SKIP {tag}: latest run {run.get('databaseId')} is {run.get('status')}/{run.get('conclusion')}")
            continue
        if not dry:
            cp = subprocess.run(["gh", "run", "rerun", str(run["databaseId"]), "--failed", "--repo", r["repo"]],
                                capture_output=True, text=True, timeout=120)
            if cp.returncode != 0:
                print(f"FAIL {tag}: rerun {run['databaseId']}: {cp.stderr.strip()[:160]}")
                continue
        done.append(f"{tag} run {run['databaseId']}")
        print(f"{'WOULD RERUN' if dry else 'RERUN'} {done[-1]}")
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=["report", "queue", "rerun"])
    ap.add_argument("--repo", action="append", help="owner/name; repeatable (default: the receipt repos)")
    ap.add_argument("--first", default="", help="comma-separated PR numbers whose stacks go first")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--not-before", help="queue: ISO-8601 with offset, or next-morning (the next 06:05)")
    ap.add_argument("--queue-dir", default=str(QUEUE_DIR))
    ap.add_argument("--max", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    first = [int(x) for x in a.first.split(",") if x.strip()]
    rows = merge_order(collect(a.repo or DEFAULT_REPOS), first)
    if a.command == "report":
        if a.json:
            print(json.dumps(rows, indent=1))
        else:
            for r in rows:
                print(f"{r['repo']} #{r['number']} {r['head'][:8]} {r['kind']:<18} {r['state']}: {r['desc'][:80]}")
            print(f"{len(rows)} PR(s) without a receipt, {datetime.now().astimezone().isoformat(timespec='minutes')}")
        return 0
    if a.command == "queue":
        if not a.not_before:
            ap.error("queue needs --not-before")
        not_before = next_morning() if a.not_before == "next-morning" else a.not_before
        print(write_job(rows, Path(a.queue_dir), not_before))
        return 0
    if a.max < 1 or a.max > 10:
        ap.error("--max must be 1..10")
    rerun(rows, a.max, a.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
