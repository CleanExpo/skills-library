#!/usr/bin/env python3
"""Tier 2 auto-merge and merge-queue receipt carry. Run ONLY by the tier2-auto-merge workflow.

Founder ruling 24/11/2026 (R2, "Yes, low-risk only"): a Tier 2 PR merges itself through
GitHub auto-merge (or the merge queue, when one is on) once every check and
`nexus/release-receipt` are green on its exact head. A Tier 1 PR always waits for Phill.
Every CARSI PR waits for Phill whatever its tier. No agent ever runs `gh pr merge` or
`gh pr ready`; the release-gate hook refuses both. This script, run by the workflow on
GITHUB_TOKEN, is the only thing that enables auto-merge.

Phill's ruling 22.2 (25/12/2026): a Tier 2 draft no longer waits for his "Ready for review"
click. When being a draft is the only thing left (pr_merge_ready.draft_only), this script marks
it ready, then judges it again from scratch. A PR parked on purpose (hold_reason), draft or ready,
is left for Phill. Outside a GitHub Actions run nothing is changed: the decision is printed.

One owner per rule, called, never copied:
  tier              tier_classify.classify (the base branch's .github/tier1-paths.txt)
  "ready to merge"  pr_merge_ready.evaluate (not draft, exact head, every check green, independent
                    receipt from the gate publisher, no open thread, mergeState CLEAN)
  "a real receipt"  pr_merge_ready.codex_blockers / receipt_autopublish.RECEIPT_DESCRIPTION
The decisions are pure functions over a facts dict (decide_pr, decide_queue); everything
that talks to GitHub is in the thin gather/act layer below them, so the rules are tested
with fixtures and the workflow is a shell around them.

Trust boundary. The workflow runs on `status`, `pull_request_target` and `merge_group`, all
of which run the BASE branch's workflow file; it checks out the base branch only, and never
runs PR-head code. The tier list and the receipt-publisher list are read from the base
branch through the API. A fork PR is refused.

Subcommands:
  pr     --repo O/R (--pr N --head SHA | --sha SHA)
         decide and act for one PR at the head the event named (or every open PR on SHA)
  queue  --repo O/R --head-sha SHA --base-sha SHA --head-ref REF
         post nexus/release-receipt on a merge-queue commit, only when that commit is exactly
         a receipted PR head merged onto its parent (see decide_queue)
Exit 0 when a decision was taken (refusals included; each is written to the job summary),
2 when GitHub could not be read or an action failed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# Appended, not inserted first: a file in this folder named like a standard-library module
# (glob.py, json.py) can never stand in for it. Local module names the decision loads are
# also Tier 1 by name (tier_classify.reserved_names), so a PR cannot add or replace one.
sys.path.append(str(Path(__file__).resolve().parent))

import pr_merge_ready  # noqa: E402  (one owner of "ready to merge")
import tier_classify  # noqa: E402  (one owner of the tier rule)
from receipt_autopublish import CONTEXT as RECEIPT_CONTEXT  # noqa: E402

TIER1_COMMENT = "Tier 1: waits for Phill"
TIER1_MARKER = "<!-- tier2-auto-merge:tier1 -->"
PUBLISHERS_FILE = ".github/receipt-publishers.txt"
QUEUE_REF = re.compile(r"gh-readonly-queue/[^/]+/pr-(\d+)-([0-9a-f]{40})")
QUEUE_DESCRIPTION = "QUEUE carry pr={pr} head={head}"
QUEUE_DESCRIPTION_RE = re.compile(r"QUEUE carry pr=\d+ head=[0-9a-f]{12}")
QUEUE_PUBLISHER = "github-actions[bot]"
SHA40 = re.compile(r"[0-9a-f]{40}")
# The checks that prove the full test suite, named by the repository and read from its base branch
# (the same file affected_tests.py reads: FULL_SUITE_DECLARATION).
FULL_SUITE_FILE = ".github/pr-release-gate-full-suite"
# Ruling 22.2 needs a PASS from a different model family than the builder. The receipt names only
# the reviewer, and Claude builds in this estate, so a Claude review never shows that by itself.
OTHER_FAMILY_RECEIPT = re.compile(r"PASS reviewer=(?!claude)[a-z]")
# Read on plain_words(): lower case, no apostrophes, every separator one space.
HOLD_WORDS = re.compile(r"\b(?:do not|dont) (?:auto ?)?merge\b|\bmerge (?:last|after)\b|\bwip\b")
HOLD_TAG = re.compile(r"(?i)\[\s*(?:draft|hold|on[\s_-]hold|unproven|blocked)\b|^\s*(?:draft|hold|on[\s_-]hold|blocked)\s*:")
HOLD_LABELS = {"hold", "on hold", "blocked"}
READY_READS, READY_WAIT = 6, 10  # after "ready", GitHub works the merge state out again: read up to 6 times


def excluded_repo(repo: str) -> str | None:
    """CARSI is excluded until Phill says otherwise (design doc R2). Matched on the repo
    name, case-insensitively, so a rename or a second CARSI repo is excluded too."""
    if "carsi" in repo.lower():
        return f"{repo} is a CARSI repository: every CARSI PR waits for Phill"
    return None


# --------------------------------------------------------------------------- decisions

def plain_words(text: str) -> str:
    return re.sub(r"[\W_]+", " ", re.sub("['\u2018\u2019]", "", text.lower())).strip()


def hold_reason(f: dict) -> str | None:
    """Why a finished PR is parked on purpose, or None. A title, a label or a person putting it
    back to draft all mean "not yet", for a draft and for the ready PR the workflow makes of it.
    Anything that was not read counts as a hold."""
    title, labels = f.get("title"), f.get("labels")
    if not isinstance(title, str) or not title.strip() or not isinstance(labels, list):
        return "its title or labels could not be read"
    if HOLD_TAG.search(title) or HOLD_WORDS.search(plain_words(title)):
        return "its title says so"
    for label in labels:
        words = plain_words(str(label))
        if words in HOLD_LABELS or HOLD_WORDS.search(words):
            return f"label {label!r}"
    if f.get("put_back_by"):
        return f"{f['put_back_by']} put it back to draft"
    return None


def missing_ci(declared: list[str], runs: list) -> list[str]:
    """The declared full-suite checks with no successful GitHub Actions run on this head. A receipt
    says the code was reviewed, not that GitHub tested it; a check that never started is not green."""
    if not declared:
        return [f"any check named in {FULL_SUITE_FILE}"]
    passed = {run.get("name") for run in runs if run.get("conclusion") == "success"
              and (run.get("app") or {}).get("slug") == pr_merge_ready.ACTIONS_APP}
    return [name for name in declared if name not in passed]


def decide_pr(f: dict) -> dict:
    """Decide for one PR. `f` keys:
      repo, number, head_sha, want_head (the SHA the event named, or None), cross_repo,
      base_is_default (the PR targets the repository's default branch),
      paths (list, or None when the file list could not be read whole), tier1_list (text or
      None), auto_merge_on, tier1_commented, switched_on (repo allows auto-merge or has a
      merge queue), merge_ready: (hard, pending) from
      pr_merge_ready.evaluate, or None when it was not run, merge_state (GitHub's
      mergeStateStatus), receipt (its description) and ci_missing (missing_ci) from the same
      read, and last_look's live_head, live_draft, title, labels and put_back_by, read last.
    Returns {"action": enable|ready|tier1_comment|none, "disable": bool, "tier": 1|2|None,
    "reasons": [...]}. "ready" marks a draft ready and merges nothing: run_pr reads the PR
    again afterwards and only a fresh "enable" can merge it."""
    out = {"action": "none", "disable": False, "tier": None, "reasons": []}
    excluded = excluded_repo(f["repo"])
    if excluded:
        out["reasons"].append(excluded)
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    if f.get("cross_repo") is not False:
        out["reasons"].append("PR head is not a branch of this repository (fork or unknown): refused")
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    if f.get("base_is_default") is not True:
        # The tier list and publisher list are read from the PR's base branch; only the
        # default branch's copies are trusted, so a PR into any other base is refused.
        out["reasons"].append("PR base is not the default branch: refused")
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    tier = tier_classify.classify(f.get("paths"), f.get("tier1_list"))
    out["tier"] = tier["tier"]
    out["reasons"] += tier["reasons"]
    if tier["tier"] != 2:
        out["action"] = "none" if f.get("tier1_commented") else "tier1_comment"
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    ready = f.get("merge_ready")
    if ready is None:
        out["reasons"].append("merge readiness was not evaluated: refused")
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    hard, pending = ready
    draft_only = pr_merge_ready.draft_only(hard, pending, f.get("merge_state"))
    if (hard or pending) and not draft_only:
        out["reasons"] += [f"not ready: {b}" for b in hard + pending]
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    if not f.get("want_head") or f["want_head"] != f.get("head_sha"):
        # evaluate() was given want_head too; this is the same rule held at the action, so a
        # caller that forgot to pass it cannot enable auto-merge for an unnamed head.
        out["reasons"].append("no exact head named for the merge: refused")
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    if f.get("ci_missing") != []:
        out["reasons"].append("GitHub has not passed the full test suite on this head: "
                              f"{f.get('ci_missing') or 'not read'}")
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    if not OTHER_FAMILY_RECEIPT.match(str(f.get("receipt") or "")):
        out["reasons"].append("the receipt does not show a different model family from the builder "
                              f"reviewed it ({f.get('receipt')!r}): waits for Phill")
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    if f.get("switched_on") is not True:
        out["reasons"].append("Tier 2 and merge-ready, but auto-merge and the merge queue are both "
                              "off in this repository's settings: nothing done (Phill switches them on)")
        return out
    held = hold_reason(f)
    if held:
        out["reasons"].append(f"held on purpose, waits for Phill: {held}")
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    if f.get("live_head") != f["head_sha"] or f.get("live_draft") is not draft_only:
        out["reasons"].append("the PR changed while it was being read: nothing done")
        out["disable"] = bool(f.get("auto_merge_on"))
        return out
    if draft_only:
        out["action"] = "ready"
        out["reasons"].append(f"Tier 2 and only a draft on {f['head_sha'][:12]}: marking it ready")
        return out
    out["action"] = "none" if f.get("auto_merge_on") else "enable"
    out["reasons"].append(f"Tier 2 and merge-ready on {f['head_sha'][:12]}: auto-merge "
                          + ("already on" if f.get("auto_merge_on") else "enabled"))
    return out


def decide_queue(f: dict) -> dict:
    """Decide whether a merge-queue commit may carry the PR head's receipt. `f` keys:
      repo, head_ref, queue_sha, base_sha, parent_sha (first parent of the queue commit),
      parent_carried (bool: the parent holds a QUEUE carry status from github-actions[bot]),
      tree_matches (bool: queue tree == `git merge-tree --write-tree parent pr_head`),
      pr_head (the PR's current head), receipt: (hard, pending) from
      pr_merge_ready.codex_blockers on that head, receipt_text: its description.
    The receipt is carried only when the queue commit adds exactly the reviewed PR head to
    a parent that is the queue's base or an already-carried queue commit. Anything else
    posts nothing: the queue stalls, which is the safe failure.
    Returns {"post": bool, "pr": int|None, "reasons": [...]}."""
    out = {"post": False, "pr": None, "reasons": []}
    excluded = excluded_repo(f["repo"])
    if excluded:
        out["reasons"].append(excluded)
        return out
    m = QUEUE_REF.fullmatch(str(f.get("head_ref") or ""))
    if not m:
        out["reasons"].append(f"merge-group ref {f.get('head_ref')!r} does not name exactly one PR")
        return out
    out["pr"], queued_head = int(m.group(1)), m.group(2)
    for key in ("queue_sha", "base_sha", "parent_sha", "pr_head"):
        if not SHA40.fullmatch(str(f.get(key) or "")):
            out["reasons"].append(f"{key} is not a full SHA: {f.get(key)!r}")
            return out
    if f["pr_head"] != queued_head:
        out["reasons"].append(f"PR #{out['pr']} head is {f['pr_head'][:12]}, the queue built "
                              f"{queued_head[:12]}: a receipt for one head never covers another")
        return out
    hard, pending = f.get("receipt") or (["receipt not read"], [])
    if hard or pending:
        out["reasons"] += [f"PR head receipt: {b}" for b in hard + pending]
        return out
    if not OTHER_FAMILY_RECEIPT.match(str(f.get("receipt_text") or "")):
        out["reasons"].append(f"PR head receipt {f.get('receipt_text')!r} would not let the PR itself merge")
        return out
    if f["parent_sha"] != f["base_sha"] and not f.get("parent_carried"):
        out["reasons"].append(f"queue commit's parent {f['parent_sha'][:12]} is neither the base "
                              "nor a carried queue commit")
        return out
    if f.get("tree_matches") is not True:
        out["reasons"].append("queue commit's tree is not the PR head merged onto its parent")
        return out
    out["post"] = True
    out["reasons"].append(f"queue commit {f['queue_sha'][:12]} is PR #{out['pr']} head "
                          f"{queued_head[:12]} (receipted) merged onto {f['parent_sha'][:12]}")
    return out


# --------------------------------------------------------------------------- GitHub I/O

def gh_json(args: list[str]):
    return pr_merge_ready.gh(args)


def read_base_file(repo: str, path: str, ref: str) -> str | None:
    """A file's text on the BASE branch, or None when it is absent or unreadable."""
    p = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                        f"repos/{repo}/contents/{path}?ref={ref}"],
                       capture_output=True, text=True, encoding="utf-8")
    return p.stdout if p.returncode == 0 else None


