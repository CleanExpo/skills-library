"""A paused shepherd writes nothing, and a card write never takes a claimed card back (UNI-3748, AC-24).

Both are red on the code before this change:
  * pause - nothing could stop the shepherd short of unloading launchd: a PAUSE file was
            ignored, so cards were still written and every repo was still walked;
  * claim - a `todo` write replaced the status of a row somebody had claimed with "todo",
            handing work already being done back to the queue.

Faked: ssh (a stand-in that runs the remote command here, as the remote shell would).
Not faked: the wrapper, board_outbox's CARD_SCRIPT, the repo's jobs_lock.py.
The last class is the red proof for strict_main, the shared main of these suites.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "scripts"
JOBS_LOCK = TESTS.parents[1] / "guardian" / "scripts" / "jobs_lock.py"
sys.path.insert(0, str(TESTS))
import strict_main  # noqa: E402

# 2026-01-02T03:04:05Z, planted on the PAUSE file so the logged time cannot be "now".
PAUSED_AT = 1767323045
PAUSED_TEXT = "2026-01-02T03:04:05Z"

MARKER_SHEPHERD = (
    "import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\nimport bot_receipt\n"
    "if __name__ == '__main__':\n"
    "    open(os.environ['HOME'] + '/ran-' + sys.argv[2].replace('/', '_'), 'w').close()\n")


class HomeCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="pause-home-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.state = self.home / ".local/state/pr-shepherd"


# ------------------------------------------------------------------ pause file

class PauseTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.scripts = self.home / "scripts"
        shutil.copytree(SCRIPTS, self.scripts, ignore=shutil.ignore_patterns("__pycache__", "*.bak*"))
        # Stands in for the shepherd, which also holds the inline bot lane: it leaves a
        # marker per repo it was started for.
        (self.scripts / "pr_shepherd.py").write_text(MARKER_SHEPHERD)

    def run_wrapper(self):
        tmp = self.home / "tmp"
        tmp.mkdir(exist_ok=True)
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "TMPDIR": str(tmp),
               "SHEPHERD_SCRIPTS": str(self.scripts),
               "SHEPHERD_REPOS": "CleanExpo/A:/nowhere CleanExpo/B:/nowhere",
               "BOARD_SSH_HOST": "shepherd-test.invalid"}
        return subprocess.run(["/bin/bash", str(self.scripts / "pr_shepherd_all.sh")],
                              env=env, capture_output=True, text=True, timeout=120)

    def pause(self):
        self.state.mkdir(parents=True, exist_ok=True)
        flag = self.state / "PAUSE"
        flag.touch()
        os.utime(flag, (PAUSED_AT, PAUSED_AT))
        return flag

    def ran(self):
        return sorted(p.name for p in self.home.glob("ran-*"))

    def break_canary(self):
        p = self.scripts / "bot_receipt.py"
        p.write_text(p.read_text() + "\n<<<<<<< HEAD\n")

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.state.iterdir() if p.is_file()}

    def test_pause_writes_no_card_and_starts_no_repo(self):
        self.pause()
        # an open alarm and a queued card: a running shepherd would close one and send both
        (self.state / "FAILED.json").write_text("{}")
        (self.state / "board-outbox.json").write_text(json.dumps(
            {"MAC-TEST-1": {"id": "MAC-TEST-1", "title": "t", "status": "todo", "note": "n"}}))
        before = self.snapshot()
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), [])
        self.assertEqual(self.snapshot(), before, "a paused run must not write in the state folder")

    def test_pause_comes_before_the_canary(self):
        self.pause()
        self.break_canary()
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("paused since", r.stdout)
        self.assertEqual(sorted(self.snapshot()), ["PAUSE"], "no alarm, no card, no report")

    def test_without_pause_the_same_broken_run_raises_the_alarm(self):
        # control for the case above: the broken canary does raise a card when not paused
        self.break_canary()
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("MAC-SHEPHERD-FAILED", (self.state / "board-outbox.json").read_text())
        self.assertNotIn("paused since", r.stdout)

    def test_pause_logs_the_time_the_file_was_made(self):
        self.pause()
        r = self.run_wrapper()
        self.assertIn("paused since " + PAUSED_TEXT, r.stdout)

    def test_pause_as_a_dangling_link_still_pauses(self):
        self.state.mkdir(parents=True)
        os.symlink(str(self.home / "nowhere"), str(self.state / "PAUSE"))
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("paused since", r.stdout)
        self.assertEqual(self.ran(), [])

    def test_removing_the_pause_file_runs_again(self):
        flag = self.pause()
        self.run_wrapper()
        flag.unlink()
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["ran-CleanExpo_A", "ran-CleanExpo_B"])


# ------------------------------------------------------------------ claimed board rows

FAKE_SSH = """#!/bin/sh
# stand-in ssh: drop the options and the host, run the rest as the remote shell would
while [ "$1" = "-o" ]; do shift 2; done
shift
exec /bin/sh -c "$*"
"""


class ClaimedRowTest(HomeCase):
    def setUp(self):
        super().setUp()
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        (bin_dir / "ssh").write_text(FAKE_SSH)
        (bin_dir / "python3").write_text('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
        for name in ("ssh", "python3"):
            (bin_dir / name).chmod(0o755)
        local = self.home / ".local/bin"
        local.mkdir(parents=True)
        shutil.copy2(JOBS_LOCK, local / "jobs_lock.py")
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "PATH": "%s:/usr/bin:/bin" % bin_dir,
                                           "BOARD_SSH_HOST": "shepherd-test.invalid"})
        env.start()
        self.addCleanup(env.stop)
        spec = importlib.util.spec_from_file_location("board_outbox_under_test", SCRIPTS / "board_outbox.py")
        self.ob = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(SCRIPTS))
        try:
            spec.loader.exec_module(self.ob)
        finally:
            sys.path.remove(str(SCRIPTS))
        self.board = self.home / "jobs.json"
        self.ob.BOARD = str(self.board)

    def seed(self, **row):
        self.board.write_text(json.dumps({"jobs": [
            {"id": "MAC-TEST-1", "title": "old", "note": "old", **row}] if row else []}))

    def write(self, status):
        held, msg = self.ob.send_ok({"id": "MAC-TEST-1", "title": "new", "status": status,
                                     "note": "new", "result": "new"})
        self.assertTrue(held, msg)
        self.assertIn("board card updated", msg)
        (row,) = json.loads(self.board.read_text())["jobs"]
        return row

    def test_todo_write_keeps_the_status_of_a_claimed_open_row(self):
        for status in ("doing", "blocked", "review"):
            with self.subTest(status=status):
                self.seed(status=status, claimed_by="captain", claimed_at="2026-12-03T00:00:00Z")
                row = self.write("todo")
                self.assertEqual(row["status"], status)
                self.assertEqual((row["claimed_by"], row["claimed_at"]), ("captain", "2026-12-03T00:00:00Z"))
                self.assertEqual((row["title"], row["note"]), ("new", "new"), "the rest of the write applies")

    def test_todo_write_reopens_a_row_nobody_claimed(self):
        for claim in (None, ""):
            with self.subTest(claimed_by=claim):
                self.seed(status="blocked", claimed_by=claim)
                self.assertEqual(self.write("todo")["status"], "todo")

    def test_todo_write_reopens_a_closed_row_even_when_claimed(self):
        for status in ("done", "superseded", "cancelled"):
            with self.subTest(status=status):
                self.seed(status=status, claimed_by="captain")
                self.assertEqual(self.write("todo")["status"], "todo")

    def test_close_still_works_on_a_claimed_row(self):
        self.seed(status="doing", claimed_by="captain")
        self.assertEqual(self.write("done")["status"], "superseded")

    def test_only_a_todo_write_is_held_back_on_a_claimed_row(self):
        for status in ("blocked", "cancelled", "superseded"):
            with self.subTest(status=status):
                self.seed(status="doing", claimed_by="captain")
                row = self.write(status)
                self.assertEqual((row["status"], row["claimed_by"]), (status, "captain"))

    def test_new_row_is_todo_and_unclaimed(self):
        self.seed()
        row = self.write("todo")
        self.assertEqual((row["status"], row["claimed_by"]), ("todo", None))


# ------------------------------------------------------------------ the shared strict main

class StrictMainTest(HomeCase):
    def run_suite(self, body, main="strict_main.main()"):
        path = self.home / "test_planted.py"
        path.write_text("import sys, unittest\nsys.path.insert(0, %r)\nimport strict_main\n\n%s\n"
                        "if __name__ == '__main__':\n    %s\n" % (str(TESTS), textwrap.dedent(body), main))
        return subprocess.run([sys.executable, str(path)], capture_output=True, text=True, timeout=60)

    PASSING = """
        class T(unittest.TestCase):
            def test_a(self):
                pass
    """
    SKIPPING = """
        class T(unittest.TestCase):
            def test_a(self):
                pass
            def test_b(self):
                self.skipTest('planted')
    """

    def test_passing_suite_exits_0(self):
        r = self.run_suite(self.PASSING)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_no_test_at_all_fails(self):
        r = self.run_suite("x = 1")
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("no test ran", r.stderr)

    def test_one_skip_fails_where_plain_unittest_passes(self):
        self.assertEqual(self.run_suite(self.SKIPPING, "unittest.main()").returncode, 0)
        r = self.run_suite(self.SKIPPING)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 skipped", r.stderr)

    def test_class_skipped_in_set_up_fails(self):
        r = self.run_suite("""
            class T(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    raise unittest.SkipTest('planted')
                def test_a(self):
                    pass
        """)
        self.assertNotEqual(r.returncode, 0, r.stderr)

    def test_failing_suite_fails(self):
        r = self.run_suite("""
            class T(unittest.TestCase):
                def test_a(self):
                    self.fail('planted')
        """)
        self.assertNotEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    strict_main.main()
