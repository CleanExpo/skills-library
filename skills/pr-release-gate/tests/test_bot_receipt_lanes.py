"""Receipt speed thread, 19/12/2026: bot lanes run side by side, bounded, one run per PR.

Before, one machine-wide lock let one PR through the receipt lane at a time, and the shepherd
waited on each run before it looked at the next PR. Unite-Group #1499-#1503 were all green at
23:13Z on 13/12/2026 and got their receipts one by one on 15/12; #1513-#1518 sat green with no
receipt on 19/12. These tests pin the new rules: independent PRs overlap, the lane count is a
hard ceiling (the old single lock file is one of the slots), a PR is never worked twice at
once, and concurrent lanes never lose each other's attempt rows.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_bot_receipt as base  # noqa: E402  the real-repo fixture, reused, not copied

bot = base.bot
SLEEP = 0.6
_live = {"now": 0, "peak": 0}
_live_lock = threading.Lock()


def slow_gate(*args):
    """A gate run that takes SLEEP seconds and records how many were running at once."""
    with _live_lock:
        _live["now"] += 1
        _live["peak"] = max(_live["peak"], _live["now"])
    try:
        time.sleep(SLEEP)
    finally:
        with _live_lock:
            _live["now"] -= 1
    return "published", "ok"


class LanesOverlap(base.RealRepoCase):
    def setUp(self):
        super().setUp()
        self.heads = {}
        for n in (11, 12, 13, 14):
            self.heads[n] = self.branch(f"dependabot/p{n}", base.wf(base.NEW).replace("v1", f"v1 p{n}"))

    def run_all(self, lanes):
        out = {}
        _live.update(now=0, peak=0)

        def go(n):
            out[n] = bot.attempt("o/r", str(self.local), n, self.heads[n], f"dependabot/p{n}", "t")

        with mock.patch.dict(os.environ, {"BOT_RECEIPT_LANES": str(lanes)}), \
                mock.patch.object(bot, "_run_gate", side_effect=slow_gate) as gate, \
                mock.patch.object(bot, "board_card", return_value=(True, "board stub")):
            threads = [threading.Thread(target=go, args=(n,)) for n in self.heads]
            t0 = time.monotonic()
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            wall = time.monotonic() - t0
        return out, wall, gate.call_count

    def test_four_prs_run_together_with_four_lanes(self):
        out, wall, calls = self.run_all(4)
        self.assertEqual({r for r, _ in out.values()}, {"published"}, out)
        self.assertEqual(calls, 4)
        self.assertGreaterEqual(_live["peak"], 2, f"gate runs never overlapped (wall {wall:.2f}s)")
        self.assertLessEqual(_live["peak"], 4)
        rows = json.loads((bot.STATE / "attempts.json").read_text())
        self.assertEqual(sorted(rows), [f"o/r#{n}" for n in (11, 12, 13, 14)],
                         "a concurrent lane lost another lane's attempt row")

    def test_lane_limit_is_a_ceiling(self):
        out, _, calls = self.run_all(2)
        results = sorted(r for r, _ in out.values())
        self.assertEqual(results, ["published", "published", "skipped", "skipped"], out)
        self.assertEqual(calls, 2)
        self.assertLessEqual(_live["peak"], 2, "more gate runs at once than the lane limit")
        busy = [w for r, w in out.values() if r == "skipped"]
        self.assertTrue(all("all 2 bot lanes are busy" in w for w in busy), busy)

    def test_one_lane_is_the_old_behaviour(self):
        out, _, calls = self.run_all(1)
        self.assertEqual(sorted(r for r, _ in out.values()), ["published", "skipped", "skipped", "skipped"])
        self.assertEqual(calls, 1)

    def test_an_older_copy_holding_the_old_lock_counts_as_a_lane(self):
        bot.STATE.mkdir(parents=True, exist_ok=True)
        old = open(bot.STATE / "lock", "w", encoding="utf-8")
        self.assertTrue(bot.file_lock.try_lock(old))
        try:
            with mock.patch.dict(os.environ, {"BOT_RECEIPT_LANES": "1"}), \
                    mock.patch.object(bot, "_run_gate", side_effect=slow_gate) as gate:
                result, why = bot.attempt("o/r", str(self.local), 11, self.heads[11], "dependabot/p11", "t")
        finally:
            bot.file_lock.unlock(old)
            old.close()
        self.assertEqual(result, "skipped")
        self.assertIn("busy", why)
        gate.assert_not_called()

    def test_the_same_pr_is_never_run_twice_at_once(self):
        out = []

        def go():
            out.append(bot.attempt("o/r", str(self.local), 11, self.heads[11], "dependabot/p11", "t"))

        with mock.patch.dict(os.environ, {"BOT_RECEIPT_LANES": "4"}), \
                mock.patch.object(bot, "_run_gate", side_effect=slow_gate) as gate, \
                mock.patch.object(bot, "board_card", return_value=(True, "board stub")):
            threads = [threading.Thread(target=go) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(gate.call_count, 1, out)
        self.assertEqual(len([r for r, _ in out if r == "published"]), 1, out)
        others = [w for r, w in out if r != "published"]
        self.assertTrue(all(("already on this PR" in w) or ("already tried this head" in w) for w in others), others)


class LaneLimitParsing(unittest.TestCase):
    def test_values(self):
        for raw, want in (("3", 3), ("1", 1), ("0", 1), ("-4", 1), ("99", bot.MAX_LANES), ("x", bot.DEFAULT_LANES)):
            with mock.patch.dict(os.environ, {"BOT_RECEIPT_LANES": raw}):
                self.assertEqual(bot.lane_limit(), want, raw)

    def test_slot_zero_is_the_old_lock_file(self):
        with mock.patch.object(bot, "STATE", Path("/s")):
            self.assertEqual(bot.slot_paths(3)[0], Path("/s/lock"))
            self.assertEqual(len(set(bot.slot_paths(3))), 3)


if __name__ == "__main__":
    unittest.main()
