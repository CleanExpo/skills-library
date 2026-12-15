# skills-library

The estate's shared brain, checked out at `~/.claude` on every machine. It holds the
skills agents load, the hooks that gate what they may do, and the scripts that keep three
machines in step. It is a **private** repository.

This file orients a person or an agent arriving cold. `CLAUDE.md` says how to work;
`AGENTS.md` says what must be installed for the gates to actually run. Both bind.

---

## Layout

| Path | What lives there |
|---|---|
| `skills/` | Skills, one directory per skill, each with a `SKILL.md`. Loaded on demand — never inlined into `CLAUDE.md`. |
| `skills/index.md` | The always-loaded router: intent phrase → canonical skill. Its own header sets a 60-line budget; it is currently 101 lines, and every session pays for the overage. |
| `skills-library/` | Larger skills kept out of the model-visible listing to hold that listing inside its character budget. Read them directly; `bin/skill get <name>` prints one. |
| `hooks/` | PreToolUse / Stop hooks. **Gitignored on a fresh machine** — they exist only if `bootstrap.sh` installs them. |
| `scripts/` | The gate runner, the audits, the smoke test. |
| `agents/` | Named agent definitions (e.g. `boris.md`, the seat the engineering-requirements bench spawns). |
| `rules/`, `fence/` | Always-loaded rule fragments imported by `CLAUDE.md`. |
| `watchdog/`, `.github/` | Scheduled checks and CI. |
| `docs/session-handoffs/` | Session transcripts. **Never published** — in estate-sync's never-sync list and not allowlisted in `.gitignore`. |

## The one command that matters

```bash
bash scripts/handoff-loop.sh
```

That is the definition of done for a change here. It runs every suite, every audit, and
reports `READY` or `BLOCKED` with the failing gate named. `--quick` skips the slow suites;
the full run is what a release binds to.

Two things it will tell you that are easy to misread:

- **`SKIPPED` is not a pass.** Each skip prints its reason.
- **`PLATFORM-UNAVAILABLE` is not a pass either.** Some suites exercise POSIX-only or
  Windows-only primitives. A gate that could not run has not run.

```bash
python3 scripts/smoke.py              # cheaper: does everything the estate points at exist here?
python3 scripts/smoke.py --self-test  # prove that check can fail before trusting a clean result
```

`smoke.py` answers a question the suites do not. Tests run code; it checks **pointers** —
every gate line to its script, every router row to its skill, every bootstrap installer to
its file. Both times that class of defect appeared it was invisible to every test in the
repo.

## Working here

1. **Read before you edit.** Most files in `hooks/` and `skills-library/estate-sync/`
   carry long comments naming the incident each guard exists for, with a date. They are
   not decoration; deleting a line usually reopens something.
2. **Watch a control fail before you trust it.** A new test that has only ever been green
   has proven nothing. Break the thing it guards, see it go red, then fix it.
3. **A null result is not evidence until the check has returned non-null.** `0 findings`
   from a broken query looks exactly like a clean system.
4. **Match the surrounding style.** Comments here explain *why*, in prose, with the
   measurement that motivated them.

## Shipping

Pushing is gated. Before any `git push`, `gh pr create`, `gh pr ready` or `gh pr merge`,
load `skills/pr-release-gate/SKILL.md` and satisfy it. In outline:

1. Bring the branch current with `origin/main`.
2. Run the full gate on the exact commit.
3. Get an **independent review** from an agent that is not the one that wrote the change.
   The runner tries every credentialled lane and stops at the first valid SHA-bound report:
   ```bash
   python3 skills/pr-release-gate/scripts/independent_review.py \
     --brief <brief> --base <FULL sha> --head <FULL sha> --repo <path> --out <report.json> \
     --heavy-lock <the repo's heavy-lock file>
   ```
   It runs lint, type-check and the tests the change can affect before any lane, and refuses
   if one fails; `--skip-tests "<reason>"` records a skip instead of `--heavy-lock`.
   **Pass full 40-character SHAs.** The report is validated by exact string compare, so a
   short `--head` rejects a valid report — and the rejection used to be reported as a
   vendor outage.
   For a large diff, scope a pass with `--paths` and check `coverage` — the runner warns
   when it truncates, and a truncated pass is not coverage.
4. Fix every P0/P1, re-run, and re-review **against the new SHA**. A PASS binds the commit
   it read; a rebase invalidates it.
5. Issue the receipt, which re-runs the tests and binds them to the head:
   ```bash
   python3 skills/pr-release-gate/scripts/pr_release_gate.py issue \
     --primary-agent claude --review-report <abs path> --test '<cmd>' ...
   ```
6. Push, open a **draft** PR, and leave the merge to a human.

An agent must never use `--no-verify`, force-push, or the human-override variable.

**One vendor being down is not "review evidence unavailable."** Lanes run
`codex` → `gemini` → `openrouter`; only the runner exiting 2 having named a reason per
lane is a genuine stop. An HTTP lane has no shell and cannot execute a mutant, so say
which lane reviewed — a PASS from a lane that could not run your controls discharges less.

**Opening the PR needs a shell whose working directory is the repo.** The gate refuses
`--repo`, `env -C` and chained `cd`, so that last step is run by a human.

## Syncing

`estate-sync` propagates changes between machines on a 15-minute timer. It **will not**
publish an edit it was not given a receipt for, and it refuses a never-sync path outright.
To publish deliberately, name the files:

```bash
zsh skills-library/estate-sync/scripts/estate-sync.sh --receipt skills/a/SKILL.md agents/b.md
```

A receipt is path + sha256, one-shot, and expires — it authorises a *version*, not a
filename.

## Two things that will bite you

- **Wired is not synced.** `hooks/` and `settings.json` are gitignored; they do not
  propagate through this repo. A gate exists on a fresh machine only if `bootstrap.sh`
  installs it. Confirm it is registered in *this* machine's `settings.json` and prove it
  fires before trusting it.
- **The two implementations drift.** `estate-sync.sh` and `estate-sync.ps1` guard the same
  origin from different machines. A fix landing in one passes on the box that was fixed
  and publishes on the other. `t55` compares them; do not weaken it into naming individual
  keys.
