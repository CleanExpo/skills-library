---
name: babysit-pr
description: "Watches one pull request through CI and review bots with a single event-driven watcher (scripts/pr-wait), fixes the real findings, dismisses false positives with a written reason, and stops when GitHub says the PR is ready or needs Phill. Never merges. Use when asked to babysit, watch or monitor a PR, or after file-pr when watching was asked for."
---

# Babysit PR

Adapted from Theo Browne's `babysit-pr` (t3dotgg/tstack, MIT; see [NOTICE.md](NOTICE.md)).
`scripts/pr-wait` is upstream's watcher, byte-for-byte.

## Waiting

Never write your own polling or `sleep` loop. One watcher per PR:

```bash
python3 ~/.claude/skills/babysit-pr/scripts/pr-wait <pr> [--repo owner/name] --until green
```

Exit 0 = green (or merged), 1 = needs action, 2 = bad input or another watcher already holds
the PR. Use `--until green`: upstream's `ready` waits for Greptile or Macroscope, which this
estate does not run. In Claude Code run it under the Monitor tool so each event wakes you.
If a wake needs no action, end the turn silently: never post "still waiting". On a GraphQL
rate limit, use REST (`gh api repos/<o>/<r>/pulls/<n>` and `.../commits/<sha>/check-runs`).

## Reviews and CI

- Act only on checks and comments newer than the latest push. Verify every bot finding
  against the code, and separate real breaks from flakes.
- CodeRabbit is advisory: fix real bugs it catches, never wait for it.
- Minor or trivial bot findings go in one follow-up ticket; reply on each thread with the
  ticket link and resolve it (pr-release-gate rule). Fix in the PR only P0/P1, security,
  data loss, or a broken build or test.
- Dismiss false positives with a written reason (`leaving-pr-comments`) and resolve the thread.
- Keep the PR small. Prove each fix. If review fixes start growing the PR meaningfully, stop
  and check with Phill.
- Every push goes through `pr-release-gate` (receipt bound to the new head).

## Base branch and readiness

- `git fetch` and check the base before calling anything ready. If the branch is behind,
  dirty, or new base commits touch its files, bring it current with `modernize` (the gate's
  update-branch path, never a local merge or force-push).
- "Ready" is decided only by `pr_merge_ready.py` (quote its `PR_MERGE_READY` line) and, before
  any bot tells Phill a PR is ready, `surface_gate.py` (`SURFACE_OK` only).
- If another PR makes this one obsolete, stop watching, report it, and put it on Phill's
  "close these" list.
- Never merge. Stop watching and report that the PR is ready or what blocks it.
