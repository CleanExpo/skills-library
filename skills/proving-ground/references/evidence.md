# Evidence: the ledger, the labels and the run pack

Read this before ingesting a run, and whenever a number is about to be reported.

## Contents

- The five labels
- The ledger and its two rules
- Statuses
- Ingesting evidence
- What the lab checks, and what it leaves to the product's own verifier
- Calibrating the crowd
- The state folder
- The run pack and the event stream

## The five labels

Every figure the lab produces carries one of these. Say the label whenever you repeat the
figure, in a report, a ticket or a message to Phill.

| Label | Means | Example |
|---|---|---|
| VERIFIED | observed on the real product by a run on the target commit, with the evidence file named | "8 of 18 cells proven" |
| RECORDED | written in a document, or seen on an earlier commit; not re-run | "21 walkthrough steps passed on 29/11/2026" |
| SIMULATED | produced by the crowd model | "62% of customers finish" |
| ASSUMED | a prior or a stated chance nobody has measured | "untested cells work 60% of the time" |
| UNMEASURED | a recorded step that measured nothing, or that the ledger did not take in (no cell, no time) | "step 2: not measured" |

A recorded step's label is worked out from its result and commit by `pack.step_label` (and the
same rule in the console), never stamped: measured on the pack's commit is VERIFIED, measured on
another commit is RECORDED, nothing measured is UNMEASURED. Only a step the ledger took in
(`admitted`) can be VERIFIED or RECORDED. A step the ledger refuses (no matching cell, no
tries, a try with no start time) is rewritten at that point by `proof.refuse`: its `result`
becomes `unmeasured`, the source file's claim moves to `claimed`, and `refused` gives the
reason, so every display and export follows the ledger rather than the source file. A run
saved without an admission record is treated the same way when a pack is built. The console
marks a pass after a failed try and a result from another commit in the step's own words.

Source files are untrusted. Every value read from one is type-checked (`shapes.text`, `shapes.items`,
`shapes.whole` in shapes.py, and `_when` in proof.py), and every observation needs an ISO 8601 time; observations are
ordered by real time, not text. A walkthrough line that cannot be read (including a line that is
not JSON) and could record a failure or gap refuses the whole run; an unreadable PASS line is only dropped.
A Playwright report is refused whole when it holds an entry that is not a test record, a try
status Playwright never writes, or a test that recorded a failure but has no start time. A document
records file is all or nothing and every cell must be on the map. A Playwright test marked
expected to fail (`test.fail()`) records a failing try as a known gap and a passing try as
unmeasured. A file in a shape the readers do not expect is refused before the ledger is written. A failure or gap naming a cell that
is not on the map, a Playwright test naming two cells, and a file already ingested under
another commit are refused too; one evidence file proves one commit.