def base_list(repo: str, path: str, base_ref: str) -> list[str]:
    """The lines of a list file on the BASE branch, without comments; [] when it is not there."""
    lines = (raw.split("#", 1)[0].strip() for raw in (read_base_file(repo, path, base_ref) or "").splitlines())
    return [line for line in lines if line]


def publisher_ids(repo: str, base_ref: str) -> list[int]:
    ids = []
    for login in base_list(repo, PUBLISHERS_FILE, base_ref):
        user = gh_json(["api", f"users/{login}"])
        if isinstance(user, dict) and type(user.get("id")) is int:
            ids.append(user["id"])
    return ids


def changed_paths(repo: str, number: int, expected: int) -> list[str] | None:
    """Every changed path (old and new name of a rename), or None when GitHub did not give
    the whole list (the files API stops at 3000; a short list is never the whole set)."""
    files: list[dict] = []
    for page in range(1, 31):
        batch = gh_json(["api", f"repos/{repo}/pulls/{number}/files?per_page=100&page={page}"])
        if not isinstance(batch, list):
            return None
        files += batch
        if len(batch) < 100:
            break
    if len(files) != expected:
        return None
    paths = []
    for f in files:
        paths.append(f.get("filename"))
        if f.get("previous_filename"):
            paths.append(f["previous_filename"])
    return paths


