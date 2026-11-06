# Ticket format

## Contents

- Layout
- board.md
- prd.md
- eval.md
- Worked example

The router and `scripts/board.py` read exactly this. Tickets are written fully before any work
starts, because a worker has only its own context and the ticket.

## Layout

```
specs/tickets/
  board.md
  001-login-form/
    prd.md
    eval.md
    notes/            # worker output: results, screenshots, logs
  002-session-api/
    prd.md
    eval.md
```

The folder name is `<id>-<slug>`: `id` is 3 or more digits, `slug` is lowercase words joined by
hyphens. `board.py validate` fails if either file is missing or blank.

## board.md

One markdown table, columns exactly `id | slug | status | mode | runs | worker` (order may vary,
header names may not). Prose above and below the table is preserved byte for byte, and `set`
rewrites only the row it changes. Cells may not contain `|`.

| Column | Values |
|---|---|
| `id` | `001`, `002`, ... unique |
| `slug` | matches the folder |
| `status` | `draft` (being written), `ready` (human approved), `doing`, `review`, `done`, `blocked`. A blocked ticket records its origin in the cell: `blocked (was doing)` |
| `mode` | `solo` (one worker, no fan-out) or `team` (the worker may split inside its own thread) |
| `runs` | `alongside`, or `after 001, 003: reason` (reason required) |
| `worker` | Cloudroom thread id of the worker; required for `doing` and `review` |

Rules `board.py` enforces. `set` runs `validate` on the whole board first and refuses every move
not in this table (nothing else is allowed, including same-state moves other than `doing`>`doing`):

| From | To | Condition |
|---|---|---|
| `draft` | `ready` | `--human-approved` only. The router never passes it |
| `ready` | `doing` | worker id given; every `after` dependency is `done` |
| `doing` | `review` | the ticket has a worker |
| `review` | `doing` | fix-back; the worker is kept |
| `review` | `done` | (`done` is reachable from nowhere else) |
| `doing` | `doing` | with a new `--worker`: hand a lost worker's ticket to its replacement |
| `draft`, `ready`, `doing`, `review` | `blocked` | records `blocked (was <state>)`, keeps the worker |
| `blocked (was X)` | `X` | only back where it came from, so `draft` > `blocked` > `doing` is refused |

- A plain `blocked` with no `(was X)` can only be released by a human editing `board.md`.
- `next` lists only `ready` tickets whose every dependency is `done`, within `--cap` minus the
  tickets already `doing`, and refuses to list anything while the board fails `validate`.
- `validate` rejects duplicate ids, unknown or self dependencies, dependency cycles, a `doing`
  or `review` ticket without a worker, and a missing or blank `prd.md` or `eval.md`.

Concurrent edits: `set` takes an exclusive `flock` on the tickets folder (no lock file to commit
by accident), re-reads `board.md` under it, changes one row, and replaces the file by rename only
if its bytes are still the ones it read. A human saving `board.md` meanwhile is never overwritten:
the cycle repeats, up to 3 times, then exits 2 with nothing written. An interrupted write leaves the
original whole. Residual risk, stated plainly: a human save that lands in the microseconds between the
byte check and the rename can still be lost, because a plain file has no server to refuse it.

## prd.md

What the worker builds. Sections:

1. **What**: the outcome, in plain words.
2. **Scope**: files or areas it may change.
3. **Not touching**: files, areas and behaviours that must stay as they are.
4. **Decisions made**: choices already settled, so the worker does not reopen them.
5. **Context**: links to the specs, tickets or code it needs. Nothing it can find itself.

## eval.md

How the router (not the worker) will judge the result. Every line must be checkable from
evidence:

1. **Checks**: numbered, each with the exact command or page and the expected result.
2. **Edge cases**: the inputs most likely to break it.
3. **Definition of done**: the whole list that must hold, including repo gates and a draft PR
   through `pr-release-gate`.

## Worked example

`specs/tickets/board.md`

```markdown
# Ticket board

| id  | slug       | status | mode | runs                           | worker    |
|-----|------------|--------|------|--------------------------------|-----------|
| 001 | tenant-col | done   | solo | alongside                      | thr_a1b2  |
| 002 | list-api   | doing  | solo | after 001: needs the column    | thr_c3d4  |
| 003 | list-page  | ready  | team | after 002: calls the list API  |           |
| 004 | csv-export | draft  | solo | alongside                      |           |
```

`specs/tickets/002-list-api/prd.md`

```markdown
# 002 list-api
## What
GET /api/jobs returns the signed-in tenant's jobs, newest first, 25 per page.
## Scope
src/app/api/jobs/route.ts, src/lib/jobs.ts and their tests.
## Not touching
Database migrations, the auth middleware, any page component.
## Decisions made
Cursor pagination on created_at. No offset paging.
## Context
Column added in ticket 001 (specs/tickets/001-tenant-col/).
```

`specs/tickets/002-list-api/eval.md`

```markdown
# 002 eval
## Checks
1. `npm test -- jobs` passes; the output is saved in notes/test.txt.
2. A request as tenant A never returns tenant B's rows (test named in notes/test.txt).
3. `curl` with a cursor returns the next 25 and no duplicates.
## Edge cases
Empty tenant (returns `[]`, not 404); exactly 25 rows; two rows with the same created_at.
## Definition of done
Checks 1-3 met, repo gates pass on the final commit, draft PR opened through pr-release-gate,
PR link and commit SHA in the final message.
```

Moving things along, with `b` as defined in SKILL.md:

```
b next --cap 3          ->  003 list-page team      (only after 002 is done)
b set 002 review        ->  002: doing -> review
b set 002 done          ->  002: review -> done
b set 004 ready         ->  REFUSED: draft -> ready is the human's call
```
