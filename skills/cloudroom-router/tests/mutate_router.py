#!/usr/bin/env python3
"""Mutation controls for the cloudroom-router suites.

A test that has never been red is not evidence. Each mutant below reintroduces ONE defect
into a throwaway copy of the skill and asserts that the named test goes red. The source
tree is never modified. The unmutated copy must pass first, or the run is void.

Two outcomes fail the run:
  * a mutant that survives (or whose pattern no longer matches the code: stale);
  * a test that no mutant turns red, unless it is declared in NOT_KILLABLE with a reason.
So the suite cannot quietly grow tests that guard nothing.

    python3 skills/cloudroom-router/tests/mutate_router.py
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent

B, W = "scripts/board.py", "scripts/watchdog.py"
D, F, K = "SKILL.md", "references/worker-brief.md", "references/ticket-format.md"
TB, TW, TD = "tests/test_board.py", "tests/test_watchdog.py", "tests/test_docs.py"
SUITES = (TB, TW, TD)

# name, file, old (must appear exactly once), new, test file, test that must go red
MUTANTS = [
    # ---- board.py
    ("cycle detection off", B, "    errs.extend(_cycles(graph))\n", "", TB, "test_cycle_is_found"),
    ("ready ignores dependencies", B, "deps is not None and all(d in done for d in deps)", "deps is not None", TB, "test_only_ready_with_all_deps_done"),
    ("router may flip draft to ready", B, "        if not human:\n", "        if False:\n", TB, "test_router_cannot_flip_draft_to_ready"),
    ("human flag ignored", B, "        if not human:\n", "        if True:\n", TB, "test_human_flag_flips_draft_to_ready"),
    ("any move allowed", B, "    elif (old, status) not in MOVES:\n", "    elif False:\n", TB, "test_done_only_from_review"),
    ("doing ignores unfinished dependencies", B, "        if waiting:\n", "        if False:\n", TB, "test_doing_refused_while_dependency_not_done"),
    ("doing needs no worker", B, '    if status in ("doing", "review"):\n        if not (worker or row["worker"]):', '    if False:\n        if not (worker or row["worker"]):', TB, "test_doing_needs_worker"),
    ("review needs no worker", B, '    if status in ("doing", "review"):\n        if not (worker or row["worker"]):', '    if status in ("doing",):\n        if not (worker or row["worker"]):', TB, "test_review_requires_a_worker_like_doing"),
    ("next dispatches from an invalid board", B, '    errs = validate(board)\n    if errs:\n        for e in errs:\n            print(e, file=sys.stderr)\n        print("REFUSED: board is invalid, nothing dispatched", file=sys.stderr)\n        return 1\n', "", TB, "test_invalid_board_dispatches_nothing"),
    ("set skips whole-board validation", B, "            errs = validate(board)\n            if errs:\n                for e in errs:", "            errs = []\n            if errs:\n                for e in errs:", TB, "test_set_validates_the_whole_board_first"),
    ("unreadable board exits 0", B, '    except BoardUnreadable as e:\n        print(f"UNKNOWN: {e}", file=sys.stderr)\n        return 2', '    except BoardUnreadable as e:\n        print(f"UNKNOWN: {e}", file=sys.stderr)\n        return 0', TB, "test_unreadable_board_is_unknown_not_clean"),
    ("eval.md not required", B, 'for name in ("prd.md", "eval.md"):', 'for name in ("prd.md",):', TB, "test_missing_eval_or_prd_is_reported"),
    ("duplicate ids allowed", B, "        if tid in seen:\n", "        if False:\n", TB, "test_duplicate_id"),
    ("unknown dependency allowed", B, "            if d not in ids:\n", "            if False:\n", TB, "test_dependency_that_does_not_exist"),
    ("self dependency allowed", B, "            if d == tid:\n", "            if False:\n", TB, "test_self_dependency"),
    ("mode not checked", B, '        if r["mode"] not in MODES:\n', "        if False:\n", TB, "test_bad_status_mode_runs_and_doing_without_worker"),
    ("valid boards rejected", B, "        if not SLUG_RE.match(r[\"slug\"]):\n", "        if True:\n", TB, "test_clean_board_passes"),
    ("validate always exits 0", B, "        return 1 if errs else 0\n", "        return 0\n", TB, "test_duplicate_id"),
    ("concurrency cap ignores workers already doing", B, 'busy = sum(1 for r in board.rows if r["status"] == "doing")', "busy = 0", TB, "test_cap_counts_workers_already_doing"),
    ("next --json ignored", B, "    if args.json:\n", "    if False:\n", TB, "test_json"),
    ("every row rewritten, not just the changed one", B, 'if r.get("_dirty"):', "if True:", TB, "test_other_rows_untouched"),
    ("blocked forgets where it came from", B, '    row["prev"] = old if status == "blocked" else ""\n', '    row["prev"] = ""\n', TB, "test_blocked_remembers_where_it_came_from"),
    ("blocked may go anywhere", B, "        if status != prev:\n", "        if False:\n", TB, "test_draft_to_blocked_to_doing_is_the_bypass_and_is_refused"),
    ("done can be blocked", B, "        if old not in RESUMABLE:\n", "        if False:\n", TB, "test_every_pair_is_decided_by_the_table_alone"),
    ("no hand-over of a lost worker", B, '("review", "done"),\n         ("doing", "doing")}', '("review", "done")}', TB, "test_reassigning_a_lost_worker_keeps_the_ticket_doing"),
    ("worker id not checked", B, "    if worker is not None and not WORKER_RE.match(worker):\n", "    if False:\n", TB, "test_bad_worker_id_refused"),
    ("unknown ticket not reported", B, '            except KeyError:\n                print(f"UNKNOWN: ticket {tid} is not on the board", file=sys.stderr)\n                return 2', '            except KeyError:\n                return 0', TB, "test_unknown_ticket_and_status"),
    # lost update, lock, interrupted write
    ("write does not check the bytes it read (lost update)", B, "    if current != board.digest:\n", "    if False:\n", TB, "test_human_edit_between_load_and_write_is_kept"),
    ("write does not check the bytes it read (direct)", B, "    if current != board.digest:\n", "    if False:\n", TB, "test_write_refuses_a_file_that_changed_since_it_was_read"),
    ("no retry after a concurrent edit", B, "ATTEMPTS = 3\n", "ATTEMPTS = 1\n", TB, "test_human_edit_between_load_and_write_is_kept"),
    ("no lock", B, "                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n", "                pass\n", TB, "test_a_second_writer_waits_for_the_lock"),
    ("write in place instead of rename", B, "        os.replace(tmp, board.path)\n", "        board.path.write_text(data)\n        os.unlink(tmp)\n", TB, "test_the_new_content_arrives_by_rename_not_in_place"),
    ("write in place instead of rename (crash case)", B, "        os.replace(tmp, board.path)\n", "        board.path.write_text(data)\n        os.unlink(tmp)\n", TB, "test_a_crash_at_the_rename_leaves_the_original_whole"),
    ("temp file left behind on failure", B, "        if os.path.exists(tmp):\n            os.unlink(tmp)\n", "        pass\n", TB, "test_a_crash_at_the_rename_leaves_the_original_whole"),
    ("write failure reported as success", B, '    except OSError as e:\n        print(f"UNKNOWN: could not update {path}: {e}", file=sys.stderr)\n        return 2', '    except OSError as e:\n        return 0', TB, "test_a_crash_at_the_rename_leaves_the_original_whole"),
    ("a second writer clobbers parallel sets", B, "                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n", "                pass\n", TB, "test_parallel_sets_all_land"),

    # ---- watchdog.py
    ("router missing from list is not fatal", W, "    if router not in by_id:\n", "    if False:\n", TW, "test_router_missing_from_list_is_a_partial_read"),
    ("empty list reads as clean", W, "not isinstance(data, list) or not data", "not isinstance(data, list)", TW, "test_empty_list"),
    ("malformed thread entry accepted", W, 'not isinstance(t, dict) or not isinstance(t.get("id"), str) or not isinstance(t.get("status"), str)', "False", TW, "test_malformed_entry"),
    ("room-cli exit status ignored", W, "        if p.returncode != 0:\n", "        if False:\n", TW, "test_room_cli_exits_nonzero"),
    ("empty room-cli output ignored", W, "    if not raw.strip():\n", "    if False:\n", TW, "test_room_cli_prints_nothing"),
    ("missing room-cli binary reported vaguely", W, "room-cli thread list failed to run", "thread list problem", TW, "test_room_cli_missing_binary"),
    ("unreadable --input reported vaguely", W, 'raise Unknown(f"cannot read --input {input_path}: {e}")', 'raise Unknown(f"bad input")', TW, "test_input_file_missing"),
    ("not-JSON reported as something else", W, 'raise Unknown(f"{source} is not JSON: {e}")', 'raise Unknown(f"{source} is odd")', TW, "test_not_json"),
    ("UNKNOWN exits 0", W, '        print(f"UNKNOWN: {e}", file=sys.stderr)\n        return 2', '        print(f"UNKNOWN: {e}", file=sys.stderr)\n        return 0', TW, "test_empty_output"),
    ("unreadable board reads as nothing doing", W, '        raise Unknown(f"cannot read board {board_path}: {e}")', "        return {}", TW, "test_board_unreadable"),
    ("tableless board accepted", W, "    if head is None:\n        raise Unknown(f\"board {board_path} has no", "    if False:\n        raise Unknown(f\"board {board_path} has no", TW, "test_board_without_table"),
    ("no router id accepted", W, "        if not args.router:\n", "        if False:\n", TW, "test_no_router_id"),
    ("router id env ignored", W, 'ap.add_argument("--router", default=env.get("ROUTER_THREAD_ID"))', 'ap.add_argument("--router", default=None)', TW, "test_router_and_board_from_environment"),
    ("stall env ignored", W, 'default=float(env.get("ROUTER_STALL_MIN", "20"))', "default=20.0", TW, "test_stall_boundary_and_option"),
    ("stall threshold inverted", W, "if age_min > stall_min:", "if age_min < stall_min:", TW, "test_stall_boundary_and_option"),
    ("active thread without updatedAt accepted", W, "            if age_min is None:\n", "            if False:\n", TW, "test_active_child_without_updatedat"),
    ("STALLED never raised", W, "            if age_min > stall_min:", "            if False:", TW, "test_each_condition_flags_exactly_once"),
    ("ORPHAN never raised", W, "        elif worker not in by_id:", "        elif False:", TW, "test_each_condition_flags_exactly_once"),
    ("FINISHED_UNREVIEWED never raised", W, '        elif status == "idle" and tid in ticket_of:', "        elif False:", TW, "test_each_condition_flags_exactly_once"),
    ("WAITING_HUMAN never raised", W, '        elif t.get("hasPendingInteraction"):', "        elif False:", TW, "test_each_condition_flags_exactly_once"),
    ("FAILED never raised", W, "        if status in FAILED_STATES or runtime_status in FAILED_STATES:", "        if False:", TW, "test_each_condition_flags_exactly_once"),
    ("a stalled worker outranks a waiting one", W, '        elif t.get("hasPendingInteraction"):', '        elif t.get("hasPendingInteraction") and status != "active":', TW, "test_waiting_beats_stalled"),
    ("review tickets flagged as finished", W, 'elif status == "idle" and tid in ticket_of:', 'elif status == "idle":', TW, "test_idle_child_with_ticket_review_is_not_flagged"),
    ("other parents' threads watched", W, 'children = [t for t in threads if t.get("parentThreadId") == router]', "children = list(threads)", TW, "test_children_of_other_parents_are_ignored"),
    ("clean run prints noise", W, "        for f in flags:\n            print(line(f))\n    return", '        print("all clear")\n        for f in flags:\n            print(line(f))\n    return', TW, "test_clean_is_silent_exit_zero"),
    ("--json ignored", W, "    if args.json:\n", "    if False:\n", TW, "test_json_output"),
    ("blocked tickets counted as doing", W, 'if row.get("status") == "doing":', 'if "doing" in row.get("status", ""):', TW, "test_same_doing_set"),
    ("flags exit 0 without --notify", W, "return 0 if (args.notify or not flags) else 1", "return 0", TW, "test_without_notify_nothing_is_sent"),
    ("notify exits 1 after delivering", W, "return 0 if (args.notify or not flags) else 1", "return 0 if not flags else 1", TW, "test_flags_are_queued_and_sent_to_the_router"),
    ("notify default on", W, 'default=env.get("ROUTER_NOTIFY") == "1"', "default=True", TW, "test_without_notify_nothing_is_sent"),
    ("ROUTER_NOTIFY env ignored", W, 'default=env.get("ROUTER_NOTIFY") == "1"', "default=False", TW, "test_notify_from_the_environment_for_a_script_loop"),
    ("same flags resent every tick", W, '    if prev.get("sig") == sig and', "    if False and", TW, "test_same_flags_are_not_resent_until_the_renotify_window_passes"),
    ("renotify window never reopens", W, "(now_ms - prev[\"at\"]) / 60000 < renotify_min", "True", TW, "test_same_flags_are_not_resent_until_the_renotify_window_passes"),
    ("flag identity includes the minutes stuck", W, "f\"{f['kind']}|{f['thread']}|{f['ticket']}\"", "f\"{f['kind']}|{f['thread']}|{f['ticket']}|{f['detail']}\"", TW, "test_same_flags_are_not_resent_until_the_renotify_window_passes"),
    ("a changed flag set waits for the window", W, "    sig = signature(flags)\n", "    sig = \"fixed\"\n", TW, "test_a_changed_flag_set_is_sent_at_once"),
    ("recovery keeps the state", W, "                forget(state)\n", "                pass\n", TW, "test_recovery_forgets_the_state_so_a_new_problem_is_reported"),
    ("queue create failure ignored", W, "    if p.returncode != 0:\n        raise Unknown(f\"could not notify router", "    if False:\n        raise Unknown(f\"could not notify router", TW, "test_queue_create_failure_is_unknown_and_is_retried_next_tick"),
    ("queue send failure ignored", W, "    if p.returncode != 0:\n        raise Unknown(f\"could not notify router", "    if False:\n        raise Unknown(f\"could not notify router", TW, "test_queue_send_failure_is_unknown"),
    ("message id not used", W, '        mid = json.loads(out)["id"]', '        mid = "qmsg_fixed"', TW, "test_flags_are_queued_and_sent_to_the_router"),
    ("send goes to the wrong thread", W, '["thread", "queue", "send", router, str(mid)]', '["thread", "queue", "send", "thr_other", str(mid)]', TW, "test_flags_are_queued_and_sent_to_the_router"),
    ("message omits the flags", W, '    body = "\\n".join(line(f) for f in flags)', '    body = ""', TW, "test_flags_are_queued_and_sent_to_the_router"),
    ("a clean run notifies", W, "            if flags:\n                notify(", "            if True:\n                notify(", TW, "test_clean_run_sends_nothing"),

    # ---- the prose that agents obey
    ("loop delete without --yes", D, '`room-cli loop delete <loopId> --project "$ROOM_PROJECT_ID" --yes`', '`room-cli loop delete <loopId> --project "$ROOM_PROJECT_ID"`', TD, "test_every_loop_delete_carries_yes"),
    ("worker brief allows no child threads at all", F, "Child threads: mode solo: no child threads.", "Do not start other threads or agents. mode solo: no child threads.", TD, "test_one_rule_for_worker_child_threads_in_both_files"),
    ("spawn without the snapshot commit", D, "  --base-branch <snapshot commit SHA> \\\n", "", TD, "test_spawn_command_pins_the_ticket_snapshot_commit"),
    ("brief loses the absolute ticket path", F, "<ABSOLUTE TICKET FOLDER> (the router's checkout)", "the router's checkout", TD, "test_worker_brief_gives_the_absolute_ticket_path_as_fallback"),
    ("loop command mixes in agent flags", D, '  --cron "*/10 * * * *" --timezone UTC \\\n', '  --cron "*/10 * * * *" --timezone UTC --prompt hi \\\n', TD, "test_watchdog_loop_is_a_script_loop_with_no_agent_flags"),
    ("router may pass the human flag", D, "The router never passes that flag", "The router may pass that flag", TD, "test_router_never_passes_the_human_flag"),
    ("skill grows past 200 lines", D, "## Rules that stay true", "\n" * 200 + "## Rules that stay true", TD, "test_skill_is_short_enough_to_be_read"),
]

# Tests that no mutant can turn red, with the reason. Keep this list short and honest.
NOT_KILLABLE: dict[str, str] = {
    # Declared here only when no plausible one-line fault breaks the test. Currently none:
    # a ROOM_CLI-ignoring mutant was dropped as EQUIVALENT, because the real room-cli wrapper
    # itself honours ROOM_CLI, so bypassing it in watchdog.py changes nothing observable here.
}

TEST_RE = re.compile(r"^(test_\w+) \(", re.M)
FAIL_RE = re.compile(r"^(?:FAIL|ERROR): (test_\w+) \(", re.M)


def run_tests(root: Path, test_file: str, verbose: bool = False) -> tuple[int, str]:
    cmd = [sys.executable, str(root / test_file)] + (["-v"] if verbose else [])
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=root)
    return p.returncode, p.stdout + p.stderr


def one(args):
    i, tmp, base, mutant = args
    name, rel, old, new, tf, guard = mutant
    work = Path(tmp) / f"m{i}"
    shutil.copytree(base, work)
    src = (work / rel).read_text()
    if src.count(old) != 1:
        return name, guard, None, f"pattern appears {src.count(old)}x in {rel}, need exactly 1 (mutant is stale)", set()
    (work / rel).write_text(src.replace(old, new))
    rc, out = run_tests(work, tf)
    failed = set(FAIL_RE.findall(out))
    shutil.rmtree(work, ignore_errors=True)
    return name, guard, rc != 0 and guard in failed, f"rc={rc}", failed


def main() -> int:
    bad: list[str] = []
    with tempfile.TemporaryDirectory(prefix="router-mut-") as tmp:
        base = Path(tmp) / "base"
        shutil.copytree(SKILL, base, ignore=shutil.ignore_patterns("__pycache__"))
        all_tests: dict[str, str] = {}
        for tf in SUITES:
            rc, out = run_tests(base, tf, verbose=True)
            if rc != 0:
                print(f"VOID: unmutated {tf} does not pass:\n{out[-1500:]}")
                return 2
            for t in TEST_RE.findall(out):
                all_tests[t] = tf
        killed: set[str] = set()
        with ThreadPoolExecutor(max_workers=4) as pool:
            for name, guard, red, detail, failed in pool.map(one, [(i, tmp, base, m) for i, m in enumerate(MUTANTS)]):
                if red is None:
                    bad.append(f"{name}: {detail}")
                    continue
                killed |= failed
                print(f"{'RED ' if red else 'LIVE'} {name}  [{guard}]")
                if not red:
                    bad.append(f"{name}: {guard} did not go red ({detail})")
        unknown = [t for t in killed if t not in all_tests]
        uncovered = sorted(t for t in all_tests if t not in killed and t not in NOT_KILLABLE)
        declared = sorted(t for t in NOT_KILLABLE if t in all_tests)
        stale_decl = sorted(t for t in NOT_KILLABLE if t not in all_tests or t in killed)
        print(f"\nmutants: {len(MUTANTS)}; tests: {len(all_tests)}; tests turned red by at least one mutant: "
              f"{len(killed & set(all_tests))}; declared not killable: {len(declared)}")
        for t in declared:
            print(f"  not killable: {t}: {NOT_KILLABLE[t]}")
        if uncovered:
            bad.append("tests no mutant turns red (add a mutant or declare it): " + ", ".join(uncovered))
        if stale_decl:
            bad.append("NOT_KILLABLE entries that are stale or now killed (remove them): " + ", ".join(stale_decl))
        if unknown:
            print(f"  note: failures seen for unlisted tests (subtests or helpers): {sorted(unknown)[:5]}")
    if bad:
        print("\nFAILED:\n  " + "\n  ".join(bad))
        return 1
    print("\nall mutants killed and every test accounted for")
    return 0


if __name__ == "__main__":
    sys.exit(main())
