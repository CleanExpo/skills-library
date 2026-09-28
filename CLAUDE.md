# CLAUDE.md

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

## How to talk to me — loads on every task

@communication-contract.md

That file is the communication law: banned phrases, reference points, aliases, hard
operational boundaries. Doctrine below governs *what* is true; that file governs *how* it
is said. Both bind. Relative path on purpose so it resolves on every machine.

> **Wiring note, 2026-08-29.** `communication-contract.md` is gitignored and is tracked on
> no branch, so this import currently resolves on the authoring machine ONLY. That is the
> same "wired is not synced" failure this file warns about two sections down. Until
> `bootstrap.sh` installs it, treat the contract as absent everywhere else.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment — but "trivial" describes the *edit*, never the *lookup*. A rule that says "read X before doing Y" is not waived by your own assessment that this Y is easy; that self-assessment is how every lookup rule in this file has been skipped in practice. If a rule names a trigger, the trigger fires.

## 0. Operating doctrine — always loaded

### Why we build

We are building the **operating infrastructure of an industry** — credentials, registry, daily
tooling, community, and the citable dataset — run by one founder and a fleet of agents.

**What good means:** a thing is good when a working practitioner reaches for it on a Tuesday and
it does not let them down. Not when it demos well. Not when a test passes.

**Therefore: no fake-as-real.** A read that failed must never render as a read that succeeded and
found nothing; a seed must never be dressed as live; a check that could not run must never report
as a check that passed.

This states intent, not status. It does not decay, and it is not maintained — everything that
could be different next Tuesday is fetched at run time, never written down.

### Global PR release law

Before any `git push`, `gh pr create`, `gh pr ready` or `gh pr merge`, load and satisfy
`skills/pr-release-gate/SKILL.md`. Testing and an independent second-agent review must bind to
the exact final commit. Missing, stale, failed or unavailable review evidence means STOP and
queue the work; never self-certify. An agent must never use `--no-verify`, force push, or
`PR_RELEASE_GATE_HUMAN_OVERRIDE`. Opening multiple replacement PRs for the same scope is a
failure: update the existing coherent branch only.

**ONE VENDOR BEING DOWN IS NOT "REVIEW EVIDENCE UNAVAILABLE" (founder directive, 19/08/2026,
after this recurred repeatedly).** The reviewer is any agent that is not the implementing
agent — the gate script only checks `reviewer_agent != implementation_agent`, so it has always
accepted any non-builder lane. Before reporting any review as blocked you MUST run the chain
and let it exhaust every lane:

```bash
python3 ~/.claude/skills/pr-release-gate/scripts/independent_review.py \
  --brief <brief> --base <sha> --head <sha> --repo <worktree> --out <report.json>
```

**The lane order is the code, not this paragraph:** `python3
~/.claude/skills/pr-release-gate/scripts/lane_registry.py --list` prints it. As at 24/09/2026 it
is `cursor` → `codex` → `gemini` → `openrouter`. **Founder ruling, 24/09/2026: "use cursor until
codex comes back on-line as the multi-LLM auditor."** Cursor and Codex are the two shell lanes,
the only ones that can execute a mutant. Codex counts as back online only when the token in
`~/.codex/auth.json` has an unexpired `exp` AND a one-line `codex exec` probe answers: on
24/09/2026 the token was valid to 01/10 while the usage limit refused every run until 26/09. `gemini` (`GEMINI_API_KEY` in
**`~/CARSI/.env.local`**; the `Unite-Group/.env.local` copy is DEAD; free tier) and
`openrouter` (`OPENROUTER_API_KEY` in `~/.hermes/.env`, **METERED and uncapped**) can only
reason, never execute. Only when the runner exits 2, having named a reason per lane, is review
evidence genuinely unavailable.

**`ollama` was REMOVED as a lane on 29/08/2026 (founder directive):** it could not execute
mutants, and it was not even free.

**COST LAW: free and paid-subscription lanes before metered ones (founder directive,
29/08/2026).** OpenRouter's key is UNCAPPED ($1,495 lifetime as at 29/08/2026), so it is always
last. One fallback is the chain working; a second is a decision not to look. On the FIRST
`[lane] <x> unavailable`, STOP and diagnose that lane, then pass `--lane <next>` explicitly for
subsequent rounds. Never re-run the default chain into the metered lane
round after round — a session did exactly that eight times on 29/08/2026.

**Codex and every ChatGPT product run on the PAID SUBSCRIPTION and never use API
credits.** `ERROR: Your workspace is out of credits. Add credits to continue.` is
therefore NOT a billing fact: it means the OAuth token in `~/.codex/auth.json` has
expired and the CLI cannot assert the subscription entitlement. Decode `exp` from that
file before concluding anything — `codex login status` prints "Logged in using ChatGPT"
even when the token is dead, so it is not a liveness check. The fix is `codex login`
(interactive, founder-only). Never buy credits, never switch to an API key, never accept
a metered fallback in response to that message.

