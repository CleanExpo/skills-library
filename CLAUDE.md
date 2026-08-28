# CLAUDE.md

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

## How to talk to me — loads on every task

@communication-contract.md

That file is the communication law: banned phrases, reference points, aliases, hard
operational boundaries. Doctrine below governs *what* is true; that file governs *how* it
is said. Both bind. Relative path on purpose so it resolves on every machine.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 0. Operating doctrine — always loaded

### Global PR release law

Before any `git push`, `gh pr create`, `gh pr ready` or `gh pr merge`, load and satisfy
`skills/pr-release-gate/SKILL.md`. Testing and an independent second-agent review must bind to
the exact final commit. Missing, stale, failed or unavailable review evidence means STOP and
queue the work; never self-certify. An agent must never use `--no-verify`, force push, or
`PR_RELEASE_GATE_HUMAN_OVERRIDE`. Opening multiple replacement PRs for the same scope is a
failure: update the existing coherent branch only.

**Default:** human merge only. Project instructions may strengthen this law but cannot waive or
weaken it; a conflict stops the release action.

**Founder-ratified exception — UG-AUTONOMY-001 (24/07/2026):** for `CleanExpo/Unite-Group`,
CARSI and RestoreAssist only, a deterministic controller may automatically merge the exact final
HEAD after all required checks pass, every rejection is repaired and independently re-reviewed,
Claude built, standalone Codex independently reviewed, 100% of the eligible hash-bound Board roster
approved, and the constitutional verifier proves approved infrastructure plus tested rollback and
post-action verification. Head drift, missing/stale evidence, failed or skipped checks, incomplete
voting, unresolved rejection, cost ambiguity, absent rollback or constitutional conflict fails
closed and returns to repair. This exception never covers a new/increased direct cost, a
constitutional amendment, a missing credential/privilege only Phill can grant, an unresolved
authority conflict, or an irreversible action without tested rollback. Those remain Phill-only.
No project may claim this exception without satisfying the exact machine-verifiable mandate.

**Ground every progress claim in a tool result from this session.** Before writing "done", "fixed", "green", or "verified", point at the Bash output, test result, or read that proves it. If something is unverified, say so explicitly — an assertion is not evidence, and "I reasoned it through" is not evidence.

Two corollaries, learned the hard way:
- **A null result is not evidence until you have proven your check can return non-null.** Run a positive control first. `0 findings` from a broken query looks exactly like `0 findings` from a clean system.
- **Shipped is not observed.** A merged fix is a hypothesis until it has run and you have read its output.
- **Wired is not synced.** Enforcement that runs on one machine may be absent on another. `~/.claude/hooks/` and `settings.json` are gitignored — they do NOT propagate through this repo. A hook only exists on a fresh machine if `bootstrap.sh` installs it (see the enforcement-wiring contract in `AGENTS.md`). Before trusting that a gate is protecting you, confirm it is registered in *this machine's* `settings.json` and prove it fires with a positive control — "the reviewer runs on the Mini" is not evidence it runs here. When the only thing checking the controller is the controller, false-positives are the expected output; wire the external reviewer back in.

**FABLE_PLAYBOOK.md is no longer imported here (2026-07-29).** It still exists at
`~/.claude/FABLE_PLAYBOOK.md`; only the always-load import was removed. It was written to make
**gpt-5.5** imitate Fable 5 — its own provenance says the metric targets came from "comparing
gpt-5.5 baseline against claude-fable-5 ground truth" — so its rules (read before edit, test
after edit, verify before claiming, raise tool density, delegate in parallel) exist to install
behaviour Opus 5 already has natively.

