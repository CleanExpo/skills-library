# Affected tests locally, full suite on GitHub (R1)

## Contents
- [What runs where](#what-runs-where)
- [When the recorded commands run again (UNI-3566)](#when-the-recorded-commands-run-again-uni-3566)
- [The repository declares its full-suite check](#the-repository-declares-its-full-suite-check)
- [How the affected set is chosen (`scripts/affected_tests.py`, the one owner)](#how-the-affected-set-is-chosen-scriptsaffected_testspy-the-one-owner)
- [The heavy lock (UNI-3541)](#the-heavy-lock-uni-3541)
- [Node (UNI-3544)](#node-uni-3544)
- [The CI mirror never claims the full suite for a partial run](#the-ci-mirror-never-claims-the-full-suite-for-a-partial-run)

Founder ruling R1, 24/11/2026 ("Yes, move to CI"; `ops/pr-throughput-design-20261124.md`).
Tickets: UNI-3541 (heavy lock), UNI-3544 (Node before any lock).

## What runs where

| Where | What | Proves |
|---|---|---|
| Mac, review start (`discovery_sweep.py`, `independent_review.py`) | the same affected-tests command `issue` records, before any lane (UNI-4023, [discovery-first.md](discovery-first.md#test-precheck-the-affected-tests-before-any-lane-uni-4023)) | no review round is spent on a head whose own tests are red |
| Mac, `issue` | type-check and lint (`--test`), plus the tests this change can affect (`--affected-tests`) | the change does not break what it touches |
| Mac, push hook, pre-push `verify` and `gh pr create` | nothing again for a work branch; the recorded commands again for every other push (UNI-3566, below) | a push that reaches `main` directly was run on this machine first |
| GitHub, required checks on the exact pushed head | the full suite (split across machines if the repo shards it) | the whole suite on this commit |

`publish`, `attest` and the PR-create check refuse the receipt status until the declared
full-suite check on the exact head has completed with conclusion `success`. Pending, failed,
cancelled, skipped or absent is refused.

## When the recorded commands run again (UNI-3566)

`issue` ran them on the clean HEAD it signed. They are **not** run again only when all three
hold (`rerun_needed` in `pr_release_gate.py` is the one owner):

1. the receipt was issued on this exact commit, not carried to it by `resign-after-update`;
2. git itself says the push goes to one address (`git remote get-url --push --all origin`, so
   pushurl, insteadOf and pushInsteadOf count), that address is the same github.com repository as
   this clone's own `remote.origin.url`, `origin` carries no setting the gate does not recognise,
   and every ref published is a recognised work branch (`WORK_BRANCH`: a ticket branch such
   as `uni-3566-slug`, or `fix/`, `feat/`, `docs/`, `chore/`, `test/`, `claude/`, `codex/`,
   `phillmcgurk/`). `gh pr create` publishes no commit;
3. the repository declares its full-suite check (next section), the same on this commit and on
   the `main` commit it started from (a branch cannot declare its own proof), so GitHub runs the
   whole suite on the same commit and no PR opens before it succeeds.

Anything else runs them again: `main`, a tag, another remote, an unrecognised name, a destination that
cannot be read from the command, a repository with no declaration, and `verify` on its own. A
push to `main` can deploy before GitHub's checks finish, so there the local run stays. Every
other check in `verify` (signature, exact commit, review, mirror, clean tree, 24 h) runs every
time, and the recorded results are read every time.

Named limit: the gate reads the address, not what carries the bytes to it. An ssh config
alias for github.com, `core.sshCommand`, a proxy or DNS that sends that address elsewhere is not
detected.

Why: on 29/11/2026 commit 4959ccef had its review in 5 minutes and reached GitHub about two
hours later; the same suites ran in `issue`, the push hook, pre-push and again on GitHub.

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
- **Paths no planner can trace:** a root config file (package.json, a lockfile, tsconfig, a
  vitest/vite/jest config, `.github/`, `.husky/`, pyproject, conftest, the test manifest), a
  deleted or renamed-away file, a file outside the module graph (JSON, SQL, docs) or outside any
  `skills/<name>/` directory, a repo whose runner the planner does not know, or an affected run
  that found zero tests ("No test files found" exits 0 in Vitest; it is not a pass).
  - **GitHub proves the full suite** (the head declares its check and the `main` commit it
    started from declares the same): those paths add no local run (UNI-3681). The traceable
    files still run; the rest is left to the declared check, which `publish` requires to have
    succeeded on the exact head. Nothing traceable at all is plan mode `github`: no test runs
    on the Mac, and the CI mirror leaves the declared job to GitHub as for an affected plan.
    Why: RA-8736, a two-file workflow change, ran the 21,690-test suite twice on the Mac
    (1,059 s each, behind the shared heavy lock) before GitHub ran it a third time.
  - **Otherwise** (no declaration, or a branch that adds or changes its own declaration): the
    full suite runs here, under the heavy lock.
  - Named limit: a branch that edits the workflow behind the declared check is proven only by
    that workflow on GitHub and by the reviewer.

## The heavy lock (UNI-3541)

`--affected-tests` always runs with a heavy lock, because an affected run can fall back to the
full suite. Since L27 (21/12/2026) nobody types it: `pr_release_gate.heavy_lock_for` derives
`~/.local/state/pr-release-gate/heavy/<repo>.lock` from the origin slug (never the worktree
folder, never `TMPDIR`), and `issue`, `preflight`, independent_review's test step, bot_receipt
and release_precheck all call it. Before, CARSI receipts ran on three spellings of one lock
and excluded nobody. A typed `--heavy-lock` that names another file is used but warned about.

- Affected plan: nothing queues.
- Full plan: only the recorded full-suite command holds the lock, in `issue` and in any
  `verify` that re-runs it. The issue as a whole, and its CI mirror, is not queued: the mirror has its
  own slot queue (RestoreAssist's lead took it out from under `ra-heavy.lock`, 24/11/2026).
- Plain `--test` commands with `--heavy-lock` keep the RA-8585 behaviour (the whole issue
  queues), and a re-run of that receipt holds the same lock. The lock is not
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
- With `--affected-tests` and an affected or `github` plan, the job named by the declaration, and the
  matrix jobs it needs, are recorded the same way, but only when every non-setup step in it
  runs tests. A declared job that also holds other guards (skills-library's `checks` runs a
  secret scan) is run whole, so no guard drops out of the local run.
- Named limit: a split hidden from both the step text and the matrix keys is not detected.
- The report then carries `"full_suite": false`. A receipt whose mirror ran partially, in a repo
  that declares no full-suite check and without a full local plan, is refused.
