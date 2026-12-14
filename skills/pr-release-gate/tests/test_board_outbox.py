"""One card the board will not take must not hold back the others (UNI-3662).

30/11/2026: the first queued card was a close the board's Done rule refuses. The sender
stopped there, 20 cards stayed on the MacBook, and the log said "board unreachable" while
the board answered reads over the same ssh.

Two boundaries are faked, never the sender itself: `ssh` (to choose what comes back), and
the board's jobs_lock (a stand-in for the Mini's Done rule, which is not in this repo).
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

# What the Mini prints when its Done rule refuses a close, after unrelated login-shell noise.
REFUSAL = ("MC-LANE KEY UNAVAILABLE: unrelated login shell line\n"
           "Traceback (most recent call last):\n"
           '  File "<string>", line 20, in <module>\n'
           "ValueError: MAC-TEST-1: no previously pinned delivery contract; keep review\n")
UNREACHABLE = "ssh: connect to host mini port 22: Operation timed out\n"

# The part of the Mini's validate_delivery_closures these cards meet: a card may become
# "done" only over an existing row with a pinned contract AND current proof (never here).
STAND_IN_JOBS_LOCK = '''
import json
def update_jobs(path, mutate):
    with open(path) as f:
        d = json.load(f)
    before = {j["id"]: dict(j) for j in d["jobs"]}
    if not mutate(d):
        return False
    for j in d["jobs"]:
        old = before.get(j["id"])
        if j.get("status") != "done" or (old and old.get("status") == "done"):
            continue
        if not old or old.get("completion_contract") is None:
            raise ValueError(j["id"] + ": no previously pinned delivery contract; keep review")
        raise ValueError(j["id"] + ": current delivery proof absent; keep review")
    with open(path, "w") as f:
        json.dump(d, f)
    return True
'''


def load_outbox():
    spec = importlib.util.spec_from_file_location("board_outbox", SCRIPTS / "board_outbox.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(SCRIPTS))
    return mod


def card(n, status="todo", **extra):
    return {"id": f"MAC-TEST-{n}", "title": f"t{n}", "status": status, "note": f"note {n}",
            "result": f"note {n}", **extra}


class Case(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="outbox-home-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        # A host that cannot resolve: if a fake ssh is ever bypassed (Windows starts the real
        # System32 ssh.exe ahead of PATH), no test can reach the real board on the Mini.
        env = mock.patch.dict(os.environ, {"HOME": str(self.home),
                                           "BOARD_SSH_HOST": "board-test.invalid"})
        env.start()
        self.addCleanup(env.stop)
        self.ob = load_outbox()

    def queue(self, *cards):
        """Put cards in the outbox the way an offline board leaves them, in this order."""
        p = self.ob.outbox_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({c["id"]: c for c in cards}))


class SshAnswers(Case):
    """`ssh` answers each card id with a chosen (exit code, stderr); unlisted ids are taken."""

    def ssh(self, answers):
        sent = []

        def run(argv, **kwargs):
            cid = json.loads(shlex.split(argv[-2])[0])["id"]
            sent.append(cid)
            rc, err = answers.get(cid, (0, ""))
            if rc == "timeout":
                raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
            return subprocess.CompletedProcess(argv, rc, "", err)

        return sent, mock.patch.object(self.ob.subprocess, "run", side_effect=run)

    def send(self, answers, new):
        sent, patch = self.ssh(answers)
        err = io.StringIO()
        with patch, contextlib.redirect_stderr(err):
            held, msg = self.ob.send_ok(new)
        return sent, held, msg, err.getvalue()

    def test_refused_card_ahead_of_a_good_one_does_not_block_it(self):
        self.queue(card(1, "done"), card(2))
        sent, held, msg, _ = self.send({"MAC-TEST-1": (1, REFUSAL)}, card(3))
        self.assertEqual(sent, ["MAC-TEST-1", "MAC-TEST-2", "MAC-TEST-3"])
        self.assertEqual(list(self.ob.pending()), ["MAC-TEST-1"], "only the refused card stays")
        self.assertTrue(held)
        self.assertIn("board card updated", msg)
        self.assertIn("1 other", msg)

    def test_refused_card_is_reported_with_the_boards_reason_not_as_unreachable(self):
        _, held, msg, err = self.send({"MAC-TEST-1": (1, REFUSAL)}, card(1, "done"))
        self.assertTrue(held)
        for text in (msg, err):
            self.assertIn("no previously pinned delivery contract; keep review", text)
            self.assertNotIn("unreachable", text)
            self.assertNotIn("MC-LANE", text)
        self.assertEqual(list(self.ob.pending()), ["MAC-TEST-1"])

    def test_every_refused_card_is_named_on_stderr(self):
        self.queue(card(1, "done"), card(2, "done"))
        _, _, _, err = self.send({"MAC-TEST-1": (1, REFUSAL), "MAC-TEST-2": (1, "ValueError: two\n")}, card(3))
        self.assertIn("MAC-TEST-1", err)
        self.assertIn("MAC-TEST-2", err)
        self.assertIn("ValueError: two", err)

    def test_failed_connection_is_unreachable_and_costs_one_push(self):
        self.queue(card(1), card(2))
        sent, held, msg, _ = self.send({"MAC-TEST-1": (255, UNREACHABLE)}, card(3))
        self.assertEqual(sent, ["MAC-TEST-1"])
        self.assertTrue(held)
        self.assertIn("board unreachable", msg)
        self.assertIn("Operation timed out", msg)
        self.assertEqual(sorted(self.ob.pending()), ["MAC-TEST-1", "MAC-TEST-2", "MAC-TEST-3"])

    def test_no_answer_in_time_stops_the_run_and_is_not_called_unreachable(self):
        # ssh may well have connected (a hung Mini drive, UNI-3575), so say what was seen.
        self.queue(card(1), card(2))
        sent, held, msg, _ = self.send({"MAC-TEST-1": ("timeout", "")}, card(3))
        self.assertEqual(sent, ["MAC-TEST-1"])
        self.assertTrue(held)
        self.assertIn("no answer", msg)
        self.assertNotIn("unreachable", msg)
        self.assertEqual(len(self.ob.pending()), 3)

    def test_connection_lost_after_a_refusal_reports_both(self):
        self.queue(card(1, "done"), card(2))
        sent, _, msg, err = self.send({"MAC-TEST-1": (1, REFUSAL), "MAC-TEST-2": (255, UNREACHABLE)}, card(3))
        self.assertEqual(sent, ["MAC-TEST-1", "MAC-TEST-2"])
        self.assertIn("board unreachable", msg)
        self.assertIn("MAC-TEST-1", err)
        self.assertEqual(len(self.ob.pending()), 3)

    def test_flush_prints_why_each_card_remains(self):
        self.queue(card(1, "done"))
        _, patch = self.ssh({"MAC-TEST-1": (1, REFUSAL)})
        out, err = io.StringIO(), io.StringIO()
        with patch, mock.patch.object(sys, "argv", ["board_outbox.py", "flush"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(self.ob.main(), 0)
        self.assertIn("outbox remaining: 1", out.getvalue())
        self.assertIn("keep review", err.getvalue())


@unittest.skipIf(os.name == "nt", "the fake ssh is a /bin/sh script that Windows cannot start; "
                 "NOT run on Windows (covered on macOS CI)")
class RealCardScript(Case):
    """A fake `ssh` on PATH runs the remote command locally, as sshd would, against a temp board."""

    def setUp(self):
        super().setUp()
        lib = self.home / ".local/bin"
        lib.mkdir(parents=True)
        (lib / "jobs_lock.py").write_text(STAND_IN_JOBS_LOCK)
        fake = self.home / "fakebin"
        fake.mkdir()
        # five leading arguments: -o ConnectTimeout=8 -o BatchMode=yes <host>
        (fake / "ssh").write_text('#!/bin/sh\nshift 5\nexec /bin/sh -c "$*"\n')
        (fake / "ssh").chmod(0o755)
        (fake / "python3").symlink_to(sys.executable)
        path = mock.patch.dict(os.environ, {"PATH": f"{fake}:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
        path.start()
        self.addCleanup(path.stop)
        self.board = self.home / "jobs.json"
        self.ob.BOARD = str(self.board)

    def seed(self, *rows):
        self.board.write_text(json.dumps({"jobs": list(rows)}))

    def rows(self):
        return {j["id"]: j for j in json.loads(self.board.read_text())["jobs"]}

    def send(self, c):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            held, msg = self.ob.send_ok(c)
        self.assertTrue(held)
        return msg

    def test_closing_an_alert_marks_it_superseded_and_claims_no_done(self):
        self.seed({"id": "MAC-TEST-1", "status": "todo", "needs_phill": True})
        msg = self.send(card(1, "done"))
        self.assertEqual(msg, "board card updated")
        row = self.rows()["MAC-TEST-1"]
        self.assertEqual(row["status"], "superseded")
        self.assertEqual(row["result"], "note 1")
        self.assertFalse(row["needs_phill"])
        self.assertEqual(self.ob.pending(), {})

    def test_card_with_a_pinned_contract_is_left_to_the_done_rule(self):
        pinned = {"id": "MAC-TEST-1", "status": "review", "completion_contract": {"work_id": "w"}}
        self.seed(pinned)
        msg = self.send(card(1, "done"))
        self.assertIn("current delivery proof absent", msg)
        self.assertEqual(self.rows()["MAC-TEST-1"], pinned)
        self.assertEqual(list(self.ob.pending()), ["MAC-TEST-1"])

    def test_close_leaves_an_already_closed_card_as_it_was(self):
        closed = [{"id": f"MAC-TEST-{n}", "status": s, "result": "earlier"}
                  for n, s in ((1, "done"), (2, "superseded"), (3, "cancelled"))]
        self.seed(*closed)
        for n in (1, 2, 3):
            self.send(card(n, "done"))
        self.assertEqual(list(self.rows().values()), closed)
        self.assertEqual(self.ob.pending(), {})

    def test_close_for_a_card_the_board_never_had_adds_nothing(self):
        self.seed()
        self.send(card(1, "done"))
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.ob.pending(), {})

    def test_a_new_alert_reopens_a_superseded_card(self):
        self.seed({"id": "MAC-TEST-1", "status": "superseded"})
        self.send(card(1, "todo"))
        self.assertEqual(self.rows()["MAC-TEST-1"]["status"], "todo")

    def test_the_stuck_backlog_drains(self):
        self.seed({"id": "MAC-TEST-1", "status": "todo"}, {"id": "MAC-TEST-2", "status": "todo"})
        self.queue(card(1, "done"), card(2, "done"), card(3, "done"), card(4, "todo"))
        self.assertEqual(self.ob.flush(), 0)
        self.assertEqual({k: v["status"] for k, v in self.rows().items()},
                         {"MAC-TEST-1": "superseded", "MAC-TEST-2": "superseded", "MAC-TEST-4": "todo"})

    def test_undecodable_remote_error_never_raises_and_does_not_block(self):
        (self.home / ".local/bin/jobs_lock.py").write_text(
            "import os, sys\n"
            "def update_jobs(path, mutate):\n"
            "    if 'MAC-TEST-1' in sys.argv[1]:\n"
            "        os.write(2, b'bad \\xff\\xfe bytes\\n'); sys.exit(1)\n")
        self.queue(card(1))
        msg = self.send(card(2))
        self.assertIn("board card updated", msg)
        self.assertEqual(list(self.ob.pending()), ["MAC-TEST-1"])


if __name__ == "__main__":
    unittest.main()
