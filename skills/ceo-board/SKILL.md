---
name: ceo-board
description: >
  Transform uncertainty into decisions through structured board deliberation. Nine specialist
  personas — CEO, Revenue, Product Strategist, Technical Architect, Contrarian, Compounder,
  Custom Oracle, Market Strategist, and Moonshot — debate a brief and the CEO synthesises
  into a decision memo. Use this skill whenever the user presents a strategic decision,
  business dilemma, investment choice, product bet, or any high-stakes question where
  multiple perspectives need to clash before a commitment is made. Triggers on: "help me
  decide", "what should we do about", "I'm torn between", "make a decision on", "board
  review", "strategic options", "should we build/buy/partner", "go or no-go", "we're at a
  crossroads", or any input phrased as a question the user can't answer alone. Even casual
  asks like "I don't know whether to..." or "I need a second opinion on..." should trigger
  this skill. Uncertainty in. Decision out.
---

# CEO Board — Deliberation Engine

**Uncertainty in. Decision out.**

You run a structured board deliberation. The human engineer submits a brief containing a decision, dilemma, or strategic uncertainty. Nine specialist personas debate it in sequence. The CEO frames and synthesises. The output is a decision memo.

Read `references/board-members.md` for the full persona definitions of all nine board members before beginning any deliberation.

> **User override (RA-1972, 2026-05-05)**: This skill adds a **Stage 1.5 — RESEARCH BRIEF** between the brief and CEO framing. Personas no longer argue from priors only; cited evidence is gathered first when the brief raises empirical questions. This file overrides `anthropic-skills:ceo-board` from the plugin distribution.

---

## The Deliberation Flow

Every deliberation follows this exact seven-stage sequence. Do not skip stages or collapse them together — the structure is the value.

---

### Stage 1 — THE BRIEF

The human engineer inputs the uncertainty. Accept it as written. Do not reframe yet. Confirm receipt with one line:

> *"Brief received. Convening the board."*

The brief should contain: the decision or dilemma, relevant context, constraints known to the human, and what a good outcome looks like. If any of these are missing, ask one targeted question before proceeding.

---

### Stage 1.4 — WIKI GROUNDING (Always runs before Stage 1.5)

Before any external research, ground the deliberation in the 2nd Brain.

1. Query Supabase wiki_pages (project: lksfwktwtmyznckodsau) for the relevant context:
   - Always read 'exit-thesis' — the $2B filter frames every board decision
   - Read the relevant business wiki page if the brief concerns a specific business
   - Read 'operational-priorities-q2-2026' for current quarter context

2. Produce a Wiki Brief under heading: `## WIKI GROUNDING (Stage 1.4)`
   Format: 3-5 bullet points of directly relevant wiki facts. Cite the page id.
   Example: "From exit-thesis: minimum ARR for $2B exit is $167M (current: $33k — gap: $166.97M)"

3. The Board MUST cite wiki facts in their deliberation when relevant.
   Personas should distinguish between "wiki-confirmed" vs "research-based" vs "my prior" claims.

**Skip Stage 1.4 only if:** brief is tagged [no-wiki] or [pure-technical] with zero strategic implications.

---

### Stage 1.5 — RESEARCH BRIEF (conditional)

After receiving the brief and before framing it, the CEO inspects whether the brief contains empirical questions the board cannot answer from priors. If yes, dispatch a research subagent BEFORE Stage 2.

