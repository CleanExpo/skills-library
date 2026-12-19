---
name: catch-up
description: "Gets Phill back into an old PR, branch, thread or work item in 15 seconds, or clears it out when the work is no longer needed. Checks live GitHub and the default branch first, then chooses DROP (superseded, park it, clean up) or CONTINUE (modernize, then a four-line plain-English summary). Use when Phill says \"catch up\", \"catch me up\", \"where is this at\" or \"is this still needed\", and when /spm finds earlier work on the same task."
---

# Catch Up

Adapted from Theo Browne's `catch-up` (t3dotgg/tstack, MIT; see [NOTICE.md](NOTICE.md)).

The point is Phill's attention: work that no longer needs him should leave his view, and work
that does should be explained in the time it takes to read four lines.

## What a catch-up request authorises

- Fetching, reading and checking any PR, branch, issue or board card for this work.
- Bringing this work's own PR current the gate's way (`modernize`: `gh pr update-branch`, then
  `resign-after-update`). Never a local merge-and-push, never rebase-and-force-push.
- Editing this work's own PR body to mark it superseded, and posting one handoff comment on
  a teammate's PR (format: `leaving-pr-comments`).
- Closing this work's own board cards and stopping processes this work started.

It does **not** authorise merging anything, closing any PR (ours or a teammate's) unless
Phill's request names that PR for closing, deleting branches, or touching another person's work.

## 1. Is the work still needed?

Fetch `origin` and check live GitHub (`gh pr view <n>`, REST if GraphQL is limited) and the
default branch. Never answer from memory or a handoff (lesson K-C: remembered PR state is a lead).

1. Was our PR already merged or closed?
2. Does the problem still exist on the default branch, or was it fixed, removed or replaced
   by newer design?
3. Is someone else further along (a merged fix, or a further-along open PR)?
4. Is it still worth Phill's attention?

Choose **DROP** only when the evidence is clear. Choose **CONTINUE** when the work is still
needed or the call is borderline.

## 2A. DROP — park it, notify, clean up

1. **Park:** edit our PR body's first line to `Superseded: <one-line reason, link>` and add
   the PR to one "close these" list for Phill (board card or the session report). Close it
   yourself only when his request named it. Close our own obsolete board cards with the reason.
2. **Notify:** if another person's open PR replaces ours, comment on theirs (via
   `leaving-pr-comments`) that ours was set aside in its favour, and ask them to say if theirs
   will not land.
3. **Clean up:** stop what this work started — dev servers, watchers, tunnels, worktrees,
   temp databases, scheduled check-ins — **strictly by recorded handle** (task id, PID after
   checking its command line, worktree path, trigger id). Never by port, process name or
   pattern. Leave shared data and anyone's uncommitted files untouched, and list them.
4. **Receipt:** one line per action with its result. On any failure, report the blocker and
   stop; do not claim the work is cleared.

## 2B. CONTINUE — modernize, then the 15-second summary

1. **Modernize** with the [`modernize`](../modernize/SKILL.md) skill: check what changed on
   the base since this work began (changed APIs, moved or deleted paths, newer invariants). A
   clean update does not prove the work still fits. If the goal holds but the design no longer
   fits, stop and name the smallest credible rework instead of pushing.
2. **Summary** in plain English, no commit logs or diff play-by-play:
   - **What this is:** one sentence on the problem and why it still matters.
   - **Where it's at:** PR link, what's built, update-from-base result, live CI and review
     state (`pr_merge_ready.py` line when a PR exists).
   - **What's left:** one to three bullets of real blockers or remaining work.
   - **Next step:** one action or one decision, recommendation first.

## Rules carried from this estate

- Second-vendor review, when catch-up needs one, comes from `lane_registry.py` under the
  current founder routing order (Codex by default; another vendor only while a dated founder
  exception is in force). Never an API-key lane.
- Pushes and PR steps go through `pr-release-gate`. A PR is called ready only on a
  `PR_MERGE_READY` line from `pr_merge_ready.py`.
