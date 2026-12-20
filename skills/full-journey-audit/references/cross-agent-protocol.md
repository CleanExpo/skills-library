# Cross-agent protocol: Claude Code builds, Cursor proves (or the reverse)

Why: one model checking its own work misses the same things twice. Phill's rule: neither agent's word alone is evidence of done.

## Roles
| | Builder | Verifier |
|---|---|---|
| Who | Claude Code (Mac lane) | Cursor: `cursor-agent --print --force --model <NAMED non-Claude model>` (Mini lane notes say which; e.g. grok or gpt), or Codex when Cursor is out |
| Where | the app repo, a feature branch | a FRESH clone of the builder's branch in its own folder (never the builder's worktree) |
| Writes | tests (locked), fixes, matrix `claude` fields | its own run results, matrix `cursor` fields, disagreements |

Never use `--model auto`: Cursor may route auto to a Claude model, which makes it self-approval. Record the model the response
reports (the run log), not the model asked for. `matrix.py` fails any row whose verifier model is unnamed or the same family.

## The verifier's brief (paste, filling the brackets)
> You are the independent verifier for [app] at commit [sha]. Do not trust the builder's notes. From this fresh clone: install,
> run the app's check script, run `npx playwright test e2e/journeys` on desktop, tablet and mobile against [base URL] with the
> test accounts in env. For each journey in audit/journeys.md, try to break it: bad input, reload, logout/login, double submit,
> other roles. Write audit/verifier/[journey-id].json: {"result": "pass"|"fail", "model": "<model the CLI reported>",
> "evidence": "<path>", "notes": "..."}. If you disagree with a builder PASS, write the exact command that shows the failure.

## Disagreements
Each goes into the row's `disagreements` list: {topic, builder_says, verifier_says, repro_command, resolved_by}. Resolution is
only ever a re-run of `repro_command` by the side that did not write it; `resolved_by` names that run's log. No resolution, no PASS.
