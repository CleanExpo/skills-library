"""Holds, founder steps and ready cards on the board (UNI-3748, spec 9.3 and 9.5, AC-7).

The real board scripts run against a temporary board under the real jobs_lock.py; only ssh,
the board path and the host name are stood in (pr_owner_harness.py). Each guard that is new
here is watched failing on a mutant of a copy of board_outbox.py, named in this file.
"""
from __future__ import annotations

import fcntl
import json
import subprocess
import sys
import time
import unittest
from unittest import mock

import pr_owner_harness as h
import strict_main

HEAD_A, HEAD_B, HEAD_C = "a" * 40, "b" * 40, "c" * 40
PR_ID = "PR-OWNER-CLEANEXPO-RESTOREASSIST-2715"
MERGE_ID = "MAC-MERGE-READY-RESTOREASSIST-2715"
LINK = "https://example.test/review/1"
ON_PR = ("--repo", h.RA, "--pr", "2715")

# One process that waits at a barrier and then records a hold, for the two-writer cases.
AT_BARRIER = """
import os, sys, time
sys.path.insert(0, sys.argv[1])
import board_outbox
open(sys.argv[2], "w").close()
while not os.path.exists(sys.argv[3]):
    time.sleep(0.005)
ok, msg = board_outbox.hold("CleanExpo/RestoreAssist", 2715, "a" * 40, "review", sys.argv[4], "captain")
print(ok, msg)
"""
# A hold recorded as the board host would: its own name, no BOARD_SSH_HOST.
AS_BOARD_HOST = """
import socket, sys
sys.path.insert(0, sys.argv[1])
socket.gethostname = lambda: "Phills-Mac-mini.local"
import board_outbox
ok, msg = board_outbox.hold("CleanExpo/RestoreAssist", 2715, "a" * 40, "review", "https://example.test/l", "captain")
print(ok, msg)
sys.exit(0 if ok else 1)
"""


def ready_card(head, note="READY FOR PHILL'S MERGE", do_first=False, **extra):
    return dict({"id": MERGE_ID, "title": "merge me", "status": "todo", "note": note, "result": note,
                 "needs_phill": True, "head": head, "pr_card": PR_ID, "do_first": do_first,
                 "withdrawn_by": None, "url": "https://github.com/CleanExpo/RestoreAssist/pull/2715"}, **extra)


def close_card():
    return {"id": MERGE_ID, "title": "merge me", "status": "done", "note": "closed", "result": "closed",
            "url": "https://github.com/CleanExpo/RestoreAssist/pull/2715"}


class Case(unittest.TestCase):
    def sandbox(self):
        return h.Sandbox(self)

    def cli(self, sb, *args, ok=True):
        r = sb.py("board_outbox.py", *args)
        self.assertEqual(r.returncode == 0, ok, "board_outbox.py %s\n%s%s" % (" ".join(args), r.stdout, r.stderr))
        return r

    def hold(self, sb, head=HEAD_A, link=LINK, kind="review", ok=True):
        return self.cli(sb, "hold", *ON_PR, "--head", head, "--kind", kind, "--link", link, "--by", "captain", ok=ok)

    def clear(self, sb, hold_id, passed, ok=True):
        return self.cli(sb, "clear-hold", *ON_PR, "--hold-id", hold_id, "--passed-head", passed,
                        "--link", "https://example.test/pass", ok=ok)

    def holds(self, sb):
        return sb.rows().get(PR_ID, {}).get("holds", [])


class BoardHostName(Case):
    """The Mini's gethostname() is Phills-Mac-mini.local: only that name, with or without the
    suffix, writes the board beside it. An explicit BOARD_SSH_HOST always means ssh."""

    def write_as(self, hostname, **env):
        sb = self.sandbox()
        ob = sb.load(self, "board_outbox")
        if env.get("BOARD_SSH_HOST", "") is None:
            del h.os.environ["BOARD_SSH_HOST"]
        with mock.patch("socket.gethostname", return_value=hostname):
            held, msg = ob.send_ok({"id": "MAC-TEST-1", "title": "t", "status": "todo", "note": "n"})
        self.assertTrue(held, msg)
        self.assertIn("MAC-TEST-1", sb.rows(), msg)
        return sb.log("ssh.log")

    def test_with_the_local_suffix_the_board_is_written_here(self):
        self.assertEqual(self.write_as("Phills-Mac-mini.local", BOARD_SSH_HOST=None), [])

    def test_without_the_suffix_the_board_is_written_here(self):
        self.assertEqual(self.write_as("Phills-Mac-mini", BOARD_SSH_HOST=None), [])

    def test_another_host_goes_over_ssh(self):
        for name in ("Phills-MacBook-Pro.local", "Phills-Mac-mini-2.local", "runner.local"):
            with self.subTest(name):
                self.assertTrue(self.write_as(name, BOARD_SSH_HOST=None))

    def test_an_explicit_ssh_host_wins_even_on_the_board_host(self):
        # The older suites set BOARD_SSH_HOST and fake ssh; on the Mini they must stay there.
        self.assertTrue(self.write_as("Phills-Mac-mini.local"))


