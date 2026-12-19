---
type: skill-catalog
updated: 2026-12-18
---

# Skills Catalog — Full Inventory

**18/12/2026 cull:** the 50 routed skills, plus the engine-room skills that hooks, scripts and CLAUDE.md depend on, stay here. 272 more sit on the synced shelf at `~/.claude/skills-shelf/` and cost no context: `node ~/.claude/skills/skill-selector/scripts/skill_shelf.mjs find "<task>"` searches them, `checkout <name>` links one in for a task.

Top-level catalog per the 2-place rule in [CLAUDE.md](CLAUDE.md) — one line per active skill (regenerated 2026-07-06, re-filed 2026-07-14, reconciled against the skill dirs 2026-09-24). Read on demand — never @include into global CLAUDE.md. Router with trigger phrases: [index.md](index.md). External connections: [library/connections.md](library/connections.md).

## Marketing (entry: `marketing-orchestrator`)
- [nexus-copywriter](nexus-copywriter/SKILL.md) — Fable-5 estate-wide content-quality GATE for any client-/public-facing words (post, article, email, landing/ad copy, video script, thought-leadership). Distilled from Synthex senior-copywriter v0.3: sourced+evidence-tagged claims, active-voice CTAs, falsifiable conversion hypothesis + kill threshold, show-the-working, NEVER-list self-audit. Drafts to standard; brand-guardian is the final mechanical gate.
- [marketing-orchestrator](marketing-orchestrator/SKILL.md) — ENTRY POINT for the Marketing Skills Package.

## SEO / GEO (entry: `seo`)
- [seo](seo/SKILL.md) — Full SEO toolkit for Claude Code, powered by the DataForSEO API.
- [geo-optimization](geo-optimization/SKILL.md) — Audit AI search visibility, score GEO readiness and optimise pages for citations in answer engines.

## Video (entry: `video-director`)
- [video-director](video-director/SKILL.md) — The 15+ year Creative Director persona that owns brief intake, composition selection, and narrative POV for every…
- [video-use](video-use/SKILL.md) — Edit any video by conversation. Transcribe, cut, color grade, generate overlay animations, burn subtitles — for talking…
- [heygen-director](heygen-director/SKILL.md) — HeyGen specialist agent — owns avatar / talking-head / spokesperson video via the HyperFrames-by-HeyGen MCP, with a…
- [sda-video](sda-video/SKILL.md) — The SDA short-form video chain as one timed run: Margot presents (HeyGen avatar, ElevenLabs voice), Blender renders 3D inserts, Artlist supplies music, and the SDA evidence gate decides release.


## Design & UI
- [impeccable](impeccable/SKILL.md) — Frontend design skill (pbakaus/impeccable v3.9.1): 23 `/impeccable` sub-commands (init, craft, shape, audit, critique, polish, bolder, quieter, animate, live…), 46 deterministic anti-pattern detector rules, live browser variant iteration. Third-party; provenance in SKILL.md. Includes the Nexus component audit rubric.
- [creative-director](creative-director/SKILL.md) — Use when someone asks to build, design, make, create, or generate any deliverable from a short prompt — a deck, web page, report, poster, campaign, brand look, prototype — especially when underspecified. Grills the gaps, routes to specialists, runs a polish gate.
- [visual-qa](visual-qa/SKILL.md) — Playwright-powered visual testing skill.


