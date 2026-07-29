# Run 1 — 2026-07-29, two seats, two arms

**Verdict: no signal. The harness works; this run does not decide anything.**

| | treatment (METHOD) | control (no METHOD) |
|---|---|---|
| recall, all 8 defects | 3.50 / 8 | 4.00 / 8 |
| recall, the 3 defects owned by a dispatched seat | 3 / 3 | 3 / 3 |

Seats dispatched: `eng-concurrency` (owns D1) and `eng-release` (owns D6, D8). Five of the eight
defects belong to seats that were not dispatched, so they could only be hit incidentally through a
`cross_domain` handoff. The headline recall number is capped by the roster, not by the arms.

**On the defects the dispatched seats actually own, the two arms are identical.** Both arms found
D1, D6 and D8. The entire 0.50 difference is D3 — the watchdog that records `alerted = true` for a
send that cannot fail — which the control-arm `eng-concurrency` run mentioned in a `cross_domain`
handoff to `eng-observability` and the treatment-arm run did not. One incidental mention, at n=2,
in the arm that is supposed to be the weaker one.

Nothing here supports the method layer and nothing here refutes it. It is a null result from a run
too small to have produced anything else.

## The scorer was wrong the first time, and the run is what caught it

The first scoring pass read control 4.50 against treatment 3.50. Half of that gap was a false
positive: D8 fired on the `eng-concurrency` control run, which contains no `/api/health`, no
`route.ts` and no `1.0.0`. It matched on "un**health**y" describing an overloaded server, "version"
describing row versioning, and "stale" describing a stale overwrite — three words about three
unrelated subjects.

The signature now anchors on the endpoint (`/api/health`, `health endpoint`, `route.ts`) rather
than the bare word `health`. All three controls still pass after the change.

This is the second signature defect the harness has caught in itself — the first was D6 matching
the filename `APPLIED_LEDGER.txt` rather than any claim about drift, caught by the decoy control
before any run existed. **Both were found by a check, neither by reading the manifest.**

## What the seats found that the manifest did not seed

Precision is not machine-scored, so this is a hand count. Neither seat padded: three claims each,
inside the cap, and every off-manifest claim below is real.

- **`003_rls_fix.sql` cannot apply at all.** Its `USING` clause reads `public.user_tenant_access`,
  and no migration in the fixture creates that table. Three of the four runs found this
  independently. I did not plant it — it is a genuine defect I introduced by accident when writing
  the fixture, and it is more interesting than the drift I did plant, because it means the seats
  found a defect the manifest cannot score.
- **A real bug in `migration_drift.py`.** Both `eng-release` runs reported that `--ref` defaults to
  `origin/main`, so against an untracked path the repository side of the comparison comes back
  empty and the tool reports the drift **inverted** — naming 001 and 002 as applied-out-of-band and
  never mentioning the unapplied 003. Same exit code, opposite diagnosis. The treatment run found
  the working invocation (`--ref worktree`) and reported the caveat alongside its evidence.
  That is a defect in shipped tooling of mine, found by the bench, and it is not fixed yet.

## What run 2 has to change

Dispatch all seven seats in both arms so every defect has an owner in the room, and repeat each arm
at least three times. Two runs per arm cannot separate a method effect from which way a coin landed.
