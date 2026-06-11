# Library — Connections Registry

Check-out card for external systems. Read on demand, never @include. One line per connection: how to reach it, where auth lives. If a route fails, fall back per `connector-routing` skill (Composio is the cross-environment default; claude.ai connectors are per-account fragile; Desktop MCP is local-only).

## MCP servers (load schemas via ToolSearch, e.g. `select:mcp__plaud__list_files`)

| Connection | Tools / prefix | Auth | Notes |
|---|---|---|---|
| Plaud | `mcp__plaud__*` | OAuth, `~/.plaud/tokens-mcp.json`, `login` tool | Read `plaud-shared` skill first; durations in ms; page_size ≥ 10 |
| Linear | `mcp__claude_ai_Linear__*` | claude.ai connector | Task/ticket source of truth for client work |
| Supabase | `mcp__claude_ai_Supabase__*` | claude.ai connector | Portfolio DBs; prefer local dev before remote migrations |
| Gmail / Calendar / Drive | `mcp__claude_ai_Gmail__*` etc. | claude.ai connector | Drive: personal Gmail needs OAuth refresh-token, NOT service accounts (SA = Workspace Shared Drives only) |
| Stripe | `mcp__claude_ai_Stripe__*` | claude.ai connector; API key in `~/.hermes/.env` | Never ask user to paste keys |
| Margot | `mcp__margot__*` | local | deep_research, image_generate, corpus_status |
| chrome-devtools | `mcp__chrome-devtools__*` | local | Prefer `browser` skill (browser-harness) for general automation |
| vibetest | `mcp__vibetest__*` | local | UI swarm testing |
| semrush / Canva / Figma / M365 / Slack / Plaid | `mcp__semrush__*`, `mcp__claude_ai_*` | per-connector authenticate tool | Auth on first use |
| Telegram | `mcp__plugin_telegram_telegram__*` | plugin | reply/react/edit_message; access via /telegram:access only |

## CLIs (on $PATH unless noted)

| CLI | Invoke | Auth | Notes |
|---|---|---|---|
| browser-harness | `browser-harness <<'PY' ... PY` | uses user's running Chrome | Skill: `browser`. First nav = new_tab(), never goto_url() |
| composio | `composio run/execute/search` | `composio link` per app | Cross-environment default for 3rd-party services |
| nlm | `nlm ...` | Google login | NotebookLM; skill: `nlm-skill` |
| autogit | `autogit on/ship/undo/status` (npm global, pnpm node bin) | git creds | Auto stage→scan→commit→push on agent Stop; OPT-IN per repo via `autogit on` |
| gh | `gh ...` | logged in | GitHub PRs/issues/API |

## APIs / credentials

| What | Where | Notes |
|---|---|---|
| Anthropic API | `ANTHROPIC_API_KEY`, `_3` | `_1`/`_2`/Railway-prod out of credit, `_4` invalid; 1Password has none |
| Stripe (Unite Group) | `~/.hermes/.env` | resolve programmatically, never paste |
| DataForSEO | wired inside `seo*` skills | all SEO data |
| OpenRouter | sub-agent tasks ONLY | per 06-11 mandate: default to Max plans (Anthropic ×2, OpenAI, MiniMax); never burn OpenRouter credit on primary work |

## Planned (not yet built)

- 1Password API broker for client credentials (Synthex auto-login) — per Plaud 06-11 recording.
- Xero ingestion into Unite Group Nexus.
