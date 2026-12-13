# Model routing (founder rule, 13/12/2026)

Read this before planning work or handing any of it to another model. `~/.claude/CLAUDE.md`
points here from its Orchestration section (kept short there to stay under the size cap
checked by `tests/test_context_entrypoint.py`). Ticket: UNI-3945.

Only these models exist on our plans (checked 13/12/2026; recheck before naming a new one):
Claude `claude-fable-5-2`, `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`
(effort low / medium / high / xhigh / max). Codex `gpt-6.3-astra` (needs codex-cli 0.177.3+;
not on the PC yet), `gpt-6-sol`, `gpt-6-luna` and the older ids in `~/.codex/models_cache.json`
(effort low to ultra; luna to max). All run on subscription logins only.

- **Orchestrator: `claude-opus-5-5` (this session).** Planning, architecture, briefs,
  verification and the final report. Never delegated.
- **Hard implementation: Codex `gpt-6.3-astra`, effort `high`.** Self-contained work where
  correctness matters: tricky logic, maths, edge cases, anything Tier 1.
- **Routine implementation: Codex `gpt-6-sol`, effort `medium`.** Boilerplate, simple tests,
  renames, formatting.
- **Read-only help: Claude subagent on `claude-haiku-5-5`** (`claude-sonnet-5-5` when the
  reading needs judgement). Searching the codebase, reading docs, summarising files.
  Never writes code.
- **Review: a different model family from the writer.** Codex-written code is reviewed by
  Claude; Claude-written code is reviewed by Codex (`gpt-6.3-astra` for Tier 1,
  `gpt-6-sol` for Tier 2). The release-gate rules in CLAUDE.md still apply.

For every task in a plan, state the model, the effort and one line on why. Record the same
in `RUNLOG.md` in the task's working folder (not committed to a public repo).

Escalation ladder: `gpt-6-sol` medium, then `gpt-6.3-astra` medium, then `gpt-6.3-astra`
high, then `gpt-6.3-astra` xhigh. A task that fails verification twice on one rung moves
up one rung before the next try. Each failed attempt still counts under RELIABILITY-RULE.md.
