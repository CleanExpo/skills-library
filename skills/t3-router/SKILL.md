---
name: t3-router
description: Runs a board of written tickets through T3 Code child threads, with this thread as a router that never does the work. Use when asked for "router", "super agent", "hand these tickets out" or "run the board", when parallel threads are getting hard to track, or when moving work from Cloudroom to T3 Code.
---

# T3 router (router + workers on T3 Code)

Successor to [cloudroom-router](../cloudroom-router/SKILL.md). The method is the same: the router
writes tickets, hands them out, reviews against `eval.md` and escalates only decisions. What
changes is who runs the workers.

**Evidence level.** Commands and tool names were read from T3 Code `v0.1.16` source
(`pingdotgg/t3code` at `64fe9a63cd58b36bf61ef950796c1a2f7fcfcbff`). One local thread has run on a Mac of
ours (18/12/2026, `t3 thread start --provider claudeAgent --wait`, reply received). Delegating, linked
machines, fix-backs and scheduled checks have not been run here yet. Re-check names after an upgrade
with `t3 --help`.

## 0. Preflight

1. `t3 thread list --project .` must exit 0. `t3 status` exits 0 with no server running, so it proves
   nothing here. If `t3` is not on PATH, try `~/.t3/bin/t3`. If it is missing or no server is
   running, stop and say so. Do not install it; that is the owner's step. Until the
   cutover, Cloudroom threads already running stay on `cloudroom-router`.
2. The providers the tickets need must show signed in under Settings, Providers. Each agent uses
   its own login on the machine that runs the T3 Code server (`claude auth login`, `codex login`).
   Missing login: name it and wait. Never switch providers silently.
3. Know which machine is the host. Agents run there and stop when it sleeps. T3 Code has no cloud
   sandbox, so work that must outlast a closed laptop needs an always-on host.
4. One board, one service. The Cloudroom watchdog reports a worker it cannot see as `ORPHAN`, and its
   router then starts a second one. Finish every Cloudroom ticket and delete that board's loop before the
   first T3 Code worker. A blocked ticket keeps its old worker, so it is not finished.

Completion: host named, logins confirmed, thread list readable, no Cloudroom worker on this board.

## 1. Tickets

Use the same folder, approval rule and state table as before: one writer per file, and only the
human creates `APPROVED`. The spec is
[ticket-format.md](../cloudroom-router/references/ticket-format.md) and the helper is shared:

```bash
b() { python3 "$HOME/.claude/skills/cloudroom-router/scripts/board.py" --tickets specs/tickets "$@"; }
b validate && b next --cap 3
```

Commit the ready tickets before dispatch (tickets only). A worker's worktree starts from a commit,
so uncommitted tickets are not in it.

## 2. Dispatch

Fill the [worker brief](../cloudroom-router/references/worker-brief.md), and change every Cloudroom
line in it: the send command at the top goes, "Cloudroom worktree" is the worker's own T3 Code worktree,
and team mode's spawn command is `delegate_task`. For a linked machine, the worktree step becomes the
checkout rule below. For the script route, take out the step that messages the router: there is
no router thread, so a decision it needs goes in its last message as BLOCKED. Then pick one route:

| Route | Use when | How |
|---|---|---|
| **Delegate** (default) | The router itself runs inside a T3 Code thread | MCP tool `delegate_task` with `task`, `title`, `isolation: "worktree"` and a `target` from `orchestrator_capabilities`. Keep `taskId`, and save `childThreadId` as the ticket's worker at once (below). Finishing wakes the router. |
| **Script** | A shell on the host, no T3 thread | `t3 thread start` (below). Prints the thread id, or with `--json` an object that holds it as `threadId`. Nothing wakes the caller; use `--wait` or check later. |
| **Another machine** | The ticket needs that machine | `delegate_task` with `target.environmentId`, after the human links it (Settings, Environments). Omit `isolation`: `worktree` is refused there. Put the ticket in `task` (below). |

```bash
t3 thread start . - --worktree <commit> --branch t3/<id>-<slug> --title "T<id> <slug>" \
  --provider <provider id> --model <model slug> --json < brief.md
```

`--provider` and `--model` go together; omit both for the project default. Claude's provider id is
`claudeAgent`; read the others from Settings, Providers. On every route, record the
worker as soon as the start returns: `b set <id> doing --worker <thread id>`, with the id alone, never the
whole JSON object. Until then the ticket reads `ready` and could be started twice. Then stop and do not poll. If a start was cut off before you
saw an id, the ticket still reads `ready`: look for its title before you
start it again: `t3 thread list` for a script start, `t3_thread_list` for a delegated one. If you cannot
tell, leave it and ask.

