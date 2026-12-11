# The method

Read this once before a product's first cycle, and again when a cycle stalls.

## Contents

- The idea in one paragraph
- What "tested 100,000 times" means here
- The fidelity ladder
- The four scenarios and the numbers they give
- How the two queues are ranked
- The cycle, and when it stops
- What simulation cannot tell you
- Sources

## The idea in one paragraph

A product is ready when a paying customer can do the job they bought it for, on the commit
that is about to ship, and we have watched that happen. Testing everything is impossible, so
the method spends proof where customers actually go. It writes the product down as a
**Decision Map** (every screen, and everything a person or the outside world can do there),
keeps a **proof ledger** of what has really been observed for each cell of that map, and
walks a **simulated crowd** over the two. The crowd does not test the product. It answers a
narrower question honestly: given what is proven and what is not, how many customers reach
their goal, and which unproven cell stands in front of the most of them? That ranked answer
is the work list. The work is then done on the real product, the evidence is ingested, and
the crowd is walked again.

## What "tested 100,000 times" means here

Three different things can be counted. Keep them apart whenever you report a number.

| Count | What it is | Label | Cost |
|---|---|---|---|
| Simulated customer journeys | Walks over the map in code. 100,000 take seconds. | SIMULATED | none |
| Jev decisions | Jev reading a persona card and choosing an option. | ASSUMED until calibrated | about US$4 to US$6 per 100,000 at the 12/12/2026 list price; re-read the price first |
| Runs on the real product | A browser or API run on the target commit, with evidence. | VERIFIED | minutes each |

Only the last one proves anything. A hundred thousand simulated journeys through a cell
nobody has run on the real product is one hundred thousand guesses. The crowd's job is to
make each real run count for the most customers.

Jev is not called once per simulated journey, because the same card gives the same answer.
It is asked once per distinct decision (persona, traits, screen), in every rotation of the
option order, and code multiplies those answers into journeys. A map of 40 decision screens
needs a few thousand Jev questions, not 100,000. Volume beyond that buys nothing until
Jev judges real screens from real runs, which needs a founder decision
(see [jev.md](jev.md), stage C).

## The fidelity ladder

Climb only as high as the cell's rank needs. Every level feeds the same ledger.

| Level | What runs | Proves | Estate asset to reuse |
|---|---|---|---|
| L0 crowd | `lab.py cycle` over the map | nothing; ranks the work | this skill |
| L1 properties | property tests on invariants (money adds up, tenant A never sees B, no write is lost) | a rule holds for generated inputs | the product's unit runner; `fast-check` where installed |
| L2 API journeys | scripted journeys against the sandbox API | the server does the job without a browser | RestoreAssist `packages/pilot-tester`, `scripts/test-programme/stress.mjs` |
| L3 browser journeys | Playwright personas, a screenshot and a result per step | a person can do it in the rendered app | RestoreAssist `e2e/walkthrough`, `e2e/programme` |
| L4 varied walks | the same personas with the deviations and faults the map lists | the product copes when people and networks misbehave | extend L3; one test per cell, tagged `@cell:<state>/<option>` |
| L5 people | a small trial with real businesses, then read-only checks on production | real behaviour; calibrates the crowd | the product's pilot plan; Phill opens it |

L0 to L4 never touch production or real customer data. L5 is a founder decision.

## The four scenarios and the numbers they give

Every simulated customer is walked four times with the same random draws, so the only thing
that differs is how the evidence is read.

| Scenario | Proven cell | Unknown cell (untested, unmeasured, stale, flaky) | Gap or failing cell |
|---|---|---|---|
| ideal | works | works | works |
| optimistic | works | works | stops the customer |
| expected | works | works with a stated chance (`p_works`, an assumption) | stops the customer |
| pessimistic | works | stops the customer | stops the customer |

- **Ceiling** (ideal): how many would finish if the product were flawless. The rest left by
  choice. That is a design and marketing number, not a testing one.
- **Ceiling minus optimistic**: customers lost to things already known to be broken.
- **Optimistic minus pessimistic** (the band): how far unproven cells could move the result.
  This is the cost of not knowing. Proving cells narrows it.
- **Vouched journeys**: of the customers who would finish, the share whose whole journey
  runs through proven cells. This is the one honest "how tested is it" figure, because it
  weights coverage by where customers go.
- **Decisions resting on a guess**: the share of simulated choices that came from a prior
  instead of Jev or observed behaviour.

A cell that degrades the job without blocking it (`impact: degrades`) lets the customer
continue and is counted under `goal_degraded`.

## How the two queues are ranked

`FIX NEXT` holds cells that are failing or known gaps. `PROVE NEXT` holds unknown cells.
Both sort the same way: gauntlet-ship's ship-blocking rank first (`exposed`, `legal`, `core`,
`undetected`, then `other`), and inside a rank by **finishers at risk**: simulated customers
who would have reached their goal and pass through the cell. `first stop for` counts the
customers for whom this cell is the first thing in the way.

Rank beats traffic on purpose. A rarely used cell that can expose another business's data
goes ahead of a busy cell that is merely unproven.

## The cycle, and when it stops

One cycle is: ingest what exists, run the crowd, take the top of `FIX NEXT` (or of
`PROVE NEXT` when nothing is known broken), do that one thing on the real product through
the estate's normal build flow, ingest the new run, run the crowd again with the same seed,
and compare the two packs. SKILL.md has the steps.

A cycle ends in exactly one of these states:

- **MOVED**: at least one cell changed status on the target commit. Report and continue
  with the next cycle if the session's contract allows.
- **BAR MET**: every gate is PASS. Hand the pack to `readiness-architect`. The lab does not
  declare a release.
- **PARKED**: the top item needs something only Phill can give (a key, a spend, a merge, a
  product decision). Record one decision with one recommendation and take the next item.
- **STALLED**: two cycles in a row moved no cell. Stop and call `goal-circuit-breaker`;
  more cycles would repeat the same failure.

## What simulation cannot tell you

- It cannot find a bug. It only knows what the map and the ledger say.
- It is only as true as the map. A screen missing from the map is invisible, which is why
  the bar has a gate comparing the map with the product's real routes.
- Simulated people are tidier than real ones. Published studies of LLM-driven test users
  find them more consistent and more agreeable than humans, useful for direction and
  ranking, and not a replacement for real behaviour. Treat every crowd figure as a
  hypothesis until it is calibrated against observed counts (see [evidence.md](evidence.md)).
- Jev is strong at choosing among options whose consequences are written in front of it,
  and weak at predicting something that is not in its input. That is why code writes the
  consequence of every option onto the card and Jev never invents one.

## Sources

Read on 12/12/2026. Re-read before relying on a detail; vendors change.

- Musa, "Operational profiles in software-reliability engineering" (IEEE Software, 1993):
  test in proportion to use.
- FoundationDB and Antithesis on deterministic simulation testing: seeded, replayable runs
  with injected faults.
- Anthropic, "Demystifying evals for AI agents" and "Harness design for long-running
  application development" (24/03/2026): separate the builder from the judge; agree what
  done means before building.
- UXAgent (CHI 2025) and Agent A/B: LLM agents as simulated usability participants;
  directionally useful, a complement to human testing.
- arXiv 2610.01834, "Code Owns the Simulation, Jev Owns the Evaluation".
- TypeSafe documentation, docs.typesafe.ai (models, System One, limitations).
- Google SRE: Production Readiness Review and the launch coordination checklist.
