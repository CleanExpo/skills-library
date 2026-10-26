# eng-concurrency case set

`eng-concurrency.json` is the case set for the `eng-concurrency` bench seat in the Specialist Board experiment
(spec 2026-10-26, sections 9 step 2 and 15 AC-1/AC-3). It is the `cases.json` shape `score_candidate.py` reads:
`{"inputs": {key: fixture text}, "defects": [...]}`.

- 24 cases (EC01 to EC24), every one `expected_seat: eng-concurrency`, 20 source groups.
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

## Frozen

File sha256 (`eng-concurrency.json`): `31849c98f8083bdbf93bcad9a4b0c5dbda3e987902cb68d1f12ce23aa1223f69`

Frozen before any candidate is drafted. Any edit to the file changes the sha; `score_candidate.py --expect-cases-sha`
refuses a changed file. Only the lead edits scorer and case files. A case that `audit_misses` flags as a near-miss
becomes UNPROVEN and is dropped from both arms, never relabelled.
