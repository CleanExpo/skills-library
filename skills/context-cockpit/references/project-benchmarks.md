# Project benchmarks

Founder direction, 25/12/2026: use the results of that night's work "as the benchmarks to
work from". A change to one of these areas reports its new number beside the baseline here.
A number is only comparable when it is measured the same way on a named commit.

## What each project is measured on

| Measure | Baseline, 25/12/2026 | Target | How to measure |
|---|---|---|---|
| RestoreAssist: New Zealand estimates with GST a cent out | 1,282 of 100,067 simulated | 0 | `tests/unit/money-rounding.property.test.ts` on the RA-9003 branch |
| RestoreAssist: Australian estimates with GST a cent out | 216 of 99,933 simulated | 0 | the same |
| RestoreAssist: discounted invoices a cent out | 39 of 160,373 simulated | 0 | the same |
| RestoreAssist: a $100 variation of a New Zealand invoice | $110 | $115 | the RA-9280 tests, then one real variation on the live site |
| Every project: model names with a shutdown date ahead | table below | 0 before each date | `check_model_pins.py --repo <path>`, `shutting_down=` (UNI-4303) |

Mentions in runtime source, on the commit shown. A mention can be a price table or a comment,
so read each one before changing it.

| Project | Commit | Shutting down | Already shut down |
|---|---|---|---|
| Unite-Group | `e50910b` | 36 | 184 |
| Synthex | `d324470` | 30 | 113 |
| DR-NRPG | `24414e3` | 9 | 25 |
| RestoreAssist | `0ae72c5` | 8 | 10 |
| Pi-Dev-Ops | `38adf08` | 6 | 8 |
| Disaster Recovery | `6649ef5` | 0 | 16 |
| CARSI | `b18fcc4` | 0 | 7 |
| Command Desk, ATO, Colosseum, Trade Hall | `df04714`, `1015060`, `4521b53`, `1c5f1ed` | 0 | 0 |

## The bar a change has to clear

1. **Rule first.** Write what the right answer is before touching the code. Never loosen the
   rule to get a pass. If the scope narrows, say so on the ticket.
2. **Measure the fault on today's code**, so the improvement is a number.
3. **10,000 or more generated cases** for any calculation, checked by a second method that
   shares no code with it.
4. **Every new test fails on the old code first.** Screen tests use the route's real answer.
5. **Two model families review it.** The review rules and the three-round cap are in
   `CLAUDE.md`. A fault that was there before gets its own ticket.
6. **Live means proven live:** the deployed commit matches, and one real customer path was
   walked. Until then say built, reviewed or merged, whichever is true.

## Keeping this page true

Update a baseline only with a new measurement, its commit and its date. When a target is met on
the live site, record that and move the row out of the way. Never edit a number from memory.
