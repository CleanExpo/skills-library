#!/usr/bin/env python3
"""Tier gate: a Tier 1 pull request cannot merge until Phill approves it. Run ONLY by the
tier-gate workflow.

Founder ruling 24/11/2026 (R2): Tier 1 PRs always wait for Phill. Until this gate, that rule
lived only in agents' hooks and in the tier2-auto-merge workflow, which merely declines to
enable auto-merge. GitHub itself knew nothing about tiers: once the required checks and
`nexus/release-receipt` were green on a branch head, anything holding the owner's login could
open a ready PR and merge it at once. Unite-Group PR 1493 (Tier 1, Stripe card checkout) was
opened through GitHub's web pull-request screen and squash-merged 11 seconds later
(12/12/2026 22:28:20Z to 22:28:31Z), before the builder's own draft step ran.

This script posts one commit status, `nexus/tier-gate`, on the PR's exact head:
  Tier 2                         success
  Tier 1, approval label present failure is lifted: success
  Tier 1, no approval label      failure "Tier 1: waits for Phill"; a ready PR is also put
                                 back to draft
  a new head was pushed          the approval label is removed, so Phill approves each head
A repository makes the status a required check (branch protection); from then on GitHub
refuses the merge button, `gh pr merge` and the API alike for an unapproved Tier 1 PR,
whoever or whatever opened it, and whenever.

One owner per rule, called, never copied:
  tier      tier_classify.classify (the BASE branch's .github/tier1-paths.txt)
  GitHub    auto_merge.gh_json / read_base_file / changed_paths / graphql / summary

Named limit: GitHub cannot tell Phill from a tool signed in as him. The approval label is a
second, deliberate act that a merge-when-green tool does not perform, and the release-gate
hook refuses agents that try to add it. It is not proof of who clicked.

Usage:
  tier_gate.py --repo O/R --pr N --head SHA --event ACTION
Exit 0 when a status was posted (success or failure), 2 when GitHub could not be read or
written (the job then fails, and a required status that never arrives also blocks merge).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# Appended, not inserted first: see auto_merge.py.
sys.path.append(str(Path(__file__).resolve().parent))

import auto_merge  # noqa: E402  (GitHub I/O helpers, one copy)
import pr_merge_ready  # noqa: E402
import tier_classify  # noqa: E402  (one owner of the tier rule)

CONTEXT = "nexus/tier-gate"
APPROVAL_LABEL = "tier1-approved-by-phill"
SHA40 = re.compile(r"[0-9a-f]{40}")
NEW_HEAD_EVENTS = {"synchronize", "reopened"}


def decide(f: dict) -> dict:
    """Pure decision. `f` keys: paths (list or None), tier1_list (text or None), labels (list
    of names), draft (bool), event (the pull_request action, e.g. opened, synchronize),
    cross_repo (the head branch lives in another repository: a fork).
    Returns {"state": success|failure, "description": str, "tier": 1|2, "reasons": [...],
    "remove_label": bool, "to_draft": bool}."""
    tier = tier_classify.classify(f.get("paths"), f.get("tier1_list"))
    out = {"tier": tier["tier"], "reasons": list(tier["reasons"]),
           "remove_label": False, "to_draft": False}
    if f.get("cross_repo"):
        # A fork's labels and files are not ours to trust: it never passes this gate.
        out.update(state="failure", description="fork PR: waits for Phill")
        out["reasons"].append("the head branch is in another repository")
        return out
    if tier["tier"] == 2:
        out.update(state="success", description="Tier 2: no founder approval needed")
        return out
    approved = APPROVAL_LABEL in (f.get("labels") or [])
    if approved and f.get("event") in NEW_HEAD_EVENTS:
        # An approval covers the head Phill looked at, never a later push.
        out["remove_label"] = True
        approved = False
        out["reasons"].append("a new head was pushed: the earlier approval no longer applies")
    if approved:
        out.update(state="success", description=f"Tier 1: approved by label {APPROVAL_LABEL}")
        return out
    out.update(state="failure",
               description=f"Tier 1: waits for Phill (label {APPROVAL_LABEL} to approve)")
    out["to_draft"] = not f.get("draft")
    return out


# --------------------------------------------------------------------------- GitHub I/O

def read_pr(repo: str, number: int) -> dict:
    pr = auto_merge.gh_json(["api", f"repos/{repo}/pulls/{number}"])
    if not isinstance(pr, dict):
        raise pr_merge_ready.ReadError("PR is not an object")
    return pr


def gather(repo: str, number: int, event: str, pr: dict) -> dict:
    """The facts decide() needs. Read only for an open PR on the event's own head."""
    return {
        "paths": auto_merge.changed_paths(repo, number, pr.get("changed_files", -1)),
        "tier1_list": auto_merge.read_base_file(repo, tier_classify.DEFAULT_LIST, pr["base"]["ref"]),
        "labels": [lb.get("name") for lb in pr.get("labels") or []],
        "draft": bool(pr.get("draft")),
        "event": event,
        "cross_repo": (pr["head"].get("repo") or {}).get("full_name") != repo,
    }


