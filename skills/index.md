---
type: skill-index
updated: 2026-08-25
---

# Skills Index — Pure-Doc Router

Always-loaded routing map — keep this file ≤60 lines. Maps intent to the canonical entry point; the entry point dispatches its own sub-skills — never invoke sub-skills directly. Full inventory: read `~/.claude/skills/README.md` on demand (do NOT inline it here).

## Entry-point map (canonical top-level skills)

| Intent / trigger phrase | Canonical skill |
|---|---|
| "make a video" / explainer / promo / social cut / demo reel / testimonial / case study video | `video-director` |
| "/brand-video" / styled faceless marketing reel / "another video in the <style> look" / batch of consistent brand videos | `brand-video` |
| "/wayfinder" / plan an effort too big for one agent session / "too much fog to spec directly" / chart a map of decision tickets on the issue tracker (upstream of `/spm`) | `wayfinder` |
| "/waterline" / dictate a goal then ramble at it / "get this out of my head" / want a build-ready brief that a fresh Codex process has independently challenged before you build (upstream of `/spm`; the only Codex adversary aimed at intent, not a diff) | `waterline` |
| "/spm" / plan/build/fix/investigate a project task / decision-grade spec before implementation | `spm` |
| "/bench" / "/boris" / "engineering requirements" / "engineer this" / "what am I missing" / "review this properly" / before ANY spec or non-trivial change becomes code — dispatches the 17-seat principal-engineer bench in parallel, merges to a machine-checked `engineering.md`, blocks until all ten categories are answered (fires automatically at `/spm` step 7a) | `engineering-requirements` |
| "/judge" / pre-build challenge gate / devil's-advocate review before approving or building | `judge` |
| "/readiness-architect" / "is X ready to ship" / go-live / ship gate / go-no-go / production-readiness / what's blocking launch | `readiness-architect` |
| "/senior-harness" / full-system overhaul / recurring regressions / false-green evidence / diagnose and repair an entire software or AI system | `senior-harness` |
| "verified" / "it's green" / "tests pass" / "done" / "complete" / "fixed" / "shipped" / before marking ANY gate, test or task passing — and before asserting any fact not yet checked against the live system | `proof-discipline` |
| "reticle" / "verify the flow" / "does it work in the browser" / after ANY UI, route or copy change in a repo with `.reticle.json` (CARSI), before calling it done or releasing it: drives the dev app, `reticle-gate.mjs` exit code is the Done evidence | `reticle-verify` |
| "add a check" / "write a test for" / "gate this" / "assert that" / "guard against" / designing any guard or assertion — BEFORE the control exists. Answers: will this FIRE when the defect is present? | `control-design` |
| "add it to the fixture" / "paste the token" / "retrieve it from the dashboard" / "so it still boots" / "generate a default if unset" / any test, runbook or startup branch that names a credential. Answers: does anything have to TOUCH the secret? | `credential-custody` |
| "confirmed" / "nothing found" / "scanned clean" / "no matches" / "sampled" / "-maxdepth" / "--include" / "the broad search timed out" / planting a canary / narrowing a search / enumerating a guarded surface. Answers: what did it LOOK AT, and what may I claim? | `control-scope` |
| "already failing" / "pre-existing" / "same before and after" / "not caused by my change" / "just the environment" / "skipped" / "no results" / "it was already red" / reading ANY verdict you did not write — the read-path half of `control-design`, for when its result IS read | `control-readout` |
| /goal Stop-hook re-fires the same "Condition unsatisfied" verdict across turns / unsatisfiable goal loop / judge won't pass on structurally-blocked residual / stop-start with no state change | `goal-circuit-breaker` |
| "/session-handoff" / handoff before stopping/switching/PR/handing to another agent | `session-handoff` |
| "/resume-from-handoff" / pick up from a prior handoff, verify state, continue | `resume-from-handoff` |
| "campaign" / "GTM" / "launch plan" / "positioning" / "landing page" / "blog post" / "email sequence" | `marketing-orchestrator` |
| "SEO" / "keyword research" / "rank check" / "backlinks" / "competitor analysis" / "site audit" / "content gap" | `seo` |
| "/geo" / "GEO" / "generative engine optimization" / "AI search visibility" / "ChatGPT/Perplexity/Gemini citations" / "AI Overviews" / "llms.txt" | `geo-optimization` |
| "AI website" / "build an AI website" / "GBP to site" / "turn this Google Business Profile into a website" / "AI-website for {business}" | `ai-website` |
| "AI communication intelligence" / "agents talking to each other" / "cross-specialist" / "specialists consult each other" / "get input from all relevant specialists" / "council" | `specialist-council` |
| "HeyGen" / "avatar video" / "talking head" / "AI presenter" / "spokesperson video" / "hyperframes" | `heygen-director` |
| "autonomy ladder" / "autonomy gate" / "can the agent do X autonomously" / "gate this action" / "should this escalate" / multi-move executor design | `autonomy-ladder` |
| "E-E-A-T" / "EEAT" / "experience expertise authoritativeness trust" / "trust signals" / "author authority" / "does this look credible" | `eeat` |
| "write/draft copy" / "post" / "caption" / "email sequence" / "landing page" / "ad copy" / "headline" / "thought leadership" / ANY client-or-public-facing words before they ship | `nexus-copywriter` |
| "what do we know about" / "have we decided" / "is there prior context" / recall from the wiki / ground this in the vault / ANY question or plan that could turn on prior estate context | `nexus-recall` |
| "search for" / "look up" / "find out" / "what's the latest on" / "who is" / any web question not answerable from context or the vault | `nexus-search` |
| a pasted URL / "read this page" / "extract" / "scrape" / "grab the content" / "summarise this link" / a list of links to process | `nexus-extract` |
| "research" / "deep dive" / "look into" / "competitive landscape" / "build me a picture of" / any question one search cannot honestly answer | `nexus-research` |
| "enrich this list" / "fill in the details for" / "build me a table of" / a CSV or list of companies/people/domains needing columns completed | `nexus-enrich` |
| "send invoice" / "stripe link" / "bill {client} deposit" / "set up billing" | `stripe-milestone-invoice` |
| "onboard {client}" / "spin up portal for" / "new client setup" | `client-portal-provision` |
| "scope statement" / "SOW" / "draft scope" | `sow-draft` |
| "scheduled task" / "cron" / "cron job for Claude" | `curator-scheduled-tasks` |
| "deploy" / "CI/CD" / "merging PRs" / "tunnel" / "LaunchAgent" | `curator-deployment` |
| `git push` / `gh pr create` / `gh pr ready` / `gh pr merge` / opening or updating any pull request | `pr-release-gate` |
| "quality checks failed" / "PR is unstable" / "emoji guard" / "lucide guard" / "au-english" / "check:no-emoji" / "green locally red in CI" / BEFORE any push in RestoreAssist — runs the ~10 extra CI Quality-Checks guards the release-gate recorder misses, so a locally-green branch never opens UNSTABLE | `ci-quality-parity` |
| "security review" / "PR review" / "pressure-test" / "adversarial review" | `opus-adversary` |
| "grill with docs" / "ubiquitous language" / "what's the right term" | `grill-with-docs` |
| "grill me" / "interview me" / "stress-test this plan" / "find the rabbit holes" — sketch before code | `grill-me` |
| "viral" / "short-form" / "reel" / "TikTok" / "YouTube Shorts" / "Instagram Reels" / "hook" / "repurpose" / "1→8" / "UGC clip" / "short video" | `nexus-viral` |
| "ingest wiki" / "session learnings" / "update brain" | `wiki-ingest` |
| "adopt the second brain standard" / "index this knowledge tree" / "put {repo/bot} under the second brain" / knowledge-base adoption | `second-brain-adopt` |
| "/pantheon" / "convene the council on" / "what would the greats say" / contested high-stakes decision needing sourced minds | `pantheon` |
| "/forge" / "forge a skill" / "turn this verdict into a skill" / "build a skill for" | `forge` |
| "/wiki-growth" / "audit the wiki" / "challenge the vault ideas" / "grow the knowledge base" | `wiki-growth` |
| "nexus prompt" / "nexus wrapper" / dispatch a task to a sub-Fable model (Opus/Sonnet/Haiku subagent, SDK, other CLI) at full discipline | `nexus` |
| second task in a domain an agent already served / iterate-review loops / "resume the agent" / warm specialist / before any follow-up sub-agent spawn | `persistent-subagents` |
| "Browser extension is not connected" / list_connected_browsers empty / new-machine Chrome setup for Claude / claude.ai account mismatch | `chrome-account-align` |
| "write a skill" / "review this skill" / "skill standard" / "skill frontmatter" / authoring or editing any skill | `skill-authoring-standard` |
| "/new-feature" / starting ANY feature, fix or task / "work on this in parallel" / before writing a line of code — one worktree + one branch per task, cut from `origin/main`, never build on main | `new-feature` |
| "/unslop" / before committing, posting or sending ANY text a person reads (commit message, PR title/body, README, doc, code comment, the closing reply) — strips em dashes, hedging, puffery and bold-label lists | `unslop` |
| "actions vs services" / "this logic is duplicated across flows" / "where does this belong" / adding a feature that shares mechanics with an existing one | `code-structure` |
| "install this repo/skills" / "add these skills" / any outside skill or tool / "are we bloating the context" / "is this skill still needed" / the daily skill-watch report | `skill-watch` |
| "/context-cockpit" / "audit my context" / "trim MCP tools" / "why is this session heavy" / "clear vs compact" / model ladder / red MCP | `context-cockpit` |
| "use both machines" / "use the fleet" / "use the mini" / "split the work" / "use all the compute" / adding a node / ANY task big enough that one box is the bottleneck — founder directive 2026-07-29 | `fleet-compute` |
| "Mac Mini disk" / "Macintosh HD is full" / "save on the external drive" / "don't write models to internal SSD" / Ollama/HF/Codex/Docker paths on Phills-Mac-mini | `mac-mini-external-storage` |
| "/crew" / "dispatch the crew" / "run the roles on this" / work wanting several independent lenses at once (map + plan + build + verify + review + security + CI + release) with a live view of what each is doing | `crew` |
| "which skills do I need" / before a multi-domain task when the right skills aren't obvious / about to read the 243-skill README to decide / prevent context bloat by loading only the skills a task earns (then check them in) | `skill-selector` |
| "test scenario" / "QA gate" / "ship gate" / "PASS or FAIL" | `qa-lead` |
| "decision" / "Board review" / "go or no-go" / "help me decide" / "should we" | `ceo-board` |
| "/deep-loop" / "deep dive on {topic}" / "research {topic} deeply with current data" / iterative MoA/swarm research / "watch this topic" | `deep-loop` |
| "/build-tournament" / "compete mode" / "tournament this build" / high-stakes page/component/app where contestants should compete (creative-variant briefs stay with `output-tournament`) | `build-tournament` |
| "/gauntlet-loop" / "gauntlet this" / "loop until it beats X" / want a paste-ready prompt that holds a fresh session to a real named bar (upstream of the build; `build-tournament` runs the contest itself) | `gauntlet-loop` |
| "/gauntlet-ship" / "ship the backlog" / "get X production ready" / "grind the go-live list" / "what's blocking launch and fix it" — gauntlet whose bar is a production-observable gate per item, ranked by what blocks selling. Use instead of `gauntlet-loop` whenever the goal is launch rather than beating a rival | `gauntlet-ship` |
| "/shipyard" / "run overnight" / "clear the shelf" / "finish these PRs" / "get this from spec to merge-ready" — queue runner: worktree → gates → review → receipt → draft PR, parks after 3 review FAILs, morning report | `shipyard` |
| "/inbox-triage" / "triage my inbox" / "morning email pass" / "what's in my email" | `inbox-triage` |
| "/daily-intel-brief" / "morning brief" / "what moved overnight" / "what's trending in {domain} today" | `daily-intel-brief` |
| "/content-cascade" / "repurpose this video into posts" / "cascade the new {brand} video" / video→blog/LinkedIn/X | `content-cascade` |
| "/nexus-scientific" / any scientific/research task — genomics, single-cell, RNA-seq, cheminformatics, drug discovery, docking, proteomics, clinical/EHR, medical imaging, materials, physics/astronomy/quantum, stats + scientific ML, geospatial — or the research workflow itself (literature review, hypothesis generation, experimental design, peer review, grants, scientific writing/figures/posters/slides). Also any named scientific library or database (rdkit, scanpy, biopython, astropy, qiskit, pymc…) | `nexus-scientific` |
| "Mobbin" / "UI reference" / "design inspiration" / BEFORE any UI build — founder directive 2026-07-13 | `mobbin-ui-patterns` |
| "SwiftUI" / "iOS app UI" / "Liquid Glass" / "iPhone Duo" / "foldable" / adaptive layout in an Apple app | `swiftui-liquid-glass` (glass look) · `swiftui-iphone-duo` (window sizes, fold) |
| "/impeccable" / "/impeccable audit\|critique\|polish\|craft <target>" / de-AI-slop a frontend / "make this design bolder/quieter" (Mobbin-first still applies) | `impeccable` |
| "build/make/design me a {deck / poster / web page / report / brand look / prototype}" from a short, underspecified prompt | `creative-director` |

