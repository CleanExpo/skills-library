"""The shepherd must turn every failure it can see into an owned, recoverable task.

UNI-3575 (25-26/11/2026): from 22 Nov a half-merged bot_receipt.py crashed every shepherd
run for four days while launchd recorded exit 0, because pr_shepherd_all.sh swallowed the
Python exit into a report file. At the same time 16 green PRs that were not Dependabot's
sat without a receipt: the shepherd printed "needs independent review + receipt" every 30
minutes into a file nobody reads, and raised nothing. And the board cards it did raise go
to the Mini over ssh, best effort, so while the Mini was offline they were simply lost.

Each test below fails on the code before this change:
  * wrapper  - a crash or a non-zero repo run exits 1 and leaves FAILED.json plus a card;
  * card     - a green non-bot PR without a receipt gets exactly one owned card per head,
               closed when the receipt appears or the PR leaves the open list;
  * outbox   - an unreachable board queues the card locally and the next run replays it.
"""
from __future__ import annotations

import contextlib
import errno
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
WRAPPER = SCRIPTS / "pr_shepherd_all.sh"
sys.path.insert(0, str(ROOT.parents[1] / "hooks" / "lib"))
import file_mode  # noqa: E402  what a chmod reads back as on this OS
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_layout  # noqa: E402  copies scripts with hooks/lib beside them


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(SCRIPTS))
    return mod


