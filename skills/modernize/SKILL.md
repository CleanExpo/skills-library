---
name: modernize
description: "Brings an old PR or branch up to date and decides whether it should still exist: MODERNIZE (update the branch from the base the gate's way, re-check), REWORK (the goal holds but the design no longer fits) or CLOSE (recommend closing to Phill, with evidence). Never force-pushes. Use when asked to rebase, update, refresh or \"modernize\" a PR, or when catch-up or takeover needs the work brought current."
---

# Modernize

Adapted from Theo Browne's `modernize` (t3dotgg/tstack, MIT; see [NOTICE.md](NOTICE.md)).

Modernize the idea, not just the branch. A clean merge does not prove the PR still belongs.

## Guardrails

- Work in a disposable worktree if the active checkout is dirty or in use.
- Bring a PR current only the estate's way: `gh pr update-branch <n>` (GitHub merges the base
  in), then `pr_release_gate.py resign-after-update` once checks on the new head are green
  ([update-branch.md](../pr-release-gate/references/update-branch.md); no receipt yet:
  `take-main`, same page). Never a local merge-and-push, never rebase-and-force-push. If the
  design must change, open a new branch and a superseding PR, and say why in both bodies.
- Never merge the PR, close it, retarget it or post unasked comments (`leaving-pr-comments`
  when asked). Pushes go through `pr-release-gate`.

## Check intent and drift

Fetch the base and the PR head, record the head SHA, and read the PR's goal, reviews and full
diff. Read the commits and merged or open PRs on the base since this branch diverged:

- Was the problem already solved or replaced?
- Did APIs, types, schemas, migrations or ownership change? (In repos with database
  migrations, check for duplicate or out-of-order migration names after the merge.)
- Was the touched code deleted, moved or deliberately simplified?
- Would landing this restore old behaviour or create two ways to do the same thing?

## Choose a disposition before pushing

- **MODERNIZE:** goal and shape still fit. Preview the update first (`git merge-tree
  --write-tree` of the head and the fetched base) to see conflicts and design clashes without
  touching the branch. Clean: update the branch as above, run the focused checks. Conflicted:
  resolving it is a content change, so it needs a fresh independent review and receipt
  through `pr-release-gate`.
- **REWORK:** the goal holds but a mechanical update keeps the wrong design. Name the smallest
  rewrite and stop before pushing, unless rework was asked for.
- **CLOSE:** superseded, obsolete or not worth the cost. Give the concrete evidence and put
  it on Phill's "close these" list. Do not close it yourself.

## Report

Lead with `MODERNIZE`, `REWORK` or `CLOSE` and the reason. Include the PR link, the base
changes that mattered, update and check results, and the remaining decision or unverified gaps.
