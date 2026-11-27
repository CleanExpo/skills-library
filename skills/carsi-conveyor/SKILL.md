---
name: carsi-conveyor
description: CARSI's autonomous review → release-gate → CI → PR → deploy-probe conveyor. A deterministic state machine plus a 15-minute Cloudroom Loop that re-reviews each builder's new head under the $20 OpenRouter cap, routes FAIL findings and gate/CI failures back to the builder thread, pushes only when the receipt verifies and every pre-merge hold is satisfied (on CARSI a push is a merge), closes auto-PRs on held branches, then proves the deploy live. Use for "run the conveyor", "conveyor status", "sign off <branch>", adding a CARSI branch to the queue, or when the coordinator is waking on a conveyor judgement call.
updated: 2026-10-19
---

# CARSI conveyor

On CleanExpo/CARSI **pushing a branch is merging it**: the CleanExpo automation opens a ready PR
on push and merges it minutes after checks go green (#910 on 19/10/2026: auto-opened 02:09Z,
merged 02:16Z, before its lockout hold; #911 auto-opened with unapproved copy and had to be
closed). So every pre-merge condition is a *hold* checked **before the push**: a held item stays
local and unpushed. The conveyor never merges, never marks a PR ready, never deploys, never
touches production data, never force-pushes and never spends past the cap.

## Files

| Path | What |
|---|---|
| `scripts/conveyor.py` | state machine + CLI (`tick`, `status`, `mode`, `signoff`, `rebut`, `unpark`, `set`, `hold`, `seed`) |
| `scripts/prod_lockout.py` | `prod-lockout-check` hold: read-only role probe, then the resolveSessionRole lockout SQL |
| `scripts/capped_review.sh` | paid OpenRouter review (gpt-5.6-terra, 900k diff budget) refusing at $18.50 of $20 |
| `scripts/or_usage.py`, `scripts/send_findings.py` | moved from `/tmp/carsi-discover` (originals left in place) |
| `scripts/loop_tick.sh` | Loop entry: quiet tick; any output is told to the coordinator thread |
| `~/.local/state/carsi-conveyor/` | `queue.json`, `mode`, `signoffs.json`, `latest.md`, `logs/`, `reviews/`, `jobs/`, `templates/`, `or-baseline-usd.txt`, `.env` (the read-only DB URL; never print it) |

## Stages

`waiting-builder → reviewing → fixing → gating → pushing → ci → ready-to-open → opened →
merged-verified | parked(reason)`. One tick, per item:

- **New head, clean tree, contains origin/main** → brief = the branch's template with base/head
  rewritten + prior findings + every rebuttal → capped review in a fresh `review-<sha>` worktree,
  as a detached job (one paid review at a time). Behind main → the owner is told to rebase (once
  per main SHA). Malformed report → one retry, then parked.
- **FAIL** → findings + report path to `owner_thread` (coordinator if unset); stage `fixing`.
- **PASS** → `pr_release_gate.py provision → issue → verify` in the item's worktree (detached
  job). BLOCKED → log tail to the owner; second BLOCKED in a row wakes the coordinator.
- **Gate PASS** → stage `pushing`. Every hold is evaluated; any unsatisfied → the item stays
  local and unpushed, and `waiting_on` names the hold. All satisfied → `verify` again, then
  `git -C <wt> push -u origin <branch>`, dispatch `ci.yml` and `security.yml`. CI is read only for
  runs whose `headSha` is the item head.
- **CI green** → holds re-checked; normally the automation's PR is already open and is adopted.
  If none exists → `verify`, then `pr_release_gate.py pr-create` (draft; it re-verifies and
  checks GitHub itself). An existing PR is recorded, never duplicated.
- **Outside PRs** (every pre-opened stage, every tick, read-only `gh pr list`): an OPEN PR on a
  branch with any unsatisfied hold is **closed** (not drafted) with a comment, and the coordinator
  is alerted (dry-run: alert only). An OPEN PR on a head that has not passed review + gate here is
  alerted. A MERGED one is adopted and alerted, naming any hold that was never satisfied.
- **Opened** → watch for merge → probe the item's route (`probe.url` must return `expect`, and
  `probe.control` must return 200) → `merged-verified`.

## Modes

`conveyor.py mode dry-run|hold-release|live`. **dry-run** (default): no side effects, plans only.
**hold-release**: reviews, gates and builder messages run; nothing is pushed or opened.
**live**: everything. The coordinator switches modes; the Loop is created disabled.

## Holds

- `founder-signoff:<name>` — satisfied only by `conveyor.py signoff <branch> "<note>" --hold <name>`,
  which needs a real terminal and the branch name typed back, and binds to the current head (a new
  head needs a new signoff). The conveyor never writes `signoffs.json`. Dropping a hold also
  needs a terminal.
- `prod-lockout-check` — `CARSI_PROD_DB_READONLY_URL` from env, else the state `.env`, else the
  estate resolver. Anything that is not `postgresql://user:pass@host:port/db?sslmode=require`
  (no scheme, host or user) is BLOCKED as "secret malformed"; split into `PG*` variables (never on argv, never logged; psql output is scrubbed).
  Session forced read-only (PGOPTIONS + `SET` + `BEGIN TRANSACTION READ ONLY`), then the role is
  probed and REFUSED if it can write (superuser, createrole/db, bypassrls, replication, CREATE on db
  or schema, any table/column write, sequence UPDATE/USAGE, pg_write_all_data). Only then does
  the lockout SELECT run. Staff list: `conveyor.py set fix/lms-admin-db-role-only staff '[...]'`
  — it must hold every production ADMIN_EMAIL / ADMIN_PANEL_EMAILS value. A PASS is re-run if it is
  older than an hour or the head moved.
- Any other hold name is never satisfied.

## Coordinator wake-ups (`tick --quiet` prints only these)

A review FAIL to triage; an auto-PR closed (or not closable) on a held branch; a PR open before
review + gate; a PR merged outside the conveyor; a gate BLOCKED twice in a row; a hold waiting more than 24 h (once per
day); a parked item (cap, malformed twice, PR closed); no CI run on the head after 2 h; a merged PR
whose probe still fails after 2 h, or that has no probe; a PR head that moved after opening; any
error.

## Operating

```bash
K=~/.claude/skills/carsi-conveyor/scripts
python3 $K/conveyor.py status                      # one screen; writes latest.md
python3 $K/conveyor.py rebut <branch> "<evidence>" # re-review the same head with the rebuttal
python3 $K/conveyor.py set <branch> probe '{"url":"https://carsi.com.au/x","expect":200,"control":"https://carsi.com.au/"}'
python3 $K/conveyor.py set <branch> owner_thread thr_...
room-cli automation resume auto_tejyxfdbzvm --project proj_rtfid74dbw   # coordinator enables the Loop
```

Settable keys: owner_thread, after, brief_template, review_paths, probe, title, notes,
base_override, tests, staff, worktree. Stages and holds are never settable.

## Tests

`python3 -m unittest discover -s tests` (fake git/gh/review/gate layer drives every transition;
real-adapter argv via fake binaries; the PGlite fixture serves a superuser, an INSERT-capable
role and a SELECT-only role over a real Postgres socket). `bash tests/run_mutants.sh` plants 35
defects in a copy of `scripts/` and requires every one to fail the suite.

## Known limits

- The founder signoff's guard is "needs a TTY", which an agent's shell lacks. It is not
  cryptographic: someone with a terminal can still sign.
- Seeded state reflects the coordinator's reports on 19/10/2026. Builders keep moving, so the first
  live tick re-reviews any head that changed.