def tier1_commented(repo: str, number: int) -> bool:
    for page in range(1, 31):
        batch = gh_json(["api", f"repos/{repo}/issues/{number}/comments?per_page=100&page={page}"])
        if not isinstance(batch, list):
            raise pr_merge_ready.ReadError("comment list is not a list")
        if any(TIER1_MARKER in str(c.get("body") or "") for c in batch):
            return True
        if len(batch) < 100:
            return False
    raise pr_merge_ready.ReadError("more than 3000 comments; not all were read")


def gather_pr(repo: str, number: int, want_head: str | None) -> tuple[dict, dict]:
    pr = gh_json(["api", f"repos/{repo}/pulls/{number}"])
    head = pr["head"]["sha"]
    base_ref = pr["base"]["ref"]
    facts = {
        "repo": repo, "number": number, "head_sha": head,
        "want_head": want_head,
        "cross_repo": (pr["head"].get("repo") or {}).get("full_name") != repo,
        "auto_merge_on": pr.get("auto_merge") is not None,
        "node_id": pr["node_id"], "state": pr.get("state"),
        "base_is_default": bool(base_ref) and base_ref == (pr["base"].get("repo") or {}).get("default_branch"),
    }
    facts["switched_on"] = switched_on(repo, pr["node_id"])
    if excluded_repo(repo) or facts["cross_repo"]:
        return facts, pr
    facts["paths"] = changed_paths(repo, number, pr.get("changed_files", -1))
    facts["tier1_list"] = read_base_file(repo, tier_classify.DEFAULT_LIST, base_ref)
    facts["tier1_commented"] = tier1_commented(repo, number)
    if tier_classify.classify(facts["paths"], facts["tier1_list"])["tier"] == 2:
        ids = publisher_ids(repo, base_ref)
        if not ids:
            facts["merge_ready"] = (["no receipt publisher listed in the base branch's "
                                     f"{PUBLISHERS_FILE}"], [])
        else:
            declared = base_list(repo, FULL_SUITE_FILE, base_ref)
            best = None
            for pid in ids:  # the receipt counts if it came from any listed publisher
                p, runs, statuses, wf = pr_merge_ready.fetch(repo, number, publisher=pid)
                runs, wf = drop_own_runs(runs, wf, os.environ.get("GITHUB_RUN_ID"))
                ready = pr_merge_ready.evaluate(p, runs, statuses, want_head, workflow_runs=wf)
                done = not (ready[0] or ready[1]) or pr_merge_ready.draft_only(*ready, p["mergeStateStatus"])
                if best is None or done:
                    best = ready
                    facts["merge_state"] = p["mergeStateStatus"]
                    facts["receipt"] = (p["receiptStatuses"] or [{}])[0].get("description")
                    facts["ci_missing"] = missing_ci(declared, runs)
                if done:
                    break
            facts["merge_ready"] = best
        facts.update(last_look(pr["node_id"]))  # last on purpose: the decision is acted on next
    return facts, pr