Plaud recordings: `plaud-shared` first, then `plaud-browse` / `plaud-find` / `plaud-read` / `plaud-digest` / `plaud-followup` / `plaud-export` by intent.
gstack planning (adapted, Pilot): idea / "is this worth building" → `gs-office-hours`; review a plan's scope → `gs-plan-ceo-review`; its architecture → `gs-plan-eng-review`; "make the decisions for me" → `gs-autoplan`; lock edits to one folder → `gs-freeze`. Long unattended runs follow `shipyard/references/autonomous-run-contract.md`.
Diagrams (architecture diagram / "show me the architecture" / system layout / workflow / sequence / data flow / state machine / Mermaid): `archify` — validated standalone HTML; `deliver` + `visual-check` are the Done evidence.
Browser work (automate / UI review / debug / QA a page): `browser-routing` — routes across claude-in-chrome, chrome-devtools MCP, `browser-harness`, the `playwright-cli` skill and the Playwright MCP, and carries the Fable 5 browser rules. (`vibetest` was replaced by `playwright-cli` on 24/09/2026; `browser-harness` is a symlink to `~/Developer/browser-harness`, so it resolves on the Mini and is dangling on Windows.)
Vercel prod incidents: `vercel-prod-debug` — "production is down" / all `/api` 500 but pages 200 / deploy URL 401 / CLI deploy succeeded but live domain stale / smoke test red against prod alias.