class HoldCommands(Case):
    def test_a_hold_makes_the_pr_card_and_two_holds_are_both_kept(self):
        sb = self.sandbox()
        self.hold(sb)
        self.hold(sb)  # the same hold again changes nothing
        self.hold(sb, link="https://example.test/review/2", kind="ruling")
        row = sb.rows()[PR_ID]
        self.assertEqual((row["schema"], row["status"], row["founder_step"], row["claimed_by"]),
                         (1, "todo", None, None))
        self.assertEqual([(x["kind"], x["head"], x["passed_head"]) for x in row["holds"]],
                         [("review", HEAD_A, None), ("ruling", HEAD_A, None)])

    def test_a_report_file_names_the_hold(self):
        sb = self.sandbox()
        (sb.root / "report.md").write_text("FAIL: the same report")
        for link in (LINK, "https://example.test/moved"):
            self.cli(sb, "hold", *ON_PR, "--head", HEAD_A, "--kind", "review", "--link", link, "--by", "captain",
                     "--report", str(sb.root / "report.md"))
        self.assertEqual(len(self.holds(sb)), 1)

    def test_a_review_hold_is_not_cleared_by_the_head_it_failed(self):
        sb = self.sandbox()
        self.hold(sb)
        hold_id = self.holds(sb)[0]["hold_id"]
        r = self.clear(sb, hold_id, HEAD_A, ok=False)
        self.assertIn("not cleared by the head it failed", r.stderr)
        self.assertIsNone(self.holds(sb)[0]["passed_head"])
        self.clear(sb, hold_id, HEAD_B)
        self.assertEqual(self.holds(sb)[0]["passed_head"], HEAD_B)

    def test_a_clear_that_does_not_reach_the_board_is_never_queued(self):
        sb = self.sandbox()
        self.hold(sb)
        hold_id = self.holds(sb)[0]["hold_id"]
        sb.flag("ssh.down")
        r = self.clear(sb, hold_id, HEAD_B, ok=False)
        self.assertIn("nothing was queued", r.stderr)
        sb.flag("ssh.down", False)
        self.cli(sb, "flush")
        self.assertIsNone(self.holds(sb)[0]["passed_head"])
        self.clear(sb, "feedfeedfeedfeed", HEAD_B, ok=False)

    def test_a_hold_withdraws_the_standing_merge_card_and_reopens_a_closed_pr_card(self):
        sb = self.sandbox()
        sb.seed(h.merge_row(), dict(h.pr_card(), status="superseded"))
        self.hold(sb)
        merge, row = sb.rows()[MERGE_ID], sb.rows()[PR_ID]
        self.assertEqual((merge["status"], merge["needs_phill"]), ("superseded", False))
        self.assertEqual(merge["withdrawn_by"], row["holds"][0]["hold_id"])
        self.assertEqual(row["status"], "todo")

    def test_an_unreadable_pr_card_is_not_written_over(self):
        sb = self.sandbox()
        sb.seed({"id": PR_ID, "title": "p", "status": "todo", "schema": 1, "holds": "none", "founder_step": None})
        before = sb.board.read_bytes()
        r = self.hold(sb, ok=False)
        self.assertIn("unreadable", r.stderr)
        self.assertEqual(sb.board.read_bytes(), before)

    def test_a_step_is_recorded_replaced_and_cleared(self):
        sb = self.sandbox()
        self.cli(sb, "step", *ON_PR, "--text", "x" * 201, "--by", "captain", ok=False)
        self.cli(sb, "step", *ON_PR, "--text", "Add the setting", "--by", "captain")
        self.assertEqual(sb.rows()[PR_ID]["founder_step"]["text"], "Add the setting")
        self.cli(sb, "clear-step", *ON_PR)
        self.assertIsNotNone(sb.rows()[PR_ID]["founder_step"]["cleared_at"])
        self.cli(sb, "clear-step", *ON_PR, ok=False)

    def test_a_late_replay_of_a_step_does_not_undo_a_newer_one(self):
        sb = self.sandbox()
        sb.flag("ssh.down")
        self.cli(sb, "step", *ON_PR, "--text", "the old step", "--by", "captain", ok=False)
        sb.flag("ssh.down", False)
        other = sb.root / "other-machine"
        r = sb.py("board_outbox.py", "step", *ON_PR, "--text", "the new step", "--by", "captain",
                  PR_OWNER_STATE=str(other))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.cli(sb, "replay")
        self.assertEqual(sb.rows()[PR_ID]["founder_step"]["text"], "the new step")


class FailedHoldReplayed(Case):
    """A review fails while the board is away. Without a replay the pull request's earlier
    receipt still passes and the next cycle offers it for merge."""

    def scenario(self, sb):
        sb.flag("ssh.down")
        r = self.hold(sb, ok=False)
        self.assertIn("queued here and replayed", r.stderr)
        self.assertNotIn(PR_ID, sb.rows())
        sb.flag("ssh.down", False)
        r = sb.py("board_outbox.py", "replay")
        self.assertEqual([x["head"] for x in self.holds(sb)], [HEAD_A],
                         "the queued hold did not reach the board: " + r.stdout + r.stderr)

    def test_the_queued_hold_reaches_the_board_on_the_next_run(self):
        self.scenario(self.sandbox())

    def test_a_ready_card_sends_the_queued_hold_first_and_is_refused(self):
        sb = self.sandbox()
        sb.flag("ssh.down")
        self.hold(sb, ok=False)
        sb.flag("ssh.down", False)
        ob = sb.load(self, "board_outbox")
        held, msg = ob.send_ok(ready_card(HEAD_A))
        self.assertFalse(held, msg)
        self.assertIn("uncleared hold", msg)
        self.assertEqual(len(self.holds(sb)), 1)
        self.assertNotIn(MERGE_ID, sb.rows())

    def test_a_hold_the_board_will_not_take_blocks_that_ready_card(self):
        sb = self.sandbox()
        sb.flag("ssh.down")
        self.hold(sb, ok=False)
        sb.flag("ssh.down", False)
        sb.seed({"id": PR_ID, "title": "p", "status": "todo", "schema": 9})
        ob = sb.load(self, "board_outbox")
        held, msg = ob.send_ok(ready_card(HEAD_B))
        self.assertFalse(held, msg)
        self.assertIn("has not reached the board", msg)

    def test_a_corrupt_hold_queue_is_not_read_as_empty(self):
        sb = self.sandbox()
        sb.state.mkdir(parents=True, exist_ok=True)
        (sb.state / "board-holds-outbox.json").write_text('[{"op": "hold", "pr_')
        ob = sb.load(self, "board_outbox")
        held, msg = ob.send_ok(ready_card(HEAD_A))
        self.assertFalse(held, msg)
        self.assertNotIn(MERGE_ID, sb.rows())
        self.cli(sb, "replay", ok=False)
        self.assertTrue((sb.state / "board-holds-outbox.json").read_text().startswith('[{"op"'))