class HomeCase(unittest.TestCase):
    """Every test gets its own HOME so no state file of the real machine is read or written."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="shepherd-home-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.state = self.home / ".local/state/pr-shepherd"


# ------------------------------------------------------------------ outbox

class OutboxTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.ob = load("board_outbox")

    def card(self, n=1, status="todo"):
        return {"id": f"MAC-TEST-{n}", "title": f"t{n}", "status": status, "note": "n", "result": "n"}

    def test_outbox_unreachable_board_queues_card(self):
        with mock.patch.object(self.ob, "_push", side_effect=self.ob.BoardDown("board unreachable")):
            msg = self.ob.send_ok(self.card())[1]
        self.assertIn("queued", msg)
        self.assertEqual(list(self.ob.pending()), ["MAC-TEST-1"])

    def test_outbox_next_send_replays_queue_first_and_empties_it(self):
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.ob.send_ok(self.card(1))
        sent = []
        with mock.patch.object(self.ob, "_push", side_effect=lambda c: (sent.append(c["id"]) or (True, "ok"))):
            self.ob.send_ok(self.card(2))
        self.assertEqual(sent, ["MAC-TEST-1", "MAC-TEST-2"])
        self.assertEqual(self.ob.pending(), {})

    def test_outbox_same_card_queued_twice_is_sent_once_with_latest_status(self):
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.ob.send_ok(self.card(1, "todo"))
            self.ob.send_ok(self.card(1, "done"))
        sent = []
        with mock.patch.object(self.ob, "_push", side_effect=lambda c: (sent.append((c["id"], c["status"])) or (True, "ok"))):
            self.ob.flush()
        self.assertEqual(sent, [("MAC-TEST-1", "done")])

    def test_outbox_partial_replay_keeps_what_failed(self):
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.ob.send_ok(self.card(1))
            self.ob.send_ok(self.card(2))
        with mock.patch.object(self.ob, "_push", side_effect=lambda c: (c["id"] == "MAC-TEST-1", "x")):
            self.ob.flush()
        self.assertEqual(list(self.ob.pending()), ["MAC-TEST-2"])

    def test_outbox_offline_board_costs_one_push_not_one_per_queued_card(self):
        down = self.ob.BoardDown("board unreachable")
        with mock.patch.object(self.ob, "_push", side_effect=down):
            for n in range(1, 4):
                self.ob.send_ok(self.card(n))
        calls = []

        def push(c):
            calls.append(c["id"])
            raise down

        with mock.patch.object(self.ob, "_push", side_effect=push):
            self.ob.send_ok(self.card(9))
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(self.ob.pending()), ["MAC-TEST-1", "MAC-TEST-2", "MAC-TEST-3", "MAC-TEST-9"])

    def test_outbox_write_failure_reports_not_held(self):
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")), \
                mock.patch.object(self.ob, "_write", side_effect=PermissionError("ro")):
            held, msg = self.ob.send_ok(self.card())
        self.assertFalse(held)
        self.assertIn("NOT queued", msg)

    def test_outbox_offers_no_send_that_hides_held(self):
        # Design fix after two review rounds found the same kind (card recorded as raised
        # while held was ignored): the only way to send returns held, so no caller can drop it.
        self.assertFalse(hasattr(self.ob, "send"))

    def test_outbox_cli_exits_nonzero_when_card_not_held(self):
        argv = ["board_outbox.py", "card", "--id", "MAC-T", "--title", "t", "--status", "todo", "--note", "n"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(self.ob, "_push", return_value=(False, "down")), \
                mock.patch.object(self.ob, "_write", side_effect=PermissionError("ro")):
            self.assertNotEqual(self.ob.main(), 0)

    def test_outbox_wrong_shape_file_is_kept_aside_not_discarded(self):
        # Review of fec9aaae (P1, ruled P2 by Phill 26/11/2026): valid JSON whose root is
        # not an object was read as empty and then overwritten, losing its cards silently.
        p = self.ob.outbox_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        for n in (1, 2):  # twice, so a second bad file cannot overwrite the first one set aside
            p.write_text(json.dumps([{"id": f"MAC-OLD-{n}"}]))
            with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
                held, _ = self.ob.send_ok(self.card(9))
            self.assertTrue(held)
            p.unlink()
        aside = sorted(x.read_text() for x in p.parent.glob("board-outbox.corrupt*.json"))
        self.assertEqual(len(aside), 2)
        self.assertIn("MAC-OLD-1", aside[0])
        self.assertIn("MAC-OLD-2", aside[1])

    # ---- set-aside recovery (UNI-3575 bounded repair, K2 continued)

    def aside_files(self):
        return sorted(self.ob.outbox_path().parent.glob("board-outbox.corrupt*.json"))

    def test_outbox_set_aside_salvages_valid_cards_and_keeps_original_bytes(self):
        p = self.ob.outbox_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps([self.card(1), {"id": "MAC-BAD"}, "junk", self.card(2)])
        p.write_text(raw)
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            held, _ = self.ob.send_ok(self.card(9))
        self.assertTrue(held)
        queued = self.ob.pending()
        self.assertIn("MAC-TEST-1", queued)
        self.assertIn("MAC-TEST-2", queued)
        self.assertNotIn("MAC-BAD", queued)
        self.assertEqual([a.read_text() for a in self.aside_files()], [raw])

    def test_outbox_set_aside_raises_one_todo_card_naming_file_and_counts(self):
        p = self.ob.outbox_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps([self.card(1), {"id": "MAC-BAD"}, "junk"]))
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.ob.send_ok(self.card(9))
        alerts = [c for k, c in self.ob.pending().items() if k.startswith("MAC-OUTBOX-SET-ASIDE")]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["status"], "todo")
        text = alerts[0]["title"] + " " + alerts[0]["note"]
        self.assertIn(self.aside_files()[0].name, text)
        self.assertIn("salvaged 1", text)
        self.assertIn("lost 2", text)

    def test_outbox_set_aside_salvages_cards_from_truncated_file(self):
        p = self.ob.outbox_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        whole = json.dumps({"MAC-TEST-1": self.card(1), "MAC-TEST-2": self.card(2)}, indent=1)
        p.write_text(whole[:whole.index('"MAC-TEST-2"') + 40])  # cut inside the second card
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.ob.send_ok(self.card(9))
        queued = self.ob.pending()
        self.assertIn("MAC-TEST-1", queued)
        self.assertNotIn("MAC-TEST-2", queued)
        self.assertTrue(any(k.startswith("MAC-OUTBOX-SET-ASIDE") for k in queued))

    def test_outbox_salvaged_cards_and_alert_reach_board_exactly_once(self):
        p = self.ob.outbox_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps([self.card(1), self.card(1), self.card(2)]))  # duplicate key
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.ob.send_ok(self.card(9))
        sent = []
        with mock.patch.object(self.ob, "_push", side_effect=lambda c: (sent.append(c["id"]) or (True, "ok"))):
            self.assertEqual(self.ob.flush(), 0)
            self.assertEqual(self.ob.flush(), 0)  # a second replay sends nothing
        self.assertEqual(sorted(i for i in sent if not i.startswith("MAC-OUTBOX-SET-ASIDE")),
                         ["MAC-TEST-1", "MAC-TEST-2", "MAC-TEST-9"])
        self.assertEqual(len([i for i in sent if i.startswith("MAC-OUTBOX-SET-ASIDE")]), 1)

    # ---- one writer, recoverable set-aside (UNI-3575 design repair, K2 third time)
    # Kind: a state write that can fail is not checked, so a failure reads as success.
    # Fault method: os.write / os.fsync / os.replace are replaced, in this process and a
    # temp HOME only, by a wrapper that raises OSError(ENOSPC) on the Nth call (macOS has
    # no /dev/full). The seam is the real syscall wrapper the one writer calls.

    def inject(self, fn, nth, target=None):
        real, calls = getattr(os, fn), {"n": 0, "fired": False}

        def inner(*a, **k):
            if target is None or str(a[-1]).endswith(target):
                calls["n"] += 1
                if calls["n"] == nth:
                    calls["fired"] = True
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            return real(*a, **k)
        patcher = mock.patch.object(os, fn, inner)
        return patcher, calls

    def garbled(self):
        p = self.ob.outbox_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps([self.card(1), "junk"])
        p.write_text(raw)
        return p, raw

    def replayed(self):
        sent = []
        with mock.patch.object(self.ob, "_push", side_effect=lambda c: (sent.append(c["id"]) or (True, "ok"))):
            self.assertEqual(self.ob.flush(), 0)
        return sent

    def test_outbox_set_aside_full_disk_when_writing_new_outbox_keeps_original_and_cards(self):
        # Review of e0e3613e, P1-a, reproduced as reported: a garbled outbox holding a real
        # card, ENOSPC on the write of the fresh outbox, then the fault clears.
        p, raw = self.garbled()
        patcher, calls = self.inject("replace", 1, target="board-outbox.json")
        with patcher, mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            held, msg = self.ob.send_ok(self.card(9))
        self.assertTrue(calls["fired"])
        self.assertFalse(held, msg)
        self.assertEqual(p.read_text(), raw)  # the original is still in place, unchanged
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.assertTrue(self.ob.send_ok(self.card(9))[0])
        sent = self.replayed()
        self.assertEqual(sorted(i for i in sent if not i.startswith("MAC-OUTBOX-SET-ASIDE")),
                         ["MAC-TEST-1", "MAC-TEST-9"])
        self.assertEqual(len([i for i in sent if i.startswith("MAC-OUTBOX-SET-ASIDE")]), 1)

    def test_outbox_set_aside_fault_at_every_step_keeps_original_and_replays_once(self):
        for fn, nth in (("write", 1), ("write", 2), ("fsync", 1), ("fsync", 2), ("replace", 1), ("replace", 2)):
            with self.subTest(fault=f"{fn}#{nth}"):
                shutil.rmtree(self.state, ignore_errors=True)
                p, raw = self.garbled()
                patcher, calls = self.inject(fn, nth)
                with patcher, mock.patch.object(self.ob, "_push", return_value=(False, "down")):
                    held, msg = self.ob.send_ok(self.card(9))
                self.assertTrue(calls["fired"], "the fault never reached the writer")
                self.assertFalse(held, msg)
                self.assertIn("NOT queued", msg)
                self.assertEqual(p.read_text(), raw)
                with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
                    self.assertTrue(self.ob.send_ok(self.card(9))[0])
                sent = self.replayed()
                self.assertEqual(sorted(i for i in sent if not i.startswith("MAC-OUTBOX-SET-ASIDE")),
                                 ["MAC-TEST-1", "MAC-TEST-9"])
                self.assertEqual(len([i for i in sent if i.startswith("MAC-OUTBOX-SET-ASIDE")]), 1)
                self.assertEqual([a.read_text() for a in self.aside_files()], [raw])  # no stray copies

    def test_outbox_write_goes_through_the_one_checked_writer(self):
        with mock.patch.object(self.ob.state_write, "write_atomic") as w:
            self.ob._write({"MAC-TEST-1": self.card(1)})
        self.assertEqual(w.call_count, 1)
        self.assertEqual(Path(w.call_args[0][0]), self.ob.outbox_path())

    def test_outbox_plain_write_full_disk_reports_not_held_and_keeps_old_queue(self):
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.assertTrue(self.ob.send_ok(self.card(1))[0])
            before = self.ob.outbox_path().read_text()
            patcher, calls = self.inject("fsync", 1)
            with patcher:
                held, _ = self.ob.send_ok(self.card(2))
        self.assertTrue(calls["fired"])
        self.assertFalse(held)
        self.assertEqual(self.ob.outbox_path().read_text(), before)

    def test_outbox_file_is_private(self):
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.ob.send_ok(self.card())
        self.assertEqual(file_mode.of(self.ob.outbox_path()), file_mode.effective(0o600))

    def test_outbox_bot_receipt_cards_go_through_the_outbox(self):
        bot = load("bot_receipt")
        with mock.patch.object(bot.board_outbox, "_push", return_value=(False, "down")):
            held, msg = bot.board_card("CleanExpo/X", 7, "todo", "needs a person")
        self.assertTrue(held)
        self.assertIn("queued", msg)
        self.assertIn("MAC-BOT-RECEIPT-X-7", bot.board_outbox.pending())

    # ---- a finished card stays finished (UNI-3575 review of c926dd9a, P1)

    RID = "MAC-RECEIPT-RESTOREASSIST-2715"

    def rcard(self, status):
        return {"id": self.RID, "title": "receipt", "status": status, "note": "n", "result": "n"}

    def board(self):
        """A fake board that applies CARD_SCRIPT's rule: a todo for a done card reopens it."""
        state, log = {}, []
        def push(c):
            log.append((c["id"], c["status"]))
            state[c["id"]] = c["status"]
            return True, ""
        return state, log, push

    def queue_stale_todo(self):
        with mock.patch.object(self.ob, "_push", return_value=(False, "down")):
            self.assertTrue(self.ob.send_ok(self.rcard("todo"))[0])

    def test_outbox_failed_clear_after_board_took_done_never_reopens_card(self):
        # The reviewer's exact case: a queued todo, the board takes done, then clearing the
        # outbox fails with EIO on unlink. The next flush pushed the stale todo.
        self.queue_stale_todo()
        state, log, push = self.board()
        real_unlink = Path.unlink
        def bad_unlink(p, *a, **k):
            if p.name == "board-outbox.json":
                raise OSError(5, "Input/output error")
            return real_unlink(p, *a, **k)
        with mock.patch.object(self.ob, "_push", side_effect=push), \
                mock.patch.object(Path, "unlink", bad_unlink):
            held, _ = self.ob.send_ok(self.rcard("done"))
        self.assertTrue(held, "the board has done; the card is held")
        with mock.patch.object(self.ob, "_push", side_effect=push):
            self.ob.flush()
        self.assertEqual(state[self.RID], "done", log)
        self.assertNotIn((self.RID, "todo"), log[log.index((self.RID, "done")):], log)

    def test_outbox_crash_right_after_board_took_done_never_reopens_card(self):
        # Crash boundary: the process dies between the board push and the outbox clear.
        self.queue_stale_todo()
        state, log, push = self.board()
        def push_then_die(c):
            push(c)
            raise SystemExit("killed")
        with mock.patch.object(self.ob, "_push", side_effect=push_then_die):
            with self.assertRaises(SystemExit):
                self.ob.send_ok(self.rcard("done"))
        with mock.patch.object(self.ob, "_push", side_effect=push):
            self.ob.flush()
        self.assertEqual(state[self.RID], "done", log)

    def test_outbox_latest_status_is_durable_before_the_board_is_contacted(self):
        self.queue_stale_todo()
        seen = []
        def push(c):
            seen.append(json.loads(self.ob.outbox_path().read_text()).get(self.RID, {}).get("status"))
            return True, ""
        with mock.patch.object(self.ob, "_push", side_effect=push):
            self.ob.send_ok(self.rcard("done"))
        self.assertEqual(seen, ["done"])


