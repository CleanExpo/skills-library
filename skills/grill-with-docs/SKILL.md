---
name: grill-with-docs
description: Use BEFORE writing a spec or plan when the feature involves domain entities, ambiguous terminology, or new vocabulary the codebase hasn't seen yet. Single-thread interview that sharpens fuzzy language against a persistent context.md glossary (creating one if absent) and writes ADRs for hard-to-reverse decisions. Replaces /grill-me for any code-bearing repo. Triggers on "grill with docs", "/grill-with-docs", "ubiquitous language", "establish shared language", "what's the right term for", or when the user describes a new entity/concept the agent has never seen before. Hands off to superpowers:writing-plans when the language is locked.
---

# /grill-with-docs

Interview-the-human skill that produces a persistent ubiquitous-language glossary and (when warranted) architectural decision records. Domain-driven-design layer for AI-pair coding.

**Announce at start:** "I'm using the grill-with-docs skill. I'll interview you one question at a time and update context.md as we go."

## When to fire

- BEFORE `superpowers:writing-plans` if domain entities or terminology are ambiguous.
- When the user introduces a new entity, status enum, or relationship the codebase doesn't already speak.
- When the agent finds itself re-explaining or verbosely describing a concept that should have a one-word name.

When NOT to fire:
- After a plan is already written — too late, use `opus-adversary` to challenge the plan instead.
- For non-code work (eulogies, life decisions, brainstorming a new business) — use `/grill-me` (still alive for non-code per Pocock).
- For implementation-detail decisions (which library, which framework) — those go in plans, not glossaries.

## Discovery convention

On entry, the skill MUST search for an existing glossary in this order:
1. `context.md` at repo root
2. `docs/context.md`
3. `docs/domain/context.md`

If found, READ IT FIRST and quote the existing definitions before asking any question. Pocock L75: "the ability to look for a context.md file. This context.md file will have document all of the shared language."

If not found, the skill's FIRST output is: "No context.md found. I'll create one at `./context.md` as we go. Confirm path or override."

ADR directory: `adrs/` at repo root (fallback `docs/adrs/`). Create on first ADR write. ADR filename: `NNN-<kebab-slug>.md` where NNN is zero-padded next sequential number.

## Interview rules

1. **One question per turn.** Wait for the human's reply before the next question. No batched questions.
2. **Quote the glossary on collision.** If the human uses a term already in `context.md`, surface the existing definition and ask if it still holds. Pocock L101: "context.md is rich. Standalone video is already defined as... before going further, I want to surface attention with the glossary."
3. **Hunt for cardinality, status enums, and naming collisions.** These are the three highest-leverage ambiguity classes. Examples from Pocock L103-107: "one pitch holds many standalone videos or one pitch corresponds to exactly one"; "terminology collision with the standalone video"; "we need some status semantics here — idle or scheduled or shipped."
4. **Surface trade-offs, don't decide for the human.** Frame each fork as A-or-B with a one-line consequence. The human picks. Per [[feedback-make-calls-not-questions]] — this skill IS allowed to ask, because the questions are about domain language (which the human owns), not implementation decisions (which the swarm owns).
5. **Update `context.md` inline.** Every confirmed answer becomes a glossary entry in the same turn. Don't batch updates to the end — that loses fidelity.
6. **Glossary entry shape:**
   ```markdown
   ### <Term>
   <One-sentence definition.> [Cardinality / status enum / collision notes if relevant.]
   ```
7. **Exit on "good enough, ship" / "save what we have" / "let's call it."** Do NOT continue past the human's stop signal. Pocock L115, L121-122: "I'm going to call this now. I'm going to say that's good enough."

## ADR rules

Write an ADR ONLY when the decision is hard to reverse. Pocock L93-97: "if it's just like oh we'll use this library instead of this library and they're kind of interchangeable, then you can always just swap later... plenty of decisions in a repo are surprising without context, especially more complex ones, and the result of a real trade-off."

Hard-to-reverse signals:
- Schema change with data migration cost.
- Deletion cascade rule (`on delete restrict` vs `cascade` vs `set null`).
- API contract published to clients.
- Auth / RLS / tenancy boundary.
- Cross-service event payload shape.

ADR template (write to `adrs/NNN-<slug>.md`):

```markdown
# ADR NNN: <Decision title>

**Date:** YYYY-MM-DD
**Status:** Accepted

## Context
<2-4 sentences: what's the surrounding situation that makes this decision non-obvious.>

## Decision
<1-3 sentences: what we chose.>

## Consequences
<Bullet list: what becomes easier, what becomes harder, what's now hard to undo.>

## Alternatives considered
<Bullet list: what else was on the table, why rejected.>
```

## Output contract

Every grill session ends with three things:

1. **Updated `context.md`** committed in-session (the artefact).
2. **Optional ADR(s)** if hard-to-reverse decisions surfaced.
3. **Hand-off line.** Exactly this format:

   > Glossary locked. Suggested next step: `superpowers:writing-plans` to author the implementation plan using this shared language.

## Anti-scope

This skill MUST NOT:
- Write production code, schemas, or migrations.
- Produce an implementation plan (task list, file diffs, test code) — hand off to `superpowers:writing-plans`.
- Run an adversarial review — hand off to `opus-adversary`.
- Touch any file outside `context.md` and `adrs/`.
- Loop past the human's stop signal.
- Ask multiple questions per turn.
- Make implementation decisions (libraries, frameworks, file structure) — those are plan-time concerns.

## Tight-code mandate

Per [[feedback-tight-code]], this skill stays ≤200 lines. The interview loop is the asset; verbosity in the skill spec itself is the anti-pattern. If a future revision needs more than 200 lines, split into a `references/` sub-folder per the Phase 2 deferral in the implementation plan.

## Cross-refs

- Research extraction: `[[research-grill-with-docs-2026-05-15]]`
- Upstream skill: `superpowers:brainstorming` (for open-ended creative work)
- Downstream skill: `superpowers:writing-plans` (for the plan after language is locked)
- Adversarial gate (post-plan): `opus-adversary` or `design-pressure-test`
- Non-code variant (still alive): `/grill-me`

## Source

Matt Pocock, "I stopped using /grill-me for coding. Here's what I use instead", published 2026-05-15. Local copy: `~/2nd Brain/2nd Brain/Sources/I stopped using grill-me for coding. Here's what I use instead.md`.
