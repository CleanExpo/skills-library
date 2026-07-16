# The Library — cross-agent consumption guide

This repo is the canonical Library for all Unite Group machines and agents: skills, an intent router, and a connections registry. Everything is plain Markdown — any model can read it. Nothing here is loaded wholesale; cards are checked out on demand.

## What lives where

- `skills/index.md` — always-loaded router (≤60 lines): intent → canonical skill.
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
| Hermes / custom agents | Point the system prompt at the cloned repo path; inject only `skills/index.md` and fetch SKILL.md bodies on demand. |
| Any other model | It's Markdown. Read `skills/index.md` first; follow links. |

## Rules (apply to every agent)

1. Never inline a SKILL.md body into an always-loaded prompt file. Check out, use, let it fall out of context.
2. Credentials are NEVER stored here — `connections.md` records *where* they live (env vars, `~/.hermes/.env`, OAuth token files), not values.
3. Edits flow through git: commit with a message, push. Machines sync by pulling; last-write-wins, no merge ceremony for doc files.
4. New skill = dir + frontmatter + one line in `skills/README.md` (3-place rule). New connection = one row in `library/connections.md`.

## Known portability gaps

Some skills are symlinks into machine-local checkouts (`marketing-*` → Pi-CEO/Pi-Dev-Ops, `browser-harness` → ~/Developer, `cua-driver` → /Applications, `composio-cli` → ~/.agents). On machines without those targets the links dangle and the skill is simply unavailable — degrade gracefully, don't fail. Canonical fix when it matters: vendor the SKILL.md into this repo. Symlink targets must be **relative** (`../../.agents/skills/x`), never a machine-absolute `/Users/<name>/...` literal — an absolute path resolves on exactly one machine and silently dangles on every other. (2026-07-16: four skill symlinks — `supabase`, `supabase-postgres-best-practices`, plus others — carried hardcoded `/Users/phill-mac/...` targets and were dead on this laptop.)

## Enforcement wiring is NOT synced by this repo — install it, don't assume it (2026-07-16)

`.gitignore` blanket-ignores everything here except an allowlist (`CLAUDE.md`, `AGENTS.md`, `FABLE_PLAYBOOK.md`, `bootstrap.sh`, `skills/`). **`~/.claude/hooks/` and `~/.claude/settings.json` are therefore NOT tracked and never sync between machines.** This is the root cause of the "it works on the Mini but not here" class of failure: the four-layer enforcement loop (below) can be live on one machine and entirely absent on another, so the only thing checking the controller is the controller itself.

**The contract, from this moment on:** any enforcement hook must ship as a synced, idempotent installer under `skills/<guard>/install/` and be wired into the local `settings.json` by `bootstrap.sh` on every machine — exactly like `skills/forge/install/install-evidence-gate.py` and `skills/standards-guard/install/install-standards-egress-gate.py` already do. Never leave enforcement as loose files in `hooks/` and assume they propagate. A hook that isn't installed by `bootstrap.sh` does not exist on a fresh machine.

**The four-layer enforcement loop** (Pi-CEO Board directive 2026-05-15), all reading/writing `~/Pi-CEO/.harness/swarm/`:
- **L1 inject** — `hooks/discipline/decision_rights_matrix.py` (UserPromptSubmit): injects the Decision-Rights Matrix + last-turn violation summary (read from `controller-violations.jsonl`) + any `pending-rewrite.json` verdict.
- **L2 critique** — `hooks/discipline/founder_voice_critique.py`: CLI/diagnostic transcript scanner (Margot's weekly trend), not a real-time hook.
- **L3+4 log** — `hooks/discipline/violation_log.py` (Stop): pattern-detects discipline violations on emit, appends to `controller-violations.jsonl` (the data source L1 reflects back).
- **L6 panel+veto** — `hooks/Stop/03_quality_gate.py` forks three `hooks/discipline/reviewer.py` roles (qa-lead / brand-guardian / contrarian) via `claude --print --model haiku`, minority-veto → `pending-rewrite.json`, which L1 injects as a REWRITE-REQUIRED block next turn.
Plus `hooks/Stop/04_evidence_gate.py` (blocks pure-narrative "done") and `hooks/PreToolUse/standards_claim_egress_gate.py` (fails closed on unverified standards claims). The Mini has run this loop for 8,357+ verdicts; other machines must be installer-wired to match.
