# Discovery-first review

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
     --brief <brief.md> --base <sha> --head <sha> --repo <worktree> --out-dir <dir>
   ```

   Every routed lane (OpenRouter once per model in `usage_policy.allowed_models`) runs
   `independent_review.py --mode discover` in its own detached worktree, with a hard time
   limit (`--timeout`, default 3900 s). Discover mode appends
   the discovery brief that `--mode discover` appends: list EVERY defect with a reproduction,
   grouped by class, P2s in `other_findings`. Output:
   - `<dir>/<lane>.json` per lane, and `<dir>/discovery-findings.json`: every finding tagged
     with its lane, grouped by same class or same file with overlapping title.
   - a record at `~/.local/state/pr-release-gate/discovery/<merge-base>__<branch>.json`
     (`PR_GATE_DISCOVERY_DIR` overrides the folder), written only when at least one lane
     produced a report.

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
   range, or a swept commit that is gone from the repository means sweeping again. When a
   sweep genuinely does not apply, `--skip-discovery "<reason>"` runs it anyway and writes
   `"discovery": {"skipped": "<reason>"}` into the report. `bot_receipt.py` uses this for
   allowlisted pin-only bot bumps.

A finding the verdict round still turns up is a missed class: fix every instance of that
class, not only the one quoted.

## Discover reports are never release evidence

The runner stamps every accepted report with `"mode"`. `pr_release_gate.py issue` and
`verify` (through `load_review`) accept only an absent mode or `"verdict"`; a discover
report is refused.