class NextCycle(Case):
    """The wiring: the shepherd itself replays the queued hold before it reads the board."""

    def scenario(self, sb):
        sb.seed()
        sb.flag("ssh.down")
        self.hold(sb, ok=False)
        sb.flag("ssh.down", False)
        sb.prs(h.ready())  # signed: without the hold it would be offered for merge
        r = sb.shepherd()
        self.assertIn("REVIEW HELD", r.stdout, r.stderr)
        self.assertNotIn("READY FOR PHILL", r.stdout)
        self.assertEqual([x["head"] for x in self.holds(sb)], [HEAD_A],
                         "the queued hold did not reach the board in the cycle\n" + r.stdout + r.stderr)

    def test_the_next_cycle_sends_the_queued_hold_and_reads_the_pr_as_held(self):
        self.scenario(self.sandbox())

    def test_a_hold_that_still_cannot_be_sent_holds_the_pr_all_the_same(self):
        sb = self.sandbox()
        sb.seed()
        sb.flag("ssh.down")
        self.hold(sb, ok=False)
        sb.prs(h.ready())
        r = sb.shepherd()
        self.assertIn("REVIEW HELD", r.stdout, r.stderr)
        self.assertNotIn("READY FOR PHILL", r.stdout)

    def test_a_merged_pull_request_has_its_cards_closed_and_its_holds_kept(self):
        sb = self.sandbox()
        sb.seed(h.pr_card(h.hold()), h.merge_row())
        sb.prs(h.ready(state="MERGED", unlisted=True))
        r = sb.shepherd()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = sb.rows()
        self.assertIn(rows[PR_ID]["status"], ("done", "superseded"), r.stdout + r.stderr)
        self.assertIn("https://github.com/CleanExpo/RestoreAssist/pull/2715", rows[PR_ID]["note"])
        self.assertEqual(len(rows[PR_ID]["holds"]), 1)
        self.assertEqual(rows[h.MERGE_ID]["status"], "superseded")

    def test_a_pull_request_card_is_not_closed_when_github_says_it_is_still_open(self):
        sb = self.sandbox()
        sb.seed(h.pr_card(h.hold()))
        sb.prs(h.ready(unlisted=True))
        r = sb.shepherd()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(sb.rows()[PR_ID]["status"], "todo")


class CycleReplayMutantGoesRed(Case):
    def test_a_cycle_that_never_replays_leaves_the_hold_off_the_board(self):
        sb = self.sandbox()
        sb.edit("pr_shepherd.py", "            board_outbox.replay_holds()\n", "            pass\n")
        with self.assertRaisesRegex(AssertionError, "did not reach the board in the cycle"):
            NextCycle.scenario(self, sb)


class ReplayMutantGoesRed(Case):
    def test_without_the_replay_the_scenario_fails(self):
        sb = self.sandbox()
        sb.edit("board_outbox.py", "    ops = pending_ops()\n    kept = []\n",
                "    ops = pending_ops()\n    return ops\n    kept = []\n")
        with self.assertRaisesRegex(AssertionError, "did not reach the board"):
            FailedHoldReplayed.scenario(self, sb)


class ReadyCards(Case):
    def held_pr(self, sb):
        self.hold(sb)
        return self.holds(sb)[0]["hold_id"]

    def refused_for_a_new_head(self, sb):
        self.held_pr(sb)
        ob = sb.load(self, "board_outbox")
        held, msg = ob.send_ok(ready_card(HEAD_B))
        self.assertFalse(held, "a ready card for a new head was taken over an uncleared hold: " + msg)
        self.assertNotIn(MERGE_ID, sb.rows())

    def test_any_uncleared_hold_refuses_a_ready_card_for_any_head(self):
        self.refused_for_a_new_head(self.sandbox())

    def test_mutant_without_the_hold_check_goes_red(self):
        sb = self.sandbox()
        sb.edit("board_outbox.py", 'if open_holds(pr_row, card.get("head")):', "if False:")
        with self.assertRaisesRegex(AssertionError, "taken over an uncleared hold"):
            self.refused_for_a_new_head(sb)

    def test_a_cleared_hold_closes_only_the_head_it_passed_on(self):
        sb = self.sandbox()
        self.clear(sb, self.held_pr(sb), HEAD_B)
        ob = sb.load(self, "board_outbox")
        self.assertFalse(ob.send_ok(ready_card(HEAD_C))[0])
        held, msg = ob.send_ok(ready_card(HEAD_B))
        self.assertTrue(held, msg)
        self.assertEqual(sb.rows()[MERGE_ID]["head"], HEAD_B)

    def test_an_open_step_needs_a_card_that_puts_it_first(self):
        sb = self.sandbox()
        self.cli(sb, "step", *ON_PR, "--text", "Add the setting", "--by", "captain")
        ob = sb.load(self, "board_outbox")
        for card in (ready_card(HEAD_A), ready_card(HEAD_A, note="Add the setting"),
                     ready_card(HEAD_A, do_first=True, note="READY"),
                     ready_card(HEAD_A, do_first="yes", note="Add the setting")):
            held, msg = ob.send_ok(card)
            self.assertFalse(held, msg)
            self.assertIn("founder step", msg)
        held, msg = ob.send_ok(ready_card(HEAD_A, do_first=True, note="FIRST: Add the setting. Then merge."))
        self.assertTrue(held, msg)
        self.assertIs(sb.rows()[MERGE_ID]["do_first"], True)

    def test_a_merge_card_must_name_its_head_and_its_own_pr_card(self):
        sb = self.sandbox()
        ob = sb.load(self, "board_outbox")
        for card in (ready_card(None), ready_card(HEAD_A, pr_card=None),
                     ready_card(HEAD_A, pr_card="PR-OWNER-CLEANEXPO-RESTOREASSIST-9")):
            held, msg = ob.send_ok(card)
            self.assertFalse(held, msg)
            self.assertNotIn(MERGE_ID, sb.rows())

    def test_a_ready_card_is_never_queued(self):
        sb = self.sandbox()
        ob = sb.load(self, "board_outbox")
        sb.flag("ssh.down")
        held, msg = ob.send_ok(ready_card(HEAD_A))
        self.assertFalse(held, msg)
        self.assertEqual(ob.pending(), {})
        sb.flag("ssh.down", False)
        ob.flush()
        self.assertNotIn(MERGE_ID, sb.rows())

    def test_a_ready_card_left_in_an_old_outbox_is_discarded(self):
        sb = self.sandbox()
        ob = sb.load(self, "board_outbox")
        sb.state.mkdir(parents=True, exist_ok=True)
        (sb.state / "board-outbox.json").write_text(json.dumps({MERGE_ID: ready_card(HEAD_A)}))
        self.assertEqual(ob.flush(), 0)
        self.assertNotIn(MERGE_ID, sb.rows())

    def test_a_taken_ready_card_drops_a_queued_close_and_a_refused_one_keeps_it(self):
        sb = self.sandbox()
        ob = sb.load(self, "board_outbox")
        sb.flag("ssh.down")
        self.assertTrue(ob.send_ok(close_card())[0])
        sb.flag("ssh.down", False)
        held, msg = ob.send_ok(ready_card(HEAD_A))
        self.assertTrue(held, msg)
        self.assertEqual((ob.pending(), sb.rows()[MERGE_ID]["status"]), ({}, "todo"))
        sb.flag("ssh.down")
        self.assertTrue(ob.send_ok(close_card())[0])
        held, msg = ob.send_ok(ready_card(HEAD_B))
        self.assertFalse(held, msg)
        self.assertEqual(ob.pending()[MERGE_ID]["status"], "done")


