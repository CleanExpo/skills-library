#!/usr/bin/env python3
"""The one question every bot asks before it tells the founder about a PR. Read-only.

  python3 surface_gate.py --repo owner/repo --pr N [--head SHA]

A bot (Guardian, away mode, shipyard, a shepherd) may print MERGE-READY, ask the founder
to merge, or wake the founder about a PR only when this prints SURFACE_OK. The answer is
pr_merge_ready.verdict(), the single owner of "ready": exact-head release receipt, not a
draft, required checks green, zero open threads, merge state CLEAN. This file never
rebuilds that rule; it only gives every lane the same refusal text (RA-8226, 06/11/2026:
a PR with a failed Codex P1 and no receipt reached the founder's Merge button).

Exit 0 SURFACE_OK. Exit 1 SURFACE_REFUSED. Exit 2 GitHub could not be read, also refused.
On a refusal the lane parks the PR and opens a follow-up PR for the fix; it never wakes the founder.
"""
import argparse
import sys

import pr_merge_ready

REFUSAL_RULE = ("Not surfaced: no valid release receipt and clean checks on this exact head. "
                "Park it, open a follow-up PR for the fix, and do not wake the founder.")


def surface(repo, pr, head=None):
    """Return (exit_code, one_text). Anything but "ready" is a refusal, including unknown words."""
    state, sha, blockers = pr_merge_ready.verdict(repo, pr, head)
    short = (sha or "unknown")[:8]
    if state == "ready":
        return 0, f"SURFACE_OK {repo}#{pr} head={short}"
    lines = [f"SURFACE_REFUSED {repo}#{pr} head={short} state={state}", REFUSAL_RULE]
    lines += [f"  - {b}" for b in blockers]
    return (2 if state == "unreadable" else 1), "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--head")
    a = ap.parse_args()
    code, text = surface(a.repo, a.pr, a.head)
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
