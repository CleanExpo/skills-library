# Skills Catalog — Full Inventory

Top-level catalog per the 3-place rule in [CLAUDE.md](CLAUDE.md). Read on demand — never @include into global CLAUDE.md. Router with trigger phrases: [index.md](index.md). External connections: [library/connections.md](library/connections.md).

## Marketing
- [marketing-orchestrator](marketing-orchestrator/SKILL.md) — ENTRY POINT; classifies brief, dispatches sub-skills
- [marketing-positioning](marketing-positioning/SKILL.md) — value prop, JTBD, competitive positioning
- [marketing-icp-research](marketing-icp-research/SKILL.md) — ICP, buyer persona, audience research
- [marketing-channel-strategist](marketing-channel-strategist/SKILL.md) — channel mix, cadence, watering-holes
- [marketing-copywriter](marketing-copywriter/SKILL.md) — long-form copy (landing, blog, email, ads)
- [marketing-social-content](marketing-social-content/SKILL.md) — short-form (LinkedIn / X / Reels / TikTok)
- [marketing-campaign-planner](marketing-campaign-planner/SKILL.md) — full campaign plan + JSON
- [marketing-launch-runbook](marketing-launch-runbook/SKILL.md) — launch sequencing + checklist
- [marketing-analytics-attribution](marketing-analytics-attribution/SKILL.md) — measurement + attribution model
- [marketing-seo-researcher](marketing-seo-researcher/SKILL.md) — keyword + SERP + content-gap upstream of copy

## SEO (entry: `seo`)
- [seo](seo/SKILL.md) — ENTRY POINT (DataForSEO data layer)
- Sub-skills: seo-audit, seo-quick, seo-keywords, seo-rankings, seo-watchlist, seo-backlinks, seo-content, seo-content-gap, seo-competitors, seo-technical, seo-page-fix, seo-gbp-audit, seo-gbp-posting, seo-report, seo-report-pdf, seo-compare

## Video (entry: `video-director`)
- [video-director](video-director/SKILL.md) — ENTRY POINT; Creative Director persona
- Production team: video-script-writer, video-cinematographer, video-editor, video-sound-designer, video-colorist, video-brand-guardian, video-distribution-strategist
- [video-use](video-use/SKILL.md) — conversational video edit (talking head / montage / tutorial)
- [faceless-video](faceless-video/SKILL.md) — faceless YouTube doodle-channel pipeline (Zen-style); script-format extraction → own-voice VO → whisper.cpp timestamps → image-per-beat → FFmpeg stitch
- [notebooklm-overlay](notebooklm-overlay/SKILL.md) — editorial overlay on NotebookLM video output
- [brand-video](brand-video/SKILL.md) — styled faceless marketing reels end-to-end (script → ElevenLabs VO → image-per-beat → FFmpeg stitch); selectable LOOK from styles.md
- Remotion sub-skills: remotion-brand-research, remotion-brand-codify, remotion-designer, remotion-screen-storyteller, remotion-composition-builder, remotion-render-pipeline, remotion-motion-language, remotion-marketing-strategist

## Plaud (recordings)
- [plaud-shared](plaud-shared/SKILL.md) — read FIRST: auth, errors, output conventions
- [plaud-browse](plaud-browse/SKILL.md) — list / paginate recordings
- [plaud-find](plaud-find/SKILL.md) — find by keyword / date / topic
- [plaud-read](plaud-read/SKILL.md) — transcript / summary / audio / structured extraction
- [plaud-digest](plaud-digest/SKILL.md) — multi-recording roll-up
- [plaud-followup](plaud-followup/SKILL.md) — email / action items / SOAP / brief from a recording
- [plaud-export](plaud-export/SKILL.md) — deliver content to Notion / Slack / CRM / webhook

## Empire-Ops
- [empire-status](empire-status/SKILL.md) — 30-sec pulse on 6 businesses
- [margot-align](margot-align/SKILL.md) — Margot context-refresh
- [ceo-board](ceo-board/SKILL.md) — 9-persona Board deliberation
- [pm-core](pm-core/SKILL.md) — autonomous ticket execution agent
- [production-gate](production-gate/SKILL.md) — explicit-approval production merge
- [qa-lead](qa-lead/SKILL.md) — PASS/FAIL deliverable gate
- [brand-guardian](brand-guardian/SKILL.md) — editorial gate on non-code output
- [client-portal-provision](client-portal-provision/SKILL.md) — Hour-1 client onboarding
- [sow-draft](sow-draft/SKILL.md) — scope-of-work drafting
- [stripe-milestone-invoice](stripe-milestone-invoice/SKILL.md) — Stripe customer + payment-link
- [wiki-ingest](wiki-ingest/SKILL.md) — session-learnings ingest to Brain-1
- [source-ingest](source-ingest/SKILL.md) — credible-data research into vault Sources/ library (tiered substrate, credibility-rated); feeds FACT content
- [evidence-board](evidence-board/SKILL.md) — multi-source, multi-viewpoint cited OPTIONS (Senior PM + Board lenses over a shared evidence corpus); options-out sibling of ceo-board