def graphql(query: str, **variables) -> dict:
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        args += ["-f", f"{k}={v}"]
    data = gh_json(args)
    if data.get("errors"):
        raise pr_merge_ready.ReadError(f"GraphQL error: {json.dumps(data['errors'])[:300]}")
    return data


def last_look(node_id: str) -> dict:
    """What a person may have changed a moment ago, in one read made straight before acting: the
    head, draft or not, title, labels, and who last turned the PR back into a draft. put_back_by is
    None when its last change was not that, or a workflow did it (RestoreAssist's ready-guard sends
    an unfinished PR back; once the PR is finished that reason is gone). Anything missing or
    malformed comes back as a value hold_reason and decide_pr refuse, never as "no hold"."""
    q = graphql("query($id:ID!){node(id:$id){... on PullRequest{headRefOid isDraft title "
                "labels(first:100){nodes{name} pageInfo{hasNextPage}} timelineItems(last:1,"
                "itemTypes:[CONVERT_TO_DRAFT_EVENT,READY_FOR_REVIEW_EVENT]){nodes{__typename "
                "... on ConvertToDraftEvent{actor{login}}}}}}}", id=node_id)

    def at(value, *keys):
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return value
    pr = at(q, "data", "node")
    nodes = at(pr, "labels", "nodes")
    names = [at(n, "name") for n in nodes] if isinstance(nodes, list) else [None]
    whole = at(pr, "labels", "pageInfo", "hasNextPage") is False and all(isinstance(n, str) and n.strip() for n in names)
    events = at(pr, "timelineItems", "nodes")
    last = at(events[-1], "__typename") if isinstance(events, list) and events else None
    if events == [] or last == "ReadyForReviewEvent":
        put_back = None
    elif last == "ConvertToDraftEvent":
        login = at(events[-1], "actor", "login") or "an unknown account"
        put_back = None if login in ("github-actions", "github-actions[bot]") else str(login)
    else:
        put_back = "someone unknown (its history could not be read)"
    return {"live_head": at(pr, "headRefOid"), "live_draft": at(pr, "isDraft"), "title": at(pr, "title"),
            "labels": names if whole else None, "put_back_by": put_back}


