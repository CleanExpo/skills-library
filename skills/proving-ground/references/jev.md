# Jev in the lab

Read this before any Jev call for the lab. The estate's `jev` skill (Pi-Dev-Ops
`skills/jev/SKILL.md`) owns how Jev is called; this file only says what the lab asks of it.
Where the two differ, that skill wins.

## Contents

- The rule: code owns the simulation, Jev owns the evaluation
- What Jev may and may not decide
- Stage A: the pilot, with today's tools
- Reading the answers
- Stage B and stage C: what scale needs
- Cost, and what to re-read first
- Known behaviour the lab is built around

## The rule: code owns the simulation, Jev owns the evaluation

Jev is a decision model: it reads a state and picks among options, with probabilities. A
published study of it (arXiv 2610.01834) found it accurate when the right option can be
judged from what is in front of it, and poor when it has to predict something absent. So
the lab never asks Jev what will happen. Code works out what each option leads to, from the
world file, and prints that on the card. Jev is asked one thing: which option does this
person take.

## What Jev may and may not decide

| Jev may | Jev may not |
|---|---|
| Say which option a described person takes at a described screen | Decide what an option leads to |
| Rank findings for attention (the estate's standing triage use) | Mark a cell proven, failing or measured |
| Flag that none of the mapped options fits (`other`) | Clear a gate or change the bar |

The founder's standing exception (28/10/2026) allows Jev for triage within a daily cap, a
hard `--max-usd` on every run, and only files in a committed `.jev-approved.json`. Its
answers are advisory and never clear or block an action. Nothing from CCW goes to Jev
without Toby's written approval. The key is injected at run time and is never written into
a file, a prompt, a log or a card.

## Stage A: the pilot, with today's tools

This needs no platform change. Keep the first pilot to the 12 busiest decision screens.

1. Write the cards and the proposal into the product repository:

   ```bash
   python3 ${CLAUDE_SKILL_DIR}/scripts/lab.py jev-plan <world.json> --top 12 \
     --out <product checkout>/proving-ground/jev --repo-prefix proving-ground/jev
   ```

   This writes `cards/<map version>/<state>/<persona>__<traits>.md`, `plan.json` and
   `manifest-proposal.json`. It sends nothing and it does not touch `.jev-approved.json`.
   It exits 1 if a question is over the platform's 1,000-character limit or a card contains
   text the boundary refuses (IICRC or Standards Australia wording); fix the map, not the limit.
2. A human reads the cards. Approving is a reviewed commit: the entries in
   `manifest-proposal.json` are pasted into the product's `.jev-approved.json` and committed
   with the cards.
3. For each state in `plan.json`, run the estate's `scout` over that state's cards with that
   state's templates and budget, and save what it prints. The shape, from the `jev` skill:

   ```bash
   cd ~/Pi-Dev-Ops/dashboard && PYTHONPATH=<worktree> vercel env run -e production --non-interactive -- \
     <worktree>/.venv/bin/python -m jev_platform scout --repo <product checkout> \
     --glob '<state glob from plan.json>' --q <template id> --q <template id> \
     --max-usd <max_usd from plan.json> > answers/<state>.json
   ```

   One template per rotation of the option order; all of a state's templates go in the one
   call (the platform takes up to 8).
4. Read the answers in:

   ```bash
   python3 ${CLAUDE_SKILL_DIR}/scripts/lab.py jev-ingest <world.json> \
     --plan <...>/proving-ground/jev/plan.json --answers answers/*.json
   ```

Done when `jev-ingest` prints how many cards became policy and the next cycle shows
"decisions resting on a guess" below 100%.

## Reading the answers

`jev-ingest` averages each card's rotations and writes a policy cell only when the card is
trustworthy. Its report (`jev-report.json` in the state folder) sorts every card into:

- **written**: all rotations answered and agree within 0.25. Becomes policy, source `jev`.
- **unstable**: the rotations disagree by more than 0.25. The answer followed the order of
  the options, not the person. The prior is kept. Rewrite the labels so the options are
  easier to tell apart, or accept that Jev has no view here.
- **does not fit**: Jev put more than half its weight on `other`. The map is missing what
  this person would really do. That is a finding about the map; add the option.
- **unavailable**: an outage, a refusal or a budget stop. No signal. Never read it as a no.

Before the answers are renormalised, every option's averaged chance is raised to at least 0.01,
so a rare deviation is never simulated away. After renormalising, an option's final share can be
slightly under 1%, because the other shares absorb the added weight.
Observed behaviour always beats a Jev answer for the same cell.

A pilot is worth scaling only if it discriminates: different personas and traits should get
visibly different answers at screens where you expect them to differ. If every card comes
back "takes the intended option", Jev is adding nothing and stage B is not worth building.

## Stage B and stage C: what scale needs

**Stage B, a lab lane in `jev_platform` (a Pi-Dev-Ops build item).** The pilot commits one
file per card, which stops being sensible past a few hundred. The platform's own principle
is that every body is assembled by code from reviewed parts. A lab lane keeps that: approve
the world file and the trait phrases by hash, let code assemble each card from them, batch
the questions, and reserve spend through the existing ledger. It is a change to reviewed
platform code and goes through that repository's plan and review, with the pilot's results
as its case.

**Stage C, judging real screens (a founder decision).** Jev's strongest use is judging what
is in front of it: does this screen say what to do next, does this error say how to fix it,
does this report contradict its own readings. That is where hundreds of thousands of calls
earn their keep, on every screen of every run. It means sending text captured from sandbox
runs with invented personas, which is not committed content, so today's boundary forbids
it. Extending the boundary is Phill's decision. Until he makes it, do not send run output
to Jev by any route.

## Cost, and what to re-read first

`jev-plan` prints an estimate from the card sizes and the price it is given
(`--usd-per-mtok`, default the 12/12/2026 list price), and the reservation the scout runs
must be allowed (cards × the platform's per-attempt reserve). Before sending, re-read the
price and limits on docs.typesafe.ai and the caps in the `jev` skill; both change, and this
file is not their source. If the estimate is more than a few dollars, something is wrong
with the plan: a 12-screen pilot is a few cents.

## Known behaviour the lab is built around

Each of these is a documented limitation with a countermeasure in the code:

| Behaviour | Countermeasure |
|---|---|
| A choice leans toward the first option | every card is asked once per rotation and averaged |
| The same call can return different numbers | rotations that disagree beyond 0.25 are reported, not used |
| Weak at arithmetic, counting and dates | cards hold no sums or date reasoning; code does any counting |
| Accuracy falls as irrelevant context grows | a card holds one person, one screen, its options and nothing else |
| Content can steer it | cards are built only from the reviewed world file |
