# Discovery-first review

Founder direction, 20/11/2026. Reviews used to run as a serial loop: build, a reviewer finds
one to three defects, fix, re-review. On RA-8468 that took 8+ rounds, because each round
surfaced the next instance of the same defect class. The default is now:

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
   to start without a discovery record for the repository's merge-base. When a sweep
   genuinely does not apply, `--skip-discovery "<reason>"` runs it anyway and writes
   `"discovery": {"skipped": "<reason>"}` into the report. `bot_receipt.py` uses this for
   allowlisted pin-only bot bumps.

A finding the verdict round still turns up is a missed class: fix every instance of that
class, not only the one quoted.

## Discover reports are never release evidence

The runner stamps every accepted report with `"mode"`. `pr_release_gate.py issue` and
`verify` (through `load_review`) accept only an absent mode or `"verdict"`; a discover
report is refused.
