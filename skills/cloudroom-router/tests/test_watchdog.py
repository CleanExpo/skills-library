#!/usr/bin/env python3
"""Tests for scripts/watchdog.py. Run: python3 skills/cloudroom-router/tests/test_watchdog.py

The load-bearing cases are the UNKNOWN ones: a failed, empty or partial `room-cli` read must
exit 2 and say UNKNOWN. It must never look like "all clear".
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
WATCHDOG = HERE.parent / "scripts" / "watchdog.py"
BOARD_PY = HERE.parent / "scripts" / "board.py"

NOW = 1_800_000_000_000
MIN = 60_000
ROUTER = "thr_router"

BOARD = """# Board

| id | slug | status | mode | runs | worker |
|----|------|--------|------|------|--------|
| 001 | done-one | done | solo | alongside | thr_old |
| 002 | running | doing | solo | alongside | thr_run |
| 003 | quiet | doing | solo | alongside | thr_quiet |
| 004 | finished | doing | solo | alongside | thr_fin |
| 005 | asking | doing | solo | alongside | thr_ask |
| 006 | lost | doing | solo | alongside | thr_gone |
| 007 | broke | doing | solo | alongside | thr_bad |
| 008 | queued | ready | solo | alongside | |
"""


def thread(tid, status="idle", age_min=1, parent=ROUTER, pending=False, bg=0):
    return {"id": tid, "status": status, "parentThreadId": parent, "updatedAt": NOW - int(age_min * MIN),
            "hasPendingInteraction": pending, "activity": {"activeBackgroundCommandCount": bg},
            "runtime": {"displayStatus": status}}


def healthy():
    return [thread(ROUTER, "active", parent=None),
            thread("thr_run", "active", age_min=2),
            thread("thr_quiet", "active", age_min=45, bg=1),
            thread("thr_fin", "idle"),
            thread("thr_ask", "active", age_min=60, pending=True),
            thread("thr_bad", "error"),
            thread("thr_unrelated", "active", age_min=500, parent="thr_someone_else")]


class Setup(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="router-wd-"))
        self.board = self.dir / "board.md"
        self.board.write_text(BOARD)
        self.threads = self.dir / "threads.json"

    def run_wd(self, threads=None, *extra, router=ROUTER, raw=None, env=None):
        if raw is not None:
            self.threads.write_text(raw)
        elif threads is not None:
            self.threads.write_text(json.dumps(threads))
        e = {k: v for k, v in os.environ.items() if not k.startswith("ROUTER_")}
        e.update(env or {})
        cmd = [sys.executable, str(WATCHDOG), "--board", str(self.board), "--now-ms", str(NOW), *extra]
        if router:
            cmd += ["--router", router]
        if threads is not None or raw is not None:
            cmd += ["--input", str(self.threads)]
        p = subprocess.run(cmd, capture_output=True, text=True, env=e)
        return p.returncode, p.stdout, p.stderr


class Flags(Setup):
    def test_each_condition_flags_exactly_once(self):
        rc, out, err = self.run_wd(healthy())
        self.assertEqual((rc, err), (1, ""))
        lines = out.strip().split("\n")
        kinds = {l.split()[0]: l for l in lines}
        self.assertEqual(sorted(kinds), ["FAILED", "FINISHED_UNREVIEWED", "ORPHAN", "STALLED", "WAITING_HUMAN"])
        self.assertEqual(len(lines), 5)
        self.assertIn("thr_bad", kinds["FAILED"])
        self.assertIn("thr_ask", kinds["WAITING_HUMAN"])
        self.assertIn("thr_quiet", kinds["STALLED"])
        self.assertIn("background commands: 1", kinds["STALLED"])
        self.assertIn("thr_fin", kinds["FINISHED_UNREVIEWED"])
        self.assertIn("thr_gone", kinds["ORPHAN"])
        self.assertIn("ticket 006", kinds["ORPHAN"])

    def test_clean_is_silent_exit_zero(self):
        threads = [thread(ROUTER, "active", parent=None), thread("thr_run", "active", age_min=2)]
        self.board.write_text(BOARD.split("| 003")[0] + "| 002 | running | doing | solo | alongside | thr_run |\n")
        # the board above kept 001 and 002 only (003 onwards cut off)
        rc, out, err = self.run_wd(threads)
        self.assertEqual((rc, out, err), (0, "", ""))

    def test_stall_boundary_and_option(self):
        mk = lambda age: [thread(ROUTER, "active", parent=None), thread("thr_run", "active", age_min=age)]
        board = "| id | slug | status | mode | runs | worker |\n|--|--|--|--|--|--|\n| 002 | r | doing | solo | alongside | thr_run |\n"
        self.board.write_text(board)
        self.assertEqual(self.run_wd(mk(19))[0], 0)
        self.assertEqual(self.run_wd(mk(21))[0], 1)
        self.assertEqual(self.run_wd(mk(21), "--stall-min", "30")[0], 0)
        self.assertEqual(self.run_wd(mk(21), env={"ROUTER_STALL_MIN": "30"})[0], 0)

    def test_idle_child_with_ticket_review_is_not_flagged(self):
        board = "| id | slug | status | mode | runs | worker |\n|--|--|--|--|--|--|\n| 002 | r | review | solo | alongside | thr_run |\n"
        self.board.write_text(board)
        rc, out, _ = self.run_wd([thread(ROUTER, "active", parent=None), thread("thr_run", "idle")])
        self.assertEqual((rc, out), (0, ""))

    def test_waiting_beats_stalled(self):
        board = "| id | slug | status | mode | runs | worker |\n|--|--|--|--|--|--|\n| 002 | r | doing | solo | alongside | thr_run |\n"
        self.board.write_text(board)
        rc, out, _ = self.run_wd([thread(ROUTER, "active", parent=None), thread("thr_run", "active", age_min=90, pending=True)])
        self.assertEqual(out.strip().count("\n"), 0)
        self.assertTrue(out.startswith("WAITING_HUMAN"))

    def test_children_of_other_parents_are_ignored(self):
        board = "| id | slug | status | mode | runs | worker |\n|--|--|--|--|--|--|\n"
        self.board.write_text(board)
        rc, out, _ = self.run_wd([thread(ROUTER, "active", parent=None), thread("thr_x", "active", age_min=999, parent="thr_other")])
        self.assertEqual((rc, out), (0, ""))

    def test_json_output(self):
        rc, out, _ = self.run_wd(healthy(), "--json")
        self.assertEqual(rc, 1)
        kinds = sorted(f["kind"] for f in json.loads(out)["flags"])
        self.assertEqual(kinds, ["FAILED", "FINISHED_UNREVIEWED", "ORPHAN", "STALLED", "WAITING_HUMAN"])

    def test_loop_mode_exits_zero_with_flags(self):
        rc, out, _ = self.run_wd(healthy(), "--loop")
        self.assertEqual(rc, 0)
        self.assertIn("STALLED", out)
        rc, out, _ = self.run_wd(healthy(), env={"ROUTER_LOOP": "1"})
        self.assertEqual(rc, 0)
        self.assertIn("STALLED", out)

    def test_router_and_board_from_environment(self):
        e = {"ROUTER_THREAD_ID": ROUTER, "ROUTER_BOARD": str(self.board)}
        self.threads.write_text(json.dumps(healthy()))
        p = subprocess.run([sys.executable, str(WATCHDOG), "--input", str(self.threads), "--now-ms", str(NOW)],
                           capture_output=True, text=True, env={**os.environ, **e})
        self.assertEqual(p.returncode, 1)
        self.assertIn("STALLED", p.stdout)


class Unknown(Setup):
    """The positive controls: an unreadable world must not read as a quiet one."""

    def assert_unknown(self, result, needle=""):
        rc, out, err = result
        self.assertEqual(rc, 2, (out, err))
        self.assertEqual(out, "")
        self.assertIn("UNKNOWN", err)
        self.assertIn(needle, err)

    def test_empty_output(self):
        self.assert_unknown(self.run_wd(raw=""), "no output")

    def test_not_json(self):
        self.assert_unknown(self.run_wd(raw="room-cli: server not running"), "not JSON")

    def test_empty_list(self):
        self.assert_unknown(self.run_wd(raw="[]"), "non-empty list")

    def test_json_object_not_list(self):
        self.assert_unknown(self.run_wd(raw='{"error": "unauthorized"}'), "non-empty list")

    def test_router_missing_from_list_is_a_partial_read(self):
        self.assert_unknown(self.run_wd([thread("thr_other", "idle", parent=None)]), "router thread thr_router")

    def test_malformed_entry(self):
        self.assert_unknown(self.run_wd([thread(ROUTER, parent=None), {"title": "no id"}]), "entry 1")

    def test_active_child_without_updatedat(self):
        t = thread("thr_run", "active")
        del t["updatedAt"]
        self.assert_unknown(self.run_wd([thread(ROUTER, parent=None), t]), "updatedAt")

    def test_board_unreadable(self):
        self.board.unlink()
        self.assert_unknown(self.run_wd(healthy()), "cannot read board")

    def test_board_without_table(self):
        self.board.write_text("nothing here\n")
        self.assert_unknown(self.run_wd(healthy()), "no 'id | slug")

    def test_no_router_id(self):
        self.assert_unknown(self.run_wd(healthy(), router=None), "no router thread id")

    def test_input_file_missing(self):
        p = subprocess.run([sys.executable, str(WATCHDOG), "--router", ROUTER, "--board", str(self.board),
                            "--input", str(self.dir / "nope.json")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn("UNKNOWN", p.stderr)

    def fake_cli(self, body: str) -> dict:
        cli = self.dir / "fake-room-cli"
        cli.write_text("#!/bin/sh\n" + body + "\n")
        cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
        return {"ROOM_CLI": str(cli)}

    def run_live(self, env):
        p = subprocess.run([sys.executable, str(WATCHDOG), "--router", ROUTER, "--board", str(self.board), "--now-ms", str(NOW)],
                           capture_output=True, text=True, env={**os.environ, **env})
        return p.returncode, p.stdout, p.stderr

    def test_room_cli_exits_nonzero(self):
        self.assert_unknown(self.run_live(self.fake_cli("echo boom >&2; exit 3")), "exited 3")

    def test_room_cli_prints_nothing(self):
        self.assert_unknown(self.run_live(self.fake_cli("exit 0")), "no output")

    def test_room_cli_missing_binary(self):
        self.assert_unknown(self.run_live({"ROOM_CLI": str(self.dir / "does-not-exist")}), "failed to run")

    def test_room_cli_happy_path_reaches_the_same_verdict(self):
        self.threads.write_text(json.dumps(healthy()))
        rc, out, err = self.run_live(self.fake_cli(f"cat {self.threads}"))
        self.assertEqual(rc, 1, err)
        self.assertIn("ORPHAN", out)


class ParserAgreement(unittest.TestCase):
    """watchdog.py carries its own board parser (a loop stores a lone copy of the file).
    It must agree with board.py about which tickets are doing."""

    def test_same_doing_set(self):
        sys.path.insert(0, str(WATCHDOG.parent))
        try:
            import board as b
            import watchdog as w
        finally:
            sys.path.pop(0)
        d = Path(tempfile.mkdtemp())
        (d / "board.md").write_text(BOARD)
        theirs = {r["id"]: r["worker"] for r in b.load(d / "board.md").rows if r["status"] == "doing"}
        ours = w.read_board_doing(str(d / "board.md"))
        self.assertEqual(ours, theirs)
        self.assertEqual(len(ours), 6)


if __name__ == "__main__":
    unittest.main(verbosity=1)
