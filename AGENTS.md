# The Library — cross-agent consumption guide

This repo is the canonical Library for all Unite Group machines and agents: skills, an intent router, and a connections registry. Everything is plain Markdown — any model can read it. Nothing here is loaded wholesale; cards are checked out on demand.

## What lives where

- `skills/index.md` — on-demand intent router (concise descriptions): intent → canonical skill.
- `skills/README.md` — full catalog, grouped by domain. Read on demand.
- `skills/library/connections.md` — external systems registry: APIs, CLIs, MCP servers, where credentials live (never the credentials themselves). Read on demand.
- `skills/<name>/SKILL.md` — one skill per dir, frontmatter (`name`, `description`) + body.
- `skills/CLAUDE.md` — catalog hygiene rules (3-place rule, lifecycle buckets).

## How each surface consumes it

| Surface | How |
|---|---|
| Claude Code (any machine) | Clone as `~/.claude` (fresh machine) or `git -C ~/.claude pull`. Skills auto-register from `skills/`. |
| Codex / Cursor / other CLI agents | You are reading the entry point now. Route via `skills/index.md`, then read the matching `SKILL.md` before acting. Do not load more than the one skill you need. |
| Cloud routines (CCR / scheduled agents) | Clone at startup: `git clone https://$GITHUB_TOKEN@github.com/CleanExpo/skills-library.git ~/.claude-library`, then read `skills/index.md`. Same pattern as composio-cloud-routine. |
| Hermes / custom agents | Point the system prompt at the cloned repo path; read the relevant route from `skills/index.md` on demand, then fetch its SKILL.md body. |
| Any other model | It's Markdown. Read `skills/index.md` first; follow links. |

## Measurement-led work

Use this method for substantive investigations and improvements in any project, including new work that aims to change or investigate an outcome. Scale it to the size and risk of the task. Lookups and small, clear edits are exempt. All existing project triggers, safeguards and checks still apply. Complete steps 1 to 5 before freezing scope.

1. **Outcome and metric.** Name the user or business result that should change and the metric that best shows it. Label any proxy and state what it leaves unproven.
2. **Baseline.** Measure the current state before changing it. For new work, measure how the need is met today. Record the source, revision, time window, sample and conditions. If measurement is impossible, write UNKNOWN and give the reason. Label every estimate.
3. **Breakdown and actual use.** Split the total by each material contributor and show any unexplained remainder. Check what people and systems actually use. Treat missing usage data as UNKNOWN.
4. **Hypotheses.** List plausible causes and the evidence that would disprove each one. Consider bigger changes, simpler changes, removal and leaving things as they are.
5. **Success criteria.** Before seeing any results, set the smallest change that would matter to the user or business, the correctness checks that must pass and the measures that must not get worse. Record any later change to these criteria with its reason.
6. **Evidence collection.** Start with existing data. If more is needed, collect the least that can settle the question, with a set limit, an end point and a way to undo it. Leave out secrets and unneeded content. Use personal data only where it is essential and already authorised, and keep it out of reports.
7. **Comparison.** Test before and after in isolation, on representative cases and under the same conditions. Change one thing at a time where practical. Repeat noisy measurements and report the spread. Check correctness alongside impact, and treat a faster or cheaper wrong result as a failure.
8. **Report.** Judge the result against the success criteria. Give before and after values with units, the absolute change, and the percentage change where the baseline makes it meaningful. State limitations, side effects and remaining gates. Limit each claim to the environment and metric measured. Mark an improvement UNPROVEN if its baseline, comparison or correctness evidence is missing. Production gains and user or business outcomes need their own evidence.
9. **History.** Keep the original baseline, criteria, failed attempts, rejected hypotheses and result in the project's existing durable task or evidence record. Add corrections as new entries with a date and reason. Keep secrets and personal details out of this record. If any get in, remove them through the approved process and note that a redaction was made.

For failures, repeated refusals, stalled work or uncertain external results, follow the reliability rule named in the root `CLAUDE.md` and its attempt limits. If that rule is unavailable, say so and use these limits: at most three distinguishing tests per strategy and three distinct strategies per issue, counted across sessions. Repeat a failed call only after something relevant has changed. At the limit, stop that line of work and report the blocker and the evidence needed.

