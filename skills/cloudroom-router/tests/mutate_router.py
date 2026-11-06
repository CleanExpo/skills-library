#!/usr/bin/env python3
"""Mutation controls for the cloudroom-router suite.

A test that has never been red is not evidence. Each mutant below reintroduces ONE defect
into a throwaway copy of the skill and asserts that the named test (and the suite) goes red.
The source tree is never modified. The unmutated copy must pass first, or the run is void.

    python3 skills/cloudroom-router/tests/mutate_router.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent

B, W = "scripts/board.py", "scripts/watchdog.py"
TB, TW = "tests/test_board.py", "tests/test_watchdog.py"

MUTANTS = [
    # name, file, old (must appear exactly once), new, test file, test that must go red
    ("cycle detection off", B, "    errs.extend(_cycles(graph))\n", "", TB, "test_cycle_is_found"),
    ("ready ignores dependencies", B, "deps is not None and all(d in done for d in deps)", "deps is not None", TB, "test_only_ready_with_all_deps_done"),
    ("router may flip draft to ready", B, 'if old == "draft" and status == "ready":', "if False:", TB, "test_router_cannot_flip_draft_to_ready"),
    ("doing ignores unfinished dependencies", B, "        if waiting:\n", "        if False:\n", TB, "test_doing_refused_while_dependency_not_done"),
    ("done allowed from any status", B, 'elif status == "done" and old != "review":', "elif False:", TB, "test_done_only_from_review"),
    ("next dispatches from an invalid board", B, '        errs = validate(board)\n        if errs:\n            for e in errs:\n                print(e, file=sys.stderr)',
     '        errs = validate(board)\n        if False:\n            for e in errs:\n                print(e, file=sys.stderr)', TB, "test_invalid_board_dispatches_nothing"),
    ("unreadable board exits 0", B, '        print(f"UNKNOWN: {e}", file=sys.stderr)\n        return 2', '        print(f"UNKNOWN: {e}", file=sys.stderr)\n        return 0', TB, "test_unreadable_board_is_unknown_not_clean"),
    ("eval.md not required", B, 'for name in ("prd.md", "eval.md"):', 'for name in ("prd.md",):', TB, "test_missing_eval_or_prd_is_reported"),
    ("duplicate ids allowed", B, '        if tid in seen:\n', '        if False:\n', TB, "test_duplicate_id"),
    ("unknown dependency allowed", B, "            if d not in ids:\n", "            if False:\n", TB, "test_dependency_that_does_not_exist"),
    ("concurrency cap ignores workers already doing", B, 'busy = sum(1 for r in board.rows if r["status"] == "doing")', "busy = 0", TB, "test_cap_counts_workers_already_doing"),
    ("every row rewritten, not just the changed one", B, 'if r.get("_dirty"):', "if True:", TB, "test_other_rows_untouched"),
    ("worker kept when ticket goes back to ready", B, '    if status in ("draft", "ready"):\n        row["worker"] = ""\n', "", TB, "test_back_to_ready_clears_worker"),
    ("doing without a worker accepted", B, '        if not w:\n', "        if False:\n", TB, "test_doing_needs_worker"),

    ("router missing from list is not fatal", W, "    if router not in by_id:\n", "    if False:\n", TW, "test_router_missing_from_list_is_a_partial_read"),
    ("empty list reads as clean", W, "not isinstance(data, list) or not data", "not isinstance(data, list)", TW, "test_empty_list"),
    ("room-cli exit status ignored", W, "        if p.returncode != 0:\n", "        if False:\n", TW, "test_room_cli_exits_nonzero"),
    ("empty room-cli output ignored", W, "    if not raw.strip():\n", "    if False:\n", TW, "test_room_cli_prints_nothing"),
    ("UNKNOWN exits 0", W, '        print(f"UNKNOWN: {e}", file=sys.stderr)\n        return 2', '        print(f"UNKNOWN: {e}", file=sys.stderr)\n        return 0', TW, "test_empty_output"),
    ("unreadable board reads as nothing doing", W, '        raise Unknown(f"cannot read board {board_path}: {e}")', "        return {}", TW, "test_board_unreadable"),
    ("stall threshold inverted", W, "if age_min > stall_min:", "if age_min < stall_min:", TW, "test_stall_boundary_and_option"),
    ("STALLED never raised", W, "            if age_min > stall_min:", "            if False:", TW, "test_each_condition_flags_exactly_once"),
    ("ORPHAN never raised", W, "        elif worker not in by_id:", "        elif False:", TW, "test_each_condition_flags_exactly_once"),
    ("FINISHED_UNREVIEWED never raised", W, '        elif status == "idle" and tid in ticket_of:', "        elif False:", TW, "test_each_condition_flags_exactly_once"),
    ("WAITING_HUMAN never raised", W, '        elif t.get("hasPendingInteraction"):', "        elif False:", TW, "test_each_condition_flags_exactly_once"),
    ("FAILED never raised", W, "        if status in FAILED_STATES or runtime_status in FAILED_STATES:", "        if False:", TW, "test_each_condition_flags_exactly_once"),
    ("review tickets flagged as finished", W, 'elif status == "idle" and tid in ticket_of:', 'elif status == "idle":', TW, "test_idle_child_with_ticket_review_is_not_flagged"),
    ("other parents' threads watched", W, 'children = [t for t in threads if t.get("parentThreadId") == router]', "children = list(threads)", TW, "test_children_of_other_parents_are_ignored"),
    ("loop mode ignored", W, "return 0 if (args.loop or not flags) else 1", "return 0 if not flags else 1", TW, "test_loop_mode_exits_zero_with_flags"),
]


def run_tests(root: Path, test_file: str) -> tuple[int, str]:
    p = subprocess.run([sys.executable, str(root / test_file)], capture_output=True, text=True, cwd=root)
    return p.returncode, p.stdout + p.stderr


def main() -> int:
    bad: list[str] = []
    with tempfile.TemporaryDirectory(prefix="router-mut-") as tmp:
        base = Path(tmp) / "base"
        shutil.copytree(SKILL, base, ignore=shutil.ignore_patterns("__pycache__"))
        for tf in (TB, TW):
            rc, out = run_tests(base, tf)
            if rc != 0:
                print(f"VOID: unmutated {tf} does not pass:\n{out[-1500:]}")
                return 2
        for i, (name, rel, old, new, tf, guard) in enumerate(MUTANTS):
            work = Path(tmp) / f"m{i}"
            shutil.copytree(base, work)
            src = (work / rel).read_text()
            if src.count(old) != 1:
                bad.append(f"{name}: pattern appears {src.count(old)}x in {rel}, need exactly 1 (mutant is stale)")
                continue
            (work / rel).write_text(src.replace(old, new))
            rc, out = run_tests(work, tf)
            red = rc != 0 and (f"FAIL: {guard} " in out or f"ERROR: {guard} " in out)
            print(f"{'RED ' if red else 'LIVE'} {name}  [{guard}]")
            if not red:
                bad.append(f"{name}: {guard} did not go red (rc={rc})")
    if bad:
        print("\nSURVIVING OR STALE MUTANTS:\n  " + "\n  ".join(bad))
        return 1
    print(f"\nall {len(MUTANTS)} mutants killed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
