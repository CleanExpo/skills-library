# Product profile: RestoreAssist

Read this before any cycle on RestoreAssist. Everything under "Verified" was read from the
repository at commit `320b3c9a56b4` on 12/12/2026. Check it again against `main` before you
rely on it; the SOP is `seek-latest-before-task`.

## Contents

- Verified: what the product already has
- Verified: what the last recorded walkthrough showed
- The starter map
- The first cycles, in order
- Founder requirement: the Sketch standard
- Commands

## Verified: what the product already has

| Thing | Fact | Where |
|---|---|---|
| Size | 211 pages and 610 route handlers | `app/**/page.tsx`, `app/**/route.ts` |
| Sections | 18, in priority order, inspections first | `scripts/test-programme/sections.mjs` |
| Test matrix | every section against six kinds of test (stress, capability, product, packages, systems, walkthrough), with a results table and a checker that has a self-test | `docs/testing/SECTION-TEST-MATRIX.md`, `scripts/test-programme/check-matrix.mjs` |
| Personas | Olivia (owner, O1 to O14), Tom (technician on a phone, T1 to T14), Claire (portal client on a phone, C1 to C11); Mia Nguyen (manager without billing rights) and Dana Whitfield (owner of a fresh business) in `e2e/programme/` | the matrix |
| Walkthrough | 39 steps, one JSON line per step with a screenshot, a verifier that refuses fabricated or mixed runs | `e2e/walkthrough/` (`steps.json`, `recorder.ts`, `verify.mjs`) |
| Where the walkthrough runs | by hand, against a local server only; the config refuses any other address; no pipeline boots one | `e2e/walkthrough/walkthrough.config.ts`, the matrix |
| AI canary | synthetic companies and jobs against the sandbox, with a spend ceiling | `packages/pilot-tester/` |
| Load | one scenario per section, local only | `scripts/test-programme/stress.mjs` |
| Browser tests | `@playwright/test ^1.65.2`; property testing with `fast-check` is installed | `package.json` |

The lab adds no test framework to this. It reads the walkthrough's output as it is.

## Verified: what the last recorded walkthrough showed

From the matrix's results rows dated 29/11/2026 (a local run). RECORDED, not re-run.

- 21 of 39 steps passed. 9 failed, 6 were EXPECTED-BY-CODE and 3 were BYPASS.
- The matrix puts 16 of those 18 down, wholly or partly, to the local stack and not the
  product: no Stripe keys (O5 to O8, O12), no Cloudinary keys (T7, C4), no workspace AI key
  (T5, T9, T10, and so C6 and C11, because the report stays a draft), an authority-form seed
  that was not run (C3), no Bluetooth meter in a test browser (T13), Restoration Pulse off
  by default (C10), and a submit that needed the missing photos (T14). The other two are
  app rules alone (O4, T11).
- So the paid journey has not been watched end to end: subscribing, buying add-ons, photo
  upload, the AI scope, signing, the report PDF and the client's download are all unproven
  by the walkthrough.
- The matrix also records: tenant isolation proven on 5 endpoints and "not measured" on the
  other 26; the durable rate limiter letting one or two extra answers through under a burst;
  a manager's menu offering Account & Billing; the `admin-ops` load result withdrawn as
  UNPROVEN (RA-8691); and the ABN-free sign-up spec switched off because its screen is not
  built.

Other kinds of test cover parts of these steps. The statement here is only about the
persona walkthrough, which is the closest thing the product has to a customer rehearsal.

## The starter map

`assets/starters/restoreassist/world.json` is a DRAFT built by this skill's author, not by
the product team. Step titles and sections are copied from the repository. The order of
each journey, which steps are optional, every weight and every bias are assumptions, listed
in the file under `assumptions`. Deviations are included only where a test file with a
matching name exists. `records.json` beside it carries the 29/11/2026 results as document
records, so they show as `stale` or `unmeasured`, never as proven.

It maps the 39 walkthrough steps and little else. Against 211 pages that is a small part of
the product, and the map gate will say so once it is given the route list.

## The first cycles, in order

1. **Put the map under review.** Copy the starter to `proving-ground/world.json` in the
   product repository and open it as an ordinary reviewed change. Someone who knows the
   product corrects the journeys and ranks. Done when `lab.py validate` exits 0 on `main`.
2. **Ingest what exists.** If a walkthrough run folder exists, ingest it with the commit it
   ran against. Done when the console shows the run's screenshots step by step.
3. **Make the walkthrough able to measure everything.** This is the largest single gain:
   16 steps could not be measured, wholly or partly because of the environment. It needs test-mode payment keys,
   test media storage, a workspace AI key and the form seed, on a stack the walkthrough is
   allowed to reach. Placing keys is Phill's; record it as one decision with the
   recommendation "give the local proving stack test-mode keys", and do not work around it.
   Done when a run has no UNMEASURED, BYPASS or environment FAIL.
4. **Tag the tests that already exist.** Add `@cell:` tags to the existing specs and a JSON
   reporter to their run, then ingest. This raises proven cells without writing a test.
5. **Work the queues.** Rank 1 first. The matrix's own named gap, isolation on the 26
   unmeasured endpoints, belongs at the top.
6. **Pilot Jev** on the 12 busiest decision screens (see [jev.md](jev.md)).
7. **Mission Control screen** as its own brief (see [console.md](console.md)).

## Founder requirement: the Sketch standard

On 12/12/2026 Phill gave a reference image and asked that the RestoreAssist Sketch reach
that level of detail. It is on the starter map as cell `T8v/to_standard`.

- The standard is the drawing style and level of detail: walls with thickness, door swings,
  windows, room names with dimensions, fixtures and furniture symbols, dimension chains
  outside the plan, a selected room with handles, and a room panel with name, dimensions
  and area. The figures in the image do not add up (7.60 m beside 4.40 m) and are not part
  of the standard.
- From reading `lib/sketch/` (not from seeing it render): wall thickness presets, door leaf
  and swing arc, a window glazing symbol, room dimension labels, a fixture type and a room
  panel are present. No furniture symbols were found. External dimension chains were not
  confirmed either way.
- First step: capture today's Sketch at the same framing as the reference and list the
  differences. Then run it as a `gauntlet-loop` against the reference.
- Phill's sign-off on the rendered Sketch is the pass. No functional test stands in for it
  and no agent may record it.

## Commands

```bash
L="python3 ${CLAUDE_SKILL_DIR}/scripts/lab.py"
W=proving-ground/world.json                       # in the RestoreAssist checkout, once step 1 has merged

node scripts/test-programme/check-matrix.mjs      # the product's own matrix check
npx playwright test -c e2e/walkthrough/walkthrough.config.ts          # needs a local server; see its header
node e2e/walkthrough/verify.mjs <run folder>/results.jsonl            # the product's own verifier, first

$L ingest walkthrough <run folder> --world $W --commit "$(git rev-parse HEAD)" --env local
$L surfaces --next app > /tmp/ra-routes.txt
$L cycle $W --commit "$(git rev-parse HEAD)" --surfaces /tmp/ra-routes.txt
```

Before step 1 has merged, the starter can be tried in place:
`$L cycle ${CLAUDE_SKILL_DIR}/assets/starters/restoreassist/world.json --state /tmp/ra-lab`
after `$L ingest records ${CLAUDE_SKILL_DIR}/assets/starters/restoreassist/records.json --world <same world> --state /tmp/ra-lab`.