class CardWritesStayInTheirFields(Case):
    def test_a_card_write_never_touches_holds_steps_or_claims(self):
        sb = self.sandbox()
        self.hold(sb)
        before = sb.rows()[PR_ID]
        ob = sb.load(self, "board_outbox")
        held, msg = ob.send_ok({"id": PR_ID, "title": "new title", "status": "todo", "note": "n", "holds": [],
                                "url": url_of(h.RA, 2715),
                                "founder_step": {"text": "x"}, "claimed_by": "someone", "schema": 2})
        self.assertTrue(held, msg)
        row = sb.rows()[PR_ID]
        self.assertEqual((row["holds"], row["founder_step"], row["claimed_by"], row["schema"], row["title"]),
                         (before["holds"], None, None, 1, "new title"))

    def test_a_new_row_is_unclaimed_and_a_card_write_never_makes_a_pr_card(self):
        sb = self.sandbox()
        ob = sb.load(self, "board_outbox")
        ob.send_ok({"id": "MAC-TEST-1", "title": "t", "status": "todo", "note": "n", "claimed_by": "someone",
                    "claimed_at": "now"})
        ob.send_ok({"id": PR_ID, "title": "t", "status": "todo", "note": "n"})
        row = sb.rows()["MAC-TEST-1"]
        self.assertEqual((row["claimed_by"], row["claimed_at"]), (None, None))
        self.assertNotIn(PR_ID, sb.rows())


class TwoWriters(Case):
    """Two machines (separate state folders) record a hold at the same moment."""

    def race(self, sb):
        (sb.root / "barrier.py").write_text(AT_BARRIER)
        go = sb.root / "go"
        if go.exists():
            go.unlink()
        sb.seed()
        procs, ready = [], []
        for n in (1, 2):
            flag = sb.root / ("ready%d" % n)
            if flag.exists():
                flag.unlink()
            ready.append(flag)
            procs.append(subprocess.Popen(
                [sys.executable, str(sb.root / "barrier.py"), str(sb.scripts), str(flag), str(go),
                 "https://example.test/writer/%d" % n],
                env=sb.env(PR_OWNER_STATE=str(sb.root / ("state%d" % n))), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True))
        deadline = time.time() + 60
        while not all(f.exists() for f in ready):
            self.assertLess(time.time(), deadline, "a writer never reached the barrier")
            time.sleep(0.01)
        go.write_text("")
        said = [p.communicate(timeout=120) for p in procs]
        return len(self.holds(sb)), said

    def test_two_processes_released_together_both_keep_their_holds(self):
        sb = self.sandbox()
        for _ in range(3):
            kept, said = self.race(sb)
            self.assertEqual(kept, 2, said)

    def test_mutant_that_reads_the_board_before_the_lock_goes_red_within_50_runs(self):
        sb = self.sandbox()
        sb.edit("board_outbox.py", 'jobs_lock.update_jobs(path, mutate, timeout=op["lock_wait"])\n',
                "import time\nwith open(path) as f:\n    early = json.load(f)\ntime.sleep(0.5)\n"
                "def stale(d):\n    mutate(early)\n    d.clear()\n    d.update(early)\n    return True\n"
                'jobs_lock.update_jobs(path, stale, timeout=op["lock_wait"])\n')
        for _ in range(50):
            if self.race(sb)[0] < 2:
                return
        self.fail("fifty races never lost a hold: this test cannot see a write made outside the lock")


