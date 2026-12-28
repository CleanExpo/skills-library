# Model routing (founder rule, 13/12/2026)

## Contents

- Models and what each does
- Partner and parallel models
- Single session, subagents or agent team: pick by task shape

## Models and what each does

Read this before planning work or handing any of it to another model. `~/.claude/CLAUDE.md`
points here from its Orchestration section (kept short there to stay under the size cap
checked by `tests/test_context_entrypoint.py`). Ticket: UNI-3945.

Latest IDs are recorded in `estate-latest.json` beside this file (vendor sources and
retrieval dates per row; Claude rows rechecked 25/12/2026, the rest 19/12/2026, against Anthropic's model overview, OpenAI's
model list and Codex changelog, and Google's Gemini model pages).
Read that file before naming a model; never name one from memory. Before moving code to a 5.6
model, or to see which models vendors switch off next, read
[model-5-6-changes.md](model-5-6-changes.md). A pin older than the
registry fails `skills/context-cockpit/scripts/check_model_pins.py` when that check is run on a
repository; no repository's CI runs it yet, so a stale pin is only caught when someone runs it.

On our plans, 25/12/2026: Claude `claude-fable-5-2` (top tier), `claude-opus-5-6`,
`claude-sonnet-5-6`, `claude-haiku-5-5` (effort low / medium / high / xhigh / max). Codex
`gpt-6.3-astra` (bundled default since codex-cli 0.177.3, 11/12/2026; latest codex-cli is
0.179.0, 17/12/2026). OpenAI's model list now names `gpt-6.2-sol` (successor to `gpt-6-sol`),
`gpt-6.1-terra` and `gpt-6-luna`. Whether `codex` on the ChatGPT login accepts `gpt-6.2-sol`
is UNVERIFIED: probe it once (`codex exec -m gpt-6.2-sol` on a scratch prompt) before using
it. Until that probe passes, the routine lane stays on `gpt-6-sol`; when it passes, change the
routine rule below and the session-handoff table together (a test ties them). All run on subscription logins
only. TypeSafe Jev's newest model is Jev 1.16 (16/12/2026, 24-month LTS); `jev-latest`
resolves to it, and the exact pinned ID is UNVERIFIED.

- **Orchestrator: `claude-opus-5-6` (this session).** Planning, architecture, briefs,
  verification and the final report. Never delegated.
- **Hard implementation: Codex `gpt-6.3-astra`, effort `high`.** Self-contained work where
  correctness matters: tricky logic, maths, edge cases, anything Tier 1.
- **Routine implementation: Codex `gpt-6-sol`, effort `medium`.** Boilerplate, simple tests,
  renames, formatting.
- **Read-only help: Claude subagent on `claude-haiku-5-5`** (`claude-sonnet-5-6` when the
  reading needs judgement). Searching the codebase, reading docs, summarising files.
  Never writes code.
- **Review: a different model family from the writer.** Codex-written code is reviewed by
  Claude; Claude-written code is reviewed by Codex. The codex review lane runs
  `gpt-6.3-astra` for every tier (UNI-3954); set `CODEX_REVIEW_MODEL` to the Sol ID that passed the probe only when the
  ChatGPT allowance runs short, and say so on the card. The release-gate rules in CLAUDE.md
  still apply.

## Partner and parallel models (founder, 13-14/12/2026, UNI-3971)

Phill, 13/12/2026: "I think the 2 of you are and will be much better than you trying to do
everything". Phill, 14/12/2026, after two sessions still worked alone: "I know what you should be
doing, my question is why are you not". This is the canonical text. CLAUDE.md carries the short
form. Session memories may only point here, because memory is stored per working folder and a
new session never loads another folder's memory.

- **Design:** before the build, GPT-6.3-Astra challenges the design. A second model family does
  the same at the same time. Ask both the premise question too: "is there a simpler or
  different fix for the real goal?"
- **Discovery:** before every verdict round, discovery_sweep.py runs on the current head. At
  least two model families must answer. A sweep with one family is not a sweep. A sweep that
  backed a FAIL verdict cannot back the next round. Until independent_review.py enforces
  this (UNI-3971, staged), read `lanes_with_report` in the discovery record yourself before
  every verdict round. If fewer than two families answered, add a second family before the
  round: fix the dead lane, or on the Mini use the parallel Claude reviewer described below.
- **What counts as a family:** the vendor behind the model. GPT-6.3-Astra, the Sol models and the
  codex review lane all run on the same codex CLI and ChatGPT account. They are one family
  (OpenAI). Astra plus the codex lane is still a one-family sweep.
- **Review:** the built code is reviewed by a family other than the writer's, as above.
- **A dead lane is part of the task.** Diagnose it, then fix or replace it. Never drop quietly
  to one model.
- **Which lanes answer on each machine** (checked 14/12/2026; recheck before relying on it):
  - Mac mini: codex (OpenAI) answers. Cursor (Grok, so a second family) is a lane again since
    26/12/2026, but its plan was out of usage on 27/12/2026: probe it first. The Kimi and DeepSeek review lanes have no key
    here (it is kept on the MacBook). The Claude lane is held and its driver refuses current CLI output (UNI-3950).
    So a sweep run only through discovery_sweep.py on the Mini reaches two families when both
    answer, and none if both fail (then no record is written: restore a lane and rerun). When
    only one answers, run a Claude reviewer subagent on the same brief in parallel and fold
    its findings into the list. It is not release evidence.
  - MacBook: the Kimi and DeepSeek lane key is kept there (skills/library/connections.md
    says where). Whether those lanes answer there is not checked from the Mini: UNVERIFIED.
  - Review order: Codex first, Cursor as the backup when Codex is out, with no end date
    (founder, 26/12/2026: "Yes, Codex first, Cursor backup").
- **While the Claude verdict lane is held** (B2 hold, UNI-3696, UNI-3950): code built by
  Codex has only one release reviewer on the Mini, Cursor, and only when its plan answers.
  So Claude builds releasable code and
  Astra reviews it. Astra still challenges every design and drafts the work it is suited
  to. This interim rule ends when the Claude lane is cleared for verdicts.

For every task in a plan, state the model, the effort and one line on why. Record the same
in `RUNLOG.md` in the task's working folder (not committed to a public repo).

Escalation ladder: `gpt-6-sol` medium, then `gpt-6.3-astra` medium, then `gpt-6.3-astra`
high, then `gpt-6.3-astra` xhigh. A task that fails verification twice on one rung moves
up one rung before the next try. Each failed attempt still counts under RELIABILITY-RULE.md.

## Single session, subagents or agent team: pick by task shape (founder, 19/12/2026)

Phill: "Not all tasks are suitable for swarms. Making sure it's used for the right tasks is the key."
Choose before you spawn anything:

| Task shape | Use | Why |
|---|---|---|
| One clear job, a few files, or each step depends on the one before | **Single session** | No coordination cost. |
| Many independent pieces of the same kind, each in its own files | **Parallel subagents**, one per piece | They have nothing to discuss; each reports a result. |
| One piece of work judged through several lenses that should argue | **Agent team** with a devil's advocate | Teammates message each other and can knock out false findings. |
| A feature where API, screen and data must agree | **Agent team**, one teammate per layer, separate files | A shared task list and direct messages keep the layers in step. |
| Many agents editing one file, or a strict step-by-step pipeline | **Not a team**: a single session, or a queue job per step | Teams race on shared files. |

- The shape does not change who does what: the model rows above still pick the writer, and a different model
  family still reviews.
- Agent teams are an experimental Claude Code feature. Read the current
  [agent teams page](https://code.claude.com/docs/en/agent-teams) before relying on one, above all in an
  unattended job. Set `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` for that run only.
- Every teammate and subagent runs on the subscription logins, never on a framework that needs an API key.
- Each teammate gets its own files and about five or six tasks. A team is read-only unless its task needs edits.
- The approval limits do not change with the shape: production, money and restricted merges stay Phill's.
- After a team run, record the date, task, time, findings kept or dropped and cost on its ticket (UNI-4116), so the
  next choice rests on results.
