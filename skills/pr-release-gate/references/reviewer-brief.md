# Reviewer brief template

The brief carries ONLY what varies per review. Everything stable lives here and in
[`reviewer-report-schema.md`](reviewer-report-schema.md) — reference them, never restate.
Seven hand-drifted briefs in one night (95→29 lines) cost two rounds to schema mismatch;
this template is the interface that prevents that.

## Template — fill the {slots}, delete nothing else

```
INDEPENDENT REVIEWER, PR release gate. REFUTE, do not bless. Default FAIL when uncertain.

Repo: {org/repo}. Your cwd is a disposable review worktree at the candidate head.
base_sha: {40-char base}
head_sha: {40-char head}
Scope: {full review | drain-verification of findings <ids> | rebind after rebase/merge}
Budget: ~{N} tool calls.

REPORT CONTRACT — non-negotiable field names:
Write `reviewer-report.json` in your cwd EARLY, then revise. Schema and exact field
names: ~/.claude/skills/pr-release-gate/references/reviewer-report-schema.md
(schema 1; verdict PASS|FAIL; `blocking_findings` = P0/P1 only; P2s are documented
warnings with a ticket reference; `reviewed_dimensions` = the standard seven-item list
verbatim). A report in any other shape is rejected by the recorder unread.

RUBRIC — every review, regardless of scope:
- Mutation control: any test claiming to prevent X must be DEMONSTRATED failing under a
  mutant that reintroduces X, then the source restored byte-identical. A regression test
  that cannot fail is P0.
- Clean environment: run suites ONCE, exactly as CI invokes them, via
  `env -i HOME="$HOME" PATH="$PATH" TERM=dumb ...`. Never export env vars first —
  poisoned test evidence voids the run.
- Cite file:line and demonstrate; do not theorise. Findings must be in the changed code
  or its direct blast radius.

KNOWN FACTS (verified this session — do not re-derive):
{facts: pre-existing failures with proof location, suite counts at this head, scope rulings}

{scope-specific attack list, if any}
```

## Rules for the dispatching agent

- Pipe the brief via stdin with a trailing `-` (`codex exec --sandbox workspace-write - < brief`);
  a positional prompt hangs in background runs.
- One brief per SHA. A new commit means a new brief with the new head — never ask a
  reviewer to "re-emit" a verdict for content it has not re-anchored to a SHA.
- Never author or edit the reviewer's report file yourself, including reformatting it.
  If the recorder rejects the report's shape, send the reviewer the recorder's exact
  error text and this template's REPORT CONTRACT block; the reviewer re-emits or refuses.