This method grants no new authority. Production instrumentation, data deletion, retention changes and spending each need approval through the existing gates. While approval is pending, continue the safe work and report what remains unproven.

## Rules (apply to every agent)

1. Never inline a SKILL.md body into an always-loaded prompt file. Check out, use, let it fall out of context.
2. Credentials are NEVER stored here — `connections.md` records *where* they live (env vars, `~/.hermes/.env`, OAuth token files), not values.
3. Edits flow through git: commit with a message, push. Machines sync by pulling; last-write-wins, no merge ceremony for doc files.
4. New skill = dir + frontmatter + one line in `skills/README.md` (3-place rule). New connection = one row in `library/connections.md`.

## Known portability gaps

Some skills are symlinks into machine-local checkouts (`marketing-*` → Pi-CEO/Pi-Dev-Ops, `browser-harness` → ~/Developer, `cua-driver` → /Applications, `composio-cli` → ~/.agents). On machines without those targets the links dangle and the skill is simply unavailable — degrade gracefully, don't fail. Canonical fix when it matters: vendor the SKILL.md into this repo. Symlink targets must be **relative** (`../../.agents/skills/x`), never a machine-absolute `/Users/<name>/...` literal — an absolute path resolves on exactly one machine and silently dangles on every other. (2026-07-16: four skill symlinks — `supabase`, `supabase-postgres-best-practices`, plus others — carried hardcoded absolute targets into the `phill-mac` account's home folder and were dead on this laptop.)

## Enforcement wiring is NOT synced by this repo — install it, don't assume it (2026-07-16)

`.gitignore` blanket-ignores everything here except an allowlist (`CLAUDE.md`, `AGENTS.md`, `FABLE_PLAYBOOK.md`, `bootstrap.sh`, `skills/`). **`~/.claude/hooks/` and `~/.claude/settings.json` are therefore NOT tracked and never sync between machines.** This is the root cause of the "it works on the Mini but not here" class of failure: the four-layer enforcement loop (below) can be live on one machine and entirely absent on another, so the only thing checking the controller is the controller itself.

**The contract, from this moment on:** any enforcement hook must ship as a synced, idempotent installer under `skills/<guard>/install/` and be wired into the local `settings.json` by `bootstrap.sh` on every machine — exactly like `skills/forge/install/install-evidence-gate.py` and `skills/standards-guard/install/install-standards-egress-gate.py` already do. Never leave enforcement as loose files in `hooks/` and assume they propagate. A hook that isn't installed by `bootstrap.sh` does not exist on a fresh machine.

