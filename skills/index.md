---
type: skill-index
updated: 2026-12-18
---

# Skills Index — the top 50

Read on demand when picking a workflow. Say the phrase, get the skill. Anything not listed here is on the shelf: `skill_shelf.mjs find "<task in plain words>"` searches it, `checkout <name>` links one in for one task, `checkin --all` puts it back. Never read the shelf in full.

| Intent / trigger phrase | Skill |
|---|---|
| "/spm" / plan, build, fix, investigate or research anything beyond a one-line answer | `spm` |
| "which skills do I need" / a task needs a skill not listed here · "write a skill" | `skill-selector` · `skill-authoring-standard` |
| "/waterline" / "get this out of my head" · "grill me" / "stress-test this plan" | `waterline` · `grill-me` |
| "/judge" / "should we build this" · "Board review" / "go or no-go" / "help me decide" | `judge` · `ceo-board` |
| "/bench" / "what am I missing" before a spec becomes code · "/wayfinder" too big or foggy for one session | `engineering-requirements` · `wayfinder` |
| "run the goal loop" / "what is the next gap" · "prove it" / "simulate customers" | `goal-loop` · `proving-ground` |
| "/new-feature" / start any feature, fix or task on a worktree off `origin/main` | `new-feature` |
| "/repo-captain" / "run the <repo> PR queue" · "/shipyard" / "run overnight" / "finish these PRs" | `repo-captain` · `shipyard` |
| "make X better" / "beat the current version" · "/tandem" / "two models" / "use Astra" | `gauntlet-loop` · `tandem` |
| before any project change · before claiming done, fixed, deployed or complete | `done-harness` |
| "tests pass" / "it's green" / "verified" · "add a check" / "gate this" | `proof-discipline` · `control-design` |
| `git push` / `gh pr create\|ready\|merge` / any PR action · "can this merge" / auto-merge / conflicts | `pr-release-gate` · `merge-gate` |
| "PR is unstable" / "green locally red in CI" · "production is down" | `ci-quality-parity` · `vercel-prod-debug` |
| "security review" / "review this PR" / "pressure-test" | `opus-adversary` |
| same failure again / a fix that did not stick / "upgrade the system" | `upgrade-system` |
| "/session-handoff" / before stopping · "/resume-from-handoff" | `session-handoff` · `resume-from-handoff` |
| "why is this session heavy" / context, model or prompt change · "where are we" / "what's in flight" | `context-cockpit` · `system-state` |
| start of any task on Phill's machines / "claim before work" | `source-of-truth` |
| "/crew" / "resume the agent" · "use the fleet" / "use both machines" | `crew` · `fleet-compute` |
| "/explore" / "scout this" / long read-only sweep | `explore` |
| names a service, API, connector or credential / "where does the key live" | `library` |
| handing Phill a command to run | `handover-commands` |
| "research" / "deep dive" / "competitive landscape" · "look up" / "who is" | `nexus-research` · `nexus-search` |
| pasted URL / "read this page" / "scrape" · "what do we know about" / "have we decided" | `nexus-extract` · `nexus-recall` |
| "ingest wiki" / "update brain" | `wiki-ingest` |
| "campaign" / "GTM" / "positioning" · "write copy" / "post" / any public words | `marketing-orchestrator` · `nexus-copywriter` |
| "SEO" / "keywords" / "backlinks" · "GEO" / "AI search visibility" | `seo` · `geo-optimization` |
| "make a video" / explainer / promo · "build me a deck / poster / page" | `video-director` · `creative-director` |
| "/impeccable" / de-slop a frontend · "/unslop" / "doesn't sound like AI" / "make it sound human" / before sending any text a person reads | `impeccable` · `unslop` |
| a draft email or message for Phill to send | `draft-guard` |
| "send invoice" / "stripe link" | `stripe-milestone-invoice` |

Diagrams ("draw the architecture" / workflow / Mermaid) → `archify`. Retired names now on the shelf: find them with `skill_shelf.mjs find`. Long unattended runs follow `shipyard/references/autonomous-run-contract.md`.

## The Library

- "which credential" / "where does the key live": read `~/.claude/skills/library/connections.md`, and **before claiming ANY credential is missing, run `find-cred <service>`**. Exit 2 + `INCOMPLETE` means a store could not be searched: never evidence of absence.
- `updated:` bumps whenever a router row changes.