def mark_ready(node_id: str) -> dict:
    """Mark ready and return GitHub's {headRefOid, isDraft} straight after. The mutation takes no
    expected head, so the caller must compare the head it made ready with the one it judged."""
    q = graphql("mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id})"
                "{pullRequest{headRefOid isDraft}}}", id=node_id)
    return ((q.get("data") or {}).get("markPullRequestReadyForReview") or {}).get("pullRequest") or {}


def back_to_draft(node_id: str) -> None:
    graphql("mutation($id:ID!){convertPullRequestToDraft(input:{pullRequestId:$id}){pullRequest{number}}}",
            id=node_id)


def pr_state(repo: str, number: int) -> str | None:
    return gh_json(["api", f"repos/{repo}/pulls/{number}"]).get("state")


def in_workflow() -> bool:
    """Everything that changes GitHub happens only in a GitHub Actions run. Anywhere else this script
    reads, prints its decision and stops, so running it by hand is a dry run. This stops an accident,
    not an agent that sets the variables; branch protection is what binds that."""
    return os.environ.get("GITHUB_ACTIONS") == "true" and bool(os.environ.get("GITHUB_RUN_ID"))


def merge_queue_on(node_id: str) -> bool:
    q = graphql("query($id:ID!){node(id:$id){... on PullRequest{isMergeQueueEnabled}}}", id=node_id)
    return bool(((q.get("data") or {}).get("node") or {}).get("isMergeQueueEnabled"))


