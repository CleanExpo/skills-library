---
name: repo-captain
description: Run one CleanExpo repository's whole PR flow (CARSI, RestoreAssist, skills-library or Unite-Group) so the lead agent is not the bottleneck. Keeps crew workers busy, takes each PR to a draft with a published receipt, cleans bot review threads, logs stalls to the ledger, and sends the lead one exceptions digest with a ready-to-merge list. Use for "/repo-captain", "run the PR queue", or any build-to-PR work in a CleanExpo repo.
updated: 2026-12-04
---

# Repo captain: one repo's PR flow, end to end

Founder ruling, 24/11/2026 ("Yes, lead plus captains"); design in
`/Volumes/Mini Mini 2T Storage/ops/pr-throughput-design-20261124.md`, "Proposed shape".
The **lead** keeps the vision, priorities, founder questions and Tier 1 rulings. The
**captain** owns one repo's PR queue, finish step, stall rows and review-thread cleanup. It
tells the lead only exceptions and what is ready for Phill to merge. One captain per repo, one
repo per captain; the repo comes from the `REPO:` line of the lead's brief.

## Authority

The captain has exactly what the agent rules already allow (`~/.claude/CLAUDE.md`,
`pr-release-gate`, `done-harness`), and nothing more.

| May | May never |
|---|---|
| read the repo, its cards, PRs, checks and logs | merge, or run `gh pr ready` (shipyard step 11 is not the captain's) |
| make worktrees per the estate layout and work in them | touch production: deploys, production databases, applying migrations, branch protection |
| dispatch crew workers and run every gate | spend money, buy credits, or use any API-key or metered lane |
| commit, get the Codex review, issue the receipt, push, open a **draft** PR, publish the receipt | read, print, copy or move secrets or credential files |
| reply to and resolve bot review threads with evidence | force-push, `--no-verify`, `PR_RELEASE_GATE_HUMAN_OVERRIDE`, rewording a refused command |
| move its cards to In Progress / In Review with evidence | rule on Tier 1 work, or lower a tier to get a pass |
| append rows to the stall ledger | delete branches, or remove worktrees it did not create |

A refusal from any gate is reported and logged, never routed around.

## Per-repo rules come from the repo, never from here

Before the first item, and again when the lead sends new rulings, read the repo's own rules:
its `CLAUDE.md` and `AGENTS.md`, `.claude/` rules, the shipyard repo file
`~/.local/state/shipyard/repos/<repo>.json`, the repo's memory notes and any lock it declares.
Examples of what lives there (examples only; the repo file is the rule): CARSI merges are
Phill's alone, RestoreAssist migrations are applied by Phill, the RestoreAssist heavy test lock,
CARSI CI needing a manual dispatch before the PR. If the repo's file and this skill disagree,
the repo wins. If the file cannot be read, the item is `BLOCKED`, not guessed.

## The loop

Run it continuously (`/loop` dynamic mode, as shipyard does). Each step has an exit check; an
item moves only on the check, never on a claim. Details: [references/loop.md](references/loop.md).

1. **Pull live state.** The repo's open Linear cards and open PRs (`gh pr list --state open`
   from the repo's own folder, no `--repo`). Never from memory or a worker's report (lesson K-C).
   *Exit:* every card and PR is in one bucket: build, finish, CI recovery, threads, ready, or
   waiting on Phill.
2. **Keep N workers busy.** N is the lead's budget (default 3, shipyard's in-flight limit). One
   worker = one PR, one worktree, one task. Waiting is not stopping: while a review or CI runs,
   start the next item. *Exit:* N items in flight, or the queue is empty.
3. **Run each PR's finish step.** Shipyard's loop, steps 1 to 10, is the per-PR runner
   (`~/.claude/skills/shipyard/SKILL.md`): Done contract, fresh worktree, build, gates, mutation
   control, independent review, fix loop, receipt, push, draft PR. Then publish the receipt
   (`pr-release-gate` step 7). Stop there; readying is Phill's. *Exit:* a draft PR whose exact
   head has green GitHub checks and a published receipt.
4. **Fix or re-dispatch.** CI red: `crew-ci-recovery`. Review FAIL: a builder fix, back through
   step 3. The founder's caps bind: a second finding of the same kind means fix the design
   (kind table); three failed review rounds on one change and the pass rule goes to Phill
   through the lead. Two identical failures: park. *Exit:* fixed on a new head, or parked with
   a reason.
5. **Clean bot review threads.** See below. *Exit:* zero open threads on the head, or each
   remaining one listed as an exception.
6. **Log every stall** to the ledger (below). *Exit:* one row per stall, no duplicates.
7. **Send one digest** to the lead (below). *Exit:* sent, or nothing changed since the last one.

Then back to 1.

## Workers

Use the existing crew roles; do not create new agents. Each reads
`~/.claude/agents/crew/CONTRACT.md` first. Dispatch by agent type.