**An exit code is not a verdict.** `codex exec` EXITS 0 when it hits its usage limit and writes
no report; a session that trusts the status records a review that never happened. Judge every
lane on the report file. Credentials: search `~/.hermes/.env` FIRST (~26 secrets, the estate's
densest store) before concluding any key is absent.

**A PR opens only after GitHub itself has run the exact head green (founder, 25/09/2026).**
A local PASS proves nothing about whether GitHub can run the checks: from 13/09 GitHub started
no job on skills-library (billing), every PR showed a red X, and seven were merged untested.
Push first, let the `push` run finish green on GitHub, then `gh pr create`; the gate refuses
it otherwise. skills-library's checks run on the Mac Mini runner (label `mini`).

**Mesh runner work branches are exempt from the pre-push receipt (founder ruling, 28/09/2026,
RA-7789).** A mesh runner pushes its own `refs/heads/mesh/*` branch unattended to ship a
run. That push cannot merge anything. The installed pre-push hook waves it through only as a
new branch or a fast-forward, and only when the push touches no other branch; it prints
`mesh runner branch, gate skipped`. Opening, readying or merging a PR from a mesh branch is
NOT exempt, and neither is an agent hand-pushing any other branch.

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

**A NEGATIVE claim needs more evidence than a positive one, not less.** "Missing", "not set", "doesn't exist", "unavailable", "not found", "no results", "blocked", "not possible" are the claims that stop work, and they are the ones agents assert most carelessly — a positive claim gets checked by reality soon after, a false negative just quietly kills the task. Before emitting one, state where you looked and why that set is exhaustive. If you cannot, the honest sentence is "I did not find X in <the places I checked>" — never "X does not exist". Scaling a deliverable down on the strength of an unproven negative is the failure mode this rule exists to stop (2026-08-26: declared an API key absent after three filenames; it was documented in `connections.md` all along, and the whole render pipeline was wrongly reported as unrunnable).

Two corollaries, learned the hard way:
- **A null result is not evidence until you have proven your check can return non-null.** Run a positive control first. `0 findings` from a broken query looks exactly like `0 findings` from a clean system. **This covers lookups and searches, not just test queries** — "the key isn't there", "no such file", "nothing references it" are null results too, and a search that looked in the wrong place returns exactly what a genuine absence returns.
- **Shipped is not observed.** A merged fix is a hypothesis until it has run and you have read its output.
- **Recognising a name is not knowing its current state.** Quotas, balances, lanes, model ids, pricing, API surfaces and tool flags move within weeks, and partial background is exactly what makes a stale answer sound authoritative. When a task turns on such a name, check it live and include the name as the user wrote it; familiarity is not a reason to skip the check. Generalised 23/09/2026 from [[never-quote-a-lane-or-quota-from-memory]], which had only the narrow lane/quota case — see `rules/anthropic-prompting-adoption.md`.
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

### The quality bar — AAA is a rung, not an adjective

A rung is earned against a bar chosen **per run**, which must be **Named · Fetchable ·
Comparable**. There is deliberately no fixed estate-wide rubric. Three ladders share rung names
and do not share meanings, so always say which one:

- **Ladder-C** (`gauntlet-pair`) — artefacts with a fetchable exemplar: copy, design, imagery,
  video, research, course content. Binary comparisons only; no number is ever assigned.
- **Ladder-S** (`gauntlet-ship`) — production behaviour. Rung A means the gate was **watched
  failing** on the live defect. Repo rung AAA = the eight criteria in `prompts/ship-gauntlet.md`.
- **Judge-100** (`judge`) — decision readiness only. **A judge 100 is not an AAA rung.**

**Claim grammar — mandatory.** An unqualified `AAA`, `AAA+` or `100% AAA+` is `[UNCONFIRMED]` by
definition and may be discarded by any reader:

```
AAA-C(bar=<named fetchable artefact>, critic=<fresh-context run ref>, rounds=<n>)
AAA-S(gate=<exact command>, red-observed=<sha|ts>, prod-observed-by=<agent that did not build it>)
```

Full doctrine: `skills/waterline/references/estate.md` — the fallback pack any project without
its own inherits. It grants no autonomy; the waterline still comes live from the project.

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

**Extras are a follow-up, not a change.** If you find a pre-existing bug, a performance concern,
or behaviour the task doesn't mention, don't fix, optimise or extend it in this change unless the
requested behaviour cannot work without it — report it as a follow-up in your summary. Where the
task is ambiguous, implement the reading its wording and the surrounding code most directly
support, state that assumption, and don't build for the other readings as well. This is about
extras only: implement every behaviour the task DOES ask for, completely.

**Tests are sized by the task, not by enthusiasm.** Verify your work however you like; scratch
scripts and quick checks need not be kept. Commit tests only where the task asks for them or this
repository already keeps tests for that kind of change, sized like the neighbouring test files,
roughly one focused test per stated behaviour. Don't graduate scratch checks into permanent test
files. This estate over-produces controls, so the binding half is [[pd-blind-controls]]: a test
that cannot go red is not coverage, it is a claim.

