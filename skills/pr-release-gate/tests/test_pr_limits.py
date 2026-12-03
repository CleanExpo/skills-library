"""Nothing the shepherd starts may hold its cycle (UNI-3748, spec 9.5, AC-6, engineering B1).

The wrapper is run as launchd runs it, against stand-ins (pr_owner_harness.py). Every guard is
watched failing on the scripts on main, or on a mutant of a copy named in this file.
"""
from __future__ import annotations

import os
import subprocess
import time
import unittest

import pr_owner_harness as h
import strict_main

# Appended to the sandbox's copy of bot_receipt.py: a gate run longer than any cycle.
SLEEPING_LANE = '''def attempt(*args, **kwargs):
    import time
    with open(%r, "w") as f:
        f.write(str(os.getpid()))
    time.sleep(600)
    return "failed", "slept"


'''
ENTRY = 'if __name__ == "__main__":'


def dependabot(**kw):
    return h.pr(author="app/dependabot", branch="dependabot/npm_and_yarn/left-pad-1.2.4", **kw)


class Case(unittest.TestCase):
    def sleeping_lane(self, sb):
        mark = sb.root / "lane.pid"
        sb.edit("bot_receipt.py", ENTRY, SLEEPING_LANE % str(mark) + ENTRY)
        return mark

    def started(self, mark, said):
        deadline = time.time() + 15
        while not (mark.exists() and mark.read_text()) and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(mark.exists() and mark.read_text(), "no bot lane was started: " + said)
        return int(mark.read_text())

    def returns_while_the_lane_sleeps(self, sb, limit=60):
        sb.prs(dependabot())
        mark = self.sleeping_lane(sb)
        try:
            r = sb.wrapper(timeout=limit)
        except subprocess.TimeoutExpired:
            self.fail("the wrapper was still waiting for the bot lane after %d s" % limit)
        pid = self.started(mark, r.stdout + r.stderr)
        os.kill(pid, 0)  # raises unless the lane is still running after the wrapper has gone
        self.assertNotEqual(os.getpgid(pid), os.getpgrp())
        return r


class LaneDoesNotHoldWrapper(Case):
    def test_the_wrapper_returns_while_a_600_second_lane_is_still_running(self):
        self.returns_while_the_lane_sleeps(h.Sandbox(self))


class LaneMutantGoesRed(Case):
    def test_a_lane_that_keeps_the_wrappers_pipe_holds_the_wrapper(self):
        sb = h.Sandbox(self)
        sb.edit("pr_shepherd.py", "stdout=out, stderr=subprocess.STDOUT,", "")
        with self.assertRaisesRegex(AssertionError, "still waiting for the bot lane"):
            self.returns_while_the_lane_sleeps(sb, limit=20)


class LaneBookkeeping(Case):
    def cycle(self, sb):
        return sb.wrapper(timeout=90)

    def report(self, sb):
        return (sb.state / "latest.txt").read_text()

    def test_only_one_lane_runs_at_a_time(self):
        sb = h.Sandbox(self)
        sb.prs(dependabot(number=1, head="1" * 40), dependabot(number=2, head="2" * 40))
        mark = self.sleeping_lane(sb)
        self.cycle(sb)
        first = self.started(mark, self.report(sb))
        mark.unlink()
        self.cycle(sb)
        time.sleep(1)
        self.assertFalse(mark.exists(), "a second lane was started: " + self.report(sb))
        os.kill(first, 0)
        self.assertIn("bot lane running", self.report(sb))

    def test_three_starts_that_end_without_a_result_go_to_the_founder_and_stop(self):
        sb = h.Sandbox(self)
        sb.prs(dependabot())
        starts = sb.root / "starts"
        sb.edit("bot_receipt.py", ENTRY, "def attempt(*a, **k):\n    open(%r, 'a').write('x')\n"
                "    raise SystemExit(70)\n\n\n" % str(starts) + ENTRY)
        for n in range(5):
            self.cycle(sb)
            self.lane_ended(sb)
        self.assertEqual(starts.read_text(), "xxx", self.report(sb))
        self.assertIn("could not finish 3 starts", self.report(sb))

    def test_a_skipped_run_is_not_counted_against_the_head(self):
        sb = h.Sandbox(self)
        sb.prs(dependabot())
        starts = sb.root / "starts"
        sb.edit("bot_receipt.py", ENTRY, "def attempt(*a, **k):\n    open(%r, 'a').write('x')\n"
                "    return 'skipped', 'another run holds the lock'\n\n\n" % str(starts) + ENTRY)
        for n in range(5):
            self.cycle(sb)
            self.lane_ended(sb)
        self.assertEqual(starts.read_text(), "xxxxx", self.report(sb))

    def lane_ended(self, sb):
        deadline = time.time() + 20
        while time.time() < deadline:
            ps = subprocess.run(["/bin/ps", "-axo", "command="], capture_output=True, text=True).stdout
            if not any(str(sb.scripts / "bot_receipt.py") in line for line in ps.splitlines()):
                return
            time.sleep(0.1)
        self.fail("the bot lane did not end")

    def test_a_dry_run_starts_nothing(self):
        sb = h.Sandbox(self)
        sb.prs(dependabot())
        mark = self.sleeping_lane(sb)
        r = sb.py("pr_shepherd.py", "--repo", h.RA, "--local", "/nowhere", "--dry-run")
        time.sleep(1)
        self.assertIn("would start the bot lane", r.stdout, r.stderr)
        self.assertFalse(mark.exists())


if __name__ == "__main__":
    strict_main.main()