def switched_on(repo: str, node_id: str) -> bool:
    """Phill's opt-in: the repository allows auto-merge, or main has a merge queue. Until he
    switches one on, a Tier 2 decision is logged and nothing is done (never a red run)."""
    meta = gh_json(["api", f"repos/{repo}"])
    return (isinstance(meta, dict) and meta.get("allow_auto_merge") is True) or merge_queue_on(node_id)


OWN_WORKFLOW_PATHS = {".github/workflows/tier2-auto-merge.yml"}


def drop_own_runs(runs: list, workflow_runs: list, run_id: str | None) -> tuple[list, list]:
    """Remove this workflow's own runs (and their check runs) before judging readiness.

    The decision job is not a check of the code: counted, its in-progress run would be a
    pending blocker on the head it is judging, and no run could ever enable. Matched by path
    (a caller must be named tier2-auto-merge.yml) and by this run's id. Every other run,
    including any other workflow that is still running, is judged unchanged."""
    own = [w for w in workflow_runs
           if w.get("path") in OWN_WORKFLOW_PATHS or (run_id and str(w.get("id")) == str(run_id))]
    suites = {w.get("check_suite_id") for w in own}
    kept_wf = [w for w in workflow_runs if w not in own]
    kept_runs = [r for r in runs if (r.get("check_suite") or {}).get("id") not in suites]
    return kept_runs, kept_wf


def enable(node_id: str, head: str) -> str:
    """Enqueue when the base branch has a merge queue, else enable squash auto-merge. All
    three paths are bound to the exact head (expectedHeadOid): a moved head is refused.

    GitHub refuses to enable auto-merge on a PR that is already mergeable ("Pull request is
    in clean status"), and decide_pr only enables a CLEAN PR, so that refusal falls through
    to an immediate squash merge of the same head. It is what auto-merge would have done."""
    if merge_queue_on(node_id):
        graphql("mutation($id:ID!,$h:GitObjectID!){enqueuePullRequest(input:{pullRequestId:$id,"
                "expectedHeadOid:$h}){mergeQueueEntry{id}}}", id=node_id, h=head)
        return "added to the merge queue"
    try:
        graphql("mutation($id:ID!,$h:GitObjectID!){enablePullRequestAutoMerge(input:{pullRequestId:$id,"
                "expectedHeadOid:$h,mergeMethod:SQUASH}){pullRequest{number}}}", id=node_id, h=head)
        return "auto-merge (squash) enabled"
    except pr_merge_ready.ReadError as exc:
        if "clean status" not in str(exc).lower():
            raise
    graphql("mutation($id:ID!,$h:GitObjectID!){mergePullRequest(input:{pullRequestId:$id,"
            "expectedHeadOid:$h,mergeMethod:SQUASH}){pullRequest{number}}}", id=node_id, h=head)
    return "already mergeable: squash-merged at the exact head"


