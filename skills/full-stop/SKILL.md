---
name: full-stop
description: "Takes a task end to end to a PR that is ready for Phill to ready and merge, and never does either: finish the change, prove it, file it, independent review and receipt through pr-release-gate, watch it to green, hand off. Use when Phill says \"full stop\" or \"full send\" as an instruction about a task (not as emphasis at the end of a sentence)."
---

# Full Stop

Adapted from Theo Browne's `full-stop` and `full-send` (t3dotgg/tstack, MIT; see
[NOTICE.md](NOTICE.md)). Upstream `full-send` merges unattended; in this estate merging is
Phill's (human merge only), so **"full send" runs this skill too**.

## Granted

- Commit and push this task's branch through `pr-release-gate`.
- Run the direct proof the change needs (browser, device, app, dev server) without asking
  first. Repo rules on *how* to test still apply.

## Never

- Merge, enable auto-merge, join a merge queue, push to the default branch, or delegate any
  of those. Turn off auto-merge if it is on.
- Force-push, `--no-verify`, or any gate override.
- Ready a draft. No agent merges or readies a PR (pr-release-gate R2); readying is Phill's.

## Steps

1. **Finish the change:** branch off the default branch; make the smallest change that
   solves the goal (inside the repo's Done contract).
2. **Prove it:** reproduce before and after, run the repo's checks, or run the app for UI and
   runtime work. Delete throwaway repro tests unless they clear the repo's bar.
3. **Review and receipt:** `pr-release-gate` — local checks, the independent review on the
   lane `lane_registry.py` picks under the current founder routing order (Codex by default;
   another vendor only while a dated founder exception is in force), drain P0/P1, issue the
   receipt on the final head.
4. **File it:** `file-pr` (draft, problem-first body, Verification, attribution).
5. **Watch to green:** `babysit-pr`. Prove every fix before pushing.
6. **Stop at the gate:** run `pr_merge_ready.py` and quote its line. Report the PR link, head,
   readiness (ready / waiting on Phill / blocked), proof, review outcome and risks, and say
   plainly that the PR is open, unmerged, and whether it is a draft.

## Pushback

If Phill questions or disagrees with an open PR, first convert it to draft
(`gh pr ready --undo`) and prefix the title `WIP:`, then investigate. Keep it that way until
resolved; then remove `WIP:` and hand back to Phill with the `pr_merge_ready.py` line. If it is already merged
or closed, stop and report.

## Blocked

If the change cannot be proved, the goal is ambiguous, the PR is obsolete, or the next step
is out of scope (production, data deletion, spend, secrets), stop watching and ask Phill one
question with the PR link and a recommendation first. Decide everything else yourself and list
those calls in the report.