## Meta / Authoring
- [skill-authoring-standard](skill-authoring-standard/SKILL.md) — design or review any skill to the Library standard (Trigger/Structure/Steering/Pruning + canonical frontmatter schema + no-bloat `.md` rule); layers on `superpowers:writing-skills`; model-invocable since 2026-07-02 so it auto-loads for all skill generation
- [nexus](nexus/SKILL.md) — master Nexus Prompt wrapper: runs sub-Fable Claude tiers (Opus/Sonnet/Haiku) and other CLIs at Fable-5-grade discipline; portable raw prompt in `references/NEXUS_PROMPT.md`; monthly recalibration via PR

## CI / Substrate Curators
- [curator-deployment](curator-deployment/SKILL.md) — pre-deploy + pre-merge checklist
- [curator-security](curator-security/SKILL.md) — secrets + env-var + CI security gate
- [curator-scheduled-tasks](curator-scheduled-tasks/SKILL.md) — scheduled-task isolation + hygiene
- [curator-deployment-unknown](curator-deployment-unknown/SKILL.md) — known-failure playbooks
- [vercel-prod-debug](vercel-prod-debug/SKILL.md) — live Vercel production incident diagnostics (all /api 500, deploy 401, stale alias)

## Connectors / Substrates
- [context-cockpit](context-cockpit/SKILL.md) — one-pass context/token audit + reclaim (/context, trim MCP <50, clear vs compact, CLI-over-MCP, model ladder, red-MCP triage); SSOT in Pi-Dev-Ops
- [connector-routing](connector-routing/SKILL.md) — Desktop MCP vs claude.ai vs Composio
- [composio-cli](composio-cli/SKILL.md) — local Composio CLI
- [composio-cloud-routine](composio-cloud-routine/SKILL.md) — Composio inside CCR remote routines
- [supabase](supabase/SKILL.md) — Supabase substrate (+ supabase-postgres-best-practices)
- [nlm-skill](nlm-skill/SKILL.md) — NotebookLM CLI + MCP
- [browser-routing](browser-routing/SKILL.md) — router for the 4 browser surfaces + Fable 5 browser rules + UI-evidence loop; SSOT in Pi-Dev-Ops
- [browser-harness](browser-harness/SKILL.md) — CDP browser control (symlink → ~/Developer/browser-harness)
- [cua-driver](cua-driver/SKILL.md) — native macOS GUI automation
- [parallel-delegate](parallel-delegate/SKILL.md) — multi-subagent dispatch
- [opus-adversary](opus-adversary/SKILL.md) — Opus adversarial review
- [design-pressure-test](design-pressure-test/SKILL.md) — pre-implementation design review
- [grill-with-docs](grill-with-docs/SKILL.md) — ubiquitous-language glossary + ADRs
- [frontend-slides](frontend-slides/SKILL.md) — HTML presentations

## Process / Planning Gates
- [spm](spm/SKILL.md) — plan/build/fix/investigate a task; decision-grade spec before implementation
- [judge](judge/SKILL.md) — pre-build challenge gate; devil's-advocate review before approving or building
- [task-completion-gate](task-completion-gate/SKILL.md) — final gate before any "done" claim; blocks completion without a this-session green tool result (RA-2141 CASHE prevention)
- [readiness-architect](readiness-architect/SKILL.md) — production-readiness / go-live ship gate ("is X ready to ship")
- [session-handoff](session-handoff/SKILL.md) — record what happened + where the next agent picks up
- [resume-from-handoff](resume-from-handoff/SKILL.md) — verify reality against a handoff, then continue

## B.U.I.L.D. Pipeline
- [data-ingestion](data-ingestion/SKILL.md) — Inflow orchestration (mine session lake → refresh OKF → sync wiki to Supabase)
- [sync-claude-sessions](sync-claude-sessions/SKILL.md) — session-lake content miner (Inflow stage)
- [improve-system](improve-system/SKILL.md) — improvement loop; graded fix proposals into Obsidian review file

## Quarantined (NOT in catalog per lifecycle rules)
- `deprecated/`: codex-adversarial, remotion-colour-family, remotion-orchestrator, semrush, video-orchestrator
- `in-progress/`: agent-shopping-safe-checkout, aura, empire-ignite

## Coordination & new specialists (added 2026-07-01)
- [specialist-council](specialist-council/SKILL.md) — AI Communication Intelligence layer: bidirectional cross-specialist consultation protocol (the round-trip the orchestrators lack). Any orchestrator/`/spm` invokes it to pull structured input from the right specialists and fold it back before finalizing.
- [heygen-director](heygen-director/SKILL.md) — HeyGen/HyperFrames specialist: avatar/talking-head presenter video with a structured status contract; bounded to presenters, NOT AI-slop b-roll.
- [geo-optimization](geo-optimization/SKILL.md) — Generative Engine Optimization (now symlinked global; fixes the dangling `seo`→`/geo` handoff).
- [autonomy-ladder](autonomy-ladder/SKILL.md) — capability-tiered autonomy gating (L0 advise → L3 strategic/irreversible), DeepMind AGI→ASI continuum mapped to gates; the formal spine of the decision-rights matrix. Enforcement (SDK tool-call hook) tracked in RA-6874.
- [eeat](eeat/SKILL.md) — E-E-A-T specialist: first-class upstream Experience/Expertise/Authoritativeness/Trust lens returning structured fixes; consumed by specialist-council/marketing/seo/geo; brand-guardian stays the terminal accuracy gate.
