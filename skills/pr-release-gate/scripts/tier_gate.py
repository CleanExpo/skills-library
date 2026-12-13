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
  Tier 2                              success
  Tier 1, the run of the event that   success, for that event's head SHA only
    ADDED the approval label
  Tier 1, label present and this SHA  nothing posted: the SHA keeps its approval
    already carries that approval
  Tier 1, anything else               failure "Tier 1: waits for Phill"; a stale approval
                                      label is removed and a ready PR is put back to draft
  a new head was pushed               failure, and the label is removed
A repository makes the status a required check (branch protection); from then on GitHub
refuses the merge button, `gh pr merge` and the API alike for an unapproved Tier 1 PR,
whoever or whatever opened it, and whenever.

Two design rules (review rounds 1-2 found each of their opposites twice):
  1. Every input is bound to an immutable commit. The changed paths come from comparing the
     PR's base SHA with the event's head SHA, the tier list is read at the base SHA, and an
     approval is a success status on one SHA, written only by the approving label event. A
     label that outlives its SHA (a failed removal, a later edit) never yields success.
  2. Reads fail closed in one place. read_* raise on any failed or incomplete read; only a
     confirmed 404 of the tier list means "absent" (Tier 1 through classify's fail-safe), and
     a change too large to list in full is Tier 1. State and head are checked before any file
     read, so a closed PR or a moved head needs none.

One owner per rule, called, never copied:
  tier      tier_classify.classify (the base SHA's .github/tier1-paths.txt)
  GitHub    auto_merge.gh_json / graphql / summary

Named limit: GitHub cannot tell Phill from a tool signed in as him. The approval label is a
second, deliberate act that a merge-when-green tool does not perform, and the release-gate
hook refuses agents that try to add it. It is not proof of who clicked.

Usage:
  tier_gate.py --repo O/R --pr N --head SHA --event ACTION [--label NAME]
(--label is the label a labeled/unlabeled event added or removed.)
Exit 0 when a status was posted (success or failure), 2 when GitHub could not be read or
written (the job then fails, and a required status that never arrives also blocks merge).
"""
from __future__ import annotations

import argparse
import base64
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
APPROVED_PREFIX = "Tier 1: approved"
ACTIONS_LOGIN = "github-actions[bot]"   # GITHUB_TOKEN's statuses carry this creator
LIST_CAP = 300   # the compare API lists at most 300 files: a list that long may be cut short


def decide(f: dict) -> dict:
    """Pure decision. `f` keys:
      paths       changed paths between the base SHA and the head SHA, or None (too many to
                  list in full: unknown, so Tier 1)
      tier1_list  the base SHA's tier list text, or None (confirmed absent: Tier 1)
      labels      label names now on the PR
      draft       bool
      event       the pull_request action (opened, synchronize, labeled, edited, ...)
      label       the label a labeled/unlabeled event is about ("" otherwise)
      prior       (state, description) of the newest nexus/tier-gate status on this head SHA,
                  or None
      cross_repo  the head branch lives in another repository (a fork)
    Returns {"state": success|failure|None, "description", "tier", "reasons",
    "remove_label", "to_draft"}. state None: post nothing (this SHA keeps its approval)."""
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
    labelled = APPROVAL_LABEL in (f.get("labels") or [])
    event = f.get("event")
    if labelled and event == "labeled" and f.get("label") == APPROVAL_LABEL:
        # The approving act itself, for the head SHA the event carries.
        out.update(state="success", description=f"{APPROVED_PREFIX} by label {APPROVAL_LABEL}")
        out["reasons"].append(f"{APPROVAL_LABEL} was added for this head")
        return out
    prior = f.get("prior") or (None, "")
    if labelled and event not in NEW_HEAD_EVENTS and prior[0] == "success" \
            and str(prior[1]).startswith(APPROVED_PREFIX):
        # This SHA was approved by its own label event; an edit or another label changes nothing.
        out.update(state=None, description="")
        out["reasons"].append("this head already carries Phill's approval: nothing posted")
        return out
    if labelled:
        # A label that outlived the head it approved (a new push, or a removal that failed).
        out["remove_label"] = True
        out["reasons"].append("the approval label does not belong to this head: removed; "
                              "add it again to approve this head")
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


def read_paths(repo: str, base_sha: str, head_sha: str) -> list[str] | None:
    """Changed paths (old and new name of a rename) between two immutable SHAs, three-dot as
    a PR shows them. None when the list may be cut short (LIST_CAP): unknown, so Tier 1.
    Raises on any failed or wrong-shape read."""
    cmp = auto_merge.gh_json(["api", f"repos/{repo}/compare/{base_sha}...{head_sha}"])
    # No default: a missing "files" key is an incomplete answer, never "no files changed".
    if not isinstance(cmp, dict) or not isinstance(cmp.get("files"), list):
        raise pr_merge_ready.ReadError("compare is not an object with a file list")
    files = cmp["files"]
    if len(files) >= LIST_CAP:
        return None
    paths = []
    for f in files:
        name = f.get("filename") if isinstance(f, dict) else None
        if not isinstance(name, str) or not name:
            raise pr_merge_ready.ReadError("compare file entry without a filename")
        paths.append(name)
        if f.get("previous_filename"):
            paths.append(f["previous_filename"])
    return paths


def read_tier1_list(repo: str, base_sha: str) -> str | None:
    """The tier list's text at the base SHA. None ONLY for a confirmed 404 (the repository
    has not opted in); any other failure raises."""
    try:
        meta = auto_merge.gh_json(["api", f"repos/{repo}/contents/{tier_classify.DEFAULT_LIST}"
                                          f"?ref={base_sha}"])
    except pr_merge_ready.ReadError as exc:
        if "HTTP 404" in str(exc):
            return None
        raise
    if not isinstance(meta, dict) or meta.get("encoding") != "base64" \
            or not isinstance(meta.get("content"), str) or type(meta.get("size")) is not int:
        raise pr_merge_ready.ReadError("tier list is not a base64 file object with a size")
    try:
        # Strict: GitHub wraps base64 with newlines; anything else that is not base64 raises.
        body = base64.b64decode(meta["content"].replace("\n", ""), validate=True)
    except ValueError as exc:
        raise pr_merge_ready.ReadError(f"tier list content is not base64: {exc}") from exc
    if len(body) != meta["size"]:
        raise pr_merge_ready.ReadError(f"tier list is {len(body)} bytes, GitHub says {meta['size']}")
    return body.decode("utf-8")


def read_prior(repo: str, sha: str) -> tuple[str, str] | None:
    """The newest nexus/tier-gate status this workflow posted on this SHA (GitHub lists newest
    first). A status of that name posted by anyone else is ignored: it is not an approval."""
    listed = auto_merge.gh_json(["api", f"repos/{repo}/commits/{sha}/statuses?per_page=100"])
    if not isinstance(listed, list):
        raise pr_merge_ready.ReadError("status list is not a list")
    for s in listed:
        if isinstance(s, dict) and s.get("context") == CONTEXT \
                and (s.get("creator") or {}).get("login") == ACTIONS_LOGIN:
            return s.get("state"), s.get("description") or ""
    return None


def read_tip(repo: str, branch: str) -> str:
    """The commit the default branch points at now. The PR's own base.sha is a cached copy
    that GitHub may not have refreshed, so the policy is never read from it."""
    ref = auto_merge.gh_json(["api", f"repos/{repo}/git/ref/heads/{branch}"])
    sha = ((ref or {}).get("object") or {}).get("sha") if isinstance(ref, dict) else None
    if not SHA40.fullmatch(str(sha)):
        raise pr_merge_ready.ReadError(f"tip of {branch} unreadable: {sha!r}")
    return sha


# How often a success is decided again when the default branch moves during the run.
TIP_TRIES = 3


def gather(repo: str, event: str, label: str, pr: dict, head: str, base_sha: str) -> dict:
    """The facts decide() needs, every one bound to the base SHA (the default branch tip read
    for this decision) and the event's head SHA. Read only for an open PR whose head is still
    the event's head."""
    return {
        "paths": read_paths(repo, base_sha, head),
        "tier1_list": read_tier1_list(repo, base_sha),
        "labels": [lb.get("name") for lb in pr.get("labels") or []],
        "draft": bool(pr.get("draft")),
        "event": event,
        "label": label,
        "prior": read_prior(repo, head),
        "cross_repo": (pr["head"].get("repo") or {}).get("full_name") != repo,
    }


def post_status(repo: str, sha: str, state: str, description: str) -> None:
    auto_merge.gh_json(["api", "-X", "POST", f"repos/{repo}/statuses/{sha}",
                        "-f", f"state={state}", "-f", f"context={CONTEXT}",
                        "-f", f"description={description[:140]}"])


def run(repo: str, number: int, head: str, event: str, label: str = "") -> int:
    # State and head are checked before any file read: a closed PR or a moved head needs no
    # paths, so an unreadable file list there must not fail the job.
    pr = read_pr(repo, number)
    if pr.get("state") != "open":
        auto_merge.summary([f"### {repo}#{number}", f"- PR is {pr.get('state')}: nothing to do"])
        return 0
    # A status belongs to the commit, not the PR: a stacked PR into another branch shares its
    # head SHA with the PR into the default branch, and its answer would replace that PR's.
    # Only a PR into the default branch (the protected one) is judged; others get nothing.
    default = ((pr.get("base") or {}).get("repo") or {}).get("default_branch")
    if not isinstance(default, str) or not default:
        raise pr_merge_ready.ReadError("the base repository's default branch is unreadable")
    if pr["base"].get("ref") != default:
        auto_merge.summary([f"### {repo}#{number}",
                            f"- base {pr['base'].get('ref')} is not {default}: nothing posted"])
        return 0
    if pr["head"]["sha"] != head:
        # The head moved after the event: the newer event's run decides for the newer head.
        # This old head still gets a failure, so it can never be merged on a stale success.
        post_status(repo, head, "failure", "head moved: decided again for the new head")
        auto_merge.summary([f"### {repo}#{number}", f"- head moved from {head[:12]}: failure posted"])
        return 0
    # The Tier 1 list lives on the default branch, and a policy PR can merge there during this
    # run. A success is posted only if the tip it was decided against is still the tip just
    # before posting; otherwise it is decided again. A tip that keeps moving gets failure.
    for _ in range(TIP_TRIES):
        base = read_tip(repo, default)
        d = decide(gather(repo, event, label, pr, head, base))
        if d["state"] != "success" or read_tip(repo, default) == base:
            break
    else:
        d = {**d, "state": "failure",
             "description": f"{default} moved while deciding: push or re-label to decide again",
             "reasons": [*d["reasons"], f"{default} moved {TIP_TRIES} times during the run"]}
    lines = [f"### {repo}#{number} head {head[:12]} tier {d['tier']}: {d['state'] or 'kept'}",
             *[f"- {r}" for r in d["reasons"]]]
    if d["state"] is None:
        auto_merge.summary(lines)
        return 0
    # The status goes first: if anything after it fails, the gate is already closed.
    post_status(repo, head, d["state"], d["description"])
    if d["remove_label"]:
        auto_merge.gh_json(["api", "-X", "DELETE",
                            f"repos/{repo}/issues/{number}/labels/{APPROVAL_LABEL}"])
        lines.append(f"- removed {APPROVAL_LABEL}: add it again to approve this head")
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
    ap.add_argument("--label", default="")
    a = ap.parse_args(argv)
    try:
        if not SHA40.fullmatch(a.head):
            raise ValueError(f"--head is not a full SHA: {a.head!r}")
        return run(a.repo, a.pr, a.head, a.event, a.label)
    except (pr_merge_ready.ReadError, RuntimeError, ValueError, KeyError, TypeError,
            AttributeError) as exc:
        auto_merge.summary([f"### tier-gate could not decide: {type(exc).__name__}: {exc}",
                            "- no success was posted; a required nexus/tier-gate blocks the merge"])
        return 2


if __name__ == "__main__":
    sys.exit(main())
