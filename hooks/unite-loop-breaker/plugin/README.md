# unite-loop-breaker

Stops an agent from spending another fortnight retrying the same blocked PR.

It does not try to fix your PRs. It makes *repetition impossible* and forces the one
thing that has been missing: a differential diagnosis, independently audited, before
the next attempt.

## What it does

| Moment | Behaviour |
|---|---|
| Session start | Injects the blockers that bind this session (the rule Stop uses): what's stuck, how many times it failed, how many days old, which theories are already dead |
| Before any `git` / `gh` command | Denies shell-substitution shapes the estate release gate already rejects (so the agent stops guessing) |
| Before a **3rd identical failed attempt** | Hard deny, with the failure history and a three-step way out |
| After each `git`/`gh`/build/test call | Fingerprints the outcome into a persistent ledger; success auto-clears the blocker |
| At 2nd failure | Warns in-context and writes an escalation card to disk |
| At turn end (`Stop`) | Refuses to end a turn that leaves a ≥2-failure blocker with no new hypothesis recorded |

The blocker is also **classified**, which is the part that matters most here. If the
error class is `branch-protection` or `ci-red`, the deny message says plainly: this is
a policy/CI condition, not a code defect — stop re-pushing. That single distinction is
usually what turns a two-week loop into a ten-minute fix.

Error classes: `gate-receipt`, `shell-substitution`, `branch-protection`, `ci-red`,
`merge-conflict`, `auth`, `no-upstream`, `pg-duplicate`, `test-fail`, `build-fail`.

## The way out (deliberately cheap)

A block always ships its own escape hatch. The agent unlocks exactly one more attempt by
logging a real theory:

```
python3 <plugin>/scripts/guard.py hypothesis "<theory> | <discriminating test>"
```

No hypothesis, no attempt. One hypothesis, one attempt. That converts "try again" into
"try something different", which is the entire fix.

## Install

Windows and macOS. `hooks/hooks.json` names `C:\Program Files\Python311\python.exe`; on a Mac the
installer writes the same file with `/usr/bin/python3` in that place and nothing else changed, after
checking that Python can compile both scripts. From a checkout of skills-library:

```
"C:\Program Files\Python311\python.exe" hooks/unite-loop-breaker/install/install-unite-loop-breaker.py
python3 hooks/unite-loop-breaker/install/install-unite-loop-breaker.py
```

The first line is Windows, the second a Mac. A Mac without the `unite-group` marketplace exits 3 and
changes nothing. On a Mac it is not yet confirmed whether the app runs the marketplace folder or its
cached copy under `~/.claude/plugins/cache`; the run says so, and
`claude plugin update unite-loop-breaker@unite-group` brings the cached copy up to date.

That writes nothing. It lists the files that would change in the local `unite-group` marketplace and
exits 3, or exits 0 when they are current. To make the change, run the same command with `--go-live`.

**`--go-live` changes the live guard at once.** The app runs a directory-source marketplace from that
folder itself, so sessions that are already open use the new scripts from their next hook. A changed
`hooks.json` waits for a new session. No `claude plugin` command is needed, and none holds the change
back. A person decides when. A file it replaces is backed up beside itself as `.bak-<date>-<time>`.
The run prints the steps that put the files back, also when a write fails part-way. It never writes
`~/.claude/plugins`, but that does not protect the live guard. Verify with `claude plugin list` (the
"Read from" line) and `/hooks`.

Exec form (no shell), no `jq`, stdlib only, Python 3.9 safe. It assumes nothing about `PATH`.

**It cannot become the next blocker.** Every path is wrapped: any internal error exits 0
silently. A guard bug degrades to no guard, never to a locked estate.

## Verify

```
python3 hooks/unite-loop-breaker/test_ledger_owner.py   # throwaway ledgers, touches no real state
python3 scripts/guard.py report
```

## Operating commands

```
guard.py report                 # what's stuck, how long, how many attempts
guard.py hypothesis "... | ..." # log a theory, unlock one attempt
guard.py resolve <repo-or-key>  # manually clear a blocker
```

Ledger: `~/.claude/plugins/data/unite-loop-breaker-unite-group/unite-loop-ledger.json`; the escalation
cards are in `blockers/` beside it. One process at a time changes it (`unite-loop-ledger.json.lock`).

---

## Prompt A — the one to paste in the Unite-Group terminal

Replaces the prompt you just sent. Same intent, but it forbids the failure mode instead
of asking nicely.

> The Unite-Group PRs have been blocked for two weeks. Treat every previous attempt as
> evidence, not as a starting point.
>
> 1. **Reconstruct the history first.** Read `~/.claude/state/unite-loop-ledger.json` and
> `~/.claude/state/blockers/`. If they are empty, rebuild the history from `gh pr list
> --state open`, `gh pr checks`, `gh pr view --json mergeStateStatus,statusCheckRollup`,
> and the reflog. Output a table: PR, days blocked, attempts, error class, what changed
> between attempts. If the answer to "what changed" is "nothing", say so.
> 2. **Classify before fixing.** For each PR decide: code defect, CI/check failure,
> branch-protection or policy condition, credential/permission problem, or local gate
> (release gate receipt, hooks). State which, and the single piece of evidence that
> proves it. A wrong classification here is what costs two weeks.
> 3. **Differential diagnosis.** Minimum three candidate causes per blocker, each with a
> cheap test that distinguishes it from the others. Run the cheapest discriminating test
> first.
> 4. **Second-model audit, mandatory.** Send the diagnosis and the raw failure output to
> the independent auditor model. Only a finding both models reach independently counts as
> established. Record disagreements verbatim.
> 5. **Fix, then prove it.** Build → smoke test → run the actual blocked command. Green
> CI is not proof; the PR moving state is proof.
> 6. **Make recurrence detectable.** Install `unite-loop-breaker` and confirm with
> `/hooks` that all five events are registered. Then add any *new* failure signature you
> hit today to the `CLASSES` list in `guard.py` so it is recognised instantly next time.
> 7. Report as: what was actually wrong, why two weeks of attempts missed it, what now
> catches it on attempt one.
>
> You may not run the same command twice. If you're about to, log a hypothesis instead.

## Prompt B — upgrade to function hooks

Function hooks (the TypeScript middleware layer) are behind a flag and their API ships
with the CLI, not the public docs. So don't hand-write it — have the built-in authoring
skill generate it against the live type definitions:

```
CLAUDE_CODE_ENABLE_FUNCTION_HOOKS=1 claude
/plugin-authoring
```

Then paste:

> Port the `unite-loop-breaker` plugin (at `~/.claude/plugins/unite-loop-breaker`) from
> shell hooks to function hooks, keeping the behaviour identical and adding four things
> the shell version cannot do:
>
> 1. **Persistent store** instead of my JSON file — the attempt ledger must survive
> restarts and be readable by every hook in the plugin.
> 2. **A status row** showing each open blocker: repo, error class, attempt count, days
> blocked. Red past 3 attempts. Dismissable, and it reappears on the next failure.
> 3. **Ask-the-user on the third attempt** rather than a silent deny: "PR #622 has failed
> 3× with branch-protection. Escalate to the auditor / override once / stop." Route the
> answer through the same ledger.
> 4. **Call the auditor model directly** from the hook when a blocker crosses three
> attempts — build the differential-diagnosis prompt from the ledger entry, and put the
> verdict in the panel instead of waiting for me to ask.
>
> Interview me before coding, and show me two prototypes of the status row first.