## Deprecated aliases (redirect to canonical above)

`remotion-orchestrator`, `video-orchestrator` → `video-director` · `codex-adversarial` → `adversarial-review` · `semrush` → `seo` · `remotion-colour-family` → `remotion-designer`

All five are gone from disk (2026-08-29) — these rows redirect prose, not live skills. `codex-adversarial` pointed at `opus-adversary` until 2026-08-29; wrong, because that is the Claude-native reviewer and sending the cross-vendor escalation back to it collapses the independence the gate exists for.

## The Library

- Full skill inventory (grouped by domain): `~/.claude/skills/README.md` — read on demand.
- External connections (APIs / CLIs / MCPs / credential locations): `~/.claude/skills/library/connections.md` — read on demand.
- **Before claiming ANY credential is missing, run `find-cred <service>`** (`~/.claude/bin/find-cred`). It sweeps all 7 stores — shell env, every `.env*` under `$HOME`, 1Password (3 vaults, by name AND key shape), Keychain, GitHub secret names, Vercel env names, `connections.md`. Exit 2 + `INCOMPLETE` means a store could not be searched: that is never evidence of absence. `--live` reports which keys still work without printing one.
- Catalog hygiene rules (3-place rule, lifecycle buckets): `~/.claude/skills/CLAUDE.md`.
- Maintained on consolidation events, not per-skill-edit. 200-line soft cap on SKILL.md per [[feedback-tight-code]].
- **`updated:` date convention** — the frontmatter `updated:` reflects the last time this router or the README catalog was reconciled (new entry-point, deprecation, or a count/date refresh), NOT every skill body edit. Bump it whenever you change a router row or the README skill count.