## Empire-Ops
- [goal-loop](goal-loop/SKILL.md) — One cycle toward a registered long-running goal: rehearse the whole journey (the Walk), take the first failing or unknown stage, build one item through the normal phases, record the lesson. Goals live in `references/goals/` (Nexus client delivery only).
- [proving-ground](proving-ground/SKILL.md) — Proves a product is ready for paying customers: maps every decision a customer can make, walks a simulated crowd over the map, ranks what to fix or prove next on the real product, and feeds the Nexus Simulation Lab console. The Walk harness for product goals; RestoreAssist is the first profile.
- [nexus-recall](nexus-recall/SKILL.md) — The estate's wiki-first RECALL GATE. Before answering/researching/planning any task, deterministically pulls grounding from the 2nd-Brain vault via `brain.js find` (scores every estate index, opens the one best section), cites it, and only reaches external on a genuine miss (which self-heals the index). Fable-5: cheap-first, context-lean. Wired into nexus G2. Read-gate counterpart to `nexus-copywriter`.
- [nexus-search](nexus-search/SKILL.md) — Web search on the estate's own tooling instead of a metered vendor API. Vault first via `nexus-recall`, then Exa (proven route), native WebSearch as fallback, docs MCPs for library questions, a real browser only for JS-rendered pages. Reports what was read versus merely listed.
- [nexus-extract](nexus-extract/SKILL.md) — URLs to clean text, batched in one call. Verifies each extraction returned real body content rather than a consent banner or truncation, and names every URL that failed instead of folding it into the summary.
- [nexus-research](nexus-research/SKILL.md) — Multi-source research returning graded findings (established / single-sourced / contested / unestablished) plus what could not be established and what would settle it. Fans out differently-angled searches, not repeated synonyms.
- [ceo-board](ceo-board/SKILL.md) — Transform uncertainty into decisions through structured board deliberation.
- [explore](explore/SKILL.md) — Cheap scouting, exploring and long research on Haiku. `/explore <question>` forks into the Haiku `scout` agent; `agents/Explore.md` replaces the built-in Explore agent with a Haiku, read-only one. Guide: explore/references/GUIDE.md.
- [draft-guard](draft-guard/SKILL.md) — Pre-handoff check for any email or message draft Phill will send: refuses bracketed placeholders, unfinished markers and a recipient that is not a real sender on the thread.
- [stripe-milestone-invoice](stripe-milestone-invoice/SKILL.md) — Creates a Stripe Customer + Product + AU GST Tax registration + Payment Link for the deposit milestone, plus draft…



## Orchestration & Tiers
- [forge](forge/SKILL.md) — Verdict → skill: 8 gated phases (new-spec gate, eval-first, OWASP scanner + AI-BOM, quarantine registration). Human promotes; forge never self-registers.
- [gauntlet-loop](gauntlet-loop/SKILL.md) — (/gauntlet-loop) Turns a goal into ONE ~150-word paste-ready prompt: offers 2–3 named/fetchable/comparable quality bars, then writes a prompt that makes a fresh session fan out builder+harsh-critic pairs per piece and `/loop` until the critic picks ours in a blind label-stripped A/B. Exit is winning, never a round count. Upstream of the build — sibling of `build-tournament` (which runs the contest itself). Technique by Matt Shumer; packaging by RoboNuggets (CC BY 4.0).
- [fleet-compute](fleet-compute/SKILL.md) — Use BEFORE any heavy multi-agent, corpus-mining, research or batch task to split work across the whole Nexus fleet instead of one machine.
- [estate-mailbox](estate-mailbox/SKILL.md) — The async channel between fleet nodes.
- [estate-sync](estate-sync/SKILL.md) — Use when fleet machines have stale/diverged skills or config ("update didn't reach the other computer"), when setting up a new machine, or when the estate-sync log sho…
- [estate-tidy](estate-tidy/SKILL.md) — The 2-hourly settle, handoff and cleanup pass on the MacBook, Mac Mini and PC: schedule, LOST/STALLED report lines, and why a worktree, process or temp file was or was not removed.
- [source-of-truth](source-of-truth/SKILL.md) — Use at the start of ANY task on Phill's machines, before re-discovering context. Board + shared learnings live on the Mini; claim before work, hand off with a result and a lesson.
- [system-state](system-state/SKILL.md) — Generated ~/.claude/SYSTEM_STATE.md at session start: open and recently merged PRs, board and WIP limit, blocked queue, local work folders; failed sources print UNAVAILABLE, never an empty list.
- [shared-knowledge](shared-knowledge/SKILL.md) — Use when changing, installing or debugging the fleet's session-start context and LESSON harvest (sot_hook.py, sot_compact.py), or when approving lessons into SHARED-KNOWLEDGE.
- [repo-captain](repo-captain/SKILL.md) — Runs one CleanExpo repository's whole PR flow (CARSI, RestoreAssist, skills-library or Unite-Group) to draft PRs with published receipts, and sends the lead one exceptions digest with a ready-to-merge list.