def disable(node_id: str) -> None:
    graphql("mutation($id:ID!){disablePullRequestAutoMerge(input:{pullRequestId:$id}){pullRequest{number}}}",
            id=node_id)


def summary(lines: list[str]) -> None:
    text = "\n".join(lines) + "\n"
    print(text, end="")
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)


def run_pr(repo: str, number: int, want_head: str | None) -> int:
    facts, _ = gather_pr(repo, number, want_head)
    if facts.get("state") != "open":
        summary([f"### {repo}#{number}", f"- PR is {facts.get('state')}: nothing to do"])
        return 0
    d = decide_pr(facts)
    lines = [f"### {repo}#{number} head {facts['head_sha'][:12]} tier {d['tier']}",
             *[f"- {r}" for r in d["reasons"]]]
    if not in_workflow():
        summary([*lines, f"- outside the workflow, nothing done; decision: {d['action']}"])
        return 0
    if d["action"] == "ready":
        try:
            marked = mark_ready(facts["node_id"])
        except pr_merge_ready.ReadError as exc:
            # Not a failed run: a red run on this head would block every other reader of its checks.
            summary([*lines, f"- GitHub refused to mark it ready, so it waits for Phill: {exc}"])
            return 0
        lines.append("- asked GitHub to mark it ready; judged again:")
        moved = marked.get("headRefOid") != want_head
        for _ in range(0 if moved else READY_READS):
            time.sleep(READY_WAIT)
            facts, _ = gather_pr(repo, number, want_head)
            d = decide_pr(facts)
            moved = facts["head_sha"] != want_head
            if facts.get("state") != "open" or d["action"] == "enable" or facts.get("auto_merge_on") or moved:
                break
        if facts.get("state") != "open":
            summary([*lines, f"- PR is {facts.get('state')}: nothing to do"])
            return 0
        if moved:
            back_to_draft(facts["node_id"])
            summary([*lines, "- a push arrived, so this head was never judged: put back to draft"])
            return 0
        lines += [f"- {r}" for r in d["reasons"]]
        if d["action"] == "ready":
            summary([*lines, "- it is still a draft on the last read, so it waits for Phill"])
            return 0
    if d["disable"]:
        disable(facts["node_id"])
        lines.append("- auto-merge disabled (no longer Tier 2 and merge-ready)")
    if d["action"] == "tier1_comment":
        gh_json(["api", "-X", "POST", f"repos/{repo}/issues/{number}/comments",
                 "-f", f"body={TIER1_COMMENT}\n\n{TIER1_MARKER}"])
        lines.append(f"- commented: {TIER1_COMMENT}")
    elif d["action"] == "enable":
        try:
            lines.append(f"- {enable(facts['node_id'], facts['head_sha'])} for {facts['head_sha'][:12]}")
        except (pr_merge_ready.ReadError, RuntimeError):
            if pr_state(repo, number) == "open":
                raise
            lines.append("- another run or a person closed or merged it first")
    lines.append(f"- decision: {d['action']}")
    summary(lines)
    return 0


def prs_for_sha(repo: str, sha: str) -> list[int]:
    pulls = gh_json(["api", f"repos/{repo}/commits/{sha}/pulls"])
    if not isinstance(pulls, list):
        raise pr_merge_ready.ReadError("commit pulls answer is not a list")
    return [p["number"] for p in pulls if p.get("state") == "open"]


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True)