**The four-layer enforcement loop** (Pi-CEO Board directive 2026-05-15), all reading/writing `~/Pi-CEO/.harness/swarm/`:
- **L1 inject** — `hooks/discipline/decision_rights_matrix.py` (UserPromptSubmit): injects the Decision-Rights Matrix + last-turn violation summary (read from `controller-violations.jsonl`) + any `pending-rewrite.json` verdict.
- **L2 critique** — `hooks/discipline/founder_voice_critique.py`: CLI/diagnostic transcript scanner (Margot's weekly trend), not a real-time hook.
- **L3+4 log** — `hooks/discipline/violation_log.py` (Stop): pattern-detects discipline violations on emit, appends to `controller-violations.jsonl` (the data source L1 reflects back).
- **L6 panel+veto** — `hooks/Stop/03_quality_gate.py` forks three `hooks/discipline/reviewer.py` roles (qa-lead / brand-guardian / contrarian) via `claude --print --model haiku`, minority-veto → `pending-rewrite.json`, which L1 injects as a REWRITE-REQUIRED block next turn.
Plus `hooks/Stop/04_evidence_gate.py` (blocks pure-narrative "done") and `hooks/PreToolUse/standards_claim_egress_gate.py` (fails closed on unverified standards claims). The Mini has run this loop for 8,357+ verdicts; other machines must be installer-wired to match.

## A repository opts OUT of the release gate by declaring it, not by being recognised (2026-08-09)

The gate used to decide which repositories it applied to by *inspecting* them — first `"skills-library" in origin_url` (#30: the repo that ships the gate exempted itself, and `verify` returned 0 printing nothing, which read as a pass), then a classifier over git remotes and URLs. Seven review rounds took that classifier apart and the blocker counts did not converge — 2, 2, no-review, 3, 3, 1, 3 — each round finding a spelling the last rule had not considered. It was deleted rather than tuned an eighth time (#31).

**The mechanism now:** a repository declares its own exemption by committing a regular file named `.pr-release-gate-exempt` at its root. Nothing else exempts anything.

- The gate reads the **tree entry** at HEAD, not the object it resolves to: mode `100644`/`100755` **and** type `blob`. A committed directory of that name, and a committed symlink (mode `120000`, type `blob`), each exempted a repository under earlier forms.
- Lookup uses `--no-replace-objects`, so a `refs/replace` substitution cannot swap in a tree carrying the marker.
- Uncommitted or merely staged does not count. Declaring is a committed, reviewable act.
- It is consulted at **one** decision point, inside `verify_receipt`. An earlier form also checked it in the push hook; refusing there fell through to `verify_receipt`, which asked again without the command and returned 0 — so the hook's check decided nothing. Two places deciding one thing is how #30 got its duplicate.
- Scope is the declared repository's own pushes. The gate does not try to work out where a push points; a revision that refused the exemption when the command held a URL-shaped token was wrong in both directions (missed local paths and `file://`, misread `release.candidate:refs/heads/x` as a repository).
- Exemption **announces on stderr**. Silence is what let #30 survive.

**A marker only exempts where it is pushed.** `~/2nd-brain` carries `6b1ae91` unpushed as of this writing, so that vault is exempt on one machine and fully gated everywhere else. That direction fails safe; the reverse would not. This repo declares nothing and is gated unconditionally.

## Partner and parallel models (Phill, 14/12/2026, UNI-3971)

Claude and GPT-6.3-Astra work as partners: one model challenges the other's design and reviews the other's built code, and every verdict round is backed by a discovery sweep that two or more model families answered. Astra, gpt-6-sol and the codex review lane are one family (OpenAI). Do an allowed next step yourself; never hand it to Phill. The canonical text is `skills/context-cockpit/references/model-routing.md`. CLAUDE.md carries the binding review-round rules, including the cap of three failed rounds; where this file differs, CLAUDE.md wins.

## Review rounds and Claude allowance (founder rule, 24/10/2026)

- Plans and config: max 2 Codex review rounds. If it still fails after round 2, park the findings in the status file (PAIR-STATUS.md), tell Phill in one line, and keep building.
- Built code (founder rule, 27/10/2026, replaces the 25/10 non-convergence stop): the fix loop runs on its own; Phill is never asked whether to continue. For each finding: find the root cause (trace back to what created it, not the symptom), write a guard test and watch it fail on the old code, apply the true fix, rerun the checks, re-review the new head. Loop until PASS.
  - 3-attempt limit per problem: a "problem" is one root cause, including its variants (the same leak found one layer further along counts as the same problem). After 3 fix attempts at one problem that still fail review or tests, stop patching. Re-adjust the steps: widen the root-cause search to every reader and writer of the affected data, fix the whole class in one change with tests for each path, then resume the loop with a fresh count of 3.
  - Only if the re-adjusted approach also uses its 3 attempts without resolving the problem: park it in PAIR-STATUS.md naming the lead lane as owner, tell Phill in one line what is stuck and why, and keep working on everything else. That is a report, not a request for permission.
  - Each round still checks Codex quota live first; a lane at quota moves to the next eligible review lane, never to paid credits.
- Review tiers (founder, 25/10/2026, "yes"; extends the RestoreAssist tiering of 23/09 to every repo):
  - Tier 1 (full review until PASS, as above): auth, sessions, roles and permissions, tenancy and RLS, billing and payments, database migrations, customer or personal data, secrets, and AI in insurance claims.
  - Tier 2 (everything else: internal tooling and gate scripts, page copy, look and layout, docs, tests, dependency bumps): local checks, GitHub CI green on the exact head, and ONE independent review round. The review brief must say: "Tier 2 change. Block (P1) only for security exposure, data loss or corruption, or a broken build or test suite. Report every other finding as P2, non-blocking." P2 findings become one Linear ticket, linked in the PR body, and the PR goes ahead. If that round returns a blocking P1 (security exposure, data loss or corruption, broken build or tests), fix it and re-review the new head; that is the only case that adds a round.
  - The lane picks the tier from the diff. If any file touches a Tier 1 area, the whole PR is Tier 1. Never lower a tier to get a PASS.
- What passes (Phill, 15/12/2026, "Yes, change the rule"; same test as the release gate's report schema): a review
  round passes when it reports no P0 or P1. P2 findings are fixed or go into one ticket, and never fail a round. Every
  review brief says so and defines P1 for that change. Never downgrade a real P1 to get a PASS.
- A PR is never left waiting on Phill for review rounds, an open review thread, or a receipt. Fix valid review comments (or reply with a reason) and resolve them; keep the job running until nexus/release-receipt reads success. The one exception is the 3-attempt limit above after a re-adjusted approach has also used its 3 attempts: then park the findings in PAIR-STATUS.md naming the lead lane as owner, and tell Phill in one line; that stop is not a request for him to run another review round.
- Codex reviews the BUILT thing, not repeated plan versions.
- Claude allowance is limited. Use Codex, Sonnet subagents and scripts for grunt work; keep Opus for lead decisions.

<!-- TRD-INTEGRATION-START -->
## Mandatory Truth, Research & Deliver gate
Before declaring factual reports, training, scopes, reviews or research verified, invoke the `trd-truth-research-deliver` skill in this repository. Collect original evidence, independently challenge with Claude and JEV, and obtain a PASS from the trusted executable gate before release. HOLD/BLOCK is not release-ready. Do not invent source facts or reviewer attestations. See `.trd/README.md`.
<!-- TRD-INTEGRATION-END -->

<!-- SOP: seek-latest-before-task -->
## SOP: Seek latest before task (`seek-latest-before-task`) - founder hard rule, 09/11/2026

The one shared SOP for this; canonical page: brain-1 `2nd Brain/Wiki/seek-latest-before-task.md`. Do not write a competing version; point at this name and id.

Hard rule: do not commit to a task until you have searched for changes made since you last knew the system. Chat memory is not a source of truth.

Before starting a task:
1. Name the markdown files, git repos, and SQL or knowledge tables the work depends on (skills, wiki pages, SOP docs, and any corpus those files feed).
2. Seek recent changes from the published source of truth, not only a local checkout or an earlier session. Fetch or otherwise read what was published after you last looked (brain-1: `python3 "$HOME/2nd-brain/2nd Brain/_system/post_ingest.py" --seek`; skills-library: `git -C ~/.claude fetch origin` and compare `HEAD` with `origin/main`).
3. Search those stores for related learnings, trainings, enhancements, and rule changes.
4. If a local file, a machine checkout, and the published source disagree, reconcile to the latest clean published data before you plan or start the work.
5. Only then commit to the task.

After a durable learning, write it back in the same cycle, not later:
1. Update the relevant .md files in place (the skill, wiki page, or SOP that a future agent will search).
2. Update the SQL or knowledge corpus those files feed (Supabase `wiki_pages` via the brain-1 post-ingest loop).
3. Publish to the shared git source of truth (brain-1 `main`; skills-library by PR, `main` is protected).
4. Do not leave the learning only in chat, a private note, or one machine.

Do not: start from an old checkout, an unpublished local dump, or remembered instructions that were never written into the system; force-push to catch up; treat a finished conversation as already saved; skip the search because the work feels familiar.
<!-- /SOP: seek-latest-before-task -->

<!-- NEXUS-HOME-START -->
## Portfolio Home Repo navigation
For work across multiple repositories, accounts, agents or businesses, open `~/.claude/home/START.md` first, then its on-demand intelligence and repo maps. This checkout is the existing private Home Repo, not a new orchestrator. Repo-local instructions, source-of-truth checks, security and release gates continue to govern. Do not copy credentials, private sessions or whole skill libraries across accounts.
<!-- NEXUS-HOME-END -->
