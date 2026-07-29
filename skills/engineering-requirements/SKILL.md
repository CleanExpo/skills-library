---
name: engineering-requirements
description: Use before any spec becomes code — sends the spec to Boris, the Senior Engineer, who returns the engineering requirements its author did not know to ask for across ten fixed categories, and writes a machine-checked engineering.md that gates the build. Fires on "/boris", "engineering requirements", "engineer this spec", "what am I missing", "review the spec as an engineer", and automatically from /spm before a spec is final.
argument-hint: "<path to spec.md, or nothing to use ./spec.md>"
allowed-tools: Read, Grep, Glob, Bash, Write, Agent
updated: 2026-07-29
---

# engineering-requirements — Boris gates the spec

The planning pipeline converts *what the founder said* into a better-organised version of *what
the founder said*. This skill performs the move nothing else in the estate performs: generating
the requirements nobody thought to ask for — then refusing to let the spec become code until
they are answered.

**This is a gate, not a seventh planning skill.** It adds one artifact and one check. If you find
yourself restructuring the spec, stop — that is `spm`'s job.

## Procedure

### 1. Locate the spec

`$ARGUMENTS` if given, else `./spec.md`. No spec, no gate — say so and stop. This runs *after*
a spec exists, never instead of one.

### 2. Send Boris in cold

Spawn the `boris` agent (`~/.claude/agents/boris.md`) with the **Agent tool**, `subagent_type:
"boris"`. Give him the spec path, the repo root, `round: 1`, and nothing else — no summary of the
spec, no account of why it was written that way, no defence of decisions already made. A warm
reviewer inherits the author's rationalisations; that is the whole reason he is a separate agent.

**You must state the round explicitly.** Boris is spawned cold and cannot count his own rounds;
without it, the two-round limit is inert text. On round 2, pass `round: 2` and include his prior
`engineering.md` so he reviews the delta instead of re-reviewing from scratch.

Tell him to read [`references/categories.md`](references/categories.md) for the shape of a good
answer, calibrated against `~/ug-hermes-board-design/spec.md` §6.

If `subagent_type: "boris"` is not found, the agent registry loaded before `agents/boris.md`
existed — spawn `general-purpose` on Opus and open the prompt with *"read
`~/.claude/agents/boris.md` and adopt it completely as your identity for this task."* Same result;
the registry picks him up at the next session start.

**Do not review the spec yourself.** A model grading its own planning output is the failure this
skill exists to prevent.

### 3. Write `engineering.md`

Beside the spec. Frontmatter carries the machine-checkable state; the body carries the reasoning.

```yaml
---
type: engineering-requirements
spec: ./spec.md
spec_sha256: <sha256sum of the spec, exactly as reviewed>
reviewer: boris
reviewed_at: <ISO-8601 with offset>
status: PASS
categories:
  data_model:         {state: DECIDED,    ref: "#data-model"}
  invariants:         {state: PRESCRIBED, ref: "#invariants"}
  failure_modes:      {state: DECIDED,    ref: "#failure-modes"}
  interface_contract: {state: DECIDED,    ref: "#interface-contract"}
  concurrency:        {state: DECIDED,    ref: "#concurrency"}
  migration:          {state: DEFERRED,   reason: "no rows exist until the pilot tenant lands"}
  rollback:           {state: DECIDED,    ref: "#rollback"}
  observability:      {state: DECIDED,    ref: "#observability"}
  budget:             {state: N/A,        reason: "pure validator, no request path or stored rows"}
  test_oracle:        {state: DECIDED,    ref: "#test-oracle"}
---
```

Then one `##` heading per `DECIDED`/`PRESCRIBED` category, matching its `ref` anchor.

Get the hash with `shasum -a 256 spec.md`. It binds the review to the exact spec Boris read —
edit the spec afterwards and the gate re-blocks, which is correct.

### 4. Run the gate

```bash
python3 ~/.claude/skills/engineering-requirements/scripts/engineering_gate.py --spec <spec.md>
```

Exit 0 = PASS. Exit 1 = BLOCKED, with the reasons on stderr. **Fix the artifact, never the
validator.** If the gate is wrong, that is a bug with a failing test to write first.

`status: PASS` in the frontmatter is a claim, not evidence — the validator ignores it and
re-derives the verdict. That is deliberate.

### 5. Report

State what Boris found that the spec did not contain. That single sentence is the whole value of
the layer; if there is nothing to say, say that too — it is a real signal that either the spec was
already good or Boris is mis-calibrated.

## The ten categories

`data_model` · `invariants` · `failure_modes` · `interface_contract` · `concurrency` ·
`migration` · `rollback` · `observability` · `budget` · `test_oracle`

All ten, every time. Legal states: `DECIDED` + ref (the spec answers it), `PRESCRIBED` + ref (Boris
supplies the answer), `DEFERRED` + reason, `N/A` + reason. Full definitions and worked examples in
[`references/categories.md`](references/categories.md).

**`PRESCRIBED` is not a softer `DECIDED`.** It marks a requirement the reviewer invented, so you
can tell an answered requirement from a supplied one and overturn the latter without re-triggering
review. A fabricated latency budget filed as `DECIDED` ends up on a dashboard as fact.

**The reason is the point.** `DEFERRED`/`N/A` must name the condition that puts the question back
on the table — "revisit before multi-tenant", not "later". The validator rejects hollow reasons
(`later`, `TBD`, `small change`, `trivial`, …) because that is how a gate gets quietly hollowed out.
Skipping a category is legal; skipping it *silently* is not.

**Most specs are small, and a short review is a passing review.** On a spec that writes nothing to
disk, `data_model`/`migration`/`concurrency` being `N/A` with "no persistent state is written" is
the correct output, not an evasion. The gate exists to stop silent skipping, not to extract ten
paragraphs from a CLI flag.

## Two rounds

Boris gets two review rounds per spec. Push back on a finding with `SendMessage` to the same agent
— he keeps his review context, so he answers rather than re-reviewing cold. A third round means
the spec is too big: decompose it and gate the pieces.

## Where this binds

| Point | Behaviour |
|---|---|
| `/spm` step 7a | A spec is not final until the gate exits 0. |
| `pr_release_gate.py` | If the branch diff (`merge-base..HEAD`) adds or edits a `spec.md`, its sibling `engineering.md` must exist and validate before push/PR. |
| Everything else | Inert — no spec in the diff, no gate. |

Scoping to the branch diff is what makes "new specs only" true: a spec that predates the gate and
is untouched does not block, and editing an old spec pulls it back into scope, which is correct —
the review binds to spec content, not to a date.

## Scope

- New specs only. No retro-fit, no shadow mode — it blocks from the first spec written after it
  lands.
- Boris is read-only and never edits code.
- Does not replace `judge` (*should we build this?*) or `spm` (*what should we build?*). This
  answers *what will break when we do*.
