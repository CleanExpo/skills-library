---
name: cloudroom-router
description: Run a board of written tickets through Cloudroom child threads, with this thread as a router that never does the work. Use for "router", "super agent", "hand these tickets out", "run the board", or when more than three parallel threads are getting hard to track.
---

# Cloudroom router (router + workers + watchdog)

Humans lose track past 3-5 parallel sessions, and a session that does the work itself is
interrupted by every new message. So split the two jobs (pattern from the DeepSeek "super
agent" demo, 06/11/2026; its 15.7 vs 29.5 minute timing is the video's claim, not verified):

| Role | Is | Never |
|---|---|---|
| **Router** (this thread, the one the human talks to) | Writes tickets, dispatches, reviews against `eval.md`, sends fixes back, escalates decisions | Edits anything outside `specs/tickets/`, breaks a ticket into steps, runs the repo's build or tests |
| **Worker** (one Cloudroom child thread per ticket, own worktree and branch) | Does exactly one ticket, reports DONE or BLOCKED with evidence | Picks up other tickets, merges. Child threads: mode solo: no child threads. mode team: only its own Cloudroom child threads (`room-cli thread spawn --parent-self`), never harness subagents. |
| **Watchdog** (a Cloudroom Loop, every 10 min) | Flags stuck, silent, finished-but-unreviewed or lost workers | Fixes anything |

The router is kept out of the work by instruction, as in the video: nothing technical stops it
editing files (its own writes are tickets, the board and the commit of them). If you catch
yourself opening a source file to change it, stop and write or send a ticket instead. Reading a
worker's diff is fine (`room-cli thread show <thr> --git-diff`).

This does not replace `parallel-delegate`, `tier-orchestrator` or `persistent-subagents`.
Those use built-in harness subagents, which Cloudroom cannot see and forbids; the router uses
Cloudroom child threads so every worker is visible, steerable and survives a restart.

## Files

Tickets live in the repo the work is for, not here (full spec: [ticket-format.md](references/ticket-format.md)):

```
specs/tickets/board.md              status table, one row per ticket
specs/tickets/NNN-slug/prd.md       what, scope, not-touch, decisions made
specs/tickets/NNN-slug/eval.md      how to check, edge cases, definition of done
specs/tickets/NNN-slug/notes/       worker results and screenshots
```

Helper (stdlib Python). Shell state does not persist between tool calls, so define `b` at the top
of any Bash call that uses it (a function, so it works in zsh and bash):

```bash
b() { python3 "$HOME/.claude/skills/cloudroom-router/scripts/board.py" --board specs/tickets/board.md "$@"; }
b validate                      # every ticket has prd+eval, ids unique, deps exist, no cycles
b next --cap 3                  # ready tickets whose deps are done, within the free worker slots
b set 002 doing --worker thr_x  # one row, under a lock, only moves the table allows
```

`set` validates the whole board first, then allows only: `ready`>`doing`, `doing`>`review`,
`review`>`doing`|`done`, `doing`>`doing` with a new `--worker` (hand over a lost worker), any live
state >`blocked`, and `blocked` back to the state it records (`blocked (was doing)`). `doing` and
`review` need a worker id; `doing` needs finished dependencies. It re-reads `board.md` under a
lock and never overwrites a human's edit made meanwhile. Full table: ticket-format.md.

Exit 2 and `UNKNOWN` mean the board could not be read. That is never "no work".

## 1. Intake: turn a request into drafts

1. Split the human's request into features, one ticket each. Do not split a ticket into steps;
   the worker owns its own plan.
2. Ask until each ticket is unambiguous: scope, what must not be touched, decisions already made,
   how it will be checked. One batched question list, not a drip.
3. Write `prd.md` and `eval.md` fully, add the board row with status `draft`, set `mode`
   (`solo`, or `team` if the worker may fan out inside its own thread) and `runs`
   (`alongside`, or `after 001: reason` for a real dependency).
4. Run `b validate`. Tell the human the drafts are ready to read.
5. **The human flips `draft` to `ready`**, by editing `board.md` or `b set <id> ready --human-approved`.
   The router never passes that flag and never edits the cell. Nothing starts without it.

## 2. Dispatch loop

1. `b validate`, then `b next --cap 3`. Default cap is 3 local workers (the human's attention
   and the Mac's CPU are the limit). For a bigger fan-out, spawn workers with `--machine cloud`;
   say so to the human, it uses Cloud Credits.
2. **Snapshot the tickets first.** A worker's worktree is cut from a commit, and the tickets may
   exist only in this checkout. Commit them: `git add specs/tickets` then
   `git commit -m "tickets: <ids> ready"` (tickets only, never other files). Then run
   `git rev-parse HEAD` in its own call and use that literal SHA below (the release gate
   rejects `$(git ...)` substitutions). A cloud worker clones from GitHub, so that commit must
   be pushed first; pushing is `pr-release-gate`'s and the human's call, not the router's.
3. For each ticket returned, fill [worker-brief.md](references/worker-brief.md) (it carries the
   absolute ticket path as a fallback) and spawn:

```bash
room-cli thread spawn --parent-self --project "$ROOM_PROJECT_ID" --new-environment worktree \
  --base-branch <snapshot commit SHA> \
  --provider <codex|cursor|claude-code> [--model <id>] --title "T<id> <slug>" \
  --prompt "$(cat /tmp/brief-<id>.md)" --json
```

4. Record it at once: `b set <id> doing --worker <new thread id>`.
5. Then stop. Do not poll. Cloudroom messages this thread when a child finishes, and the
   watchdog reports the ones that go quiet. Between those, the router answers the human.

**Provider choice.** Workers run on Codex, Cursor or Claude Sonnet, chosen per ticket (Codex for
focused code and tests, Cursor for UI and multi-file edits, Sonnet for writing and glue). The
router stays on the lead model. Omit `--model` to get the provider's catalog default rather than
naming a model that may have been retired. If a provider login is missing or expired, tell the
human which login to fix (Settings, Agents) and wait; do not switch providers silently.

## 3. Review against eval.md

When a worker reports DONE, `b set <id> review`, then check the claim yourself, from evidence:

1. Read the worker's final message (`room-cli thread output <thr>`) and `notes/`.
2. Check each line of `eval.md` against evidence the worker produced or you can read
   (`room-cli thread show <thr> --work-status --git-diff`). A worker saying "tests pass" is a
   claim, not a result; the output and the commit it ran against must be there.
3. All lines met: `b set <id> done`. Any line unmet or unproven: fix-back. `set done` is only
   reachable from `review`, so the review step cannot be skipped.
4. The worker's PR goes through `pr-release-gate`; the router does not push, open or ready
   anything. Merging stays with the human.

## 4. Fix-back (same worker, same context)

Send the failing eval lines to the SAME thread; a fresh worker would lose what it learned.

```bash
room-cli thread queue create <thr> "Eval line 3 fails: <what you saw>. Fix, re-run, report DONE/BLOCKED." --json
room-cli thread queue send <thr> <messageId>
b set <id> doing        # worker is kept; the ticket is back in the worker's hands
```

Use `--hard` on `queue create` to wait until the worker and its children are idle instead of
interrupting. After 3 fix-backs on the same eval line, stop looping: write what is failing into
`notes/`, `b set <id> blocked` (it records `blocked (was review)` and can only return there),
and bring it to the human as a decision.

## 5. Escalation: decisions only

Come to the human only for a decision the tickets do not already settle: scope, a product
choice, a spend, a conflict between tickets, a worker BLOCKED on something only they can
supply. Give one recommendation and ask once. Never forward a worker's raw question.
Protected actions stay human: merge, secrets, spend, production changes, force-push, deleting
branches. A worker that needs one is BLOCKED, not authorised.

## 6. The watchdog

The router hears nothing from a silent worker, so a Loop checks every 10 minutes. It flags
(one line each) `STALLED`, `WAITING_HUMAN`, `FINISHED_UNREVIEWED`, `ORPHAN`, `FAILED`
([watchdog.py](scripts/watchdog.py) header has the rules). `room-cli loop create` takes agent
flags XOR script flags, so the loop is a script loop and the script itself tells the router
(`--notify`: `room-cli thread queue create` then `queue send` to this thread, only when there are
flags, and not again for the same flags within 60 minutes). Create it once per router thread, from
inside the router thread. This exact command was accepted and run once by Cloudroom in a throwaway
project on 06/11/2026 (then deleted); it is not created for you:

```bash
room-cli loop create --project "$ROOM_PROJECT_ID" --name "router-watchdog $ROOM_THREAD_ID" \
  --cron "*/10 * * * *" --timezone UTC \
  --script-file "$HOME/.claude/skills/cloudroom-router/scripts/watchdog.py" --interpreter python3 \
  --env-json "{\"ROUTER_THREAD_ID\":\"$ROOM_THREAD_ID\",\"ROUTER_BOARD\":\"$PWD/specs/tickets/board.md\",\"ROUTER_NOTIFY\":\"1\"}"
```

- Clean: no output, a skipped tick. Flags: printed to the run log and sent to you; the run succeeds.
- `UNKNOWN: ...` with exit 2 means `room-cli`, the board or the notification could not be done.
  That fails the run on purpose (an unreadable world must not look like a quiet one) and is retried
  next tick. Three in a row pause the loop; read `room-cli loop runs <loopId> --project "$ROOM_PROJECT_ID"`.
- Pause or delete it when the board is finished:
  `room-cli loop pause <loopId> --project "$ROOM_PROJECT_ID"`, or
  `room-cli loop delete <loopId> --project "$ROOM_PROJECT_ID" --yes`.
- Responding: `STALLED` and `FINISHED_UNREVIEWED`: look at the thread, then nudge it (fix-back) or
  review it. `ORPHAN`: the worker is gone; spawn a new one from the same brief, then
  `b set <id> doing --worker <new thread id>`. `WAITING_HUMAN` is the human's: tell them which
  thread is asking, in one line. `FAILED`: read `thread output`, then re-dispatch or escalate.

## Rules that stay true

- Never edit anything outside `specs/tickets/`, run builds, or open a PR from the router thread.
- Never start a worker for a ticket that is not `ready` with its dependencies `done`.
- Never mark `done` without evidence against every `eval.md` line.
- Never leave a worker running when its ticket is done or blocked: archive its thread.
- One board writer for the router: only it calls `board.py set` (never with `--human-approved`).
  The human edits `board.md` to flip `draft` to `ready` and to add tickets; `set` keeps those edits.
- Leave other threads alone; the watchdog and `thread list` filter to this router's children.

Tests: `python3 skills/cloudroom-router/tests/test_board.py`, `test_watchdog.py`, `test_docs.py`, and
`mutate_router.py` (plants faults, requires the named test to go red, and reports which tests no fault reaches).