def post_status(repo: str, sha: str, state: str, description: str) -> None:
    auto_merge.gh_json(["api", "-X", "POST", f"repos/{repo}/statuses/{sha}",
                        "-f", f"state={state}", "-f", f"context={CONTEXT}",
                        "-f", f"description={description[:140]}"])


def run(repo: str, number: int, head: str, event: str) -> int:
    # State and head are checked before any file read: a closed PR or a moved head needs no
    # paths, so an unreadable file list there must not fail the job.
    pr = read_pr(repo, number)
    if pr.get("state") != "open":
        auto_merge.summary([f"### {repo}#{number}", f"- PR is {pr.get('state')}: nothing to do"])
        return 0
    if pr["head"]["sha"] != head:
        # The head moved after the event: the newer event's run decides for the newer head.
        # This old head still gets a failure, so it can never be merged on a stale success.
        post_status(repo, head, "failure", "head moved: decided again for the new head")
        auto_merge.summary([f"### {repo}#{number}", f"- head moved from {head[:12]}: failure posted"])
        return 0
    d = decide(gather(repo, number, event, pr))
    # The status goes first: if anything after it fails, the gate is already closed.
    post_status(repo, head, d["state"], d["description"])
    lines = [f"### {repo}#{number} head {head[:12]} tier {d['tier']}: {d['state']}",
             *[f"- {r}" for r in d["reasons"]]]
    if d["remove_label"]:
        auto_merge.gh_json(["api", "-X", "DELETE",
                            f"repos/{repo}/issues/{number}/labels/{APPROVAL_LABEL}"])
        lines.append(f"- removed {APPROVAL_LABEL}: approve the new head again")
    if d["to_draft"]:
        auto_merge.graphql("mutation($id:ID!){convertPullRequestToDraft(input:{pullRequestId:$id})"
                           "{pullRequest{number}}}", id=pr["node_id"])
        lines.append("- put back to draft: a Tier 1 PR waits for Phill")
    auto_merge.summary(lines)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--head", required=True)
    ap.add_argument("--event", required=True)
    a = ap.parse_args(argv)
    try:
        if not SHA40.fullmatch(a.head):
            raise ValueError(f"--head is not a full SHA: {a.head!r}")
        return run(a.repo, a.pr, a.head, a.event)
    except (pr_merge_ready.ReadError, RuntimeError, ValueError, KeyError, TypeError,
            AttributeError) as exc:
        auto_merge.summary([f"### tier-gate could not decide: {type(exc).__name__}: {exc}",
                            "- no success was posted; a required nexus/tier-gate blocks the merge"])
        return 2


if __name__ == "__main__":
    sys.exit(main())