## TAO Engine
- [tao](tao/SKILL.md) — The Tao is the autonomous execution engine that ties self-direction with governance. Orchestrates /nexus (routing), /tao-loop, /tao-judge, and /session-handoff into a single autonomous mission-runner.
- [tao-judge](tao-judge/SKILL.md) — Single-scalar termination gate for the TAO judge-gated loop.

## Process / Planning Gates
- [proof-discipline](proof-discipline/SKILL.md) — Before marking ANY gate, test or task passing — "verified", "green", "done", "fixed", "shipped". Catches vacuous verification, claims never checked against the live system, silent caps, deployed-vs-source drift. _(was live and routed but missing from this catalog until 2026-08-03)_
- [control-design](control-design/SKILL.md) — WRITE path: design a control so it can actually fail. Precondition/vacuous controls, first-run-must-be-red, fixtures that generate rather than hardcode secrets, verifications that require handling what they protect, invented-credential startup branches. _(was live and routed but missing from this catalog until 2026-08-03)_
- [control-scope](control-scope/SKILL.md) — SCOPE path, split out of `control-design` 2026-08-03: what did the instrument look at, and what sentence may I write? Misaimed instruments, fixed sets going stale, canary placement, claim-shape qualifiers. Worked incidents in `references/worked-examples.md`.
- [control-readout](control-readout/SKILL.md) — READ path counterpart to `control-design`: interpreting a verdict you did not write. A differential ATTRIBUTES, it does not EXONERATE; `skipped` ≠ `passed`; a red baseline hides other red; absent ≠ benign. Fires on "already failing", "pre-existing", "just the environment".
- [handover-commands](handover-commands/SKILL.md) — Before handing Phill any command to run himself: checks it names its machine, uses absolute paths, carries a host guard and points at paths that exist there.
- [wayfinder](wayfinder/SKILL.md) — (/wayfinder) Chart an effort too big for one agent session as a shared map of decision tickets on the issue tracker; resolve one at a time until the way is clear. Sits upstream of /spm — run it when there's too much fog to spec directly. From mattpocock/skills.
- [crew](crew/SKILL.md) — (/crew) Dispatch the eight operational roles from `.harness/agents/registry.yaml` (scout, planner, builder, verifier, reviewer, security, ci-recovery, release-monitor) against one task, each grounded in the vault via brain.js before it reads any code, each gated by an allowlist against its `risk_tier_ceiling`. Every step lands in an append-only, flock-serialised evidence log that mirrors to `~/Pi-CEO/.harness/swarm/` when present and never creates it when absent; the terminal render reads only that log and distinguishes an absent run from a broken one from an empty one. Grounding drift is stamped DEGRADED, never hidden.
- [waterline](waterline/SKILL.md) — (/waterline) Dictate a goal and ramble at it. Loads the project's North Star pack, holds five intent slots and advances on the turn that adds nothing new (never asks "are you done"), sets one named/fetchable/comparable bar, researches recall-first, drafts a build-ready brief — then hands it to a fresh **Codex** process as an independent challenger (read-only sandbox, schema-enforced report, claims anchored verbatim or discarded) and loops until zero blocking findings survive, or emits an honest UNCONVERGED. The only Codex-as-adversary path aimed at intent rather than a diff. Upstream of `/spm`.
- [spm](spm/SKILL.md) — Senior Project Manager command (/spm). Use before implementation to turn a rough task, feature, bug, idea, ticket, PR…
- [tandem](tandem/SKILL.md) — (/tandem) Runs one `/spm` job with GPT-6.3 Astra (Codex, ChatGPT login) and Claude as two independent engineers: blind plans, one builder, the other model attacks the result, finished only on evidence. For substantial builds, migrations, stubborn bugs and risky changes; not for one-line answers or micro-specs.
- [judge](judge/SKILL.md) — Mandatory pre-build challenge gate (/judge).
- [grill-me](grill-me/SKILL.md) — Run a relentless one-question-at-a-time interview on a sketch or plan until every branch of the decision tree resolves…
- [opus-adversary](opus-adversary/SKILL.md) — Run a Claude-native adversarial review using an Opus subagent to challenge the design, find race conditions, and…
- [orchestrator](orchestrator/SKILL.md) — Orchestrator v1 on the Mini: a read-only 30-minute morning page of board, lane logins, stalls and Needs-Phill items, with a 15-minute deadman; never writes the board or dispatches.
- [guardian](guardian/SKILL.md) — The Mini's site, PR and Jev-spend watchers and the daily live ~/.claude drift alarm, versioned with their installer: three states (OK / FAIL / UNKNOWN), a shared jobs.json lock, and the weekly false-green count that measures the Proof Loop.
- [done-harness](done-harness/SKILL.md) — The Done gate and `donectl` (status, selftest, start, lock, verify): completion is a locked, revision-bound contract whose recipes pass on this commit. Carries the rule for cloud sandboxes where `rules/done-gate.md` is not loaded.
- [gatehouse](gatehouse/SKILL.md) — Gatehouse, the run discipline proven on RA-8100: golden rules, decisions log, ledger, build baton, receipts, one status page and the repeat-finding tripwires. `gatehouse.py` keeps run state that refuses contradictions; `verify_evidence.py` binds receipts to one commit; `review_evidence_audit.py` checks review coverage. Sits under done-harness and pr-release-gate, never in place of them.
- [upgrade-system](upgrade-system/SKILL.md) — Phill's Upgrade System Method: after a failure, try, prove, diagnose, research, fix, review, verify, immunise, rewrite the manual, retire the old cache, publish globally, record and measure the repeat rate.
- [session-handoff](session-handoff/SKILL.md) — Gate the tree green, then generate a precise session handoff before stopping, switching terminals, opening a PR…
- [resume-from-handoff](resume-from-handoff/SKILL.md) — Resume work from a session handoff. Reads the latest handoff, verifies current repo state against it, reconciles any…
- [engineering-requirements](engineering-requirements/SKILL.md) — Use before any spec or non-trivial change becomes code — dispatches the principal-engineer bench (17 specialist seats) to return the engineering requirements the autho…
- [dead-checks](dead-checks/SKILL.md) — Use BEFORE trusting any check, guard, test, gate, verifier or metric that reports success — and before writing a new one.
- [credential-custody](credential-custody/SKILL.md) — Use when a secret, token, password or key is about to be written into a test, handled during a verification, or read at startup.
- [claim-verifier](claim-verifier/SKILL.md) — The runnable cite-or-cut gate for FINISHED Nexus copy — walks every checkable factual claim in a completed asset, resolves each to a substantiation record or cuts it…

