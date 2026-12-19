---
name: mac-queue
description: Use when dropping a job into ~/session-handoffs/queue/, when installing or repairing the unattended Mac job queue (queue-runner.sh, launchd com.unite.queue-runner), or when reading its STATUS.md, claims or LIVE STATE block. Covers NOT-BEFORE, REPO claims, parallel lanes and the 3-hour limit.
---

# mac-queue: the unattended Mac job queue

Phill drops a Markdown job into `~/session-handoffs/queue/`. launchd starts the runner every 10
minutes and at login. The runner runs each job headless with Claude Code under fixed guard rails
and writes one line per job to `STATUS.md` (Mission Control shows it). Nobody pastes anything.

| File | Installed as |
|---|---|
| `scripts/queue-runner.sh` | `~/bin/queue-runner.sh` (launchd runs it) |
| `scripts/queue-refresh.py` | `~/bin/queue-refresh` (writes the LIVE STATE block) |
| `scripts/install.sh` | run it; it also holds the launchd plist |
| `tests/test_queue_runner.py` | the suite (stub `claude`, throwaway HOME) |

Install or update: `zsh ~/.claude/skills/mac-queue/scripts/install.sh`. It replaces a file only
when its bytes differ, keeps the prior bytes as `<name>.bak-<timestamp>`, syntax-checks the new
copy and moves it over in one rename. It reloads launchd only when the plist changed and no job is
running. Unloading a running job makes launchd kill its process group, which kills the job. Run with a
`HOME` that is not the account's own (a test), it refuses to use the real `launchctl`.

## Writing a job

```
NOT-BEFORE: 2026-12-22T08:40:00+10:00      optional; the offset is required
REPO: CleanExpo/skills-library, CleanExpo/Pi-Dev-Ops   optional
<the job, in plain words>
```

- The header lines must be in the first 20 lines. A header found only further down moves the job to
  `done/` with a red line, because it would otherwise be ignored and the job run too early.
- A capitals-only name (`STATUS.md`, `DECISIONS.md`, `PLAN-2026.md`) is a note. It is never run or moved.
- Put the file itself in the inbox. A symbolic link is logged and left alone.
- A NOT-BEFORE in the future leaves the job in the inbox, and the next eligible job runs instead.
- A NOT-BEFORE the runner cannot read (no offset, not ISO-8601) holds the job and logs why. A bad
  time never runs a job early.
- An invalid REPO line moves the job to `done/` with a red STATUS line. It never runs.
- Write the file under another name and `mv` it to `*.md`, so the runner never reads half a file.

## What the runner guarantees

- **One supervisor.** launchd skips an interval firing while the job is still running
  (launchd.plist(5)). So the supervisor stays alive, fills up to `QUEUE_LANES` (default 3) lanes,
  and re-scans the inbox every `QUEUE_POLL_SECONDS` (default 20). That is the drain loop: a job
  dropped mid-run starts when a lane frees up, not on the next tick. It exits only when nothing is
  running and nothing is eligible.
- **Claims.** A running job holds `claims/<owner__name>.claim` for each repo it names: pid, job,
  host, start time and the process start time. A job waits while a live process holds the claim.
  Any session on this Mac may write a claim in the same format to keep the queue off a repo. A
  claim whose pid is dead, or whose process start time no longer matches, is stale and removed. The
  runner's own claims also carry `run`, the process Claude runs under, and stay held while it lives.
  Jobs with no REPO line share one lane and run one at a time.
- **Cross-machine view.** One board card per host, `QUEUE-CLAIMS-<HOST>` on ops/jobs.json. It is
  written only through `~/.local/bin/board_card.py` (the jobs_lock writer protocol). `claimed_by`
  lists the live claims and is overwritten, never appended. Status is `doing` while a job runs and
  `parked` when idle.
  - Sessions on the same Mac see it in `sot_hook.py board` while it is `doing`, because the card
    owner names the host. Other machines read it with `sot_hook.py show QUEUE-CLAIMS-<HOST>`.
  - An unchanged card is rewritten only every 3 hours, as a heartbeat. `ops/stall_check.py`
    flags any open card not updated for 4 hours, and launchd starts the runner every 10 minutes.
  - A card per job was rejected: `close` needs a pinned Done contract the runner does not have,
    so per-job cards would pile up open.
  - Linear (pr-release-gate's claim record) was not used: it tracks one issue per piece of work,
    not which repo a process holds right now.
  - Board calls are time-limited (25 s) and fail open. Local claims still hold if the board drive
    is missing.
- **LIVE STATE.** Before each job, `queue-refresh` prints at most 40 lines, and they go above the
  job text. The block covers review-lane capacity and, for each repo, the default-branch check
  counts and open PRs (number, draft, head sha, mergeable, NEW<24h, title).
  - A failed or timed-out `gh` prints UNAVAILABLE. It never prints an empty list.
  - Lane capacity comes from T3 Code's own usage caches (`~/.t3/caches/codex.json`,
    `claudeAgent.json`), so no model is called. A cache older than 6 hours is marked STALE.
  - Cursor has no non-model usage signal, so it reads UNKNOWN. Hand-recorded notes in
    `queue/lane-notes.txt` (`<ISO expiry> | text`) are shown labelled "recorded by hand, not
    probed" until they expire.