class BothRoutesTakeTheBoardLock(Case):
    def waits_for_the_lock(self, sb, argv, env):
        with open(str(sb.board) + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            before = sb.board.read_bytes()
            p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(1.5)
            early, held = p.poll(), sb.board.read_bytes()
            fcntl.flock(lock, fcntl.LOCK_UN)
        said = p.communicate(timeout=60)
        self.assertIsNone(early, said)
        self.assertEqual(held, before)
        self.assertEqual(p.returncode, 0, said)
        self.assertEqual(len(self.holds(sb)), 1)

    def test_the_ssh_route_waits(self):
        sb = self.sandbox()
        self.waits_for_the_lock(sb, [sys.executable, str(sb.scripts / "board_outbox.py"), "hold", *ON_PR, "--head",
                                     HEAD_A, "--kind", "review", "--link", LINK, "--by", "captain"], sb.env())
        self.assertTrue(sb.log("ssh.log"))

    def test_the_local_route_waits(self):
        sb = self.sandbox()
        (sb.root / "host.py").write_text(AS_BOARD_HOST)
        self.waits_for_the_lock(sb, [sys.executable, str(sb.root / "host.py"), str(sb.scripts)],
                                sb.env(BOARD_SSH_HOST=None))
        self.assertEqual(sb.log("ssh.log"), [])


class Reading(Case):
    def test_a_read_returns_the_pr_cards_the_merge_cards_and_the_watcher_stamp(self):
        sb = self.sandbox()
        ob = sb.load(self, "board_outbox")
        first = ob.read()
        self.assertEqual((first["cards"], first["watch"], first["total"]), ({}, None, 1))
        self.hold(sb)
        (sb.ops / "pr-owner").mkdir()
        (sb.ops / "pr-owner/watch.json").write_text('{"at": "2026-12-04T00:00:00+00:00"}')
        data = ob.read()
        self.assertEqual(sorted(data["cards"]), [PR_ID])
        self.assertEqual(data["watch"]["at"], "2026-12-04T00:00:00+00:00")
        (sb.ops / "pr-owner/watch.json").write_text("{cut")
        self.assertIn("unreadable", ob.read()["watch"])

    def test_nothing_that_is_not_a_full_answer_counts_as_a_board(self):
        sb = self.sandbox()
        ob = sb.load(self, "board_outbox")
        sb.flag("ssh.empty")  # exit 0 and no output
        with self.assertRaises(ob.BoardUnreadable):
            ob.read()
        self.assertEqual(sb.py("board_outbox.py", "read").returncode, 2)
        sb.flag("ssh.empty", False)
        for body in ('{"schema": 1, "tot', '{"schema": 2, "complete": true, "total": 4, "cards": {}, "watch": null}',
                     '{"schema": 1, "complete": true, "total": 0, "cards": {}, "watch": null}', "[]",
                     '{"schema": 1, "total": 4, "cards": {}, "watch": null}'):  # no mark: not a full answer
            with self.subTest(body), mock.patch.object(
                    ob, "_run", return_value=subprocess.CompletedProcess([], 0, body, "")):
                with self.assertRaises(ob.BoardUnreadable):
                    ob.read()
        sb.board.write_text('{"jobs": []}')
        with self.assertRaises(ob.BoardUnreadable):
            ob.read()
        sb.board.unlink()
        with self.assertRaises(ob.BoardUnreadable):
            ob.read()


class Heartbeat(Case):
    def beat(self, sb, *args, ok=True):
        self.cli(sb, "beat", *args, ok=ok)
        return json.loads((sb.ops / "pr-owner/heartbeat.json").read_text())

    def test_failures_are_counted_and_the_last_good_end_is_kept(self):
        sb = self.sandbox()
        summary = sb.root / "summary.json"  # a clean run is exit 0 and a cycle that read everything
        summary.write_text(json.dumps({"complete": True, "repos_read": [], "repos_unknown": [],
                                       "repos_dropped": [], "unknown_prs": [], "lines": []}))
        clean = ("--exit", "0", "--summary", str(summary))
        good = self.beat(sb, *clean)
        self.assertEqual((good["consecutive_nonzero"], good["last_ok_at"], good["paused"]),
                         (0, good["ended_at"], False))
        for key in ("revision", "dirty", "host", "interpreter", "repos_read", "repos_unknown", "lines"):
            self.assertIn(key, good)
        self.beat(sb, "--exit", "1")
        bad = self.beat(sb, "--exit", "1")
        self.assertEqual((bad["consecutive_nonzero"], bad["last_ok_at"]), (2, good["ended_at"]))
        paused = self.beat(sb, "--exit", "0", "--paused")
        self.assertEqual((paused["consecutive_nonzero"], paused["last_ok_at"], paused["paused"]),
                         (2, good["ended_at"], True))
        self.assertEqual(self.beat(sb, *clean)["consecutive_nonzero"], 0)

    def test_nothing_unbelievable_in_the_old_heartbeat_is_carried_on(self):
        ahead = "2999-01-01T00:00:00+00:00"
        for old in ({"last_ok_at": ahead, "consecutive_nonzero": 0}, {"last_ok_at": "soon", "consecutive_nonzero": -7},
                    {"last_ok_at": 5, "consecutive_nonzero": True}, "[" * 100000):
            with self.subTest(str(old)[:60]):
                sb = self.sandbox()
                (sb.ops / "pr-owner").mkdir()
                (sb.ops / "pr-owner/heartbeat.json").write_text(old if isinstance(old, str) else json.dumps(old))
                new = self.beat(sb, "--exit", "1")
                self.assertEqual((new["last_ok_at"], new["consecutive_nonzero"]), (None, 1))

    def test_a_beat_the_board_did_not_take_is_not_queued(self):
        sb = self.sandbox()
        sb.flag("ssh.down")
        self.cli(sb, "beat", "--exit", "0", ok=False)
        self.assertEqual([p.name for p in sb.state.glob("*.json")], [])


# ---- two pull requests can share a card id: the stored url says whose a card is (UNI-3748 1b) ----

HYPHEN_OWNER, HYPHEN_NAME = "Ab-Cd/Ef", "Ab/Cd-Ef"  # both own PR-OWNER-AB-CD-EF-7
SHARED_ID = "PR-OWNER-AB-CD-EF-7"
OTHER = "Other/RestoreAssist"  # its merge card id is the one CleanExpo/RestoreAssist #2715 has
OTHER_PR_ID = "PR-OWNER-OTHER-RESTOREASSIST-2715"


def url_of(repo, number):
    return "https://github.com/%s/pull/%d" % (repo, number)


def theirs(*holds, step=None):
    """The owner card of HYPHEN_OWNER #7, standing under the id HYPHEN_NAME #7 also has."""
    return h.pr_card(*holds, step=step, card_id=SHARED_ID, url=url_of(HYPHEN_OWNER, 7))


def on(repo, number):
    return ("--repo", repo, "--pr", str(number))


def their_ready(repo, merge_id):
    return ready_card(HEAD_A, id=merge_id, pr_card=SHARED_ID, url=url_of(repo, 7))


def queued_urls(sb):
    p = sb.state / "board-holds-outbox.json"
    return sorted(o["url"] for o in json.loads(p.read_text())) if p.is_file() else []


def no_record_lands_on_their_card(case, sb):
    sb.seed(theirs(h.hold(), step="their step"))
    before = sb.rows()[SHARED_ID]
    said = ("--link", LINK)
    for args in (("hold", *on(HYPHEN_NAME, 7), "--head", HEAD_C, "--kind", "review", *said, "--by", "captain"),
                 ("step", *on(HYPHEN_NAME, 7), "--text", "not theirs", "--by", "captain"),
                 ("clear-hold", *on(HYPHEN_NAME, 7), "--hold-id", "h1", "--passed-head", HEAD_B, *said),
                 ("clear-step", *on(HYPHEN_NAME, 7))):
        r = sb.py("board_outbox.py", *args)
        case.assertEqual(sb.rows()[SHARED_ID], before, args[0] + " was written on another pull request's card")
        case.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        case.assertIn("belongs to " + url_of(HYPHEN_OWNER, 7), r.stdout + r.stderr)


def another_owners_merge_card_is_not_withdrawn(case, sb):
    sb.seed(h.merge_row())
    r = sb.py("board_outbox.py", "hold", *on(OTHER, 2715), "--head", HEAD_A, "--kind", "review",
              "--link", LINK, "--by", "captain")
    case.assertEqual(sb.rows()[MERGE_ID]["status"], "todo", "another owner's merge card was withdrawn")
    case.assertEqual((r.returncode, len(sb.rows()[OTHER_PR_ID]["holds"])), (0, 1), r.stdout + r.stderr)


def no_card_write_takes_over(case, sb):
    sb.seed(h.merge_row())
    before = sb.rows()[MERGE_ID]
    ob = sb.load(case, "board_outbox")
    held, msg = ob.send_ok(ready_card(HEAD_A, url=url_of(OTHER, 2715), pr_card=OTHER_PR_ID))
    case.assertEqual(sb.rows()[MERGE_ID], before, "a ready card was written over another owner's")
    case.assertFalse(held, msg)
    case.assertIn("belongs to " + url_of(h.RA, 2715), msg)
    ob.send_ok(dict(close_card(), url=url_of(OTHER, 2715)))
    case.assertEqual(sb.rows()[MERGE_ID], before, "another owner's merge card was closed")


def their_pr_card_refuses_a_ready_card(case, sb):
    sb.seed(theirs())
    ob = sb.load(case, "board_outbox")
    held, msg = ob.send_ok(their_ready(HYPHEN_NAME, "MAC-MERGE-READY-CD-EF-7"))
    case.assertNotIn("MAC-MERGE-READY-CD-EF-7", sb.rows(), "a ready card was passed on another's PR card")
    case.assertFalse(held, msg)
    case.assertIn("belongs to " + url_of(HYPHEN_OWNER, 7), msg)


def queued_cards_do_not_replace_each_other(case, sb):
    ob = sb.load(case, "board_outbox")
    sb.flag("ssh.down")
    ob.send_ok(close_card())
    ob.send_ok(dict(close_card(), url=url_of(OTHER, 2715)))
    ob.send_ok(dict(close_card(), note="closed again"))  # replaces its own queued copy only
    case.assertEqual(sorted((c["url"], c["note"]) for c in ob.pending().values()),
                     [(url_of(h.RA, 2715), "closed again"), (url_of(OTHER, 2715), "closed")],
                     "a queued card of one pull request replaced another's")


class CardIdentity(Case):
    def test_no_hold_step_or_clear_lands_on_another_pull_requests_card(self):
        no_record_lands_on_their_card(self, self.sandbox())

    def test_the_owner_of_the_card_writes_it_whatever_the_case_of_its_name(self):
        sb = self.sandbox()
        sb.seed(theirs())
        self.cli(sb, "step", *on(HYPHEN_OWNER.lower(), 7), "--text", "mine", "--by", "captain")
        self.assertEqual(sb.rows()[SHARED_ID]["founder_step"]["text"], "mine")

    def test_a_hold_does_not_withdraw_another_owners_merge_card(self):
        another_owners_merge_card_is_not_withdrawn(self, self.sandbox())

    def test_a_card_write_never_takes_over_another_pull_requests_card(self):
        no_card_write_takes_over(self, self.sandbox())

    def test_a_ready_card_is_refused_on_another_pull_requests_record(self):
        their_pr_card_refuses_a_ready_card(self, self.sandbox())

    def test_a_card_that_does_not_say_whose_it_is_writes_nothing(self):
        sb = self.sandbox()
        sb.seed(h.merge_row())
        before = sb.rows()[MERGE_ID]
        ob = sb.load(self, "board_outbox")
        nameless = {k: v for k, v in close_card().items() if k != "url"}
        for card in (nameless, dict(close_card(), url=url_of(h.RA, 9)), dict(close_card(), url="soon")):
            ob.send_ok(card)
            self.assertEqual(sb.rows()[MERGE_ID], before, "written by a card naming %r" % card.get("url"))

    def test_a_standing_card_that_names_no_pull_request_is_never_written_over(self):
        sb = self.sandbox()
        sb.seed({k: v for k, v in h.merge_row().items() if k != "url"})
        before = sb.rows()[MERGE_ID]
        sb.load(self, "board_outbox").send_ok(close_card())
        self.assertEqual(sb.rows()[MERGE_ID], before)

    def test_queued_cards_of_two_pull_requests_do_not_replace_each_other(self):
        queued_cards_do_not_replace_each_other(self, self.sandbox())

    def test_a_ready_card_does_not_drop_another_pull_requests_queued_close(self):
        sb = self.sandbox()
        sb.seed(h.merge_row(url=url_of(OTHER, 2715)))
        ob = sb.load(self, "board_outbox")
        sb.flag("ssh.down")
        ob.send_ok(close_card())  # CleanExpo's, which the board will refuse
        sb.flag("ssh.down", False)
        held, msg = ob.send_ok(ready_card(HEAD_A, url=url_of(OTHER, 2715), pr_card=OTHER_PR_ID))
        self.assertTrue(held, msg)
        self.assertEqual([c["url"] for c in ob.pending().values()], [url_of(h.RA, 2715)])

    def test_both_cards_survive_an_outbox_that_was_cut_off(self):
        sb = self.sandbox()
        sb.state.mkdir(parents=True, exist_ok=True)
        both = [close_card(), dict(close_card(), url=url_of(OTHER, 2715))]
        (sb.state / "board-outbox.json").write_text(json.dumps(both)[:-1])
        ob = sb.load(self, "board_outbox")
        self.assertEqual(sorted(c["url"] for c in ob.pending().values() if c["id"] == MERGE_ID),
                         [url_of(h.RA, 2715), url_of(OTHER, 2715)])

    def test_queued_steps_of_two_pull_requests_are_both_kept(self):
        sb = self.sandbox()
        sb.flag("ssh.down")
        for repo in (HYPHEN_OWNER, HYPHEN_NAME):
            self.cli(sb, "step", *on(repo, 7), "--text", "for " + repo, "--by", "captain", ok=False)
        self.assertEqual(queued_urls(sb), [url_of(HYPHEN_OWNER, 7), url_of(HYPHEN_NAME, 7)])

    def waiting_step_of_the_other(self, sb, step=None):
        """The board holds HYPHEN_OWNER's card; a step for HYPHEN_NAME could not land and waits."""
        sb.seed(theirs(step=step))
        sb.flag("ssh.down")
        self.cli(sb, "step", *on(HYPHEN_NAME, 7), "--text", "not theirs", "--by", "captain", ok=False)
        sb.flag("ssh.down", False)

    def test_a_clear_drops_only_its_own_pull_requests_queued_copy(self):
        sb = self.sandbox()
        self.waiting_step_of_the_other(sb, step="their step")
        self.cli(sb, "clear-step", *on(HYPHEN_OWNER, 7))
        self.assertEqual(queued_urls(sb), [url_of(HYPHEN_NAME, 7)])

    def test_another_pull_requests_waiting_step_does_not_block_a_ready_card(self):
        sb = self.sandbox()
        self.waiting_step_of_the_other(sb)
        held, msg = sb.load(self, "board_outbox").send_ok(their_ready(HYPHEN_OWNER, "MAC-MERGE-READY-EF-7"))
        self.assertTrue(held, msg)

    def test_a_queued_record_that_names_no_pull_request_is_not_read_as_nothing(self):
        sb = self.sandbox()
        sb.state.mkdir(parents=True, exist_ok=True)
        op = {k: v for k, v in queued_step(T2).items() if k != "url"}
        (sb.state / "board-holds-outbox.json").write_text(json.dumps([op]))
        ob = sb.load(self, "board_outbox")
        with self.assertRaises(ValueError):
            ob.pending_ops()


def a_clash_is_said_and_never_ready(case, sb, board, repo, number, owner):
    """`board` stands under an id of `repo` #`number` and is the card of `owner`'s pull request."""
    sb.seed(board)
    before = sb.rows()[board["id"]]
    sb.prs(h.ready(number), repo=repo)
    r = sb.shepherd(repo=repo)
    case.assertIn("REVIEW HELD", r.stdout, r.stdout + r.stderr)
    case.assertNotIn("RULING NEEDED", r.stdout)
    case.assertNotIn("READY FOR PHILL", r.stdout)
    whole = sb.wrapper(repos="%s:/nowhere" % repo)  # a whole cycle, which writes the view
    view = sb.view()
    case.assertNotIn("READY FOR PHILL", whole.stdout + sb.report())
    case.assertEqual(sb.rows()[board["id"]], before, "another pull request's card was written")
    case.assertEqual([j["id"] for j in sb.rows().values() if j.get("needs_phill") and j["id"] != board["id"]], [])
    cannot = view.split("## Cannot confirm", 1)
    case.assertEqual(len(cannot), 2, "the clash is not in the view:\n" + view + whole.stdout + whole.stderr)
    case.assertIn("belongs to " + owner, cannot[1])
    case.assertIn(url_of(repo, number), cannot[1])
    queue = sb.state / "board-outbox.json"
    case.assertNotIn(board["id"], queue.read_text() if queue.is_file() else "")


def pr_card_clash(case, sb):
    a_clash_is_said_and_never_ready(case, sb, theirs(h.hold("ruling")), HYPHEN_NAME, 7, url_of(HYPHEN_OWNER, 7))


class CardIdentityInTheCycle(Case):
    def test_another_owners_pr_card_is_said_and_its_holds_are_not_applied(self):
        pr_card_clash(self, self.sandbox())

    def test_another_owners_merge_card_is_said_and_never_written(self):
        a_clash_is_said_and_never_ready(self, self.sandbox(), h.merge_row(), OTHER, 2715, url_of(h.RA, 2715))

    def test_a_card_raised_here_before_the_clash_is_not_closed_over_theirs(self):
        for state in ("OPEN", "MERGED"):
            with self.subTest(state):
                sb = self.sandbox()
                sb.seed(h.merge_row())
                before = sb.rows()[MERGE_ID]
                sb.state.mkdir(parents=True, exist_ok=True)
                (sb.state / "Other__RestoreAssist-merge-cards.json").write_text(
                    json.dumps({"2715": {"head": HEAD_A, "kind": "ready"}}))
                sb.prs(h.red() if state == "OPEN" else h.ready(state="MERGED", unlisted=True), repo=OTHER)
                r = sb.shepherd(repo=OTHER)
                self.assertEqual(sb.rows()[MERGE_ID], before, r.stdout + r.stderr)
                self.assertIn("belongs to " + url_of(h.RA, 2715), r.stdout)

    def test_a_cycle_does_not_take_another_repositorys_card_for_its_own(self):
        sb = self.sandbox()
        sb.seed(theirs())
        sb.prs(h.ready(7, state="MERGED", unlisted=True), repo=HYPHEN_NAME)
        r = sb.shepherd(repo=HYPHEN_NAME)
        self.assertEqual(sb.rows()[SHARED_ID]["status"], "todo", "another repository's card was closed\n" + r.stdout)

    def test_nothing_is_started_under_a_card_that_is_anothers(self):
        for board, repo, number in ((theirs(), HYPHEN_NAME, 7), (h.merge_row(), OTHER, 2715)):
            with self.subTest(repo):
                sb = self.sandbox()
                sb.seed(board)
                ps = sb.load(self, "board_outbox", "pr_shepherd")[1]
                self.assertIn("not started", ps.still_clear(repo, number, HEAD_A) or "")


class CardIdentityMutantsGoRed(Case):
    def red(self, scenario, script, old, new, why):
        sb = self.sandbox()
        sb.edit(script, old, new)
        with self.assertRaisesRegex(AssertionError, why):
            scenario(self, sb)

    def test_a_card_taken_as_ones_own_by_its_id_alone(self):
        check = 'if stored is not None and stored == pr_named({"url": url}):'
        for scenario, why in ((no_record_lands_on_their_card, "written on another pull request's card"),
                              (another_owners_merge_card_is_not_withdrawn, "was withdrawn"),
                              (no_card_write_takes_over, "written over another owner's"),
                              (their_pr_card_refuses_a_ready_card, "passed on another's PR card")):
            self.red(scenario, "board_outbox.py", check, "if True:", why)

    def test_queued_cards_told_apart_by_their_id_alone(self):
        self.red(queued_cards_do_not_replace_each_other, "board_outbox.py",
                 "return pr_named(a) == pr_named(b)", "return True", "replaced another's")

    def test_a_clash_that_does_not_hold_the_pull_request(self):
        self.red(pr_card_clash, "pr_shepherd.py", 'if c.f.get("card_clash"):', "if False:", "REVIEW HELD")

    def test_a_clash_that_is_not_said_in_the_view(self):
        self.red(pr_card_clash, "pr_shepherd.py", 'for e in entries if e.get("clash")]',
                 'for e in entries if e.get("clash") and False]', "the clash is not in the view")


# ---- a queued step takes the place of the board's only when it is newer (UNI-3748 1b) -------------

T1, T2, T3 = ("2026-12-01T00:00:00+00:00", "2026-12-02T00:00:00+00:00", "2026-12-03T00:00:00+00:00")
# name: (board step recorded, board step cleared, queued step recorded, queued applies, queue kept)
ORDER = {
    "older than the board's step": (T2, None, T1, False, False),
    "older than the board's clear": (T1, T3, T2, False, False),
    "the same instant": (T1, None, T1, False, False),
    "newer than the board's step": (T1, None, T2, True, False),
    "newer than the board's clear": (T1, T2, T3, True, False),
    "newer, though its text sorts first": ("2026-12-04T10:00:00+10:00", None, "2026-12-04T05:00:00+00:00",
                                           True, False),
    "newer than a time written with a Z": ("2026-12-04T00:00:00Z", None, "2026-12-04T00:00:00.000001+00:00",
                                           True, False),
    "the board's time cannot be read, its step open": ("yesterday", None, T2, False, True),
    "the board's time cannot be read, its step cleared": ("yesterday", "later", T2, True, False),
}


def queued_step(recorded):
    return {"pr_card": PR_ID, "merge_card": MERGE_ID, "title": "t", "url": url_of(h.RA, 2715), "now": recorded,
            "op": "step", "link": "", "marker": "step",
            "step": {"text": "queued step", "recorded_by": "captain", "recorded_at": recorded, "cleared_at": None}}


def board_and_queue(sb, recorded, cleared, queued):
    card = h.pr_card()
    card["founder_step"] = {"text": "board step", "recorded_by": "captain", "recorded_at": recorded,
                            "cleared_at": cleared}
    sb.seed(card)
    sb.state.mkdir(parents=True, exist_ok=True)
    (sb.state / "board-holds-outbox.json").write_text(json.dumps([queued_step(queued)]))


def open_text(ob, row):
    step = ob.open_step(row)
    return step["text"] if step else None


def the_view_keeps_the_order(case, sb, name):
    recorded, cleared, queued, applies, _ = ORDER[name]
    board_and_queue(sb, recorded, cleared, queued)
    ob, ps = sb.load(case, "board_outbox", "pr_shepherd")
    cards = ps.read_board(replay=False)[0]
    expected = "queued step" if applies else None if cleared else "board step"
    case.assertEqual(open_text(ob, cards[PR_ID]), expected, name + ": the view shows the wrong step")


def the_replay_keeps_the_order(case, sb, name):
    recorded, cleared, queued, applies, kept = ORDER[name]
    board_and_queue(sb, recorded, cleared, queued)
    r = sb.py("board_outbox.py", "replay")
    step = sb.rows()[PR_ID]["founder_step"]
    case.assertEqual(step["text"], "queued step" if applies else "board step",
                     name + ": the replay left the wrong step\n" + r.stdout + r.stderr)
    case.assertEqual(bool(queued_urls(sb)), kept, name + ": the queue after the replay\n" + r.stdout + r.stderr)


class QueuedStepOrder(Case):
    def test_the_view_shows_a_queued_step_only_when_it_is_newer(self):
        for name in ORDER:
            with self.subTest(name):
                the_view_keeps_the_order(self, self.sandbox(), name)

    def test_the_replay_writes_a_queued_step_only_when_it_is_newer(self):
        for name in ORDER:
            with self.subTest(name):
                the_replay_keeps_the_order(self, self.sandbox(), name)

    def test_a_dry_cycle_does_not_bring_back_a_cleared_step(self):
        sb = self.sandbox()
        board_and_queue(sb, T1, T3, T2)
        sb.prs(h.ready())
        r = sb.shepherd("/nowhere", "--dry-run")
        self.assertNotIn("DO FIRST", r.stdout, r.stderr)
        self.assertIn("READY", r.stdout, r.stderr)


class QueuedStepMutantGoesRed(Case):
    def test_every_queued_step_taken_as_the_newer(self):
        for scenario in (the_view_keeps_the_order, the_replay_keeps_the_order):
            sb = self.sandbox()
            sb.edit("board_outbox.py", "return at > max(times)", "return True")
            with self.assertRaisesRegex(AssertionError, "older than the board's clear"):
                scenario(self, sb, "older than the board's clear")


if __name__ == "__main__":
    strict_main.main()
