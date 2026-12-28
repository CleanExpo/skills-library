# Discovery-first review

## Contents
- [The method](#the-method)
- [Static precheck: lint and type-check before any lane (UNI-3540)](#static-precheck-lint-and-type-check-before-any-lane-uni-3540)
- [Test precheck: the affected tests before any lane (UNI-4023)](#test-precheck-the-affected-tests-before-any-lane-uni-4023)
- [Discover reports are never release evidence](#discover-reports-are-never-release-evidence)

## The method

Founder direction, 20/11/2026. Reviews used to run as a serial loop: build, a reviewer finds
one to three defects, fix, re-review. On RA-8468 that took 8+ rounds, because each round
surfaced the next instance of the same defect class. The default is now:

0. **Preflight, before committing or requesting review** (founder, 20/11/2026: "how does it
   even get to the reviews with these simple mistakes?"). In skills-library:

   ```bash
   python3 <worktree>/scripts/preflight.py --brief <brief.md>
   ```

   In seconds it runs the fast static checks estate-checks.yml runs (test-manifest coverage,
   skill best-practices, refs, fork size, listing), read from that workflow, plus the brief
   check the lanes use. It prints PASS or each failure with its fix. The sweep below also
   checks the brief once before starting any lane, and exits 3 without launching one.

1. **Discovery sweep, every lane in parallel.**

   ```bash
   python3 ~/.claude/skills/pr-release-gate/scripts/discovery_sweep.py \
     --brief <brief.md> --base <sha> --head <sha> --repo <worktree> --out-dir <dir> \
     --heavy-lock <the repo's heavy-lock file>
   ```

   Every routed lane (OpenRouter once per model in `usage_policy.allowed_models`) runs
   `independent_review.py --mode discover` in its own detached worktree, with a hard time
   limit (`--timeout`, default 3900 s). Discover mode appends
   the discovery brief that `--mode discover` appends: list EVERY defect with a reproduction,
   grouped by class, P2s in `other_findings`. Output:
   - `<dir>/<lane>.json` per lane, and `<dir>/discovery-findings.json`: every finding tagged
     with its lane, grouped by same class or same file with overlapping title.
   - a record at `~/.local/state/pr-release-gate/discovery/<merge-base>__<branch>__<sweep-id>.json`
     (`PR_GATE_DISCOVERY_DIR` overrides the folder), written only when at least one lane
     produced a report. Each sweep writes a new file, atomically; no record is ever
     rewritten (UNI-3971). A top-up sweep of the same head carries the earlier sweeps'
     lanes into its own record and names them in `merged_from`, so a one-lane top-up adds
     a lane and never erases one.

   An unavailable lane is reported with its reason, not fatal. Zero reports exits 2 and
   writes no record.

2. **Fix the whole list in one pass**, with one failing test per defect class, watched red
   on the old code.

3. **One verdict round**: `independent_review.py` (default `--mode verdict`). It refuses
   to start without a discovery record for the repository's merge-base whose recorded
   head is the head under review or an ancestor of it (UNI-3515: matched by history, never
   by branch name, so a sibling change on the same merge-base cannot satisfy it). After a
   rebase the record still counts when every non-merge commit it swept has a patch-identical
   commit in the rebased change (same stable patch-id, the test range-diff's `=` rows use;
   RA-8585). The verdict report then carries `matched_by`, `swept_range`, `swept_commits`
   and `current_range` as the proof. One commit whose patch changed, a merge in the swept
   range, or a swept commit this clone does not hold means sweeping again. The walk never
   fetches to find that out (UNI-3751: in a partial clone each such fetch took about a
   minute to fail); if the swept commit is on the remote, `git fetch` it and rerun. When a
   sweep genuinely does not apply, `--skip-discovery "<reason>"` runs it anyway and writes
   `"discovery": {"skipped": "<reason>"}` into the report. `bot_receipt.py` uses this for
   allowlisted pin-only bot bumps.

A finding the verdict round still turns up is a missed class: fix every instance of that
class, not only the one quoted.

**A FAIL retires the sweep behind it (UNI-3971 stage 3, 14/12/2026).** A verdict FAIL
writes `failed-heads/<head>__<merge-base>.json` in the discovery folder before the runner
returns. Each entry is created and never replaced, so two FAILs finishing together, or two
FAILs on one head against different bases, cannot lose one. If that write fails,
or the stamped report will not read back, the round does not count (exit 2, report set aside as
`.unledgered`, or `.unledgered.<n>` when an earlier one holds that name; nothing set aside is
ever overwritten). From then on a record that would have matched the failed head, by either
rule above (its head is the failed head or an ancestor of it, or every commit it swept is
patch-identical in the failed change), does not count, and the refusal names the failed
head. Sweep the fixed head before the next verdict round. A question git cannot answer,
or a commit this clone lacks on the failed side, counts as disproved. Why: on UNI-3942 one sweep of a1933bbc backed rounds on 45473bf0
(FAIL), 15ada706 (FAIL) and 67e78550 by ancestry, so a sweep a FAIL had already shown to be
incomplete kept clearing new rounds. An unreadable or malformed failed-head file refuses
the round (exit 3); it is never skipped or read as empty.

Named limit: a failed head this clone does not hold is skipped, never fetched (UNI-3751),
so a FAIL recorded in another clone does not retire a sweep here until that commit is
fetched.

When several records match, by ancestry or after a rebase alike, the one with the most
lanes (then the newest) is cited, so the
report never points at a record a later top-up sweep widened.

## Static precheck: lint and type-check before any lane (UNI-3540)

On 23/11/2026 the CARSI GP-759 builder spent three Codex rounds on commits that `issue`
refused in seconds because `npm run lint` failed. Now both `discovery_sweep.py` (once, on
the candidate) and `independent_review.py` (both modes) run the repository's lint and
type-check through `issue`'s own provision + run path before any lane, and exit 3 naming
the failing command. The affected tests run in the same step, after these (next section).

- **Which commands.** `--static-check '<cmd>'` (repeatable): the same strings you will give
  `issue --test`. Without it, the `type-check` (or `typecheck`) and `lint` scripts the root
  `package.json` declares, run as `npm run` or `pnpm run` per the declared package manager.
- **Unite-Group** declares neither at the root, so the review refuses until you pass them,
  e.g. `--static-check 'corepack pnpm@9.15.0 --dir apps/web run type-check' --static-check
  'corepack pnpm@9.15.0 --dir apps/web run lint'`.
- **No package.json** (skills-library): nothing runs, and the report says so.
- The worktree must be clean and at `--head`; anything else is refused, because lint reads
  files on disk.
- `--skip-static-check "<reason>"` runs nothing and writes the reason into the report as
  `"static_precheck": {"skipped": ...}`; the sweep passes it to each lane with its own result.

## A review that needs longer than the lane's own limit (UNI-4186)

`independent_review.py --lane-timeout SECONDS` sets how long the reviewer process may run in the
cursor lane (default 2400) and the codex lane (default 3600). An outer `timeout` cannot lengthen
those limits; it must be longer than the flag, because it also covers the checks before the lane.
The report records what applied: `"lane_timeout": {"lane", "seconds", "source"}`. The flag is
refused when no lane in the run honours it. `discovery_sweep.py --timeout` is a separate outer
limit: it does not raise these.

## Test precheck: the affected tests before any lane (UNI-4023)

On 14/12/2026 Unite-Group PR 1485 spent a whole Codex verdict round (round 4, FAIL) on a
head whose own `legal-parity.test.tsx` was already red; a one-second test run would have
shown the same finding. Both runners now also run the tests the change can affect, in the
same step and the same provisioned worktree, after lint and type-check, and exit 3 with no
lane launched when one fails.

- **The command is `issue`'s.** It is built by `pr_release_gate.affected_tests_command`, the
  function `issue --affected-tests` uses: `affected_tests.py run --base B --head H
  --heavy-lock L ...` ([affected-tests.md](affected-tests.md)). So the review start and the
  receipt select the same tests, and a full-suite fallback holds the same heavy lock.
- **Options, the same strings `issue` takes:** `--heavy-lock <file>` (required unless
  skipped), `--full-command '<cmd>'`, `--lock-timeout <s>`. Without `--heavy-lock` or
  `--skip-tests` the runner refuses with exit 3 and names both flags.
- `--skip-tests "<reason>"` runs no test and writes `"test_precheck": {"skipped": ...}`
  into the report. It cannot be combined with `--heavy-lock` or `--full-command`.
- The report carries `"test_precheck": {"command", "mode", "reason", "files", "head_sha"}`.
- `discovery_sweep.py` runs it once on the candidate and passes each lane
  `--skip-tests "discovery_sweep tested once at <head>: <command>"`.
- `bot_receipt.py`: the general lane passes its heavy lock to the sweep and the verdict
  round; the pin-only lane records a skip (its `issue` binds only check-diff).
- Named cost: the affected tests now run at the sweep, at the verdict round and again in
  `issue`. In a repo whose full suite GitHub proves that is the affected set only; in a repo
  with no declared full-suite check it is the full suite under the heavy lock each time.

## Discover reports are never release evidence

The runner stamps every accepted report with `"mode"`. `pr_release_gate.py issue` and
`verify` (through `load_review`) accept only an absent mode or `"verdict"`; a discover
report is refused.
