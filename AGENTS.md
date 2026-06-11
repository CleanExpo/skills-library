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

Some skills are symlinks into machine-local checkouts (`marketing-*` → Pi-CEO/Pi-Dev-Ops, `browser-harness` → ~/Developer, `cua-driver` → /Applications, `composio-cli` → ~/.agents). On machines without those targets the links dangle and the skill is simply unavailable — degrade gracefully, don't fail. Canonical fix when it matters: vendor the SKILL.md into this repo.
