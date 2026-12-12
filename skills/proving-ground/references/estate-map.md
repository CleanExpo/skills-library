# Where the lab sits in the estate

Read this before the first cycle on any machine, and whenever a step seems to belong to
another skill. This skill does one job: it proves. Everything else already has an owner.
Where one of those skills and this one disagree about its own job, that skill wins.

## Who owns each step

| Step | Owner | What passes between us |
|---|---|---|
| Phill asks for something | `spm` | the task; this skill is one of the things `spm` may start |
| Read what changed since you last knew the system | the `seek-latest-before-task` SOP in the estate's CLAUDE.md | nothing; do it first |
| Permission to change anything | `done-harness` | a locked Done contract before any mutation-capable work |
| Claim the product so two agents do not collide | `source-of-truth`, `system-state` | the board claim; one writer per product state folder |
| Decide what the long-running goal is | `goal-loop` and its goal files | this skill is the Walk harness for a product goal: a cycle is the Walk |
| Rank what blocks shipping | `gauntlet-ship` | its four ranks are the `rank` field on every cell |
| Build or fix one item to a draft PR | `repo-captain` (one repository), `shipyard` (overnight queue) | a brief per item: the cell, its expectation, its evidence, the done test |
| Beat a visual or quality reference | `gauntlet-loop` | the reference and the cell it belongs to |
| Review, and the tiers of review | the estate's CLAUDE.md review rules; Codex as the non-builder | nothing from here; never review your own build |
| Push, open, ready or merge a PR | `pr-release-gate`, `merge-gate` | nothing from here; this skill never pushes |
| Say whether the product is ready | `readiness-architect` | the run pack and the ledger, as evidence to read |
| Ask Jev | the `jev` skill in Pi-Dev-Ops; `guardian` watches the spend | cards and a manifest proposal out, scout output in |
| Spread heavy work across machines | `fleet-compute` | probe first; cycles are light, real runs are not |
| Run on a schedule | `scheduled-tasks`, `shipyard` | the command for one cycle |
| A stall | `goal-circuit-breaker` | two cycles that moved no cell |
| Any claim about the real world | `trd-truth-research-deliver` | simulated figures are never such a claim |
| Mission Control screens | Pi-Dev-Ops' own brief and review flow | `references/console.md` is the brief |

## What stays with Phill

Record each as one decision with one recommendation, mark it GATED, and carry on with work
that does not depend on it. Never act on one.

- Merging, readying a PR, and deploying to production.
- Any spend, plan change or paid retry. Jev runs inside its standing cap; nothing else is
  authorised by that.
- Keys and secrets: creating, rotating or placing them, including test-mode keys for a
  proving environment.
- Sending anything from a sandbox run to Jev (stage C in `references/jev.md`).
- Opening a trial with real businesses, and anything said to a customer or in public.
- Changing a rank, a gate or the bar in a world file.
- Visual acceptance where he has set a reference.

## Running without him, inside his rules

Phill wants the work to move without being asked at every step, and on 12/11/2026 he also
retired the hook that forced sessions to keep going. Both hold. So:

- Inside a locked Done contract, carry on through read-only inspection, local edits, tests
  and private preparation without asking. Scope a blocker to the action it blocks.
- Do not add or change hooks, and do not keep a session alive to satisfy a board. Continuity
  comes from scheduled cycles and the overnight runner, each bounded, each ending with a
  report and at most one decision.
- A cycle's report is not its end. The cycle ends when its top item has been handed to its
  owner with a brief, or parked on Phill with a recommendation.

## The brief this skill hands to a captain

One per item, in the captain's own format (`repo-captain`, lead contract):

```
REPO: <product repository>
GOAL: make cell <state/option> pass on the target commit, in the proving environment
PRIORITIES: <card id for this cell>
BUDGET: workers=1 review_rounds=3 wall_clock=<hours> claude=normal
RULINGS: <any founder ruling that applies, with its date>
DIGEST_TO: <lead>
```

and, in the card: the cell's label and `consequence` (the expectation), the evidence file
and screenshot from the pack, the planted-fault check the test must be seen failing on
first, and the test's tag (`@cell:<state>/<option>`) so the next ingest finds it.

## Rules this skill inherits and does not restate

Subscription logins only, with Jev as the one standing exception. No test against
production or real customer data. No secret in a file, prompt, log, ticket or card. Plain
professional English to Phill, the outcome first, one recommendation, never a list of
options. Dates as DD/MM/YYYY. A finding that repeats means the design is wrong, not the
instance.
