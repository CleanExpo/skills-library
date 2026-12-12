---
name: proving-ground
description: Proves a product is ready for paying customers. Maps every decision a customer can make, walks a simulated crowd over that map, ranks what to fix or prove next on the real product, and feeds the Nexus Simulation Lab console. Use when Phill says "run the proving ground", "simulate customers", "open the Simulation Lab", "what should we test next" or "is it proven", or when goal-loop needs the Walk for a product goal. Not for a one-off test run.
---

# proving-ground

One cycle answers three questions about one product on one commit: what is proven, what is
in the way of the most customers, and what is the single next thing to do about it. The
engine is `scripts/lab.py`. The screen is the Nexus Simulation Lab console. This skill
proves; it does not build, release or give the verdict.

`L` below means `python3 ${CLAUDE_SKILL_DIR}/scripts/lab.py`. Run `$L selftest` once per
machine before trusting it there: it must print `SELFTEST PASS`.

## When to invoke

- Phill asks to run the proving ground, simulate customers, open the Simulation Lab, or
  asks what to test next or whether a product is proven.
- `goal-loop` reaches the Walk for a product goal. A cycle of this skill is that Walk.
- A fix has merged and its cell must be re-proven on the new commit.
- **You are about to say a product, a journey or a fix is "tested", "working" or "ready"
  without a run on that commit ingested into the lab: stop and run a cycle first.**
- **You are about to write a new end-to-end test without knowing which cell it proves:
  stop and read the queues first.**

## Core procedure

DO NOT DEVIATE from the order. Each step ends on something you can check.

1. **Gate and truth.** Follow `seek-latest-before-task`. Hold a locked Done contract
   (`done-harness`) and the board claim for this product. Read the product profile if one
   exists ([references/restoreassist.md](references/restoreassist.md)) and
   [references/estate-map.md](references/estate-map.md). Before relying on how any outside
   tool behaves (Jev, Playwright, Claude Code, Codex), read its current documentation and
   note the page and date. *Done when* the contract is locked and the notes name what you read.
2. **Map.** Find `proving-ground/world.json` in the product repository. If it is missing or
   the product has changed shape, write or correct it from the product itself, following
   [references/world-model.md](references/world-model.md) and
   [references/lanes.md](references/lanes.md), and put it through the product's normal
   review. *Done when* `$L validate <world.json>` exits 0 with no warnings.
3. **Ingest what already exists.** Find the product's own recorded runs for the target
   commit and ingest them. Never type in a result a run should have produced.
   [references/evidence.md](references/evidence.md) has the commands and the rules.
   *Done when* each ingest prints `INGESTED` and lists no unmapped result you have not
   either mapped or written down as unmapped.
   One state folder holds results for one version of the map. After you change
   `world.json`, use a new `--state` folder and ingest the evidence again.
4. **Cycle.** `$L cycle <world.json> --commit <sha> --surfaces <routes file>`. *Done when*
   it prints the summary and a console path. Exit 1 means the bar is not met, which is the
   normal state, or that the world file or the bar cannot be used (the command says which);
   exit 2 means it did not run: every command prints `NOT RUN` with the file it could not use
   and why (a damaged ledger, policy or runs file, a missing file, a console page with no pack
   block), and writes nothing. In the rare case a save fails after the main file was saved, the
   command says exactly which file was saved (`REPORT NOT SAVED ... was saved`).
5. **Choose one item.** Take the first row of `FIX NEXT`. If it is empty, take the first row
   of `PROVE NEXT`. If the item needs something only Phill can give, record one decision
   with one recommendation, mark it GATED and take the next row. *Done when* one cell is
   named, with its expectation, in the session notes.
6. **Do it on the real product, through its owner.** To prove a cell: write or extend the
   product's own test for it, tagged `@cell:<state>/<option>`; watch it fail on a planted
   fault first; run it in the proving environment, never production. To fix a cell: hand
   the brief in [references/estate-map.md](references/estate-map.md) to `repo-captain` or
   the `shipyard` queue. This skill never pushes, opens a PR or merges. *Done when* a new
   run exists for the cell, or the brief has an owner and a card.
7. **Ingest and cycle again with the same seed.** Open the new console and use "Compare
   with" on the previous pack. *Done when* the cell's status changed on the target commit,
   or you can say exactly why it did not.
8. **Behaviour, when guesses lead.** If "decisions resting on a guess" is 100% and the
   queues are led by cells whose rank depends on how people behave, run the Jev pilot in
   [references/jev.md](references/jev.md). When real behaviour exists, calibrate
   ([references/evidence.md](references/evidence.md)). *Done when* the next cycle reports
   the share that no longer rests on a guess.
9. **Report, and end in a state.** Give the output below, with the console path. The cycle
   ends MOVED, BAR MET, PARKED or STALLED, as [references/method.md](references/method.md)
   defines them. *Done when* the report is sent and the next item has an owner.

To show Phill the screen, or to work on the Mission Control version, read
[references/console.md](references/console.md) first.

## Output format

Paste the numbers from the cycle's `summary.txt`; do not retype or round them. Then:

```
PROVING GROUND <product> at <commit, 12 characters>   cycle ended: MOVED | BAR MET | PARKED | STALLED
Proven (VERIFIED): <n> of <cells> cells, was <n>
Lab bar: <p> of <t> gates PASS, <f> FAIL, <u> UNKNOWN: MET | NOT MET
Customers who finish (SIMULATED): <low>% counting only what is proven, <high>% if every unproven cell works
Moved this cycle: <cell: old status to new status, run id> | none
Fix next: <cell> <one line> -> <owner and card> | none
Prove next: <cell> <one line> | none
One decision for Phill: <the decision, with one recommendation> | none
Console: <path or link>
```

The words VERIFIED and SIMULATED stay on those lines. A reader who sees only this block must
not be able to mistake a simulated figure for a measured one.

## Calibration

- A cycle of 100,000 simulated customers takes seconds (about 2 on a 14-screen map). If it
  takes minutes, the map has a loop; read the `no-endless-loops` gate.
- A journey is 8 to 20 screens and a product 30 to 80. Past about 150, split by persona.
  Under 5, it is a checklist: go back to the map step.
- Rank 1 cells (`exposed`, `legal`) need 3 passes on the target commit; core cells need 1.
- One item per cycle. Two cycles that move no cell is STALLED: stop and call
  `goal-circuit-breaker`.
- A Jev pilot is 12 screens and a few cents. An estimate over a few dollars means the plan
  is wrong. Rotations that disagree by more than 0.25 are not used.
- Observed behaviour replaces a guess from 30 observations per group.
- A first map covers a small part of a real product (RestoreAssist's starter: 39 steps
  against 211 pages). Expect the map gate to fail for several cycles.

## What this skill is NOT

- Not the verdict. Meeting the lab bar goes to `readiness-architect`, then to Phill.
- Not the builder or the overnight runner. That is `repo-captain` and `shipyard`.
- Not the release gate. That is `pr-release-gate` and `merge-gate`.
- Not `goal-loop`. That runs the long goal; this is the Walk it calls.
- Not a test framework. It ranks and reads the product's own tests and adds none.
- Not a load test, and not market research. The crowd's figures are hypotheses.
- Not Mission Control. The console is a page and a brief; the screen is Pi-Dev-Ops' build.

## Hard rules

1. **Never say proven, tested or ready without a run on the target commit ingested into the
   lab.** Earlier versions of this work reported "done" from reading code.
2. **Never present a simulated figure as a measurement.** Keep the label on every number.
   A crowd result that reads as a readiness score is the failure this skill exists to stop.
3. **Never test against production or real customer data.** Lab runs use the proving
   environment and invented people.
4. **Nothing reaches Jev except reviewed, committed cards, under a hard cap, and its answer
   never passes anything.** Run output goes to Jev only after Phill decides it may.
5. **Do not build a second runner, console, data store or test suite.** The previous
   version of this skill rebuilt machinery the estate already had, because only two
   repositories were read first. Read [references/estate-map.md](references/estate-map.md).
6. **Do not write a model name, price, limit or version from memory.** The previous version
   named models that were superseded within days. Read the vendor's page and date it.
7. **A report is not the end of a cycle.** The cycle ends when the next item has an owner or
   is parked on Phill with a recommendation.
8. **Never weaken a check to pass it.** A rank, a gate or the bar changes only through a
   reviewed change to the world file that Phill merges.
9. **Do not add or change hooks, and do not force a session to continue.** Continuity comes
   from scheduled cycles (founder directive, 12/11/2026).
10. **Merging, production, spend, secrets and visual acceptance are Phill's.** Park them;
    never act on them.

## Known limits of the tool

- The tool deletes nothing (a test holds it to this). The one exception is a save's own
  half-written temporary file, removed only while its name still holds the file `mkstemp` made.
- A cycle is written into a hidden folder, `cycles/.<stamp>-<seed>.partial`, and renamed to
  `cycles/<stamp>-<seed>` only when every file is in it. A cycle that fails leaves its `.partial`
  folder for a person to inspect and remove; the message names it. Anything that lists `cycles/`
  must ignore names starting with a dot. `latest.json` only ever names a published cycle.
- `jev-plan` writes cards under `cards/<map version>/<state>/`, one folder per version of the map.
  Cards from an earlier plan or map version stay on disk and are never read: the plan's globs
  match only its own folder, and `jev-ingest` counts only the cards `plan.json` lists. A card a
  person adds beside the plan's cards is likewise not read. `plan.json` is the single list.
- A temporary file left by a save that was killed (SIGKILL, power cut) is a hidden
  `.<name>.<random>.tmp` file beside the target. It is not removed automatically; delete it by hand.
- `jev-plan` and `cycle` do not check that the `--out` or `--state` folder itself, or its parents,
  are not links, except that `journey` and `jev-plan` refuse a `--state` that is itself a link;
  only folders the tool makes inside them are checked.

## Provenance

Method and sources are in [references/method.md](references/method.md). The Jev seat follows
arXiv 2610.01834 and the TypeSafe documentation. The proof rules follow RestoreAssist's
`e2e/walkthrough/verify.mjs` and the Live Wall brief in Pi-Dev-Ops. The console follows
Phill's benchmark image of 12/12/2026. Built in a cloud session against CleanExpo
skills-library `81422df`, Pi-Dev-Ops `9753a47` and RestoreAssist `320b3c9`; no code copied.