## Launch & Ship
- [shipyard](shipyard/SKILL.md) — Overnight start-to-finish runner.
- [ci-quality-parity](ci-quality-parity/SKILL.md) — Run every gate CI's "Quality Checks" job runs, LOCALLY, before you push or open a PR — so a locally-green branch never opens UNSTABLE.
- [new-feature](new-feature/SKILL.md) — Start a new task in an isolated Git worktree branched from origin/main so multiple agents can work on the same repo in parallel without conflicts.
- [adopt-gstack](adopt-gstack/SKILL.md) — gstack (garrytan/gstack) pinned + curated install for Claude Code and Codex; which `gstack-*` skill (qa, benchmark, careful/freeze, retro, document-release, office-hours) to use vs estate skills.

## CI / Deployment Curators
- [mac-mini-external-storage](mac-mini-external-storage/SKILL.md) — Mac Mini only: models, caches, worktrees, TMP, Docker, HuggingFace must live on `/Volumes/Storage Unit`, never Macintosh HD.
- [vercel-prod-debug](vercel-prod-debug/SKILL.md) — Use when a Vercel-hosted app (esp. Next.js App Router) is misbehaving in production — all /api routes 500 while pages…
- [merge-gate](merge-gate/SKILL.md) — Use before opening any PR, pushing to a shared branch, or merging in this estate — where automation force-readies draft PRs and squash-merges them on green within minutes, so opening a PR is authorising its merge.
- [pr-release-gate](pr-release-gate/SKILL.md) — Require exact-SHA local tests and an independent second-agent PASS before any branch push or pull request action.
- [supabase-write-gate](supabase-write-gate/SKILL.md) — Fail-closed PreToolUse gate on Supabase MCP writes.