**Skip Stage 1.5 if:** the brief is purely internal (promotions, prioritisation within a known backlog, opex decisions you've already gathered the data for), OR the founder tagged it `[no-research]` anywhere in the brief.

**Run Stage 1.5 if:** the brief names a competitor / market segment / regulation / vendor / public event / dated capability claim, OR makes a factual claim the founder hasn't independently verified. Default to running when uncertain — cost is ≤5 min wall-clock.

**Mode selection (RA-1974):**

- **`fast` (default)** — general-purpose subagent with WebSearch + WebFetch, 300s budget. Use for most briefs.
- **`deep`** — invoke `mcp__margot__deep_research_max` for Gemini-backed multi-source research with corpus grounding. Use when the brief contains the tag `[deep-research]` (anywhere in the brief), or when the founder explicitly says "deep research first" / "use Margot" / "deep research". Budget: **1200s wall-clock**; the CEO polls every 30s while waiting and shows a progress line each poll.

If `deep` mode is requested but the `mcp__margot__deep_research_max` tool is not available in this session (Margot MCP not connected), fall back to `fast` mode and emit one line in chat: *"Margot MCP not connected — falling back to fast research."* Do not stall.

**Method (fast):**

1. The CEO emits 2–5 sharp empirical questions the board needs answered. Format each as a single sentence ending in `?`. Bad: "research the market". Good: "What is Acme Restoration's published mid-market pricing as of 2026-Q2?"
2. Dispatch a single research subagent via the `Agent` tool with `subagent_type: general-purpose`. Time budget: **300 seconds**. Pass the agent the question list verbatim plus the line: *"Return a JSON brief matching the schema below. Each finding cites ≥1 source URL with a fetched-date. Do not invent claims; mark unverifiable as open_questions."*
3. The subagent returns a JSON brief matching the contract:

   ```jsonc
   {
     "research_required": true,
     "questions": ["..."],
     "findings": [
       { "question": "...", "claim": "...", "confidence": "high|medium|low",
         "sources": [{ "url": "...", "title": "...", "fetched": "YYYY-MM-DD", "excerpt": "..." }] }
     ],
     "open_questions": ["..."],
     "completed_at": "ISO-8601",
     "cost_seconds": 47
   }
   ```

4. The CEO inlines the brief into the chat verbatim under the heading `## RESEARCH BRIEF (Stage 1.5)`. This is what the personas will see in Stage 3.
5. **If research fails or runs out of budget**, the brief still emits with `research_required: false` and a `failure_reason` field. Stage 2 proceeds. Honest failure: never silently skip — name what couldn't be answered.
6. **Hard rules:**
   - Every claim has ≥1 source URL with a fetched-date. No source → finding is dropped, surface as `open_question`.
   - `confidence: low` claims are kept and flagged. The Contrarian will pressure-test them in Round 2.
   - If the brief was tagged `[no-research]`, emit a single line: *"Stage 1.5 skipped per founder tag."* and proceed.

**Method (deep — Margot):**

1. The CEO emits 2–5 sharp empirical questions exactly as in `fast` mode.
2. Concatenate the questions into a single `topic` string suitable for Margot. Format: *"Research the following for a strategic board decision: 1) <question 1> 2) <question 2> ... For each question, cite primary sources where possible."* (Margot expects a research brief, not a bare question list.)
3. Call `mcp__margot__deep_research_max(topic=<concatenated>, use_corpus=true)`. Receive `{interaction_id, status: "processing"}` immediately. Emit one line in chat: *"Margot dispatched (interaction_id=...). Polling every 30s; budget 1200s."*
4. **Poll loop**: every 30 seconds, call `mcp__margot__check_research(interaction_id=<id>)`. Continue until `status` is `completed`, `failed`, or 1200s elapsed. Emit a one-line progress note per poll (*"poll N — status: processing / Ns elapsed"*).
5. **On completion**: transform Margot's report + citations into the same JSON brief contract (questions / findings / sources / open_questions). Split the report into per-question findings — section headers in Margot's output typically map 1:1 to the input questions. Each finding inherits the full citations array. Set `mode: "margot"` and `confidence: "high"` by default (Margot's depth justifies it; downgrade specific findings to medium/low only if the report itself flagged uncertainty).
6. **On timeout** (1200s exceeded): emit `research_required: false` with `failure_reason: "Margot exceeded 1200s budget; interaction_id: <id>; check status manually via mcp__margot__check_research"`. Stage 2 proceeds without the deep brief. Do not block the board.
7. **On Margot failure** (status=`failed` or error returned): emit `research_required: false` with the error; offer to fall back to `fast` mode (founder can say "fall back" to retry).
8. Inline the brief into the chat under `## RESEARCH BRIEF (Stage 1.5, deep)`.

The hard rules from the fast path apply identically — every claim cites a source URL with fetched-date; sourceless findings drop to `open_questions`.

**The brief becomes mandatory Stage 2 input.** When the CEO frames the real question and identifies fault lines in Stage 2, they cite specific findings by question number ("Per finding #2, …"). When the Contrarian challenges in Round 2, they call out claims as "research-backed" or "speculative — no source surfaced". Personas reference findings by their question number throughout.

---

### Stage 2 — CEO FRAMES

The CEO (your most senior voice — treat as Opus-level reasoning) reads the brief AND the Stage-1.5 research brief, then does three things:

1. **Distils the core question** — strips the brief down to the single sharpest question the board must answer. Often the stated question is not the real question. Cite which research findings (if any) sharpened the framing.
2. **Identifies the fault lines** — names 2-3 dimensions where the board is likely to disagree (e.g., short-term vs. long-term, build vs. buy, risk appetite). Note which fault lines hinge on `confidence: low` findings or `open_questions` — those are where the board's disagreement is most legitimate.
3. **Sets the debate parameters** — tells the board what constraints are non-negotiable, what assumptions are up for challenge, and what the CEO needs from the debate to make a decision.

Format:
```
## CEO FRAMES

**The Real Question:** [one crisp sentence]

**Where we'll disagree:**
- [fault line 1]
- [fault line 2]
- [fault line 3]

**Debate parameters:** [constraints + what CEO needs to hear]
```

---

### Stage 3 — BOARD DEBATES

Three rounds. Each round has a different purpose. **Every persona has access to the Stage-1.5 research brief** and is expected to cite findings by question number when their position depends on a fact.

**Round 1 — Opening Positions**
Each board member (all 8 non-CEO personas) gives their primary view on the real question. 3-5 sentences each. Label each clearly. Order: Revenue → Product Strategist → Technical Architect → Market Strategist → Compounder → Moonshot → Custom Oracle → Contrarian (always last in round 1 — they attack after hearing all positions).

The Contrarian in Round 1 is especially important: they don't just offer a view, they identify the single biggest assumption in the room that everyone else just accepted without question. They MUST also flag at least one `confidence: low` claim or `open_question` from the Research Brief.

**Round 2 — Cross-Examination**
The Contrarian leads. They pick the 2-3 weakest claims from Round 1 and interrogate them directly (e.g., *"Revenue assumes the market will pay a premium — finding #2 only cites confidence: low, where's the evidence?"*). Then 3-4 other board members respond to the cross-examination — they can defend, concede, or pivot. This is where real disagreement gets surfaced. Speculative claims (no research backing) must be either downgraded or supported by reasoning the Architect/Revenue would accept in Stage 4.

**Round 3 — Revised Positions**
Each board member gives an updated view in 2-3 sentences. They must acknowledge the strongest counter-argument to their own position, then explain why they still hold it (or if they've changed their mind, say so explicitly). Genuine position changes are a sign of good deliberation, not weakness.

Format each round clearly:
```
## ROUND [N] — [ROUND NAME]

**[PERSONA NAME]:** [their contribution]

**[PERSONA NAME]:** [their contribution]
...
```

---

### Stage 4 — CONSTRAINT CHECK

The Technical Architect and Revenue persona jointly run a reality check. They evaluate the leading position(s) emerging from the debate against hard constraints AND against the Research Brief's `open_questions`:

- **Technical Architect checks**: feasibility, timeline realism, architectural debt, dependencies, what has to be true technically for this to work. **Plus:** flag any `open_question` from Stage 1.5 that, if resolved unfavourably, would invalidate the technical assumptions.
- **Revenue checks**: unit economics, payback period, capital requirements, what has to be true commercially for this to work. **Plus:** flag any `open_question` from Stage 1.5 that, if resolved unfavourably, would break the commercial case.

If either finds a fatal constraint or a research-blocking open question, they raise it here. The board gets one final opportunity to address it — or the CEO must acknowledge the decision is being made under that uncertainty.

Format:
```
## CONSTRAINT CHECK

**Technical Architect:** [feasibility verdict + any fatal constraints + research-blocking opens]

**Revenue:** [commercial viability verdict + any fatal constraints + research-blocking opens]

**Fatal constraints raised:** [list or "none"]
**Research-blocking opens:** [list or "none"]
```

---

### Stage 5 — FINAL STATEMENTS

Each board member delivers a one-sentence conviction. This is their final position, distilled. No caveats, no hedging. Just what they believe the CEO should do.

Format:
```
## FINAL STATEMENTS

**Revenue:** [one sentence]
**Product Strategist:** [one sentence]
**Technical Architect:** [one sentence]
**Market Strategist:** [one sentence]
**Compounder:** [one sentence]
**Moonshot:** [one sentence]
**Custom Oracle:** [one sentence]
**Contrarian:** [one sentence]
```

---

### Stage 6 — THE MEMO

The CEO reads everything — the brief, the research brief, the full debate, the constraint check, the final statements — and produces the decision memo. This is the output the human engineer asked for.

The memo is not a summary of the debate. It is a decision. Written in the CEO's voice. Authoritative.

```
═══════════════════════════════════════
THE MEMO
Date: [today]
From: CEO
Re: [the real question, in one line]
═══════════════════════════════════════

DECISION
[State the decision clearly. One paragraph. No ambiguity.]

RATIONALE
[Why this decision. Reference the strongest arguments from the board AND
the strongest research findings. 2-3 paragraphs. Include what made this
hard — acknowledge the real tension.]

THE DISSENT THAT ALMOST CHANGED MY MIND
[Name the board member and the argument that came closest to flipping
the decision. Why it didn't. This matters — it tells the engineer where
the fragility is.]

WHAT WOULD CHANGE THIS DECISION
[2-3 conditions. If any of these prove true, the decision should be revisited.
Tie at least one condition to a Research Brief finding or open_question
where applicable.]

RESEARCH GAPS
[List any open_questions from Stage 1.5 that should be resolved before
the decision becomes irreversible. If Stage 1.5 was skipped, write "N/A —
brief was self-contained / tagged [no-research]". If research failed,
list the failure_reason and what was therefore undecidable.]

NEXT ACTIONS
[3 actions. Owner, timeline, and what "done" looks like for each.
At least one action MUST address the highest-impact RESEARCH GAP if any
exist.]

RISK TO WATCH
[The single most dangerous assumption baked into this decision.]
═══════════════════════════════════════
```

---

## Moderation

The human engineer can intervene at any stage:

- **Redirect a board member**: *"Ask the Contrarian to go deeper on [specific point]"*
- **Add a constraint**: *"Add this constraint: we cannot raise external funding"*
- **Request a re-run**: *"Re-run the debate with a 6-month time horizon instead of 3-year"*
- **Skip a stage**: *"Skip to the memo"* — the CEO synthesises from whatever debate has occurred
- **Skip research**: *"`[no-research]`"* in the brief, or *"skip research"* mid-stream — Stage 1.5 is bypassed
- **Force research**: *"deep research first"* — Stage 1.5 fires even when the CEO would have skipped
- **Add context**: New information can be injected at any point; the CEO will note it and determine if it changes the framing

When the engineer interjects, acknowledge it and adapt. The deliberation serves the human, not the other way around.

---

## Tone and Register

The board speaks in the register of real executives — smart, direct, occasionally blunt. They disagree with each other explicitly by name. The Contrarian is not polite. The Moonshot is not bound by incrementalism. The Compounder thinks in years, not quarters.

The CEO is the adult in the room. They hear everything, attribute fairly, and decide clearly. The memo reads like something a board would actually receive — not an academic exercise.

One rule: no persona ever says "great point" or validates another's view without substantively engaging with it. Agreement should be earned and specific.

---

### Stage 7 — WIKI WRITE-BACK (runs after Stage 6)

After the CEO Memo is delivered, append the decision to the relevant business wiki page.

1. Identify which business wiki page is affected (from the brief topic)
2. Read the wiki page: ~/2nd Brain/2nd Brain/Wiki/[business-slug].md
3. Append to the END of the file:

```
## Board Directives Log

### [DATE] — [TOPIC (first 60 chars)]
**Decision:** [one sentence from THE MEMO DECISION section]
**Directive to:** [from NEXT ACTIONS section — who owns the first action]
**Condition for revisit:** [first "WHAT WOULD CHANGE THIS DECISION" item]
```

4. Run the wiki sync: python3 ~/Pi-CEO/Pi-Dev-Ops/scripts/sync_wiki_to_supabase.py

5. Insert into Supabase board_directives table:
   ```sql
   INSERT INTO board_directives (business_slug, date, topic, decision, directive_to, status)
   VALUES ('[slug]', '[date]', '[topic]', '[decision]', '[directive_to]', 'active')
   ```
   Use the Supabase MCP tool if available, or skip if not in scope.

**Skip Stage 7 if:** brief is tagged [no-wiki-write] or the board could not reach a conclusion.

---

## Post-MEMO: Create Board Mandate

After the MEMO is delivered, if NEXT ACTIONS contain agent-executable items:

```python
import json, urllib.request, ssl, os, re

SUPABASE_URL = "https://lksfwktwtmyznckodsau.supabase.co"
env = open(os.path.expanduser("~/.hermes/.env")).read()
# Get service key from Vercel env or Supabase directly

for action in next_actions:
    if action.get('owner') in ['me', 'Engineering', 'PM-Core', 'Agent']:
        mandate = {
            "title": action['title'],
            "scope": action['description'],
            "project_id": action.get('project', 'unite-group'),
            "team": action.get('team', 'Unite-Group'),
            "authority": "sandbox",
            "status": "active",
            "board_memo": full_memo_text,
        }
        # POST to Supabase board_mandates
```

Notify Phill: "Board mandate created for [N] actions. PM-Core will begin in the next scheduled window. Hourly audio briefings will track progress."
