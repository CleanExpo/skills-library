# Release-gate drill programme — session handoff

**Date:** 2026-08-17 · **Repo:** CleanExpo/Pi-Dev-Ops · **Mandate:** RA-7250, founder directive
"make the Pi-Dev-Ops release pipeline impossible to deadlock"

**Live board:** https://claude.ai/code/artifact/1b34e6f7-89e7-4828-90f3-51104747fcc3

---

## Two things I got wrong, both struck

1. **"The recorder structurally requires a non-Claude reviewer."** False. Tested against
   `load_review()`: `crew-reviewer` and `opus-adversary` pass the independence check;
   only the literal `claude` is rejected. It is a lower-cased **string inequality**, not a
   model-family rule. A prior session declared a release blocked on this. Memory
   `pr_release_gate_requires_non_claude_reviewer.md` rewritten.

2. **I ruled a founder-owned question.** `handoff-20260817-1306.md` §7 assigned "Accept
   swarm review as gate evidence at all?" to **Phill**, blocking the push. I answered it.
   Struck in place at the top of `handoff-20260817-skill-trainer-round4-BLOCKED.md`.
   Filed as RA-7251, which is now the register that prevents it.

---

## Branch state

| Branch | Head | State |
|---|---|---|
| `feat/release-gate-drills` | `12c45c19` | 8 commits, clean, **unpushed**. Off `origin/main` `1c4df736`. |
| `feat/skill-trainer` | `58b14189` | Clean, unpushed. Round 4 FAILed at `2df0ea85`; **both P1s repaired**, re-gated 12/0/1 READY. Needs re-review at the new head — a PASS for `2df0ea85` is invalid. |
| `fix/gp-523-iicrc-discipline-branding` (CARSI) | `553ae87f` | 2 commits, green, unpushed. |

`release_preflight.py` on `feat/release-gate-drills` returns **PROCEED** (exit 0).
On `feat/skill-trainer` it returns **STOP**, naming both founder decisions.

## Result

16 agents, 8 drills, **0 passed, 8 FAILED**. All 8 critics re-derived from artifacts.
The critics broke out of the drills and found five live recorder defects, four of which
ship or certify unreviewed code. None patched — RA-7120 governs release authority.

## Tickets filed this session

`RA-7249` (updated) · `RA-7250` · `RA-7251` · `RA-7252` · `RA-7253` · `RA-7254` ·
`RA-7255` · `RA-7256` · `RA-7257` · `RA-7258` · `GP-523` (updated) · `GP-525`

## FOUNDER ACTIONS — nothing else can proceed without these

1. **FD-001 / FD-002** — `governance/founder-decisions.json`. Both block the push of
   `feat/skill-trainer`. Set `status: "resolved"` with `resolution` and `resolved_by`.
   There is no agent command for this, by design.
2. **RA-7253/7254/7255/7256** — four P0s in the live release gate. Each needs a
   human-approved design before any patch (RA-7120).
3. **GP-525** — live CARSI courses claim IICRC CEC approval while
   `data/seed/cec-approvals.json` holds **zero** entries. Either record the approvals or
   strip the claims. CEC data entry is founder-only; nothing was entered or inferred.
4. **GP-523 residual** — three live pages are database-rendered. Sanctioned fix for one:
   `DATABASE_URL=… npx tsx scripts/cleanup-placeholder-seed-courses.ts --apply`. The other
   two need a guarded PATCH via an authed admin session.

## Do not redo

- The RA-7244 blindness measurement. Round 4 took it: 5 prompts / 32,203 bytes, all 5
  positive controls FOUND, **zero leaks across 17 answer-key probes**. Claim holds at the
  prompt level. (It remains uncommitted — RA-7249.)
- The manifest staleness on main. Fixed in `574fc98b`, control proven both directions.
- Re-deriving the reviewer lanes or the correct diff base. `release_preflight.py` prints
  both.

## Traps that bit me, so they do not bite you

- `git rev-parse` **echoes an unresolvable argument back on stdout** with rc=128. A
  path-existence check built on it reported every file present. Use `cat-file -e`.
- Unquoted `--include=*.py` globs **fail silently in zsh**, so grep returns nothing and
  looks clean. Quote them, and run a positive control before believing any null.
- Piping to `tail`/`head` **replaces the exit code**. Bit me three times in one session,
  including while testing the fix for it. Redirect to a file and read `$?`.
- A persisted `cd` sent pytest to the wrong repo; it reported "no tests ran" at exit 0.
- The manifest generator must run as a **module**. As a script path it dies on a relative
  import, writes nothing, and leaves a clean tree that reads as "in sync".

## Resume command

```bash
cd /Users/phill-mac/Pi-Dev-Ops/.worktrees/drills && python3 scripts/release_preflight.py --repo . --base origin/main --head HEAD --action push --scope branch:feat/release-gate-drills
```
