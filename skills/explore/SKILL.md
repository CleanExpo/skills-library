---
name: explore
description: Routes scouting, exploring and first-pass research to the Haiku-pinned Explore agent so the lead model spends tokens on decisions, not on reading. Use when a task needs a sweep across many files or folders, a long trawl through logs or notes, "find where", "how does X work", "what calls this", a list of sources on a topic, or any search whose raw output the lead does not need to see.
---

# explore — scouting on Haiku

`agents/Explore.md` replaces Claude Code's built-in Explore agent with a read-only scout
pinned to the `haiku` alias. Every `Agent` call with `subagent_type: "Explore"` now runs on
Haiku unless the call names another model. Measured on 17/11/2026: the built-in ran on the
lead's Opus model and read about 85,000 tokens of context per scout; the replacement ran on
Haiku and read about 20,000, because it loads six tools and no CLAUDE.md. Evidence and the probe: [`references/proof.md`](references/proof.md).

## 1. Decide: scout or not

Send it to Explore when all three hold:

- the work is finding and reading, not deciding;
- the raw output is large or noisy and only the conclusion matters;
- a wrong answer would be caught, because you will reopen the source before acting on it.

Keep it on the lead, or pass a stronger model, when the work is a review, an audit, a plan, a
security or data-safety judgement, or anything that produces a verdict. Haiku scouts; it does
not judge.

**Complete when:** the task is classed as scout work, or kept with a stated reason.

## 2. Brief it

The scout starts with no context and, by design, without CLAUDE.md. The brief is all it has.
Give it:

- the question in one sentence, and what the answer will be used for;
- the scope: which folders, repositories, stores or sites, and what is out of bounds;
- what you already know or have ruled out, so it does not repeat it;
- the shape of the answer you want (a path and line, a table, a list of sources).

One question per scout. A brief with two unrelated questions gets a shallow answer to both.

**Complete when:** the brief names question, scope, known facts and answer shape.

## 3. Go wide and long cheaply

- **Fan out.** For several independent questions, send several Explore calls in one message
  so they run at the same time. Split by area (one folder, one service, one source each),
  never by guess.
- **Long scouts.** For a scope too large for one pass, split it into fixed slices and give
  each slice its own scout. Ask each to list what it covered, then check the slices add up
  to the whole scope.
- **Two-stage research.** Stage one: scouts collect sources and exact quotes. Stage two: the
  lead reads only what the scouts flagged. Do not ask a scout to both collect and conclude
  on a contested question.
- **Follow up, do not restart.** Continue a finished scout with `SendMessage` when the next
  question is about what it already read.

**Complete when:** every slice of the scope has an owner and a returned report.

## 4. Treat the report as a lead

A scout's report is evidence class **L** (lead only) under the Done gate. Before relying on a
claim, reopen the cited `path:line` or address yourself. A cited location takes seconds to
confirm; an unconfirmed claim that turns out wrong costs a round.

- "Not found" means not found in the scope the scout lists. Check that scope against yours.
- A report with no locations is not usable. Send it back once with the same brief plus "cite
  every claim"; if it still has none, do that search on the lead.
- A scout never clears or blocks a release, a merge or a Done criterion.

**Complete when:** each claim you act on has been reopened at its source.

## 5. Escalate with a reason

Pass `model: "sonnet"` (or stronger) on the `Agent` call for one scout when Haiku's answer was
checked and found wrong, when the trail needs reasoning across many files at once, or when
the material is dense (legal, security, concurrency). Say why in one line. Do not escalate by
default, and do not set `CLAUDE_CODE_SUBAGENT_MODEL` with the force switch: it is per-machine,
not synced, and it would also move the planner, the reviewers and the bench off their models.

**Complete when:** any non-Haiku scout carries a one-line reason.

## Limits

- The scout has six tools: Read, Grep, Glob, Bash, WebFetch, WebSearch. It has no connected
  services (2nd Brain, Linear, Exa). Do those lookups on the lead, or name another agent.
- Read-only is an instruction, not a sandbox: the scout has Bash, and a shell command can
  write. Do not point a scout at a task where an accidental write would matter.
- `plan` and `review` no longer fork into Explore. They fork into the `planner` and `reviewer`
  agents on Opus, the model they ran on before this change.
- The agent file's name must be exactly `Explore`. A lower-case `explore` does not replace
  the built-in (measured).
- A skill that forks with `agent: Explore` and its own `model:` keeps that model but gets the
  scout's prompt and six tools, so no skill that plans or judges may fork into Explore
  (guarded by `tests/test_explore_agent.py`).
- Global means merged to skills-library `main` and pulled on each machine. A session that
  was already running keeps the agent list it started with.