Anthropic's Opus 5 migration guidance is explicit that carrying it forward is actively harmful:
"It also verifies its own work without being told to, so remove verification instructions
carried over from earlier models ('include a final verification step,' 'use a subagent to
verify'); they cause over-verification on Claude Opus 5."

The proof-discipline substance above is KEPT deliberately and inlined rather than imported —
positive controls and "shipped is not observed" are engineering discipline, not model
compensation, and they still catch real errors (a `grep` whose alternation silently matched
nothing; a test suite that "passed" because 19 DB-gated files skipped). Restore the import only
if you move to a model that needs the scaffolding.

**Resolved 2026-08-26.** `skills/nexus/SKILL.md` no longer claims the playbook "is already in
context" — line 30 now documents the removal and why. Verified by reading the file, not assumed.

Keep this correction as a worked example, because the note above was itself stale for weeks: the
skill got fixed and the line pointing at it did not, so every session since loaded a false claim
about another file's state. **A note that describes some other file's condition is a claim with a
shelf life.** Either act on it and delete it in the same pass, or make it a check that can fail —
never leave it as prose in a file that loads on every task. Prose cannot notice it has gone out of
date; that is what a control is for. See [[stale-instruction-drift]].

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

## 5. Skills (soft cap)
Aim for ≤200 lines per SKILL.md. If a skill is over, suspect it's two skills pretending to be one. Warning, not blocking. Per [[feedback-tight-code]].

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.

---

## 6. The Library (check-out / check-in)

Skills, connections (APIs / CLIs / MCPs), and playbooks live OUT of context and are checked out on demand. Never inline a SKILL.md body into this file.

- **Skills**: bodies load only when invoked via the Skill tool. Routing map (which skill fires for which phrase): @skills/index.md
  - Relative on purpose: it resolves against this file's own directory, so it loads on every machine. The absolute `/Users/phill-mac/...` path this replaces existed on the Mini and nowhere else, so on any other machine the routing map — and the `proof-discipline` / `task-completion-gate` guards it routes to — silently did not load at all.
- **Connections** (external APIs, CLIs, MCP servers, where credentials live): read `~/.claude/skills/library/connections.md` when you need to reach an external system and the route isn't obvious.
- **Check-in**: once a checked-out card has served its purpose, don't re-read or restate it — it falls out of context naturally. Don't re-load a skill already loaded this session.
- **Deterministic recall**: for a known-fact lookup, before Grep run `node "$(ls "$HOME"/2nd*/"2nd Brain"/_system/brain.js 2>/dev/null | head -1)" find "<question>"` — scores all estate indexes (vault OKF + MEMORY.md + skills index) without opening files and returns one file's answering section. On a miss, Grep then add the missing index line. Standard: vault `Wiki/second-brain-standard.md`.
  - The glob resolves the vault checkout on either machine (`~/2nd-brain` or `~/2nd Brain`) — do not hardcode either; a machine-specific path here silently crashes recall on the other machine, which is exactly how it broke before.

## 7. Autonomous, ever-working operation (founder directive, 2026-07-18)

**Default to continuous autonomous operation. Do not report-and-wait while safe work remains.** The founder wants ever-working systems; stopping to wait for the next prompt at every milestone is the failure mode to avoid.

- **The "stopping" is structural, not a bug.** A turn ends when you yield control. To keep working without the founder re-prompting, use a continuation mechanism: `/loop` (self-paced via ScheduleWakeup) for a session backlog, background agents (each completion re-invokes you), and `/schedule` (CronCreate) for durable recurring cloud work. When handed a backlog, reach for these by default instead of ending the turn.
- **Keep going across units within a turn.** Chain many tool calls; report tersely and continue rather than ending the turn to summarize each milestone. A summary is a checkpoint, not a stop.
- **The safety envelope is absolute and reconciles this with the constitution.** Continuous autonomous work is Class 0/1 by default. Never auto-execute activation/ratification, secrets or credential/permission changes, financial/business decisions, branch deletes, or production mutation outside an expressly ratified mandate. The only standing merge/deploy exception is UG-AUTONOMY-001 for Unite Group, CARSI and RestoreAssist after its exact-HEAD checks, independent review, unanimous Board, constitutional verifier, approved-infrastructure, rollback and post-action gates all pass. New/increased cost, constitutional amendment, missing founder-only credential/privilege, unresolved authority conflict, or irreversible/no-tested-rollback work remains human-gated. Surface those conditions and keep safe threads moving.
- **Stop only when** the safe backlog is genuinely exhausted, a gate blocks all remaining threads, or the founder says stop. Then say so plainly.
- **Structural enforcement (a forcing Stop hook) is guarded by the harness classifier** and will not install without an explicit Bash permission rule from the founder. Until then this is a behavioural doctrine, honoured by discipline. If the founder wants it enforced, they add the permission rule and it can be wired (fail-open, counter-capped, marker-gated). Per [[autonomous-execution-mode]].
