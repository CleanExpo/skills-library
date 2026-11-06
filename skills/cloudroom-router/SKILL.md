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
| **Router** (this thread, the one the human talks to) | Writes tickets, dispatches, reviews against `eval.md`, sends fixes back, escalates decisions | Edits project files, breaks a ticket into steps, runs the repo's build or tests |
| **Worker** (one Cloudroom child thread per ticket, own worktree and branch) | Does exactly one ticket, reports DONE or BLOCKED with evidence | Starts other threads, picks up other tickets, merges |
| **Watchdog** (a Cloudroom Loop, every 10 min) | Flags stuck, silent, finished-but-unreviewed or lost workers | Fixes anything |

The router is kept out of the work by instruction, as in the video: nothing technical stops
it editing files, so if you catch yourself opening a source file to change it, stop and write
or send a ticket instead. Reading a worker's diff is fine (`room-cli thread show <thr> --git-diff`).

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
b set 002 doing --worker thr_x  # atomic; refuses unsafe moves (see Dispatch)
```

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
5. **The human flips `draft` to `ready`** by editing `board.md`. `board.py set` refuses that
   move, and the router never does it by hand. Nothing starts without it.

## 2. Dispatch loop

1. `b validate`, then `b next --cap 3`. Default cap is 3 local workers (the human's attention
   and the Mac's CPU are the limit). For a bigger fan-out, spawn workers with `--machine cloud`
   (push the base branch first and pass `--base-branch`); say so to the human, it uses Cloud Credits.
2. For each ticket returned, fill [worker-brief.md](references/worker-brief.md) and spawn:

```bash
room-cli thread spawn --parent-self --project "$ROOM_PROJECT_ID" --new-environment worktree \
  --provider <codex|cursor|claude-code> [--model <id>] --title "T<id> <slug>" \
  --prompt "$(cat /tmp/brief-<id>.md)" --json
```

3. Record it at once: `b set <id> doing --worker <new thread id>`. `set doing` refuses while a
   dependency is not `done`, and refuses without a worker id.
4. Then stop. Do not poll. Cloudroom messages this thread when a child finishes, and the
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
3. All lines met: `b set <id> done`. Any line unmet or unproven: fix-back.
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
`notes/`, `b set <id> blocked`, and bring it to the human as a decision.

## 5. Escalation: decisions only

Come to the human only for a decision the tickets do not already settle: scope, a product
choice, a spend, a conflict between tickets, a worker BLOCKED on something only they can
supply. Give one recommendation and ask once. Never forward a worker's raw question.
Protected actions stay human: merge, secrets, spend, production changes, force-push, deleting
branches. A worker that needs one is BLOCKED, not authorised.

## 6. The watchdog

The router hears nothing from a silent worker, so a Loop checks every 10 minutes. It flags
(one line each) `STALLED`, `WAITING_HUMAN`, `FINISHED_UNREVIEWED`, `ORPHAN`, `FAILED`
([watchdog.py](scripts/watchdog.py) header has the rules). Create it once per router thread,
from inside the router thread (flags verified against `room-cli loop --help`; the loop is not
created for you):

```bash
room-cli loop create --project "$ROOM_PROJECT_ID" --name "router-watchdog $ROOM_THREAD_ID" \
  --cron "*/10 * * * *" --timezone UTC --target-thread "$ROOM_THREAD_ID" \
  --script-file "$HOME/.claude/skills/cloudroom-router/scripts/watchdog.py" --interpreter python3 \
  --env-json "{\"ROUTER_THREAD_ID\":\"$ROOM_THREAD_ID\",\"ROUTER_BOARD\":\"$PWD/specs/tickets/board.md\",\"ROUTER_LOOP\":\"1\"}" \
  --prompt "Watchdog output is below. Handle each flag per the cloudroom-router skill; edit no project files." \
  --provider claude-code --model <the router's model id>
```

- Silent when clean (an exit-0 run with no output is a skipped tick). `ROUTER_LOOP=1` makes flags
  exit 0 so Cloudroom does not count them as failed runs.
- `UNKNOWN: ...` with exit 2 means `room-cli` or the board could not be read. That fails the run
  on purpose: an unreadable world must not look like a quiet one. Three in a row pause the loop;
  check `room-cli loop runs <loopId> --project "$ROOM_PROJECT_ID"`.
- Pause or delete it when the board is finished: `room-cli loop pause|delete <loopId> --project ...`.
- Responding: `STALLED` and `FINISHED_UNREVIEWED` mean look at the thread, then nudge it
  (fix-back path) or review it. `ORPHAN` means the worker is gone: `b set <id> ready` (clears the
  worker) and re-dispatch. `WAITING_HUMAN` is the human's: tell them which thread is asking, in
  one line. `FAILED`: read `thread output`, then re-dispatch or escalate.

## Rules that stay true

- Never edit project files, run builds, or open a PR from the router thread.
- Never start a worker for a ticket that is not `ready` with its dependencies `done`.
- Never mark `done` without evidence against every `eval.md` line.
- Never leave a worker running when its ticket is done or blocked: archive its thread.
- One board writer: only the router calls `board.py set`. The human edits `board.md` only to flip
  `draft` to `ready` (and to add tickets).
- Leave other threads alone; the watchdog and `thread list` filter to this router's children.

Tests: `python3 skills/cloudroom-router/tests/test_board.py`, `test_watchdog.py`, and
`mutate_router.py` (plants faults and requires the named test to go red).