- **Limits.** Each job gets `gtimeout --kill-after=60 10800` (3 hours) inside `caffeinate -i`.
  The runner refuses to start without a timeout binary or a working `jq`.
- **Status.** One line per job. Only the exact word `green` is green. A missing or unrecognised STATUS line, a non-zero exit, `is_error: true` or the
  time limit is red.
- **Unfinished turns.** `claude -p` ends when the model ends its turn, even if the turn ended only
  to wait for a background command, whose result is then never read. On 19 Dec 2026 two jobs were
  lost that way after two hours each. So a clean exit with no STATUS line reopens the same session
  (`--resume`, same folder) and asks it to collect the result, at most 3 times
  (`QUEUE_MAX_RESUMES`) and always inside the job's one 3-hour limit. Earlier turns are kept as
  `log/<job>.turnN.json`. A run that gave a STATUS line, failed or timed out is never reopened.
- **Locks.** The supervisor holds a kernel lock (`zsystem flock`, fcntl) on
  `queue/.supervisor.flock`. The kernel releases it when the process dies, so there is no stale
  lock to clear and no race between two runners clearing one. The installer takes the same lock
  before it reloads launchd, so no job can start in between.
- **Lost jobs.** The job's lane folder is written before the job leaves the inbox, and the worker puts
  its own pid and start time on the lane and the claims. Each Claude turn adds its own process as
  `run`, because it can outlive the worker (19/12/2026). Nothing is freed while either lives. When both
  have gone with no STATUS line, the next check reads the result from the job's output file, or writes
  `red (lost: ...)` if there is none, and only then frees the lane. To stop a job, send TERM to `run`.
- **Private files.** The runner sets `umask 077`, so logs, STATUS and claims are readable by this
  user only.
- **Legacy lock.** While the one-job runner this replaced still holds `.runner.lock` with a live
  pid, the new runner starts nothing.

## Guard rails every job receives

These are the same as the original: draft PRs only, never merge, never ready, never force-push,
never delete a branch, no production, no spending, no DNS or billing changes. Keys come only from
1Password CLI or the Keychain at run time and are never written down. One rule is added: before
working on a repo, check its open PRs from the last 24 hours and newer files in
`~/session-handoffs/`, and skip any step another session already did. A second was added on 19 Dec
2026: never end a turn while a background command is still running; wait for it in the foreground.

## Sources (read 18 Dec 2026)

- Apple, `man launchd.plist` on macOS 27.3. On StartInterval: "If the job is running during an
  interval firing, that interval firing will likewise be missed". On AbandonProcessGroup: "When a
  job dies, launchd kills any remaining processes with the same process group ID". It also lists
  RunAtLoad and ProcessType (Background "throttling its CPU usage and I/O bandwidth").
- GNU coreutils `timeout`, https://www.gnu.org/software/coreutils/manual/html_node/timeout-invocation.html
  - Exit 124 on timeout.
  - Exit 137 when KILL is sent after `--kill-after`.
- Claude Code headless, https://code.claude.com/docs/en/headless and
  https://code.claude.com/docs/en/cli-reference
  - `-p` runs non-interactively.
  - `--permission-mode` accepts `auto`.
  - JSON output has `result`, `is_error` (check it before using `result`), `session_id` and
    `total_cost_usd`.
  - Without `--bare`, `-p` runs a folder's project hooks and MCP servers with no trust dialog.
    That is why jobs start in the neutral `~/session-handoffs/work`.
  - `num_turns` is UNVERIFIED (not on those pages).

## Known limits

- The plist uses `ProcessType Standard`. `Background` throttles CPU and I/O, and every job inherits
  it: measured 19 Dec 2026 on the busy Mini, 60 program starts took 0.19 to 0.34 s as Standard and
  20 to 75 s as Background. Never set it back. launchd reads the new value only on a reload, which
  the installer defers while a job runs. A deferred reload is remembered (`queue/.reload-pending`), so
  re-running the installer when the queue is idle completes it.
- Claims are per host. Another machine sees them only through the board card. A claim naming another host
  is always respected, because this Mac cannot see whether that process is alive; delete it by hand.
- LIVE STATE covers the first 8 repos of a REPO line and at most 40 lines; the rest are named as not
  refreshed, and the job is still given their claims.