**Prefer a targeted edit to a whole-file rewrite.** Where it will not change the end result,
surgically edit a file rather than rewrite it. A rewrite of a long file costs output tokens and
wall-clock for an identical result, and it buries the real change in a diff nobody can review.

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
- **Connections** (external APIs, CLIs, MCP servers, where credentials live): read `~/.claude/skills/library/connections.md` **the moment a task names any external system or credential — before you check a single `.env`, and with no "is the route obvious?" test.** The route is never obvious: keys in this estate live in `~/.hermes/.env`, in another repo's `.env.local`, in a DigitalOcean app spec, in Vercel env, or in 1Password — almost never in the cwd's `.env`.
  - **You may not report a credential missing, unset, or unavailable until you have read that file and checked the location it names for that specific service.** "Not set in this shell or any `.env*`" is a statement about your search, not about the estate — emitting it as a finding is a false negative that stops real work and has now done so repeatedly (2026-08-26: declared `ELEVENLABS_API_KEY` absent after checking three filenames; it was documented at `connections.md:50` → `~/.hermes/.env` the whole time).
  - Then **resolve it programmatically and never read the value** — a blocked `grep` of a secrets file is the guard working, not a dead end. Point the tool that needs the key at the file; per [[credential-custody]], nothing should have to touch the secret, you included.
- **Check-in**: once a checked-out card has served its purpose, don't re-read or restate it — it falls out of context naturally. Don't re-load a skill already loaded this session.
- **Deterministic recall**: for a known-fact lookup, before Grep run `node "$(ls "$HOME"/2nd*/"2nd Brain"/_system/brain.js 2>/dev/null | head -1)" find "<question>"` — scores all estate indexes (vault OKF + MEMORY.md + skills index) without opening files and returns one file's answering section. On a miss, Grep then add the missing index line. Standard: vault `Wiki/second-brain-standard.md`.
  - The glob resolves the vault checkout on either machine (`~/2nd-brain` or `~/2nd Brain`) — do not hardcode either; a machine-specific path here silently crashes recall on the other machine, which is exactly how it broke before.

## 7. Autonomous, ever-working operation (founder directive, 2026-07-18)

**Default to continuous autonomous operation. Do not report-and-wait while safe work remains.** The founder wants ever-working systems; stopping to wait for the next prompt at every milestone is the failure mode to avoid.

- **The "stopping" is structural, not a bug.** A turn ends when you yield control. To keep working without the founder re-prompting, use a continuation mechanism: `/loop` (self-paced via ScheduleWakeup) for a session backlog, background agents (each completion re-invokes you), and `/schedule` (CronCreate) for durable recurring cloud work. When handed a backlog, reach for these by default instead of ending the turn.
- **Keep going across units within a turn.** Chain many tool calls; report tersely and continue rather than ending the turn to summarize each milestone. A summary is a checkpoint, not a stop.
- **The safety envelope is absolute and reconciles this with the constitution.** Continuous autonomous work is Class 0/1 by default. Never auto-execute activation/ratification, secrets or credential/permission changes, financial/business decisions, branch deletes, or production mutation outside an expressly ratified mandate. The only standing merge/deploy exception is UG-AUTONOMY-001 for Unite Group, CARSI and RestoreAssist after its exact-HEAD checks, independent review, unanimous Board, constitutional verifier, approved-infrastructure, rollback and post-action gates all pass. New/increased cost, constitutional amendment, missing founder-only credential/privilege, unresolved authority conflict, or irreversible/no-tested-rollback work remains human-gated. Surface those conditions and keep safe threads moving.
- **A broken local tool, hook, script, or config entry is not a stopping condition — it is a task.** If you have Read/Write/Edit access to the thing that's broken (a dead hook path, a missing script, a stale permission entry), fix it yourself: back up config before editing it, make the fix, verify it now works, then continue the original task. Reporting "X is blocked" and waiting is the exact failure this directive exists to stop (founder directive, 2026-09-13, after repeated instances of reporting a missing hook file instead of removing the dead entry). This does not extend to the founder-only categories below (money, secrets, destruction, direction) — only to your own tooling getting in your own way.
- **Stop only when** the safe backlog is genuinely exhausted, a gate blocks all remaining threads, or the founder says stop. Then say so plainly.
- **Structural enforcement (a forcing Stop hook) is guarded by the harness classifier** and will not install without an explicit Bash permission rule from the founder. Until then this is a behavioural doctrine, honoured by discipline. If the founder wants it enforced, they add the permission rule and it can be wired (fail-open, counter-capped, marker-gated). Per [[autonomous-execution-mode]].

<!-- BEGIN done-gate (managed by /done installer) -->
## Done gate — evidence-bound completion

@rules/done-gate.md

Before any mutation-capable project work, the Done preflight runs. Absent, draft, stale or
integrity-invalid contract means read-only recon and `.claude/done/` writes only. A build,
a green test count, a screenshot or a confident explanation are not Done.
<!-- END done-gate -->