Every result lands on exactly one cell, or the file is refused. An evidence key may be listed
by one cell only, may not have spaces at either end, and may not be another state's or cell's
name (a key may repeat its own state's name only when that state has no other `ok` cell). A
walkthrough line whose `cell` disagrees with the cell its step implies refuses the run. In a
Playwright title only `@cell:<id>` names a cell. A name given twice in one JSON object (map,
results line or report) is refused, as is an outcome table that maps to anything but pass,
fail, gap or unmeasured. One ledger holds results for one version of the map: a changed map
needs a new `--state` folder, so a renamed or reused cell never inherits old results.

Observed behaviour files and the policy are held to the same rule. An observed row needs a
whole count `n` of 1 or more and may name only traits and values the map has; a line with a
name given twice is refused. A policy cell must say where its numbers came from (`source`:
prior, jev or observed); nothing is assumed observed, an observed cell must carry its whole
count `n`, and every weight must be a number of 0 or more.

Every number read from any file must be finite and no larger than 10^12 (`shapes.LIMIT`). The
JSON reader accepts NaN, Infinity, 1e308 and 10**400; a nan weight once passed the map check, and
two 1e308 weights add up to infinity, which gave one option every simulated journey. A bound on
each number cannot bound a product of many, so the map check also refuses a state whose option
weights times their biases above 1 could add up past a number, and the simulator refuses any
option total that is not a finite number (`sim._Tables.build`, the one place weights become
chances).

Every file the tool writes goes through one function, `shapes.save_bytes` (`save` and `save_text`
call it), and a test reads every module to refuse any other write. Each file is saved all or
nothing: written to a new file beside its target whose name no one can guess, created only if
nothing is there, then moved into place in one step. A link left beside or at the target is
replaced, never written through. Two files cannot be swapped in one step, so a command first checks that every file
it will save can be written (`shapes.ready_to_save`), then saves them one at a time in a fixed
order: copies the readers check against the main file first, the main file at one commit point,
reports for people last. `ingest` saves `runs.json` before `proof.json`; a run the ledger does
not hold shows only as unmeasured, and if `proof.json` cannot be saved the run list is put back
as it was. A save keeps the mode of the file it replaces and is on disk before it takes the
target's name. `jev-ingest` and `calibrate --write` save the policy, then their
report; if the report cannot be saved the command prints REPORT NOT SAVED, names the policy as
saved, and exits 2. `jev-plan` removes an earlier `plan.json` before its first card, then saves the
cards, the manifest proposal and the plan last, so a run that stops partway leaves no plan. A cycle
writes its own new folder first and points `latest.json` at it last.

The tool's own files are read back under the same rule. The ledger is checked observation by
observation on load, with the same rules as when an observation is added; one bad entry refuses
the ledger. The saved run list is checked against the ledger before a pack is built: a step
shows VERIFIED or RECORDED only if the results and times the saved steps claim for a cell, try by
try and in order, are exactly those the ledger holds for that run, cell and commit (and a step's
own result is its last try),
and frames are read only from a run folder the ledger recorded. A policy must carry this
product and the policy schema. A Jev plan must match this map; each card is answered once;
probabilities must be shares from 0 to 1 and spend a figure of 0 or more. A file the command
needs must exist. A bar gate must carry settings that measure something, and a gate with
nothing in scope, or a drift check against an empty list of screens, is UNKNOWN, never PASS.

The rule for Playwright, in one line: a test that will not be counted (no tries, a try with no
time, or a cell that is not on the map) may be left out only when the report itself shows it
passed or was skipped; otherwise the whole report is refused. A test whose status says it failed
while its tries say it passed, report totals that count more failing or flaky tests than the
tests show, and run errors outside any test refuse the report too.

Stated limits (rules of the ledger, kept on purpose):

- A walkthrough step that reached no network is unmeasured whatever it recorded, pass or
  failure; it ran nothing (the RestoreAssist verify.mjs rule).
- A cell is judged by its latest decisive result on the target commit. A known gap followed
  by a later pass reads proven: the pass is the newer evidence. Any failure on the target
  commit keeps the cell from proven (flaky).
- Runs on the target commit are judged on their own; documents only inform cells with no
  run on that commit.
- Time order comes from the evidence files. A time with no zone is read as UTC, and equal
  times keep the order they were ingested in. The default target commit is the commit of
  the latest run observation; pass --commit to fix it.
- Tests and steps that name no cell are listed as unmapped and counted nowhere. The console page makes no network
request: its Content-Security-Policy refuses other sites, it uses the reader's own fonts, and it
shows only screenshots from its own folder or embedded in the pack.

The founder intent sets the standard this follows: simulated state is never presented as
real fact, and AI output is unverified until checked against a source that is not a model.

## The ledger and its two rules

`proof.json` in the state folder is an append-only list of observations. A status is
derived from it for one target commit each time; nothing stores "proven".

1. **A pass belongs to its commit.** On any other commit it is only `stale`. A release
   candidate is proven by runs on that candidate.
2. **A failure stands until disproven.** A failing or gap result keeps its status on later
   commits until a run on the target commit passes.

A run observation must name the run and the commit. The lab refuses one that does not.

Every observation also names the record it came from: the evidence file with its sha256, and
the line or test try inside it. Only a second reading of the same record is merged, so two
different results are always two observations, even at the same moment. A walkthrough step,
pass or fail, that reached no network is recorded as unmeasured. A Playwright try with no start
time takes the test's last start time; a test with no start time at all is reported as a
problem and none of its tries count.

## Statuses

| Status | Meaning | Scenario treatment |
|---|---|---|
| `proven` | every measured run on the target commit passed | works everywhere |
| `flaky` | passes and failures on the target commit, latest a pass | unknown |
| `stale` | passed on an earlier commit or in a document | unknown |
| `unmeasured` | tried; the environment could not measure it | unknown |
| `untested` | nothing observed | unknown |
| `gap` | the code is known not to support it yet | stops the customer |
| `defect` | the latest measured run failed, for any reason | stops the customer |

`defect` means "failing in the latest run", not "the product is at fault". A checkout that
answers 500 because the test stack has no payment keys shows as failing until it passes.
The fix may be to the environment. Either way it is the next thing in the way.

## Ingesting evidence

```bash
L="python3 ${CLAUDE_SKILL_DIR}/scripts/lab.py"
$L ingest walkthrough <run folder> --world <world.json> --commit <sha> --env <where it ran>
$L ingest playwright  <report.json> --world <world.json> --run <id> --commit <sha> --env <where>
$L ingest records     <records.json> --world <world.json>
```

- **walkthrough** reads `<run folder>/results.jsonl` in the shape RestoreAssist's
  `e2e/walkthrough/recorder.ts` writes (one line per step, with outcome, note, screenshot,
  requests and `observed`). Outcomes map as: PASS and PURCHASED pass; FAIL fails;
  EXPECTED-BY-CODE is a gap; SIMULATED, BYPASS and UNMEASURED are unmeasured. A world may
  set its own map under `evidence.outcomes`.
- **playwright** reads the JSON reporter's file (`--reporter=json`). Every try of a test is
  kept, so a test that failed and then passed on retry shows as `flaky`. Checked against a
  real Playwright 1.63.0 report; the fixture is `tests/fixtures/playwright-report.json`.
  Screenshots are used only when they are image files inside the report file's folder, so
  write the report at the project root (beside `test-results/`). An attachment outside it,
  or one that is not an image, is dropped and the console says so.
- **records** takes results written down elsewhere: a JSON list of
  `{cell, result, at, ref, note}`. They can show as `stale`, `gap`, `unmeasured` or
  `defect`. They can never show as `proven`. Use it to carry a document's history into the
  lab, and for nothing else. Never type in a pass that a run should have produced.

## What the lab checks, and what it leaves to the product's own verifier

The lab checks the shape of what it reads: one run per file, a known outcome, a time, a
screenshot path that resolves inside the run folder, and that a failure or gap reached the
network (a step that reached nothing is `unmeasured`, however its screenshot looks; this is
RestoreAssist's own rule from `e2e/walkthrough/verify.mjs`). It records the evidence file's
path and sha256 on every observation so an auditor can re-check the source.

It does not replace the product's verifier. Run that first (for RestoreAssist,
`node e2e/walkthrough/verify.mjs <results.jsonl>`) and keep its output beside the run. A
release decision rests on the estate's gates, which bind independent review to the exact
commit. The ledger is an index of evidence, not a release receipt.

## Calibrating the crowd

When real behaviour exists (pilot users, or decisions recorded in real runs), score the
crowd against it:

```bash
$L calibrate <world.json> --observed <observed.jsonl> [--write]
```

`observed.jsonl` holds counts only, one object per line:
`{"persona": "tom", "state": "T5", "option": "manual", "n": 37, "traits": {"experience": "seasoned"}}`.
No names, emails, account ids or free text; the reader refuses any other field. The score is
the multi-class Brier score against a know-nothing baseline. Skill at or below 0 means the
policy tells you nothing about these customers yet. `--write` replaces the guess with the
observed frequencies, smoothed by half a count per option (`(count + 0.5) / (n + 0.5 * options)`), for every group of `--min-n` (default 30) or more. A Jev answer never overwrites one.

## The state folder

`~/.local/state/proving-ground/<product>/` unless `--state` says otherwise. One writer at a
time: claim the product on the board before a cycle.

| File | What it is |
|---|---|
| `proof.json` | the ledger |
| `policy.json` | behaviour cells from Jev or observation, each with its source |
| `runs.json` | the last 12 ingested runs, step by step, for the console |
| `jev-report.json` | what the last `jev-ingest` did with each card: stable, unstable, does not fit or unavailable |
| `calibration.json` | the last `calibrate` score of the policy against observed counts |
| `cycles/<stamp>-<seed>/` | one folder per published cycle (a second cycle in the same second gets -2, -3; a failed one stays as a hidden `.<stamp>-<seed>.partial` folder, which readers ignore): `summary.txt`, `sim.json`, `run-pack.json`, `events.jsonl`, `console.html`, `frames/` |
| `latest.json` | pointer to the newest cycle |

## The run pack and the event stream

`run-pack.json` (`proving-ground.pack/1`) is one snapshot: the map, every cell's status and
traffic, the simulation, the bar, the two queues and the recorded runs. `console.html` is
the console with that pack embedded, so it opens from a double-click.

`events.jsonl` is the same snapshot as ordered events for a consumer that ingests rows:
`snapshot`, `run`, `step`, `sim`, `finding`, `gate`, `bar`. Every event has `v: 1` and a
`type`; step, sim and finding events carry a `label`. A consumer must treat a missing
snapshot as unknown, never as a pass.