def run_queue(repo: str, head_sha: str, base_sha: str, head_ref: str) -> int:
    facts = {"repo": repo, "head_ref": head_ref.removeprefix("refs/heads/"),
             "queue_sha": head_sha, "base_sha": base_sha}
    m = QUEUE_REF.fullmatch(facts["head_ref"])
    if m and not excluded_repo(repo):
        number = int(m.group(1))
        pr = gh_json(["api", f"repos/{repo}/pulls/{number}"])
        facts["pr_head"] = pr["head"]["sha"]
        ids = publisher_ids(repo, pr["base"]["ref"])
        receipt = (["no receipt publisher listed"], [])
        for pid in ids:
            p, _, _, _ = pr_merge_ready.fetch(repo, number, publisher=pid)
            receipt = pr_merge_ready.codex_blockers(p, [])
            facts["receipt_text"] = (p["receiptStatuses"] or [{}])[0].get("description")
            if p["headRefOid"] != facts["pr_head"]:
                receipt = (["the PR moved while its receipt was being read"], [])
            if not (receipt[0] or receipt[1]):
                break
        facts["receipt"] = receipt
        fetched = git("fetch", "--no-tags", "--quiet", "origin", head_sha, facts["pr_head"], base_sha)
        if fetched.returncode == 0:
            parents = git("rev-list", "--parents", "-n", "1", head_sha).stdout.split()
            facts["parent_sha"] = parents[1] if len(parents) >= 2 else ""
            if len(parents) >= 2 and git("cat-file", "-e", parents[1]).returncode != 0:
                git("fetch", "--no-tags", "--quiet", "origin", parents[1])
            merged = git("merge-tree", "--write-tree", facts["parent_sha"], facts["pr_head"])
            queue_tree = git("rev-parse", f"{head_sha}^{{tree}}").stdout.strip()
            facts["tree_matches"] = (merged.returncode == 0 and bool(queue_tree)
                                     and merged.stdout.split("\n", 1)[0].strip() == queue_tree)
            if facts["parent_sha"] and facts["parent_sha"] != base_sha:
                listed = gh_json(["api", f"repos/{repo}/commits/{facts['parent_sha']}/statuses?per_page=100"])
                latest = next((s for s in listed if s.get("context") == RECEIPT_CONTEXT), None)
                facts["parent_carried"] = bool(
                    latest and latest.get("state") == "success"
                    and (latest.get("creator") or {}).get("login") == QUEUE_PUBLISHER
                    and QUEUE_DESCRIPTION_RE.fullmatch(str(latest.get("description") or "")))
    d = decide_queue(facts)
    lines = [f"### merge queue {head_sha[:12]} ({facts['head_ref']})", *[f"- {r}" for r in d["reasons"]]]
    if d["post"] and not in_workflow():
        lines.append("- outside the workflow, nothing posted")
    elif d["post"]:
        gh_json(["api", "-X", "POST", f"repos/{repo}/statuses/{head_sha}", "-f", "state=success",
                 "-f", f"context={RECEIPT_CONTEXT}",
                 "-f", f"description={QUEUE_DESCRIPTION.format(pr=d['pr'], head=facts['pr_head'][:12])}"])
        lines.append(f"- posted {RECEIPT_CONTEXT} success on {head_sha[:12]}")
    else:
        lines.append("- nothing posted: the queue entry waits, then fails its required check")
    summary(lines)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pr")
    p.add_argument("--repo", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--pr", type=int)
    g.add_argument("--sha")
    p.add_argument("--head", help="with --pr: the exact head the event named (required)")
    q = sub.add_parser("queue")
    q.add_argument("--repo", required=True)
    q.add_argument("--head-sha", required=True)
    q.add_argument("--base-sha", required=True)
    q.add_argument("--head-ref", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "queue":
            return run_queue(a.repo, a.head_sha, a.base_sha, a.head_ref)
        if a.pr is not None:
            if not SHA40.fullmatch(str(a.head or "")):
                raise ValueError("--pr needs --head, the full SHA the event named")
            return run_pr(a.repo, a.pr, a.head)
        if not SHA40.fullmatch(a.sha):
            raise ValueError(f"--sha is not a full SHA: {a.sha!r}")
        numbers = prs_for_sha(a.repo, a.sha)
        if not numbers:
            summary([f"### {a.sha[:12]}", "- no open PR carries this commit: nothing to do"])
        rc = 0
        for n in numbers:
            rc = max(rc, run_pr(a.repo, n, a.sha))
        return rc
    except (pr_merge_ready.ReadError, RuntimeError, ValueError, KeyError, TypeError,
            AttributeError, json.JSONDecodeError) as exc:
        summary([f"### tier2-auto-merge could not decide: {type(exc).__name__}: {exc}",
                 "- nothing was enabled"])
        return 2


if __name__ == "__main__":
    sys.exit(main())
