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
| `status` | `draft` (being written), `ready` (human approved), `doing`, `review`, `done`, `blocked` |
| `mode` | `solo` (one worker, no fan-out) or `team` (the worker may split inside its own thread) |
| `runs` | `alongside`, or `after 001, 003: reason` (reason required) |
| `worker` | Cloudroom thread id of the worker; required for `doing` and `review` |

Rules `board.py` enforces:

- Only `ready` tickets whose every `after` dependency is `done` are returned by `next`.
- `draft` to `ready` is refused: the human flips it, by editing the file.
- `doing` needs a worker id and finished dependencies. `done` is only reachable from `review`.
- Going back to `ready` or `draft` clears the worker. Fix-back (`review` to `doing`) keeps it.
- `validate` rejects duplicate ids, unknown or self dependencies, and dependency cycles.
- `next` refuses to list anything while the board fails `validate`.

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