**Another machine** sends only the task text: no commits, files or ticket folder. The worker runs in
that machine's own checkout of the project, not a worktree, so send one ticket at a time to each
machine. Paste the full `prd.md` and `eval.md` into `task` and replace the brief's paths to the
router's checkout, which do not exist there. Name a base commit that is already pushed, and have the
worker fetch it, stop and report BLOCKED if the checkout has uncommitted changes, then start a new
branch from that commit. Keep `taskId`, and record the `threadId` in `remoteChild` (from
`task_status`) as the ticket's worker.

Pressing **Stop** on the router also stops its delegated workers. Use the script route for a worker
that must survive that.

## 3. Review and fix-back

In this section `<id>` is the ticket's number and `<thread id>` is the worker saved on it.

1. `b set <id> review`. Read the result with `task_status` (delegated) or `t3 thread show <thread id>`.
2. `t3 thread show` prints the branch and worktree path but no diff. Read the diff with
   `git -C <worktree path> diff <base>...HEAD`. A linked machine's checkout is not on this host:
   review its draft PR, or fetch the branch it pushed.
3. Check each `eval.md` line against evidence. A claim is not a result. All met: `b set <id> done`.
4. Unmet: send the failing lines to the same worker, then `b set <id> doing`:
   `t3_thread_send` inside T3 Code, or `t3 thread send <thread id> "Eval line 3 fails: ..."`. A busy thread
   queues it. If the thread is waiting on a question, `t3 thread send` ANSWERS that question, so
   run `t3 thread show <thread id>` first. `t3_thread_send` is refused in that state: read the question with
   `task_status`, then answer it or ask the human.
   A linked worker needs both ids: `delegate_task` returned only `taskId`, so read `remoteChild` from
   `task_status` and pass its `environmentId` and `threadId` to `t3_thread_send`. Without
   `environmentId` the message goes to this host. `t3 thread send` is for local workers only.
5. After 3 fix-backs on one line, `b set <id> blocked` and bring the human a decision.

PRs go through `pr-release-gate`. Merge, spend, secrets and production stay with the human.

## 4. Watching for silent workers

Cloudroom's `watchdog.py` reads `room-cli` output and does not work here. Delegated workers wake the
router when they finish, and questions surface in the parent. For one that goes quiet, create a
check with MCP tool `schedule_task`: interval schedule, `everyMs` 1800000 (the minimum is 60000),
`bindToCurrentThread: true`, and a prompt to compare tickets marked `doing` with `t3_thread_list`.

- Flag `failed`, `waitingForInput`, an idle or completed worker whose ticket still says `doing`, a
  missing thread, and a running one whose `updatedAt` is over 20 minutes old.
- If the list cannot be read, report UNKNOWN. Never report it as clear.
- Each check is an agent turn and spends plan usage; Cloudroom's script loop did not. The host must
  be awake.
- `t3 thread list` hides delegated workers. Use `t3_thread_list` or `task_status` for those.
- Remove it when the board is finished: `delete_scheduled_task`.

T3 Code Workflows can run code on a timer without an agent, but they are a Labs feature that is off
by default. The human turns them on.

## 5. Secrets

T3 Code is not a shared vault. It can read 1Password references (`op://vault/item/field`) for its
own settings, and an agent can call `request_secret` to show the human a private card. Typed values
are kept in owner-only files on the host, not encrypted by T3 Code, and a value handed to a shell
command sits in a temporary file the agent can read for about 24 hours.

- Service keys live in 1Password or the macOS Keychain. Find them with `~/.claude/bin/find-cred`
  and follow `credential-custody`.
- Agents inherit the server's environment. Give a 1Password service account only the vaults they
  may read.
- Never put a secret in a ticket, brief, `--title` or thread message.

## Rules that stay true

- The router edits nothing outside `specs/tickets/`, and starts only `ready` tickets.
- Never mark `done` without evidence for every `eval.md` line.
- Never leave a worker running on a closed ticket: `task_cancel` for a delegate, or
  `t3_thread_interrupt` then `t3_thread_organize` with `archive`. The `t3 thread` CLI has no stop
  or archive command; use the app when no MCP tools are available.

Tests: `python3 skills/t3-router/tests/test_docs.py`.
