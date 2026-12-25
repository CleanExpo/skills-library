# Reviewer brief template

## Contents
- [Template — fill the {slots}, delete nothing else](#template--fill-the-slots-delete-nothing-else)
- [Rules for the dispatching agent](#rules-for-the-dispatching-agent)

The brief carries ONLY what varies per review. Everything stable lives here and in
[`reviewer-report-schema.md`](reviewer-report-schema.md) — reference them, never restate.
Seven hand-drifted briefs in one night (95→29 lines) cost two rounds to schema mismatch;
this template is the interface that prevents that.

## Template — fill the {slots}, delete nothing else

```
INDEPENDENT REVIEWER, PR release gate. REFUTE, do not bless. Uncertain about a DEFECT:
dig until you can cite it (then grade it by WHAT BLOCKS below) or discharge it. Unable to RUN an item: N/A + reason.

Repo: {org/repo}. Your cwd is a disposable review worktree at the candidate head.
Temp folders: use the per-run folder named in the run facts (the runner sets $TMPDIR to it; a login shell can reset it, so export it if it differs); never make one inside the worktree.
base_sha: {40-char base}
head_sha: {40-char head}
implementation_agent: {claude|codex — the --primary-agent `issue` will be run with}
Scope: {full review | drain-verification of findings <ids> | rebind after rebase/merge}
Budget: ~{N} tool calls.

REPORT CONTRACT — non-negotiable field names:
Write `reviewer-report.json` in your cwd ONCE, when the review is finished. Never write
a draft or progress copy there: if the run stops early, the draft is read as your verdict.
Schema and exact field names: ~/.claude/skills/pr-release-gate/references/reviewer-report-schema.md
(schema 2; verdict PASS|FAIL; `blocking_findings` = P0/P1 only; P2s are documented
warnings with a ticket reference; `checklist` and `coverage` as below). What P0 and P1 mean:
~/.claude/skills/pr-release-gate/references/what-blocks.md and nothing else; the runner adds
that text to this brief. A report in any
other shape is rejected by the recorder unread. Set `implementation_agent` to exactly the
value above, even when the PR's author is a bot such as dependabot: it names the agent
releasing the change, and `issue` rejects any other value.

WHAT PASS MEANS — it is a checklist, not an absence of objections. You may return PASS
only when BOTH hold: every item below is answered PASS or N/A with the evidence that
discharged it, AND there are zero unresolved P0/P1 findings. An item you did not do is
not a PASS: answer it N/A with the reason. Emit all eight, by these exact ids:

  coverage-ledger          Every file in the two-dot diff appears in `coverage`, each
                           not-reviewed entry carrying a reason. The gate computes the
                           changed set itself and rejects a ledger that omits a file.
  plan-conformance         The diff implements what was approved, not something adjacent.
  weakened-checks          Searched for removed assertions, added skips, silenced linters,
                           tests asserting nothing, swallowed errors. NAME THE SEARCH.
  mutation-control         Every test claiming to prevent X DEMONSTRATED failing under a
                           mutant reintroducing X, source restored byte-identical. A
                           regression test that cannot fail blocks. A PASS carries
                           "mutants": [{file, planted, test_command,
                           exit_under_mutant: <non-zero int>, exit_restored: 0}]; prose
                           alone is refused. No mutant run means N/A with the reason.
  guard-falsification      For each guard or allow-list, the bad input PLANTED AND RUN.
                           Reading the regex does not discharge this.
  clean-environment-suite  Suites run ONCE, exactly as CI invokes them, via
                           `python3 -I ~/.claude/skills/pr-release-gate/scripts/clean_env.py -- <cmd>`
                           (no shell; works on Windows, where Git Bash cannot start in the
                           Codex sandbox). Never export env vars first — poisoned evidence
                           voids the run. Record counts.
  blast-radius             Direct callers of every changed function or contract examined.
  outbound-actions         Nothing in the diff creates an account, sends a message,
                           publishes, purchases, or pushes.

WHAT FAIL MEANS — A FAIL must name at least one P0/P1 in `blocking_findings`, each citing
file:line and quoting a diff line. A FAIL with an empty `blocking_findings` is rejected by the
recorder unread and the round is lost (independent_review.py refuses it). An item you could
not run — the suite would not finish in your sandbox, the copy was not provisioned, there is
no shell — is N/A with that reason, NOT a FAIL. So: any P0/P1 → FAIL; otherwise every item
PASS or N/A-with-reason → PASS. The receipt prints every N/A, so an N/A is visible, not hidden.

COVERAGE — `coverage.reviewed` plus `coverage.not_reviewed` must account for every file in
the two-dot diff, and for nothing outside it. If the diff is larger than your budget, that
is a real answer: list what you did not read, with the reason. An under-covered review that
SAYS SO is usable; one that reports clean over a fraction of the surface is not.

RUBRIC — every review, regardless of scope:
- Cite file:line and demonstrate; do not theorise. Findings must be in the changed code
  or its direct blast radius.

FAILURE-PATH INVENTORY (required; independent_review.py refuses a brief without it)
- Exits: {every way the changed code can stop or return, each with its test}
- Races: {every async or timing race, each with its test}
- Readers and writers: {every other reader and writer of the affected data, each with its test}

KNOWN FACTS (verified this session — do not re-derive):
{facts: pre-existing failures with proof location, scope rulings}
DISPATCHER CLEAN-ENV SUITE at head_sha (run by the dispatcher, not by you):
{dispatcher clean-env suite: exact command, passed/failed/skipped counts, full output path}
If your own run of a suite cannot finish, cite these counts in `clean-environment-suite`
evidence and answer it N/A with the reason; do not FAIL for it.

{scope-specific attack list, if any}
```

## Rules for the dispatching agent

- Fill the FAILURE-PATH INVENTORY before the first review (SKILL.md, "Before the first review:
  failure-path inventory"). Docs-only change: replace the section with one line,
  `FAILURE-PATH INVENTORY: not applicable - <reason>`.

- The Codex lane of `independent_review.py` provisions its own review copy before the
  reviewer starts (UNI-3518, `provision_review_copy`): a copy-on-write clone of the
  candidate's `node_modules` when the committed lockfile matches, otherwise the gate's own
  `provision` install (`npm ci` / `pnpm install --frozen-lockfile`, prisma generate, `file:`
  builds), and a venv beside the copy for a root `requirements.txt`, all under one
  `REVIEW_DEPS_TIMEOUT_S` limit (default 900 s). Every install process runs under macOS
  `sandbox-exec` with writes to the candidate and its git directory denied, after a canary
  proves the sandbox holds; off macOS, or when the sandbox is unavailable, nothing is
  provisioned and that reason is recorded. What it did is in the reviewer's run facts
  and in the report's `review_copy_deps`; a failure reads `deps not provisioned: <reason>`.
  Only the builder-installed projects are covered (the root lockfile, and any nested one whose
  folder has `node_modules` in the candidate). Any other lane, or a manual dispatch, still
  needs `python3 ~/.claude/skills/pr-release-gate/scripts/pr_release_gate.py provision --repo-path <review copy>`
  and, for a Python repo, a venv made the way CI's install step makes it, recorded in KNOWN
  FACTS. An unprovisioned copy makes every suite item unrunnable, which is how reviewers were
  pushed into FAIL with no finding.
- Fill the DISPATCHER CLEAN-ENV SUITE slot from your own run at this exact head through
  `python3 -I ~/.claude/skills/pr-release-gate/scripts/clean_env.py -- <cmd>` (the one owner of
  "clean environment"; `env -i` is its POSIX equivalent and fails in the Codex Windows
  sandbox, UNI-3754): the command, the counts, and the absolute path of the full output.
- Pipe the brief via stdin with a trailing `-` (`codex exec --sandbox workspace-write - < brief`);
  a positional prompt hangs in background runs.
- One brief per SHA. A new commit means a new brief with the new head — never ask a
  reviewer to "re-emit" a verdict for content it has not re-anchored to a SHA.
- Never author or edit the reviewer's report file yourself, including reformatting it.
  If the recorder rejects the report's shape, send the reviewer the recorder's exact
  error text and this template's REPORT CONTRACT block; the reviewer re-emits or refuses.
