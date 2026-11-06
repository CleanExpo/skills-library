#!/usr/bin/env python3
"""Tests for scripts/board.py. Run: python3 skills/cloudroom-router/tests/test_board.py

Every case drives the real CLI in a subprocess against a throwaway tickets folder.
mutate_router.py proves each guard here goes red when its code is broken.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BOARD = HERE.parent / "scripts" / "board.py"
sys.path.insert(0, str(BOARD.parent))
import board as bm  # noqa: E402  (in-process access for the interleaving tests)

HEADER = "| id | slug | status | mode | runs | worker |\n|----|------|--------|------|------|--------|\n"


def make(rows: list[str], folders: bool = True, prose: bool = True) -> Path:
    d = Path(tempfile.mkdtemp(prefix="router-board-"))
    text = ("# Board\n\nNotes the script must keep.\n\n" if prose else "") + HEADER + "\n".join(rows) + "\n"
    if prose:
        text += "\nTrailer line kept too.\n"
    (d / "board.md").write_text(text)
    if folders:
        for r in rows:
            cells = [c.strip() for c in r.strip().strip("|").split("|")]
            f = d / f"{cells[0]}-{cells[1]}"
            f.mkdir()
            (f / "prd.md").write_text("# prd\nwhat\n")
            (f / "eval.md").write_text("# eval\nhow\n")
    return d / "board.md"


def run(board: Path, *args: str):
    p = subprocess.run([sys.executable, str(BOARD), "--board", str(board), *args], capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


GOOD = [
    "| 001 | schema | done | solo | alongside | thr_a |",
    "| 002 | api | ready | solo | after 001: needs the schema | |",
    "| 003 | ui | ready | team | after 001, 002: needs the api | |",
    "| 004 | docs | draft | solo | alongside | |",
    "| 005 | other | ready | solo | alongside | |",
]


class Validate(unittest.TestCase):
    def test_clean_board_passes(self):
        rc, out, err = run(make(GOOD), "validate")
        self.assertEqual((rc, out, err), (0, "", ""))

    def test_missing_eval_or_prd_is_reported(self):
        b = make(GOOD)
        (b.parent / "002-api" / "eval.md").unlink()
        (b.parent / "003-ui" / "prd.md").write_text("   \n")
        rc, out, _ = run(b, "validate")
        self.assertEqual(rc, 1)
        self.assertIn("002-api/eval.md is missing or empty", out)
        self.assertIn("003-ui/prd.md is missing or empty", out)

    def test_duplicate_id(self):
        rows = GOOD + ["| 002 | again | ready | solo | alongside | |"]
        rc, out, _ = run(make(rows), "validate")
        self.assertEqual(rc, 1)
        self.assertIn("002: duplicate id", out)

    def test_dependency_that_does_not_exist(self):
        rows = ["| 001 | a | ready | solo | after 009: because | |"]
        rc, out, _ = run(make(rows), "validate")
        self.assertEqual(rc, 1)
        self.assertIn("depends on 009, which is not on the board", out)

    def test_cycle_is_found(self):
        rows = ["| 001 | a | ready | solo | after 002: x | |",
                "| 002 | b | ready | solo | after 003: x | |",
                "| 003 | c | ready | solo | after 001: x | |"]
        rc, out, _ = run(make(rows), "validate")
        self.assertEqual(rc, 1)
        self.assertIn("dependency cycle", out)

    def test_self_dependency(self):
        rc, out, _ = run(make(["| 001 | a | ready | solo | after 001: x | |"]), "validate")
        self.assertEqual(rc, 1)
        self.assertIn("depends on itself", out)

    def test_bad_status_mode_runs_and_doing_without_worker(self):
        rows = ["| 001 | a | started | solo | alongside | |",
                "| 002 | b | ready | duo | alongside | |",
                "| 003 | c | ready | solo | after 001 | |",
                "| 004 | d | doing | solo | alongside | |"]
        rc, out, _ = run(make(rows), "validate")
        self.assertEqual(rc, 1)
        for needle in ("001: status 'started'", "002: mode 'duo'", "003: runs 'after 001'", "004: status doing needs a worker"):
            self.assertIn(needle, out)

    def test_unreadable_board_is_unknown_not_clean(self):
        d = Path(tempfile.mkdtemp())
        for args in (["validate"], ["next"]):
            rc, out, err = run(d / "nope.md", *args)
            self.assertEqual((rc, out), (2, ""), args)
            self.assertIn("UNKNOWN", err)
        (d / "empty.md").write_text("no table here\n")
        rc, out, err = run(d / "empty.md", "validate")
        self.assertEqual(rc, 2)
        self.assertIn("UNKNOWN", err)


class Next(unittest.TestCase):
    def test_only_ready_with_all_deps_done(self):
        rc, out, _ = run(make(GOOD), "next")
        self.assertEqual(rc, 0)
        # 002 (dep 001 done) and 005 qualify; 003 waits on 002; 004 is draft; 001 is done.
        self.assertEqual(out.split("\n")[:-1], ["002 api solo", "005 other solo"])

    def test_doing_is_not_offered_again(self):
        rows = [r.replace("| ready | solo | after 001: needs the schema | |", "| doing | solo | after 001: needs the schema | thr_w |") for r in GOOD]
        rc, out, _ = run(make(rows), "next")
        self.assertEqual(out.split("\n")[:-1], ["005 other solo"])

    def test_cap_counts_workers_already_doing(self):
        rc, out, _ = run(make(GOOD), "next", "--cap", "1")
        self.assertEqual(out.split("\n")[:-1], ["002 api solo"])
        rows = GOOD[:1] + ["| 002 | api | doing | solo | after 001: x | thr_w |", GOOD[4]]
        rc, out, _ = run(make(rows), "next", "--cap", "1")
        self.assertEqual((rc, out), (0, ""))

    def test_json(self):
        rc, out, _ = run(make(GOOD), "next", "--json")
        self.assertEqual(json.loads(out), [{"id": "002", "slug": "api", "mode": "solo"}, {"id": "005", "slug": "other", "mode": "solo"}])

    def test_invalid_board_dispatches_nothing(self):
        b = make(GOOD)
        (b.parent / "005-other" / "eval.md").unlink()
        rc, out, err = run(b, "next")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("REFUSED", err)


class SetStatus(unittest.TestCase):
    def test_dispatch_and_prose_survives(self):
        b = make(GOOD)
        rc, out, _ = run(b, "set", "002", "doing", "--worker", "thr_w9")
        self.assertEqual((rc, out), (0, "002: ready -> doing\n"))
        text = b.read_text()
        self.assertIn("| 002 | api | doing | solo | after 001: needs the schema | thr_w9 |", text)
        self.assertIn("Notes the script must keep.", text)
        self.assertIn("Trailer line kept too.", text)
        self.assertEqual(run(b, "validate")[0], 0)
        self.assertEqual([p.name for p in b.parent.iterdir() if p.name.startswith(".board-")], [], "temp file left behind")

    def test_other_rows_untouched(self):
        # A human's hand-formatted row must keep its exact bytes when a different row changes.
        odd = "|006|odd|ready|solo|alongside||"
        b = make(GOOD + [odd])
        before = b.read_text().split("\n")
        run(b, "set", "005", "doing", "--worker", "thr_z")
        after = b.read_text().split("\n")
        changed = [i for i, (x, y) in enumerate(zip(before, after)) if x != y]
        self.assertEqual(len(changed), 1)
        self.assertEqual(len(before), len(after))
        self.assertIn(odd, after)

    def test_router_cannot_flip_draft_to_ready(self):
        b = make(GOOD)
        before = b.read_text()
        rc, _, err = run(b, "set", "004", "ready")
        self.assertEqual(rc, 1)
        self.assertIn("human", err)
        self.assertEqual(b.read_text(), before)

    def test_human_flag_flips_draft_to_ready(self):
        b = make(GOOD)
        rc, out, _ = run(b, "set", "004", "ready", "--human-approved")
        self.assertEqual((rc, out), (0, "004: draft -> ready\n"))
        self.assertIn("| 004 | docs | ready |", b.read_text())

    def test_human_flag_opens_no_other_door(self):
        b = make(GOOD)
        before = b.read_text()
        rc, _, _ = run(b, "set", "004", "done", "--human-approved")
        self.assertEqual(rc, 1)
        self.assertEqual(b.read_text(), before)

    def test_doing_needs_worker(self):
        b = make(GOOD)
        rc, _, err = run(b, "set", "005", "doing")
        self.assertEqual(rc, 1)
        self.assertIn("--worker", err)

    def test_doing_refused_while_dependency_not_done(self):
        b = make(GOOD)
        before = b.read_text()
        rc, _, err = run(b, "set", "003", "doing", "--worker", "thr_w")
        self.assertEqual(rc, 1)
        self.assertIn("002", err)
        self.assertEqual(b.read_text(), before)

    def test_done_only_from_review(self):
        b = make(GOOD)
        self.assertEqual(run(b, "set", "005", "done")[0], 1)
        self.assertEqual(run(b, "set", "005", "doing", "--worker", "thr_w")[0], 0)
        self.assertEqual(run(b, "set", "005", "done")[0], 1)
        self.assertEqual(run(b, "set", "005", "review")[0], 0)
        self.assertEqual(run(b, "set", "005", "doing")[0], 0, "fix-back keeps the same worker")
        self.assertIn("thr_w", b.read_text())
        self.assertEqual(run(b, "set", "005", "review")[0], 0)
        self.assertEqual(run(b, "set", "005", "done")[0], 0)

    def test_reassigning_a_lost_worker_keeps_the_ticket_doing(self):
        b = make(GOOD)
        run(b, "set", "005", "doing", "--worker", "thr_old")
        rc, out, _ = run(b, "set", "005", "doing", "--worker", "thr_new")
        self.assertEqual((rc, out), (0, "005: doing -> doing\n"))
        text = b.read_text()
        self.assertIn("| 005 | other | doing | solo | alongside | thr_new |", text)
        self.assertNotIn("thr_old", text)

    def test_unknown_ticket_and_status(self):
        b = make(GOOD)
        rc, _, err = run(b, "set", "099", "doing", "--worker", "t")
        self.assertEqual(rc, 2)
        self.assertIn("UNKNOWN", err)
        self.assertEqual(run(b, "set", "005", "finished")[0], 1)

    def test_bad_worker_id_refused(self):
        b = make(GOOD)
        self.assertEqual(run(b, "set", "005", "doing", "--worker", "a | b")[0], 1)


def single(status: str, worker: str = "") -> Path:
    return make([f"| 001 | only | {status} | solo | alongside | {worker} |"])


STATES = {
    "draft": ("draft", ""), "ready": ("ready", ""), "doing": ("doing", "thr_w"), "review": ("review", "thr_w"),
    "done": ("done", "thr_w"), "blocked": ("blocked", ""),
    "blocked (was draft)": ("blocked (was draft)", ""), "blocked (was ready)": ("blocked (was ready)", ""),
    "blocked (was doing)": ("blocked (was doing)", "thr_w"), "blocked (was review)": ("blocked (was review)", "thr_w"),
}
ALLOWED = {
    ("ready", "doing"), ("doing", "review"), ("review", "doing"), ("review", "done"), ("doing", "doing"),
    ("draft", "blocked"), ("ready", "blocked"), ("doing", "blocked"), ("review", "blocked"),
    ("blocked (was draft)", "draft"), ("blocked (was ready)", "ready"),
    ("blocked (was doing)", "doing"), ("blocked (was review)", "review"),
}


class TransitionTable(unittest.TestCase):
    def test_every_pair_is_decided_by_the_table_alone(self):
        for src, (cell, worker) in STATES.items():
            for dst in bm.STATUSES:
                with self.subTest(src=src, dst=dst):
                    b = single(cell, worker)
                    before = b.read_text()
                    args = ["set", "001", dst] + (["--worker", "thr_w"] if dst in ("doing", "review") else [])
                    rc, _, err = run(b, *args)
                    if (src, dst) in ALLOWED:
                        self.assertEqual(rc, 0, err)
                    else:
                        self.assertEqual(rc, 1, f"{src} -> {dst} must be refused")
                        self.assertEqual(b.read_text(), before)

    def test_blocked_remembers_where_it_came_from(self):
        b = make(GOOD)
        self.assertEqual(run(b, "set", "005", "doing", "--worker", "thr_w")[0], 0)
        self.assertEqual(run(b, "set", "005", "blocked")[0], 0)
        self.assertIn("| 005 | other | blocked (was doing) | solo | alongside | thr_w |", b.read_text())
        self.assertEqual(run(b, "validate")[0], 0)
        self.assertEqual(run(b, "next")[1], "002 api solo\n", "a blocked ticket is never offered")
        self.assertEqual(run(b, "set", "005", "doing")[0], 0)
        self.assertIn("| 005 | other | doing |", b.read_text())

    def test_draft_to_blocked_to_doing_is_the_bypass_and_is_refused(self):
        b = make(GOOD)
        self.assertEqual(run(b, "set", "004", "blocked")[0], 0)
        for dst in ("doing", "ready"):
            rc, _, _ = run(b, "set", "004", dst, "--worker", "thr_w")
            self.assertEqual(rc, 1, dst)
            rc, _, _ = run(b, "set", "004", dst, "--worker", "thr_w", "--human-approved")
            self.assertEqual(rc, 1, f"{dst} with the human flag")
        self.assertIn("| 004 | docs | blocked (was draft) |", b.read_text())

    def test_set_validates_the_whole_board_first(self):
        rows = ["| 001 | a | ready | solo | alongside | |", "| 002 | b | ready | solo | after typo | |"]
        b = make(rows)
        before = b.read_text()
        rc, _, err = run(b, "set", "001", "doing", "--worker", "thr_w")
        self.assertEqual(rc, 1)
        self.assertIn("002: runs 'after typo'", err)
        self.assertEqual(b.read_text(), before)

    def test_review_requires_a_worker_like_doing(self):
        b = make(["| 001 | a | doing | solo | alongside | |"])
        board = bm.load(b)                      # in memory: bypasses validate on purpose
        with self.assertRaises(ValueError) as cm:
            bm.set_status(board, "001", "review", None)
        self.assertIn("--worker", str(cm.exception))
        self.assertEqual(run(single("doing", "thr_w"), "set", "001", "review")[0], 0)


class LostUpdate(unittest.TestCase):
    """A human edit made while `set` is running must survive (round 1, P1)."""

    def test_human_edit_between_load_and_write_is_kept(self):
        b = make(GOOD)
        real_load = bm.load

        def load_then_human_edits(path):
            board = real_load(path)
            path.write_text(path.read_text().replace("| 004 | docs | draft", "| 004 | docs | ready"))
            return board

        with mock.patch.object(bm, "load", load_then_human_edits):
            rc = bm.main(["--board", str(b), "set", "005", "doing", "--worker", "thr_z"])
        text = b.read_text()
        self.assertIn("| 004 | docs | ready |", text, "the human's edit was wiped")
        self.assertEqual(rc, 0, "set should read again and succeed, not give up")
        self.assertIn("| 005 | other | doing |", text)

    def test_write_refuses_a_file_that_changed_since_it_was_read(self):
        b = make(GOOD)
        board = bm.load(b)
        b.write_text(b.read_text() + "\nhuman added a line\n")
        board.rows[0]["_dirty"] = True
        with self.assertRaises(bm.BoardChanged):
            bm.write_atomic(board)
        self.assertTrue(b.read_text().endswith("human added a line\n"))

    def test_edit_made_before_the_command_starts_is_kept(self):
        b = make(GOOD)
        b.write_text(b.read_text().replace("| 004 | docs | draft", "| 004 | docs | ready"))
        self.assertEqual(run(b, "set", "005", "doing", "--worker", "thr_z")[0], 0)
        text = b.read_text()
        self.assertIn("| 004 | docs | ready |", text)
        self.assertIn("| 005 | other | doing |", text)

    def test_a_second_writer_waits_for_the_lock(self):
        b = make(GOOD)
        fd = os.open(b.parent, os.O_RDONLY)       # the lock is flock on the tickets folder itself
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            p = subprocess.Popen([sys.executable, str(BOARD), "--board", str(b), "set", "005", "doing", "--worker", "thr_z"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(0.6)
            self.assertIsNone(p.poll(), "set ran while another writer held the lock")
            self.assertNotIn("thr_z", b.read_text())
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0, err)
        self.assertIn("| 005 | other | doing |", b.read_text())

    def test_parallel_sets_all_land(self):
        rows = [f"| 00{i} | t{i} | ready | solo | alongside | |" for i in range(1, 7)]
        b = make(rows)
        procs = [subprocess.Popen([sys.executable, str(BOARD), "--board", str(b), "set", f"00{i}", "doing", "--worker", f"thr_{i}"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(1, 7)]
        results = [(p.wait(timeout=60), p.stderr.read()) for p in procs]
        self.assertEqual([r[0] for r in results], [0] * 6, results)
        text = b.read_text()
        for i in range(1, 7):
            self.assertIn(f"| 00{i} | t{i} | doing | solo | alongside | thr_{i} |", text)


class InterruptedWrite(unittest.TestCase):
    def test_a_crash_at_the_rename_leaves_the_original_whole(self):
        b = make(GOOD)
        before = b.read_bytes()
        with mock.patch("os.replace", side_effect=OSError("disk gone")):
            rc = bm.main(["--board", str(b), "set", "005", "doing", "--worker", "thr_z"])
        self.assertEqual(rc, 2)
        self.assertEqual(b.read_bytes(), before)
        self.assertEqual([p.name for p in b.parent.iterdir() if p.name.startswith(".board-")], [])

    def test_the_new_content_arrives_by_rename_not_in_place(self):
        b = make(GOOD)
        old_inode = b.stat().st_ino
        reader = open(b, "rb")                    # a reader that opened the board before the write
        try:
            original = reader.read()
            reader.seek(0)
            self.assertEqual(run(b, "set", "005", "doing", "--worker", "thr_z")[0], 0)
            self.assertEqual(reader.read(), original, "the write truncated or rewrote the file in place")
        finally:
            reader.close()
        self.assertNotEqual(b.stat().st_ino, old_inode)


if __name__ == "__main__":
    unittest.main(verbosity=1)