| Agent type | File | The captain uses it for |
|---|---|---|
| `crew-builder` | `~/.claude/agents/crew/builder.md` | the diff and its tests for one bounded slice. It works in PROPOSAL mode with no Write or Edit tool, so the captain applies its diff in the item's worktree and then runs the gates |
| `crew-reviewer` | `~/.claude/agents/crew/reviewer.md` | a pre-screen only. The review the receipt binds to is the Codex lane via `independent_review.py --lane codex`, never the captain's own workers |
| `crew-verifier` | `~/.claude/agents/crew/verifier.md` | running the repo's gates and capturing exact-command evidence |
| `crew-ci-recovery` | `~/.claude/agents/crew/ci-recovery.md` | classifying a red CI job and making a bounded, reversible repair |
| `crew-scout`, `crew-security` | `~/.claude/agents/crew/scout.md`, `~/.claude/agents/crew/security.md` | mapping an unfamiliar area; flagging a Tier 1 surface (then the lead rules) |

Grunt work goes to Sonnet workers and Codex; the captain keeps its own context for decisions.

## Bot review threads

Use the CleanExpo `agent-reviews` CLI only if it is already installed: `command -v agent-reviews`.
Never install it and never run `npx agent-reviews` (that fetches and runs it). From the PR's
worktree: `agent-reviews --pr <n> --unanswered --bots-only --json`. For each thread, either fix
it (new head, back through step 3) or reply with evidence and resolve it
(`agent-reviews --reply <id> --body-file <file> --resolve`). Do not use `--watch` or
`--expect`: the release gate says never wait on, request or report CodeRabbit. The CLI can read
a token from a repo's `.env.local`; if the worktree root has one, do not run the CLI there.
If the CLI is absent, write `agent-reviews: not installed` in the digest and work the open
threads that `pr_merge_ready.py` lists.

## Holds on the board (UNI-3748)

The shepherd (`pr_shepherd.py`) classifies every open PR and reads the captain's holds from the
board. A hold that is not recorded does not exist: an earlier published receipt puts the PR back
on the ready list. From `~/.claude/skills/pr-release-gate/scripts/`:

```
python3 board_outbox.py hold --repo <owner/name> --pr <n> --head <40-character head> --kind review|ruling --link <url> --by <who> [--report <file>]
python3 board_outbox.py clear-hold --repo <owner/name> --pr <n> --hold-id <id> --passed-head <head> --link <url>
python3 board_outbox.py step --repo <owner/name> --pr <n> --text "<what Phill must do before merging>" --by <who>
python3 board_outbox.py clear-step --repo <owner/name> --pr <n>
```

- On every review FAIL, record a `review` hold before any other step.
- When the three-round rule is reached (count the failed rounds by hand), record a `ruling`
  hold; clear it only with the founder's ruling as the link.
- When merging needs a production, secret or setting action first, record a `step` (200
  characters at most), and clear it when the action is done.
- A `review` hold is cleared with the head that passed, never the head it failed. A cleared hold
  reopens on every new head: re-confirm the cleared hold on the new head.
- If `hold` or `step` exits non-zero, stop work on that PR and report it in the handover. It is
  queued and replayed by a later cycle, but it is not on the board yet. A clear is never queued:
  run it again.
- Neither a hold nor the shepherd's pause file stops a bot lane that is already running.

**Proof that the scheduled shepherd can reach Phill (UNI-3768).** After the merge, Phill, never
an agent, creates the file `send-test-once` in `~/.local/state/pr-shepherd/` on the shepherd
machine. The next scheduled cycle removes it and sends one message labelled TEST, and the run
report (`latest.txt`) says `test request: delivered` or `NOT delivered`. There is no retry:
another try needs a new file. A paused shepherd does not look.

## Stall ledger

Every stall (an item that stops moving for a reason outside its own code) gets one row in
`/Volumes/Mini Mini 2T Storage/ops/pr-stall-ledger.tsv`. Columns, tab-separated, in this order:

`when_utc	repo	pr_or_branch	head	finish_step	stopped_at	kind	kind_name	evidence	owner	fix_ticket`

Use the `kind` and `kind_name` values the ledger already holds (read it first); a new kind is
a question for the lead, not something to invent. Before appending, check for a row with the
same repo, PR, head and kind, and do not duplicate it. Append one whole line in a single write.

## Lead contract

The lead sends a brief and the captain never waits on the lead synchronously. Anything that
needs the lead goes into the next digest as an exception; that item parks and the captain moves
on. Brief fields and the fixed digest shape: [references/lead-contract.md](references/lead-contract.md).

## Traps seen in the stall ledger

- The shell resetting to another worktree made the receipt look stale (UNI-3545). Run `cd` as
  its own call, then print `git rev-parse --show-toplevel` and `HEAD` before every release action.
- A flaky test outside the diff refused a release (RA-8621). Log it as kind 2 with the failing
  file; do not retry blindly and do not weaken the gate.

## Retired for build-to-PR work

For build-to-PR work in CleanExpo repos, captains replace `tao`, `gatehouse`,
`tier-orchestrator` and the `orchestra` agent. Those stay for their own uses.