## Engineering Conventions & Runtime
- [unslop](unslop/SKILL.md) — Cut AI tells from text you write or edit for a human reader (commit messages, PR titles and bodies, docs, code comments, replies).

## Connectors / Substrates
- [skill-selector](skill-selector/SKILL.md) — The library's check-out / check-in loop, as a tool: `scripts/skill_shelf.mjs find "<task>"` searches active + vault skills (router trigger phrases scored; top 5 only), `checkout` symlinks a vault skill into `~/.claude/skills` (live-reloaded, no restart), `checkin` returns it (symlink-into-vault only, `unlink` never `rm -rf`), `pull` fetches a reviewed, SHA-pinned outside repo into the vault at zero listing cost, `overrides` lists the local long tail as `name-only` so router entry-points keep their descriptions. Search vendored unchanged from sorcerai/skill-router (MIT). ≤5 skills per task, load-on-earn, check in when done.
- [context-cockpit](context-cockpit/SKILL.md) — Audit and reclaim a session's context/token budget in one pass — read /context, trim MCP tools, clear vs compact…
- [library](library/SKILL.md) — Routes any task that names an external service, API, MCP connector, CLI login or credential to `connections.md`, the registry of how each connection is reached and where its auth lives (never the values).
- [composio-cli](composio-cli/SKILL.md) — Help users operate the published Composio CLI to find the right tool, connect accounts, inspect schemas, execute tools…
- [supabase](supabase/SKILL.md) — Use when doing ANY task involving Supabase.
- [supabase-postgres-best-practices](supabase-postgres-best-practices/SKILL.md) — Postgres performance optimization and best practices from Supabase.
- [archify](archify/SKILL.md) — tt-a1i/archify (vendored @ `9e35d2b`, MIT): validated architecture, workflow, sequence, data-flow and lifecycle diagrams as standalone interactive HTML; reads repo evidence or Mermaid. Update check removed; tracked by `skill-watch`.
- [browser-harness](browser-harness/SKILL.md) — (upstream frontmatter name: `browser-use`; symlink to ~/Developer/browser-harness) — Always use browser-use for any web interaction: automation, scraping, testing, or site/app work.

## Knowledge & Research
- [wiki-ingest](wiki-ingest/SKILL.md) — Ingest current session learnings into the Brain-1 wiki at ~/2nd Brain/2nd Brain/Wiki/.
- [trd-truth-research-deliver](trd-truth-research-deliver/SKILL.md) — Global truth, source authentication, cross-check and independent evidence verification for real data, reports, inspection scopes, reviews, training and research. Use when factual reliability matters, or to verify older reports.
- [teach](teach/SKILL.md) — (/teach, or /spm Learn lane) Teach the user a topic over many sessions: mission first, starting-point diagnostic, cited HTML lessons with a shuffling quiz component, learning records, spaced-review queue. Estate fork of mattpocock `teach`, pinned; changes in PROVENANCE.md.


## Meta / Authoring
- [skill-watch](skill-watch/SKILL.md) — Daily 06:17 check of outside skills/tools (pinned SHA or npm version), context budget via `claude plugin details`, and unreviewed Claude Code releases; optional bounded model review. Registry: `external-skills.json`. Built 17/09/2026.
- [skill-authoring-standard](skill-authoring-standard/SKILL.md) — Design or review any skill to the Library standard — frontmatter, structure, steering, and pruning.
- [nexus](nexus/SKILL.md) — Master-orchestrator command. Type /nexus <goal> to have the estate's best minds work a goal end-to-end — frame it…


## Quarantined (NOT in catalog per lifecycle rules)
- `deprecated/`: aura, codex-adversarial, council-of-logic, empire-ignite, nexus-session-handoff-legacy, pr-merge-ci-gate, release-path, semrush, video-orchestrator
- `in-progress/`: agent-shopping-safe-checkout, pantheon-forge-build, water-category-classifier
