# Affected tests locally, full suite on GitHub (R1)

Founder ruling R1, 24/11/2026 ("Yes, move to CI"; `ops/pr-throughput-design-20261124.md`).
Tickets: UNI-3541 (heavy lock), UNI-3544 (Node before any lock).

## What runs where

| Where | What | Proves |
|---|---|---|
| Mac, `issue` and pre-push `verify` | type-check and lint (`--test`), plus the tests this change can affect (`--affected-tests`) | the change does not break what it touches |
| GitHub, required checks on the exact pushed head | the full suite (split across machines if the repo shards it) | the whole suite on this commit |

`publish`, `attest` and the PR-create check refuse the receipt status until the declared
full-suite check on the exact head has completed with conclusion `success`. Pending, failed,
cancelled, skipped or absent is refused.

## The repository declares its full-suite check

`.github/pr-release-gate-full-suite`, committed, one GitHub check name per line (`#` starts a
comment). Name the required check itself: for a sharded matrix, the aggregate job that fails
when any shard fails (RestoreAssist RA-8625), never the shard names. The file is read from the
commit, not the working tree.

A repository with no declaration keeps the full suite on the Mac: `--affected-tests` plans
`full` there, because GitHub may not run its tests as a required check at all.

## How the affected set is chosen (`scripts/affected_tests.py`, the one owner)

- **Vitest:** `npx vitest related --run [--config C] <changed files>`, with the `--config` the
  repo's `test:unit` (or `test`) script passes. `related` selects a changed test file and every
  test that imports a changed source file, from the exact `base..head` list the receipt binds.
  `--changed` was not used: it re-reads git at run time and counts uncommitted edits.
- **Python manifest repos** (skills-library): the touched suites the manifest runs, plus every
  manifest suite in the same `skills/<name>/` directory as a touched file.
- **Full suite instead**, under the heavy lock: a root config file changed (package.json, a
  lockfile, tsconfig, a vitest/vite/jest config, `.github/`, `.husky/`, pyproject, conftest,
  the test manifest), a file was deleted or renamed, a changed file is outside the module graph
  (JSON, SQL, docs), the repo has no runner the planner knows, no full-suite check is declared,
  or the affected run found zero tests ("No test files found" exits 0 in Vitest; it is not a
  pass).

## The heavy lock (UNI-3541)

`--affected-tests` requires `--heavy-lock <file>` and refuses at once without it, because an
affected run can fall back to the full suite. The path is never derived from `TMPDIR`: two
lanes with different temp directories would lock different files and exclude nobody.

- Affected plan: nothing queues.
- Full plan: only the recorded full-suite command holds the lock, in `issue` and again in the
  pre-push `verify`. The issue as a whole, and its CI mirror, is not queued: the mirror has its
  own slot queue (RestoreAssist's lead took it out from under `ra-heavy.lock`, 24/11/2026).
- Plain `--test` commands with `--heavy-lock` keep the RA-8585 behaviour (the whole issue
  queues), and the pre-push re-run of that receipt now holds the same lock. The lock is not
  re-entrant, so the held path is passed to children in `PR_RELEASE_GATE_HEAVY_LOCK_HELD` and
  they do not take it again.

## Node (UNI-3544)

The Node check runs with the cheap checks, before any lock. When the Node on PATH does not
match `engines.node` or `.node-version`, the gate picks an installed one that does (nvm, then
Homebrew `node@N`) and puts it first on PATH for everything it starts. If none matches, it
refuses in seconds; it never installs Node.

## The CI mirror never claims the full suite for a partial run

- A job whose steps pass `--shard`, or whose matrix has a key naming a shard, is recorded as
  a counted `SKIP-test-gap` row marked `partial`: the mirror runs one matrix entry, which
  would be one shard.
- With `--affected-tests` and an affected plan, the job named by the declaration, and the
  matrix jobs it needs, are recorded the same way, but only when every non-setup step in it
  runs tests. A declared job that also holds other guards (skills-library's `checks` runs a
  secret scan) is run whole, so no guard drops out of the local run.
- Named limit: a split hidden from both the step text and the matrix keys is not detected.
- The report then carries `"full_suite": false`. A receipt whose mirror ran partially, in a repo
  that declares no full-suite check and without a full local plan, is refused.
