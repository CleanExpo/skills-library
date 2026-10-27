# eng-concurrency case set

`eng-concurrency.json` is the case set for the `eng-concurrency` bench seat in the Specialist Board experiment
(spec 2026-10-26, sections 9 step 2 and 15 AC-1/AC-3). It is the `cases.json` shape `score_candidate.py` reads:
`{"inputs": {key: fixture text}, "defects": [...]}`.

- 44 cases (EC01 to EC44), every one `expected_seat: eng-concurrency`, 37 source groups (24 cases in 20 groups frozen 26/10; 20 cases in 17 groups added 27/10, see Extension below).
- EC01 is the existing D1 (retry backoff never read) with the whole of `fixture/lib/sync-queue.ts` as its input.
- EC02 to EC24 are real past findings from review reports and memory files. Each has its own small fixture
  (15 to 45 lines, in the defect's language, no comment or name that points at the defect), a signature, and its own
  `controls.perfect`, `controls.decoy` and `controls.verbose_decoy`.
- Check the controls with: `python3 score.py --self-test --cases cases/eng-concurrency.json` (exit 0 = every case's
  perfect hits, the shared empty text hits nothing, decoy and verbose decoy hit nothing).

## Held-out split

Drawn by source, never by case (findings from one review share a `source_group` and stay on one side).
Rule: order the distinct `source_group` ids by `sha256(source_group)` hex ascending; mark groups held out in that
order until at least 8 defects are held out; every other group is training. `D1-fixture` (EC01) takes part like the rest.

Held out (6 groups, 10 defects): S9 (EC10), S13 (EC13, EC14, EC15), M2 (EC22), S5 (EC08), M1 (EC21), S1 (EC02, EC03, EC04).
Training (14 groups, 14 defects): S10, M4, S3, M3, D1-fixture, S16, S2, S6, S4, S17, S12, S18, S15, S14.

## Extension, 27/10/2026: held-out set grown to 30 (Phill: "yes")

The 27/10 controls-only diagnostic (report `ops/board/reports/2026-10-27-eng-concurrency-diagnostic.md`) found
one-run noise of 0.2 (two of ten held-out cases flipping between identical runs), as large as the KEEP bar. With
10 held-out cases one case moves recall by 0.1, so the held-out set grew to 30.

- 20 new cases, EC25 to EC44, all **held out**, in 17 new source groups (N01 to N17). No original case or
  group moved: EC01 to EC24, their inputs and the split above are byte-for-byte the 26/10 file, kept verbatim as
  `eng-concurrency.frozen-20261026.json` (sha `31849c98...`). Candidate c1b was drafted against that file, so
  nothing a candidate could have seen entered the scored set.
- Each new case is a real past finding, citing its review report or memory note (durable paths only), with a
  15-45 line fixture, a signature, and its own perfect, decoy and verbose-decoy controls.
- Rule for new cases: every `must_include` term is a code identifier that appears in the case's own fixture, never
  an everyday word (the first draft's "spool", "sent", "record" made the contamination guard fire on unrelated text).
- Dropped before freezing: a draft EC45 (asynchronous hook verified synchronously, group N19). Its fixture never
  shows the `async` setting, so no reviewer could find the defect from the code given; an unfindable case adds noise.
- `test_case_set.py` checks all of this and that this README records the file's current sha.

Known limit (follow-up): `check_contaminated` also matches each held-out case's `any_of` synonyms ("crashes",
"interrupt", "mutable"), which any concurrency prompt uses, so c1b now reads as contaminated against the grown set
although it was written before these cases existed. Controls-only runs skip that guard.

## Frozen

File sha256 (`eng-concurrency.json`): `fe6b2dc02b5e70bffa6aa1f6425e9ed8523078c6be76a3c810e924b15fa8cb8f`
(26/10 file: `31849c98f8083bdbf93bcad9a4b0c5dbda3e987902cb68d1f12ce23aa1223f69`, kept as `eng-concurrency.frozen-20261026.json`)

Frozen before any candidate is drafted. Any edit to the file changes the sha; `score_candidate.py --expect-cases-sha`
refuses a changed file. Only the lead edits scorer and case files. A case that `audit_misses` flags as a near-miss
becomes UNPROVEN and is dropped from both arms, never relabelled.