# ------------------------------------------------------------------ cards for stranded PRs

def rollup(green=True, receipt=False):
    r = [{"name": "build", "conclusion": "SUCCESS" if green else "FAILURE"}]
    if receipt:
        r.append({"context": "nexus/release-receipt", "state": "SUCCESS"})
    return r


RECEIPT = "nexus/release-receipt"
PUBLISHER = 161467050  # the account the gate publishes receipts as
CODEX_PASS = "PASS reviewer=codex review=bffd795cb92f"
MERGE_CARD = "MAC-MERGE-READY-RESTOREASSIST-2715"
PR_URL = "https://github.com/CleanExpo/RestoreAssist/pull/2715"


def rule_module():
    """pr_merge_ready as the shepherd imports it (by name), so a patch here is the one it sees."""
    sys.path.insert(0, str(SCRIPTS))
    try:
        import pr_merge_ready
    finally:
        sys.path.remove(str(SCRIPTS))
    return pr_merge_ready


class ShepherdCase(HomeCase):
    """Runs pr_shepherd.main() against fake GitHub answers. The merge rule is NOT faked: the
    real pr_merge_ready reads the fake GitHub in rule_gh, so these tests fail if the shepherd
    and the rule ever disagree about what ready means."""

    def setUp(self):
        super().setUp()
        self.sh = load("pr_shepherd")
        self.rm = rule_module()
        self.cards, self.sent = [], []  # (id, status, note) per card; and every whole card
        self.deliver = True
        self.rows, self.rule, self.compare_fail, self.out = {}, {}, set(), ""
        self.pr_state = {}  # number -> what GitHub says about a PR the open list left out; "FAIL" = read fails
        self.lane_calls = []  # (number, head, lane, dry_run) per bot_receipt.attempt call
        self.lane_activity = []  # last_activity per call
        self.lane_authors = []  # pr_author per call
        self.lane_answer = ("skipped", "lane stub")
        for target, name, fake in ((self.sh.board_outbox, "send_ok", self.send_ok),
                                   (self.rm, "gh", self.rule_gh),
                                   (self.rm, "publisher_id", lambda: PUBLISHER),
                                   (self.sh.bot_receipt, "attempt", self.lane)):
            p = mock.patch.object(target, name, side_effect=fake)
            p.start()
            self.addCleanup(p.stop)

    def old_card(self, n=2715, head="a" * 40):
        """A receipt card the shepherd itself raised before UNI-3874, still on its list."""
        self.sh.STATE.mkdir(parents=True, exist_ok=True)
        (self.sh.STATE / "CleanExpo__RestoreAssist-receipt-cards.json").write_text(json.dumps({str(n): head}))

    def lane(self, repo, local, number, head, branch, title, dry_run=False, lane="bot", last_activity=None,
             pr_author=None):
        self.lane_calls.append((number, head, lane, dry_run))
        self.lane_activity.append(last_activity)
        self.lane_authors.append(pr_author)
        return self.lane_answer

    def send_ok(self, card):
        self.sent.append(dict(card))
        self.cards.append((card["id"], card["status"], card["note"]))
        return self.deliver, "board card updated" if self.deliver else "NOT queued"

    def rule_gh(self, args):
        """GitHub as pr_merge_ready reads it, answered from the PR rows the shepherd listed.
        self.rule[number] sets what the list row cannot say: codex (the receipt is a Codex PASS
        from the gate publisher), threads (open review threads), merge_state, github_head (the
        head GitHub has by the time the rule reads), fail (reads that fail first; True = every read)."""
        url = args[1]
        if "/contents/.github/pr-release-gate-founder-steps" in url:  # no founder-step declaration on this repository (the answer every repository but RestoreAssist gives)
            raise self.rm.ReadError("gh api repos/x/contents exit 1: gh: Not Found (HTTP 404)", status=404)
        if url == "graphql":
            n = int(args[-1].split("=", 1)[1])
            row, o = self.rows[n], self.rule.setdefault(n, {})
            if o.get("fail"):
                if o["fail"] is not True:
                    o["fail"] -= 1
                raise self.rm.ReadError("gh api graphql exit 1: HTTP 502")
            thread = {"isResolved": False, "path": "app/x.ts", "line": 7,
                      "comments": {"nodes": [{"author": {"login": "coderabbitai"}, "body": "Potential issue"}]}}
            return {"data": {"repository": {"pullRequest": {
                "state": "OPEN", "isDraft": row["isDraft"], "mergeStateStatus": o.get("merge_state", "CLEAN"),
                "headRefOid": o.get("github_head", row["headRefOid"]),
                "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [thread] * o.get("threads", 0)}}}}}
        if "/actions/runs" in url:
            return {"total_count": 0, "workflow_runs": []}
        sha = url.split("/commits/")[1].split("/")[0]
        found = [r for n, r in self.rows.items() if self.rule.get(n, {}).get("github_head", r["headRefOid"]) == sha]
        assert len(found) == 1, f"test PRs must not share a head: {sha[:8]} matches {len(found)}"
        row = found[0]
        codex = self.rule.get(row["number"], {}).get("codex")
        receipts = [{"context": RECEIPT, "state": "success", "description": CODEX_PASS if codex else None,
                     "creator": {"id": PUBLISHER if codex else 1, "login": "gate" if codex else "someone-else"}}
                    for c in row["statusCheckRollup"] if c.get("context") == RECEIPT]
        if "/statuses?" in url:
            return receipts
        if "/status?" in url:
            return {"state": "success" if receipts else "pending", "total_count": len(receipts),
                    "statuses": [{k: r[k] for k in ("context", "state", "description")} for r in receipts]}
        if "/check-runs?" in url:
            runs = [{"name": c["name"], "status": "completed" if c.get("conclusion") else "in_progress",
                     "conclusion": (c.get("conclusion") or "").lower() or None,
                     "app": {"slug": c.get("app", "github-actions")}}
                    for c in row["statusCheckRollup"] if c.get("name")]
            return {"total_count": len(runs), "check_runs": runs}
        raise AssertionError(args)

    def run_shepherd(self, prs, dry=False):
        self.rows = {p["number"]: p for p in prs}

        def gh_json(*args):
            if args[1].endswith("/commits/main"):
                return {"sha": "m" * 40}
            if "check-runs" in args[1]:
                return []
            if args[:2] == ("pr", "view"):
                state = self.pr_state.get(int(args[2]), "MERGED")
                if state == "FAIL":
                    raise RuntimeError("gh pr view failed: HTTP 502")
                return {"state": state}
            if args[0] == "pr":
                return prs
            if "/compare/" in args[1]:
                if any(head in args[1] for head in self.compare_fail):
                    raise RuntimeError("gh api repos/CleanExpo/RestoreAssist/compare failed: HTTP 502")
                return {"n": 0}
            raise AssertionError(args)
        argv = ["pr_shepherd.py", "--repo", "CleanExpo/RestoreAssist", "--local", str(self.home)] + (["--dry-run"] if dry else [])
        out = io.StringIO()
        try:
            with mock.patch.object(self.sh, "gh_json", side_effect=gh_json), \
                    mock.patch.object(self.sh, "worktree_with_receipt", return_value=None), \
                    mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(out):
                return self.sh.main()
        finally:
            self.out = out.getvalue()

    def pr(self, n=2715, head="a" * 40, draft=False, **kw):
        return {"number": n, "title": "Mesh fix", "author": {"login": "mesh-bot"}, "headRefName": "mesh/x",
                "headRefOid": head, "isDraft": draft, "statusCheckRollup": rollup(**kw)}

    def ready_pr(self, n=2715, head="a" * 40, draft=False, **rule):
        """A PR the merge rule passes: green, a Codex receipt from the gate publisher, no open
        threads, merge state CLEAN. `rule` then changes what GitHub tells the rule."""
        self.rule[n] = dict({"codex": True}, **rule)
        return self.pr(n=n, head=head, draft=draft, receipt=True)

    def need(self, n=2715):
        """What the report says this PR needs: the line after its '#<n> ' heading."""
        lines = self.out.splitlines()
        at = [i for i, l in enumerate(lines) if l.startswith(f"#{n} ")]
        self.assertEqual(len(at), 1, self.out)
        return lines[at[0] + 1].split("-> ", 1)[1]

    def merge_cards(self):
        return [c for c in self.sent if c["id"].startswith("MAC-MERGE-READY-")]

    def assert_not_called_ready(self):
        self.assertNotIn("MERGE-READY", self.out)
        self.assertNotIn("READY FOR PHILL'S MERGE", self.out)
        self.assertEqual([c for c in self.merge_cards() if c["status"] == "todo"], [], self.out)


class CardTest(ShepherdCase):
    """UNI-3874: a green non-bot PR with no receipt goes to bot_receipt's general lane, which
    runs the review. Before, the shepherd raised a card nobody picked up (#1487, 15 hours).
    Cards raised by that older rule are still closed when the receipt appears or the PR closes."""

    def test_green_non_bot_pr_without_receipt_goes_to_the_general_lane(self):
        self.assertEqual(self.run_shepherd([self.pr()]), 0)
        self.assertEqual(self.lane_calls, [(2715, "a" * 40, "general", False)])
        self.assertEqual(self.cards, [], "the shepherd raises no card of its own; the lane owns cards")
        self.assertIn("general receipt lane", self.need())
        self.assertIn("lane stub", self.out)

    def test_the_lane_gets_the_latest_check_start_on_the_head(self):
        # Sweep of bc15c607: commit time does not say when the builder last pushed or ran CI.
        pr = self.pr()
        pr["statusCheckRollup"] = [
            {"name": "build", "conclusion": "SUCCESS", "startedAt": "2026-12-10T20:33:33Z"},
            {"name": "lint", "conclusion": "SUCCESS", "startedAt": "2026-12-10T21:12:39Z"}]
        self.run_shepherd([pr])
        self.assertEqual(self.lane_activity, [1796937159.0])  # 2026-12-10T21:12:39Z, the later start

    def test_the_lane_gets_the_pr_author(self):
        # Verdict round on 4c700a0f: the shepherd read the author and did not pass it on.
        self.run_shepherd([dict(self.pr(), author={"login": "chatgpt-codex-connector"})])
        self.assertEqual(self.lane_authors, ["chatgpt-codex-connector"])

    def test_the_shepherd_loads_on_the_macbooks_python_39(self):
        # pr_shepherd_all.sh runs /usr/bin/python3 (3.9 on the MacBook) unless SHEPHERD_PYTHON
        # is set; a `float | None` annotation is a TypeError there without postponed annotations.
        src = (Path(self.sh.__file__)).read_text()
        self.assertIn("from __future__ import annotations", src)

    def test_no_checks_at_all_is_not_green(self):
        # Sweep of bc15c607: an empty check list read as green and started the costly lane.
        pr = self.pr()
        pr["statusCheckRollup"] = []
        self.run_shepherd([pr])
        self.assertEqual(self.lane_calls, [])
        self.assertIn("no GitHub check", self.need())

    def test_dependabot_pr_takes_the_bot_lane(self):
        bot_pr = dict(self.pr(), author={"login": "app/dependabot"})
        self.run_shepherd([bot_pr])
        self.assertEqual(self.lane_calls, [(2715, "a" * 40, "bot", False)])

    def test_green_prs_share_the_lanes_instead_of_queueing(self):
        # Receipt speed thread, 19/12/2026: the shepherd waited on each PR's lane run before it looked at the next,
        # so four green PRs took four runs end to end (Unite-Group #1513-#1518, 19/12/2026).
        def slow(*a, **k):
            self.lane(*a, **k)
            time.sleep(0.5)
            return ("published", f"lane ran for #{a[2]}")
        self.sh.bot_receipt.attempt.side_effect = slow
        prs = [self.pr(n=n, head=c * 40) for n, c in ((1513, "a"), (1514, "b"), (1515, "c"), (1518, "d"))]
        for lanes, most in (("4", 1.4), ("1", None)):
            self.lane_calls.clear()
            with mock.patch.dict(os.environ, {"BOT_RECEIPT_LANES": lanes}):
                t0 = time.monotonic()
                self.run_shepherd(prs)
                wall = time.monotonic() - t0
            self.assertEqual(sorted(c[0] for c in self.lane_calls), [1513, 1514, 1515, 1518])
            if most:
                self.assertLess(wall, most, f"4 lanes took {wall:.2f}s: the PRs still queued")
            else:
                self.assertGreaterEqual(wall, 2.0, "one lane must still mean one PR at a time")
            for n in (1513, 1514, 1515, 1518):  # each row carries its own PR's result, in order
                self.assertIn(f"#{n} ", self.out)
                self.assertIn(f"done: published: lane ran for #{n}", self.out.split(f"#{n} ", 1)[1].split("\n#", 1)[0])

    def test_a_lane_that_raises_is_a_failure_not_a_pass(self):
        def boom(*a, **k):
            raise RuntimeError("lane crashed")
        self.sh.bot_receipt.attempt.side_effect = boom
        self.run_shepherd([self.pr()])
        self.assertIn("failed: RuntimeError: lane crashed", self.out)

    def test_each_run_offers_the_current_head(self):
        self.run_shepherd([self.pr()])
        self.run_shepherd([self.pr(head="b" * 40)])
        self.assertEqual([c[1] for c in self.lane_calls], ["a" * 40, "b" * 40])

    def test_old_card_closed_when_receipt_appears(self):
        self.old_card()
        self.run_shepherd([self.pr(receipt=True)])
        self.assertEqual(self.cards[-1][:2], ("MAC-RECEIPT-RESTOREASSIST-2715", "done"))
        self.assertEqual(self.lane_calls, [])

    def test_old_card_closed_when_pr_leaves_open_list(self):
        self.old_card()
        self.run_shepherd([])
        self.assertEqual(self.cards[-1][:2], ("MAC-RECEIPT-RESTOREASSIST-2715", "done"))

    def test_old_card_undelivered_close_is_retried_next_run(self):
        self.old_card()
        self.deliver = False
        self.run_shepherd([])
        self.deliver = True
        self.run_shepherd([])
        self.assertEqual([c[1] for c in self.cards], ["done", "done"])

    def test_red_pr_never_reaches_the_lane_and_dry_run_is_passed_on(self):
        self.run_shepherd([self.pr(green=False)])
        self.assertEqual(self.lane_calls, [])
        self.run_shepherd([self.pr(n=1)], dry=True)
        self.assertEqual(self.lane_calls, [(1, "a" * 40, "general", True)])
        self.assertEqual(self.cards, [])


# ------------------------------------------------------------------ ready for Phill's merge, by one rule (UNI-3620)
# Measured 28/11/2026: the 09:00Z report called Unite-Group #1434 (a draft with four open
# threads) and Pi-Dev-Ops #1039 (two open threads) "MERGE-READY: founder merges" while
# pr_merge_ready.py printed PR_MERGE_NOT_READY for both, and called #1419 "WAITING" while the
# rule printed PR_MERGE_READY. The shepherd kept its own copy of the rule. It now asks the rule.

class MergeReadyRuleTest(ShepherdCase):
    def test_rule_draft_with_open_threads_is_never_called_ready(self):
        # Unite-Group #1434: green summary, receipt present, draft, four open threads.
        pr = self.ready_pr(draft=True, threads=4, merge_state="BLOCKED")
        self.assertEqual(self.run_shepherd([pr]), 0)
        self.assert_not_called_ready()
        self.assertTrue(self.need().startswith("NOT READY for merge"), self.out)
        self.assertIn("PR is a draft", self.need())
        self.assertIn("open thread app/x.ts:7", self.need())

    def test_rule_open_threads_alone_are_not_called_ready(self):
        # Pi-Dev-Ops #1039: not a draft, green summary, receipt present, two open threads.
        self.assertEqual(self.run_shepherd([self.ready_pr(threads=2, merge_state="BLOCKED")]), 0)
        self.assert_not_called_ready()
        self.assertTrue(self.need().startswith("NOT READY for merge"), self.out)

    def test_rule_receipt_that_is_not_a_codex_pass_is_not_called_ready(self):
        # A success status named nexus/release-receipt is all the old shepherd looked for.
        self.assertEqual(self.run_shepherd([self.pr(receipt=True)]), 0)
        self.assert_not_called_ready()
        self.assertIn("not a registered subscription review PASS", self.need())

    def test_rule_answer_wins_over_a_perfect_looking_check_summary(self):
        # The shepherd holds no copy of the rule: whatever the rule answers is what it reports.
        answer = ("not_ready", "a" * 40, ["blocker only the rule knows about"])
        with mock.patch.object(self.rm, "verdict", create=True, return_value=answer) as asked:
            self.assertEqual(self.run_shepherd([self.ready_pr()]), 0)
        asked.assert_called_once_with("CleanExpo/RestoreAssist", 2715, "a" * 40)
        self.assert_not_called_ready()
        self.assertIn("blocker only the rule knows about", self.need())

    def test_rule_ready_wins_over_the_shepherds_own_waiting_summary(self):
        # Unite-Group #1419: the Cursor app's check never finishes; the rule ignores it.
        pr = self.ready_pr(merge_state="UNSTABLE")
        pr["statusCheckRollup"].append({"name": "Cursor Security Agent: Security Reviewer",
                                        "status": "IN_PROGRESS", "app": "cursor"})
        self.assertEqual(self.run_shepherd([pr]), 0)
        self.assertTrue(self.need().startswith("READY FOR PHILL'S MERGE"), self.out)
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo"])

    def test_rule_failed_github_read_is_unknown_and_exit_2_never_ready(self):
        self.assertEqual(self.run_shepherd([self.ready_pr(fail=True)]), 2, self.out)
        self.assert_not_called_ready()
        self.assertTrue(self.need().startswith("UNKNOWN"), self.out)
        self.assertIn("HTTP 502", self.need())
        self.assertIn("SHEPHERD_READ_FAILED", self.out)

    def test_rule_wrong_shape_answer_is_unknown_never_ready(self):
        pr = self.ready_pr()
        with mock.patch.object(self.rm, "gh", side_effect=lambda args: {"data": {"repository": None}}):
            self.assertEqual(self.run_shepherd([pr]), 2, self.out)
        self.assert_not_called_ready()
        self.assertTrue(self.need().startswith("UNKNOWN"), self.out)

    def test_rule_failed_read_of_one_pr_still_reports_the_others(self):
        prs = [self.ready_pr(n=7, head="c" * 40, fail=True), self.ready_pr()]
        self.assertEqual(self.run_shepherd(prs), 2, self.out)
        self.assertTrue(self.need(7).startswith("UNKNOWN"), self.out)
        self.assertTrue(self.need(2715).startswith("READY FOR PHILL'S MERGE"), self.out)
        self.assertEqual([c["id"] for c in self.merge_cards()], [MERGE_CARD])

    def test_rule_failed_read_neither_closes_nor_re_raises_an_open_card(self):
        self.run_shepherd([self.ready_pr()])
        self.assertEqual(self.run_shepherd([self.ready_pr(fail=True)]), 2)
        self.assertEqual(self.run_shepherd([self.ready_pr()]), 0)
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo"])

    def test_rule_one_failed_read_is_read_again_before_calling_it_unknown(self):
        self.assertEqual(self.run_shepherd([self.ready_pr(fail=1)]), 0, self.out)
        self.assertTrue(self.need().startswith("READY FOR PHILL'S MERGE"), self.out)

    def test_rule_failed_behind_main_read_does_not_lose_the_report(self):
        """Measured 28/11/2026: one HTTP 502 on the compare call for one PR ended the run with
        a traceback, and no PR of that repo was reported at all, ready ones included."""
        prs = [self.pr(n=9, head="c" * 40, green=False), self.ready_pr()]
        self.compare_fail = {"c" * 40}
        self.assertEqual(self.run_shepherd(prs), 2, self.out)
        self.assertIn("RED on ['build']", self.need(9))
        self.assertIn("UNKNOWN", self.need(9))
        self.assertNotIn("0 behind", self.need(9))
        self.assertTrue(self.need(2715).startswith("READY FOR PHILL'S MERGE"), self.out)
        self.assertIn("SHEPHERD_READ_FAILED", self.out)

    def test_rule_ready_pr_is_reported_without_reading_how_far_behind_main_it_is(self):
        self.compare_fail = {"a" * 40}
        self.assertEqual(self.run_shepherd([self.ready_pr()]), 0, self.out)
        self.assertTrue(self.need().startswith("READY FOR PHILL'S MERGE"), self.out)

    def test_rule_head_that_moved_after_the_list_read_is_not_called_ready(self):
        self.assertEqual(self.run_shepherd([self.ready_pr(github_head="b" * 40)]), 0)
        self.assert_not_called_ready()
        self.assertIn("head is bbbbbbbb, expected aaaaaaaa", self.need())

    def test_rule_draft_that_passes_everything_else_is_reported_as_a_draft(self):
        self.assertEqual(self.run_shepherd([self.ready_pr(draft=True, merge_state="BLOCKED")]), 0)
        self.assertNotIn("MERGE-READY", self.out)
        self.assertNotIn("READY FOR PHILL'S MERGE", self.out)
        self.assertTrue(self.need().startswith("DRAFT, everything else passed"), self.out)

    def test_rule_draft_that_conflicts_with_main_is_not_ready(self):
        self.assertEqual(self.run_shepherd([self.ready_pr(draft=True, merge_state="DIRTY")]), 0)
        self.assert_not_called_ready()
        self.assertIn("mergeStateStatus DIRTY", self.need())


class MergeReadyCardTest(ShepherdCase):
    def test_merge_card_ready_pr_gets_one_card_for_phill_with_the_link(self):
        self.assertEqual(self.run_shepherd([self.ready_pr()]), 0)
        self.assertEqual(len(self.merge_cards()), 1, self.out)
        card = self.merge_cards()[0]
        self.assertEqual((card["id"], card["status"]), (MERGE_CARD, "todo"))
        self.assertIs(card["needs_phill"], True)  # the Mini's morning page lists it under Needs Phill
        self.assertIn("Phill", card["title"])
        self.assertIn("ready for you to merge", card["title"])
        self.assertIn(PR_URL, card["note"])
        self.assertIn("aaaaaaaaaaaa", card["note"])
        self.assertIn("press Merge", card["note"])
        self.assertEqual(card["note"], card["result"])

    def test_merge_card_same_head_on_later_runs_raises_no_second_card(self):
        for _ in range(3):
            self.run_shepherd([self.ready_pr()])
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo"])
        self.assertIn("merge card already raised for this head", self.out)

    def test_merge_card_closes_when_pr_is_merged_or_closed(self):
        self.run_shepherd([self.ready_pr()])
        self.run_shepherd([])
        self.assertEqual([(c["id"], c["status"]) for c in self.merge_cards()],
                         [(MERGE_CARD, "todo"), (MERGE_CARD, "done")])
        self.assertIs(self.merge_cards()[-1]["needs_phill"], False)
        self.run_shepherd([])
        self.assertEqual(len(self.merge_cards()), 2)

    def test_merge_card_is_kept_when_the_open_list_left_out_a_pr_that_is_still_open(self):
        # gh pr list is capped; a PR missing from it is not proof the PR is merged or closed
        self.run_shepherd([self.ready_pr()])
        self.pr_state[2715] = "OPEN"
        self.assertEqual(self.run_shepherd([]), 2, self.out)
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo"], self.out)
        self.assertIn("#2715", self.out)
        self.assertIn("still open", self.out)
        self.pr_state[2715] = "MERGED"
        self.assertEqual(self.run_shepherd([]), 0, self.out)
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo", "done"], self.out)

    def test_merge_card_is_kept_when_the_missing_pr_cannot_be_read(self):
        self.run_shepherd([self.ready_pr()])
        self.pr_state[2715] = "FAIL"
        self.assertEqual(self.run_shepherd([]), 2, self.out)
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo"], self.out)
        self.pr_state[2715] = "CLOSED"
        self.assertEqual(self.run_shepherd([]), 0, self.out)
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo", "done"], self.out)

    def test_receipt_card_is_kept_when_the_open_list_left_out_a_pr_that_is_still_open(self):
        self.old_card(n=2716, head="b" * 40)  # raised by the shepherd before UNI-3874
        self.pr_state[2716] = "OPEN"
        self.assertEqual(self.run_shepherd([]), 2, self.out)
        receipt = [c for c in self.sent if c["id"].startswith("MAC-RECEIPT-")]
        self.assertEqual(receipt, [], "a card for a PR GitHub says is open is never closed")

    def test_merge_card_closes_when_head_changes_and_new_head_is_not_ready(self):
        self.run_shepherd([self.ready_pr()])
        self.rule.clear()
        self.run_shepherd([self.pr(head="b" * 40)])  # new commit: green, no receipt yet
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo", "done"])
        self.assertIn("bbbbbbbbbbbb", self.merge_cards()[-1]["note"])

    def test_merge_card_new_head_that_is_ready_updates_the_one_card(self):
        self.run_shepherd([self.ready_pr()])
        self.run_shepherd([self.ready_pr(head="b" * 40)])
        self.run_shepherd([self.ready_pr(head="b" * 40)])
        self.assertEqual([(c["id"], c["status"]) for c in self.merge_cards()],
                         [(MERGE_CARD, "todo"), (MERGE_CARD, "todo")])
        self.assertIn("bbbbbbbbbbbb", self.merge_cards()[-1]["note"])

    def test_merge_card_closes_when_the_rule_stops_calling_it_ready(self):
        self.run_shepherd([self.ready_pr()])
        self.run_shepherd([self.ready_pr(threads=1, merge_state="BLOCKED")])
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo", "done"])
        self.assertIn("open thread", self.merge_cards()[-1]["note"])

    def test_merge_card_undelivered_card_is_retried_next_run(self):
        self.deliver = False
        self.run_shepherd([self.ready_pr()])
        self.deliver = True
        self.run_shepherd([self.ready_pr()])
        self.run_shepherd([self.ready_pr()])
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo", "todo"])

    def test_merge_card_undelivered_close_is_retried_next_run(self):
        self.run_shepherd([self.ready_pr()])
        self.deliver = False
        self.run_shepherd([])
        self.deliver = True
        self.run_shepherd([])
        self.run_shepherd([])
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo", "done", "done"])

    def test_merge_card_dry_run_sends_nothing_and_remembers_nothing(self):
        self.assertEqual(self.run_shepherd([self.ready_pr()], dry=True), 0)
        self.assertTrue(self.need().startswith("READY FOR PHILL'S MERGE"), self.out)
        self.assertEqual(self.sent, [])
        self.run_shepherd([self.ready_pr()])
        self.run_shepherd([], dry=True)
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo"])

    def test_merge_card_is_remembered_even_when_a_later_pr_crashes_the_run(self):
        prs = [self.ready_pr(n=7), self.pr(n=9, head="c" * 40)]
        real_checks = self.sh.checks

        def checks(rollup):  # PR 9 has no receipt on its row; PR 7 has one
            if not any(c.get("context") == RECEIPT for c in rollup):
                raise RuntimeError("an unexpected fault while reporting a later PR")
            return real_checks(rollup)
        with mock.patch.object(self.sh, "checks", side_effect=checks), self.assertRaises(RuntimeError):
            self.run_shepherd(prs)
        self.run_shepherd(prs)
        self.assertEqual([c["status"] for c in self.merge_cards()], ["todo"])

    def test_merge_card_for_a_draft_asks_for_ready_for_review_first(self):
        self.run_shepherd([self.ready_pr(draft=True, merge_state="BLOCKED")])
        self.assertEqual(len(self.merge_cards()), 1, self.out)
        card = self.merge_cards()[0]
        self.assertEqual((card["id"], card["status"], card["needs_phill"]), (MERGE_CARD, "todo", True))
        self.assertIn("draft", card["title"])
        self.assertNotIn("ready for you to merge", card["title"])
        self.assertIn("Ready for review", card["note"])
        self.assertIn(PR_URL, card["note"])

    def test_merge_card_changes_to_merge_once_the_draft_is_marked_ready(self):
        self.run_shepherd([self.ready_pr(draft=True, merge_state="BLOCKED")])
        self.run_shepherd([self.ready_pr()])
        self.run_shepherd([self.ready_pr()])
        titles = [c["title"] for c in self.merge_cards()]
        self.assertEqual(len(titles), 2, titles)
        self.assertIn("ready for you to merge", titles[1])

    def test_merge_card_not_ready_pr_gets_no_card(self):
        self.run_shepherd([self.ready_pr(threads=1, merge_state="BLOCKED"), self.pr(n=9, head="c" * 40, green=False)])
        self.assertEqual(self.merge_cards(), [])

    def test_merge_card_leaves_the_receipt_card_alone(self):
        self.old_card()  # raised by the shepherd before UNI-3874
        self.run_shepherd([self.ready_pr()])
        self.assertEqual(sorted((c["id"], c["status"]) for c in self.sent),
                         [(MERGE_CARD, "todo"), ("MAC-RECEIPT-RESTOREASSIST-2715", "done")])


# ------------------------------------------------------------------ wrapper exit and alarm

FAKE_SHEPHERD_OK = "import sys\nprint('main ok')\nsys.exit(0)\n"


@unittest.skipIf(os.name == "nt", "pr_shepherd_all.sh is the macOS launch agent's bash wrapper, and "
                 "these tests need /bin/bash and POSIX folder permissions; NOT run on Windows "
                 "(covered on macOS CI)")
class WrapperTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.scripts = gate_layout.copy_gate_scripts(self.home)

    def run_wrapper(self, repos="CleanExpo/A:/nowhere CleanExpo/B:/nowhere", extra=None):
        self.tmp = self.home / "tmp"
        self.tmp.mkdir(exist_ok=True)
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "TMPDIR": str(self.tmp),
               "SHEPHERD_SCRIPTS": str(self.scripts), "SHEPHERD_REPOS": repos,
               "BOARD_SSH_HOST": "shepherd-test.invalid", **(extra or {})}
        return subprocess.run(["/bin/bash", str(self.scripts / "pr_shepherd_all.sh")],
                              env=env, capture_output=True, text=True, timeout=120)

    def failed(self):
        f = self.state / "FAILED.json"
        return json.loads(f.read_text()) if f.is_file() else None

    def test_wrapper_syntax_error_in_bot_receipt_exits_1_and_raises_alarm(self):
        p = self.scripts / "bot_receipt.py"
        p.write_text(p.read_text() + "\n<<<<<<< HEAD\n")
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.failed()["failures"], ["canary"])
        queued = json.loads((self.state / "board-outbox.json").read_text())
        self.assertIn("MAC-SHEPHERD-FAILED", queued)

    def test_wrapper_repo_run_nonzero_exits_1_naming_the_repo(self):
        (self.scripts / "pr_shepherd.py").write_text(
            "import sys\nsys.path.insert(0, __import__('os').path.dirname(__file__))\nimport bot_receipt\n"
            "if __name__ == '__main__':\n    sys.exit(2 if 'CleanExpo/B' in sys.argv else 0)\n")
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.failed()["failures"], ["CleanExpo/B"])

    def test_wrapper_clean_run_exits_0_and_clears_alarm(self):
        (self.scripts / "pr_shepherd.py").write_text(
            "import sys\nsys.path.insert(0, __import__('os').path.dirname(__file__))\nimport bot_receipt\n"
            "if __name__ == '__main__':\n    print('main green')\n")
        self.state.mkdir(parents=True)
        (self.state / "FAILED.json").write_text("{}")
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIsNone(self.failed())
        self.assertIn("(exit 0)", (self.state / "latest.txt").read_text())

    def test_wrapper_clean_run_keeps_alarm_open_until_close_card_is_held(self):
        # Same kind as reviews of 86521d63 and 28632901: FAILED.json was removed before the
        # close card was held, so a lost close was never retried and the board alarm stuck.
        (self.scripts / "pr_shepherd.py").write_text(
            "import sys\nsys.path.insert(0, __import__('os').path.dirname(__file__))\nimport bot_receipt\n"
            "if __name__ == '__main__':\n    print('main green')\n")
        self.state.mkdir(parents=True)
        (self.state / "FAILED.json").write_text("{}")
        (self.state / "board-outbox.json").mkdir()  # the outbox cannot be read or written
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIsNotNone(self.failed())
        (self.state / "board-outbox.json").rmdir()
        self.run_wrapper()
        self.assertIsNone(self.failed())


    # ---- scheduled runs stay off external volumes (UNI-3575, 27/11/2026)
    # Under launchd every scheduled run hung in open(): Xcode Python's bytecode cache
    # (~/Library/Caches/com.apple.python) is a symlink onto the external SSD, and a stuck
    # RemovableVolumes approval blocks launchd processes on that volume. The interactive
    # shell never writes bytecode, so manual runs passed. The wrapper itself now points the
    # cache and bot_receipt's review worktrees at internal state folders.

    def env_shepherd(self):
        (self.scripts / "pr_shepherd.py").write_text(
            "import sys, os, json\nsys.path.insert(0, os.path.dirname(__file__))\nimport bot_receipt\n"
            "if __name__ == '__main__':\n"
            "    rec = {'cache_env': os.environ.get('PYTHONPYCACHEPREFIX'),\n"
            "           'cache_prefix': sys.pycache_prefix,\n"
            "           'worktrees_env': os.environ.get('BOT_RECEIPT_WORKTREES'),\n"
            "           'worktrees': str(bot_receipt.WORKTREES)}\n"
            "    open(os.environ['HOME'] + '/env-' + sys.argv[2].replace('/', '_'), 'w').write(json.dumps(rec))\n")

    def recorded(self, repo="CleanExpo_A"):
        return json.loads((self.home / f"env-{repo}").read_text())

    def test_wrapper_keeps_python_cache_and_review_worktrees_on_internal_state(self):
        self.env_shepherd()
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rec = self.recorded()
        cache = str(self.state / "pycache")
        worktrees = str(self.state / "bot-receipt-worktrees")
        self.assertEqual(rec["cache_env"], cache)
        self.assertEqual(rec["cache_prefix"], cache)
        self.assertEqual(rec["worktrees_env"], worktrees)
        self.assertEqual(rec["worktrees"], worktrees)
        self.assertFalse(rec["cache_prefix"].startswith("/Volumes/"))

    def test_wrapper_keeps_explicit_cache_and_worktree_settings(self):
        self.env_shepherd()
        cache, worktrees = str(self.home / "my-cache"), str(self.home / "my-worktrees")
        r = self.run_wrapper(extra={"PYTHONPYCACHEPREFIX": cache, "BOT_RECEIPT_WORKTREES": worktrees})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rec = self.recorded()
        self.assertEqual((rec["cache_prefix"], rec["worktrees"]), (cache, worktrees))

    # ---- state folder not writable (UNI-3575 bounded repair, K3)

    def marker_shepherd(self):
        (self.scripts / "pr_shepherd.py").write_text(
            "import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\nimport bot_receipt\n"
            "if __name__ == '__main__':\n    open(os.environ['HOME'] + '/ran-' + sys.argv[2].replace('/', '_'), 'w').close()\n")

    def ran(self):
        return sorted(p.name for p in self.home.glob("ran-*"))

    def test_wrapper_unwritable_state_dir_exits_nonzero_with_stderr_and_runs_no_repo(self):
        self.marker_shepherd()
        self.state.mkdir(parents=True)
        self.state.chmod(0o500)
        self.addCleanup(self.state.chmod, 0o700)
        r = self.run_wrapper()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("not writable", r.stderr)
        self.assertEqual(self.ran(), [])

    def test_wrapper_unwritable_state_parent_exits_nonzero_with_stderr(self):
        self.marker_shepherd()
        (self.home / ".local").mkdir()
        (self.home / ".local").chmod(0o500)  # state dir cannot even be created
        self.addCleanup((self.home / ".local").chmod, 0o700)
        r = self.run_wrapper()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("not writable", r.stderr)
        self.assertEqual(self.ran(), [])

    def test_wrapper_recovers_once_state_dir_is_writable(self):
        self.marker_shepherd()
        self.state.mkdir(parents=True)
        self.state.chmod(0o500)
        self.assertNotEqual(self.run_wrapper().returncode, 0)
        self.state.chmod(0o700)
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["ran-CleanExpo_A", "ran-CleanExpo_B"])
        self.assertTrue((self.state / "latest.txt").is_file())
        self.assertEqual(list(self.state.glob(".probe*")), [])

    def test_wrapper_failed_list_unwritable_mid_run_exits_nonzero_and_runs_no_repo(self):
        self.marker_shepherd()
        self.state.mkdir(parents=True)
        (self.state / "FAILED.list").mkdir()  # passes the probe, cannot be truncated as a file
        r = self.run_wrapper()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("FAILED.list", r.stderr)
        self.assertEqual(self.ran(), [])

    def test_wrapper_latest_report_unwritable_mid_run_exits_nonzero(self):
        self.marker_shepherd()
        self.state.mkdir(parents=True)
        (self.state / "latest.txt").write_text("old")
        (self.state / "latest.txt").chmod(0o400)  # the dir passes the probe, this file cannot be replaced
        r = self.run_wrapper()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("latest.txt", r.stderr)


    # ---- every state write checked (UNI-3575 design repair, K3 third time)

    def failing_shepherd(self, mutate=""):
        (self.scripts / "pr_shepherd.py").write_text(
            "import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\nimport bot_receipt\n"
            "if __name__ == '__main__':\n"
            + "".join("    " + l + "\n" for l in mutate.splitlines())
            + "    sys.exit(2 if 'CleanExpo/B' in sys.argv else 0)\n")

    def test_wrapper_failed_list_made_read_only_mid_run_exits_nonzero_with_stderr(self):
        # Review of e0e3613e, P1-b, as reported: a repo run chmods FAILED.list to 0400 and
        # exits 2. The append used to fail into the report, and the wrapper exited 0.
        self.failing_shepherd(
            "if 'CleanExpo/B' in sys.argv:\n    os.chmod(os.environ['HOME'] + '/.local/state/pr-shepherd/FAILED.list', 0o400)")
        self.addCleanup(lambda: (self.state / "FAILED.list").exists() and (self.state / "FAILED.list").chmod(0o600))
        r = self.run_wrapper()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("FAILED.list", r.stderr)
        self.assertIn("CleanExpo/B", r.stderr)
        self.assertEqual(self.failed()["failures"], ["CleanExpo/B"])  # the alarm still names the repo

    def test_wrapper_failed_json_unwritable_exits_nonzero_with_stderr(self):
        self.failing_shepherd()
        self.state.mkdir(parents=True)
        (self.state / "FAILED.json").mkdir()
        r = self.run_wrapper()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("FAILED.json", r.stderr)

    def test_wrapper_failing_repo_always_says_so_on_stderr(self):
        self.failing_shepherd()
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 1)
        self.assertIn("CleanExpo/B", r.stderr)

    # ---- report construction cannot fail silently (UNI-3575 review of 3596c5b7, P1)

    def locking_shepherd(self):
        # As the review reproduced it: the LAST repo run makes every file in TMPDIR read-only
        # (the old scratch report lived there), then returns 0.
        (self.scripts / "pr_shepherd.py").write_text(
            "import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\nimport bot_receipt\n"
            "if __name__ == '__main__':\n"
            "    d = os.environ['TMPDIR']\n"
            "    for n in (os.listdir(d) if 'CleanExpo/B' in sys.argv else []):\n"
            "        os.chmod(os.path.join(d, n), 0o400)\n"
            "    print('main green ' + sys.argv[2])\n")

    def test_wrapper_scratch_made_read_only_mid_run_never_publishes_partial_report_as_clean(self):
        self.locking_shepherd()
        r = self.run_wrapper()
        latest = (self.state / "latest.txt").read_text()
        complete = latest.count("(exit 0)") == 2 and "main green CleanExpo/B" in latest
        self.assertTrue(complete or r.returncode != 0,
                        f"exit {r.returncode} with an incomplete report:\n{latest}\n{r.stderr}")

    def test_wrapper_report_keeps_each_repo_output_and_exit(self):
        self.locking_shepherd()
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        latest = (self.state / "latest.txt").read_text()
        for repo in ("CleanExpo/A", "CleanExpo/B"):
            self.assertIn(f"=== {repo}\nmain green {repo}\n(exit 0)", latest)

    def test_wrapper_repo_exit_code_survives_output_capture(self):
        self.failing_shepherd("print('noise')")
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 1)
        self.assertIn("(exit 2)", (self.state / "latest.txt").read_text())
        self.assertEqual(self.failed()["failures"], ["CleanExpo/B"])

    def test_wrapper_default_repo_list_covers_skills_library(self):
        # UNI-3620: skills-library's own PRs were never walked, so nothing said when one was
        # ready. This runs the wrapper with its DEFAULT list (no SHEPHERD_REPOS) against a
        # stand-in shepherd that only records which repos it was asked to walk.
        (self.scripts / "pr_shepherd.py").write_text(
            "import os, sys\nsys.path.insert(0, os.path.dirname(__file__))\nimport bot_receipt\n"
            "if __name__ == '__main__':\n"
            "    with open(os.path.expanduser('~/walked.txt'), 'a') as f:\n"
            "        f.write(' '.join(sys.argv[1:]) + '\\n')\n")
        tmp = self.home / "tmp"
        tmp.mkdir(exist_ok=True)
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "TMPDIR": str(tmp),
               "SHEPHERD_SCRIPTS": str(self.scripts), "BOARD_SSH_HOST": "shepherd-test.invalid"}
        r = subprocess.run(["/bin/bash", str(self.scripts / "pr_shepherd_all.sh")],
                           env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        walked = (self.home / "walked.txt").read_text().splitlines()
        self.assertEqual(walked, [f"--repo CleanExpo/{repo} --local {self.home}/{folder}" for repo, folder in (
            ("Unite-Group", "Unite-Group"), ("RestoreAssist", "RestoreAssist"), ("CARSI", "CARSI"),
            ("Pi-Dev-Ops", "Pi-Dev-Ops"), ("skills-library", ".claude"))])


if __name__ == "__main__":
    unittest.main()
