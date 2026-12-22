---
name: estate-watch
description: Use when asked "which mains are red", "red mains", "key health", "which keys are dead", "what needs my decision" or "decision card", or to read or regenerate ~/session-handoffs/RED-MAINS.md, KEY-HEALTH.md or DECISIONS.md. Read-only daily watch over every CleanExpo repository's default branch, the secrets its scheduled workflows need, and the yes/no decisions waiting on Phill.
---

# estate-watch

Three read-only reports, regenerated every day at 06:30 by one launchd agent and readable by
any session or by Mission Control. It exists because Synthex checks sat red for months
unnoticed (Supabase Preview, Repo Controls Drift) and Pi-Dev-Ops ran 20 red scheduled checks
on dead or missing keys.

| Command | Writes | What it answers |
|---|---|---|
| `red-mains` | `~/session-handoffs/RED-MAINS.md` | Which default branches are red, since when, and whether a check really failed or never started because of the Actions budget |
| `key-health` | `~/session-handoffs/KEY-HEALTH.md` | Which secret names scheduled workflows need, which are missing or dead, and the state of local CLI logins |
| `decisions` | `~/session-handoffs/DECISIONS.md` | At most 7 plain yes/no questions for Phill, each with one recommendation, evidence and what happens on yes |
| `all` | all three | The daily run |

```bash
python3 skills/estate-watch/scripts/estate_watch.py all         # the daily run
python3 skills/estate-watch/scripts/estate_watch.py red-mains   # one report
```

Machine data sits in `~/session-handoffs/estate-watch/`: `red-mains.json`, `key-health.json`,
`linear-drafts.json`, `linear-ledger.json` and `decisions-seed.json`.

## How each report decides

**Red mains.** Repositories come from `gh api user/repos?affiliation=owner` (the public
`users/<name>/repos` listing omits private repositories). For each non-archived repository it
reads the default branch HEAD's check runs and commit statuses, plus the latest completed run
of every active workflow on that branch, so a weekly schedule that ran on an older commit is
still seen. A failing job whose annotation says the job was not started because of an
Actions budget is labelled "never started", not failed. Since-when walks a workflow's runs
back to its last success; for app checks and statuses it gallops back through up to 500
commits and says how many it sampled. Empty repositories and unreadable ones are listed
apart; neither is called green. Branches red for over 24 hours get one Linear ticket draft
per repository in `linear-drafts.json` (dedupe key `red-main:<owner/repo>`).

**Key health.** Secret names come from `secrets.X` references in scheduled workflows; present
names come from the repository and environment secrets endpoints, which return names only.
A listed secret is never "missing". A key is "dead" only when its workflow's failed-step log
shows an authentication failure (401, 403, bad credentials) and names the key or the key is
the workflow's only secret. Log text is scanned in memory and dropped; only the pattern name
and run id are kept. A missing key whose workflow is disabled, idle for 30 days or green
without it is marked "nobody" rather than sent to Phill. CLI probes (`gh api rate_limit`,
`vercel whoami`, `op account list`, `codex login status`, `claude auth status`) keep only a
derived state; the Supabase CLI is not probed because the supabase-write-gate hook refuses it.

**Decisions.** Seeded items live in `decisions-seed.json`; each carries a `resolve` rule
(`pr_closed`, `check_green`, `no_budget_blocks`, `keys_ok`, `expires`) and drops off by itself
when the evidence shows it answered. Green, mergeable, non-draft CleanExpo PRs and
Phill-owned dead keys are added. Queue `STATUS.md` and handoff "Waiting on Phill" lines that
no seed already covers are counted below the card with the file to open; their words are not copied.

**What a report may contain.** Names GitHub already shows to anyone who can read the repository
(repository, branch, check, workflow and secret names, PR titles), our own seed file, dates,
counts, links built from a repository name and an id, and a fixed list of failure reasons. Links found in a
reply, environment names, command errors, log lines, and handoff or queue
text are never copied, so a secret of any shape in them cannot reach a report. Named limit: a
secret that someone typed into a PR title or check name is already public to that audience;
`redact()` masks the known shapes there, and cannot promise more.

## Linear tickets

The 06:30 job cannot call the Linear MCP, so it only writes drafts. A session with Linear
access turns new drafts into tickets: search for the dedupe key first, update the existing
ticket if found, else create one with the key in its body, then record
`{"red-main:<repo>": "<ticket id>"}` in `linear-ledger.json`. The report shows the ticket id
from the ledger, or "draft only".

## Mission Control hook point (not wired yet)

Neither Mission Control reader can pick these files up through configuration today (read
18/12/2026):

- The ops board (`ops_board.py` in the `ops-board` folder on the Mini Mini 2T SSD) reads two
  hardcoded files from the SSD's own `session-handoffs` folder: `needs_you()` reads
  `NEEDS-PHILL.md` and `tasks()` reads `TASKS.json`; `render()` calls both. It never reads the
  home `session-handoffs` folder these reports are written to. Wiring is a code change: add
  a reader for the three files beside `needs_you()` and call it in `render()`. It is not a
  git checkout, so back the file up first.
- The `mission-control` plugin's `fleet_status` reads only the server's mesh fleet API and
  no files; showing these reports there needs a server route.

Until one of those lands, read the three files directly.

## Install and test

- `python3 install/install_estate_watch.py` copies the script to a live folder outside the repository (named in its docstring) and
  writes `~/Library/LaunchAgents/com.unite.estate-watch.plist` (06:30 daily plus RunAtLoad,
  log `~/session-handoffs/queue/log/estate-watch.log`), keeping `.bak-estate-watch-<ts>`
  copies of replaced bytes, then reloads the agent. `--no-load` writes only.
- `python3 tests/test_estate_watch.py` runs offline; every command is stubbed.
  `python3 tests/positive_control.py` re-introduces each known defect, one at a time, and
  fails unless the suite catches every one.

Sources and their read dates are in [references/sources.md](references/sources.md).
Related: `github-actions-quota-guard` (why private-repo jobs do not start),
`system-state` (session-start PR snapshot), `control-readout` (reading a red you did not write).
