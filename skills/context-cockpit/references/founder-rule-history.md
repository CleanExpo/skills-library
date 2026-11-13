# Founder rule history

Why some always-loaded rules exist. The rules themselves stay in `CLAUDE.md` and
`rules/*.md`; the incidents behind them live here so they are not loaded into every
session. Text is moved verbatim from the files named in each heading.

## Repeated finding means fix the design (CLAUDE.md, 04/11/2026)

Why: the vendor-routing register, 02-04/11/2026. Nine Codex rounds, about 50 findings, but only about four kinds. Each instance was patched alone: the guard grew to 1089 lines, the selftest to 111 cases, the mutation check passed 2 hours, and its timeout kill left a broken guard in the real file.

## Video delivery gate (rules/video-delivery-gate.md, 09/11/2026)

## Why

On 09/11/2026 Toby (CCW) replied to week 1: "Is there supposed to be any sound?"
Every file had a levelled sound track, and every check passed, because the checks
asked "is there a track?" and not "will the client hear it?". Six of the ten
files carried 96 kHz sound, which Windows plays as silence (Microsoft: "Sampling
rates above 48 kHz are not supported",
learn.microsoft.com/en-us/windows/win32/medfound/aac-decoder). The video gate
checked size and duration only. This is the recurring "no sound" fault.

## Context ceiling enforcement hook (rules/context-ceiling.md)

**Do not rebuild the enforcement hook.** It was built, audited twice, and abandoned as
structurally unwinnable: the hard line clears when a handoff file exists, but the constrained
agent must keep `Write` to produce that handoff — so it can always unlock itself. `git` must
stay permitted to commit work, and `git -c alias.x='!…'` makes it an arbitrary-command
carrier. Enforcement has to sit outside the agent's write scope (the runner that starts
sessions), not in a PreToolUse hook. The measurement half survives and is what `--report` uses.
