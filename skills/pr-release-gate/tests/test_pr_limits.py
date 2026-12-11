"""Nothing the shepherd starts may hold its cycle (UNI-3748, spec 9.5, AC-6, engineering B1).

The wrapper is run as launchd runs it, against stand-ins (pr_owner_harness.py). Every guard is
watched failing on the scripts on main, or on a mutant of a copy named in this file.
"""
from __future__ import annotations

import os
import subprocess
import sys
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


READ_ONE = """import sys
sys.path.insert(0, %r)
import pr_merge_ready as m
m.READ_TIMEOUT = 3
try:
    m.gh(["api", "user"])
except m.ReadError as exc:
    print("READ_ERROR", exc)
"""
DECIDE_ONE = """import sys
sys.path.insert(0, %r)
import pr_merge_ready as m
m.READ_TIMEOUT = 3
import auto_merge
sys.exit(auto_merge.main(["pr", "--repo", %r, "--pr", "1", "--head", "a" * 40]))
"""
# Stands in for pr_release_gate.py attest. %(root)r is the sandbox, %(body)s what it does.
FAKE_GATE = """import subprocess, sys, time
def hang():
    child = subprocess.Popen(["/bin/sleep", "600"])
    open(%(root)r + "/hang.pids", "a").write("%%d\\n" %% child.pid)
    time.sleep(600)
%(body)s
"""


class Bounded(Case):
    def bounded(self, sb, argv, limit, what, **env):
        try:
            return sb.run(argv, timeout=limit, **env)
        except subprocess.TimeoutExpired:
            self.fail("%s was still waiting after %d s" % (what, limit))


class HungReads(Bounded):
    def hung_gh(self, sb):
        sb.world["hang"] = ["api"]
        sb.save_world()

    def read_ends(self, sb):
        self.hung_gh(sb)
        r = self.bounded(sb, [sys.executable, "-c", READ_ONE % str(sb.scripts)], 30, "the merge rule's gh read")
        self.assertIn("READ_ERROR", r.stdout, r.stderr)
        self.assertEqual(sb.hung_children(), [], "the read's grandchild was left running")

    def test_a_merge_rule_read_that_never_answers_is_a_read_error_and_nothing_is_left_running(self):
        self.read_ends(h.Sandbox(self))

    def test_mutant_ending_only_the_direct_child_leaves_the_grandchild(self):
        sb = h.Sandbox(self)
        sb.edit("pr_merge_ready.py", "os.killpg(p.pid, signal.SIGKILL) if group else p.kill()", "p.kill()")
        with self.assertRaisesRegex(AssertionError, "grandchild was left running"):
            self.read_ends(sb)

    def test_auto_merge_given_a_read_that_never_answers_decides_nothing(self):
        sb = h.Sandbox(self)
        self.hung_gh(sb)
        r = self.bounded(sb, [sys.executable, "-c", DECIDE_ONE % (str(sb.scripts), h.RA)], 40, "auto_merge")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("could not decide: ReadError", r.stdout)
        self.assertIn("nothing was enabled", r.stdout)


class CycleEndsInsideItsDeadline(Bounded):
    """AC-6: a read that never answers costs its own repository, never the cycle, the view or the
    heartbeat."""

    def cycle_ends(self, hang=None, edits=(), sb=None, repos=h.RA + ":/nowhere", deadline=12):
        """One wrapper cycle with `hang` never answered. Returns (sandbox, report)."""
        sb = sb or h.Sandbox(self)
        for edit in edits:
            sb.edit(*edit)
        if not sb.world["repos"][h.RA]["prs"]:
            sb.prs(h.ready())
        if hang:
            sb.world["hang"] = [hang]
            sb.save_world()
        r = self.bounded(sb, ["/bin/bash", sb.scripts / "pr_shepherd_all.sh"], 60, "the cycle",
                         SHEPHERD_SCRIPTS=str(sb.scripts), SHEPHERD_PYTHON=str(sb.bin / "shepherd-python"),
                         SHEPHERD_REPOS=repos, PR_OWNER_DEADLINE=str(time.time() + deadline))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        report = (sb.state / "latest.txt").read_text()
        self.assertNotIn("READY FOR PHILL", report)
        self.assertEqual(sb.hung_children(), [])
        self.stderr = r.stderr
        return sb, report

    def says_so(self, sb, said):
        """The view and the heartbeat of a cycle that could not read something."""
        beat = sb.heartbeat()
        self.assertIsNotNone(beat, "the cycle left no heartbeat")
        self.assertEqual(beat["exit"], 1, beat)
        self.assertIn(said, sb.view())
        self.assertNotIn("Nothing needs you", sb.view())
        return beat

    def test_a_pr_list_that_never_answers(self):
        sb, report = self.cycle_ends("pr list")
        self.assertIn("did not answer in time", report)
        self.assertIn(h.RA, self.says_so(sb, "Could not read %s since " % h.RA)["repos_unknown"])

    def test_a_merge_read_that_never_answers_leaves_the_pr_unknown(self):
        sb, report = self.cycle_ends("api graphql")
        self.assertIn("#2715 ", report)
        self.assertIn("UNKNOWN", report)
        self.assertIn([h.RA, 2715], self.says_so(sb, "Could not read 1 pull request(s) since ")["unknown_prs"])

    def test_a_publisher_read_that_never_answers_leaves_every_pr_unknown(self):
        sb, report = self.cycle_ends("api user", [("pr_shepherd.py", "READ_LIMIT = 60  #", "READ_LIMIT = 3  #")])
        self.assertIn("#2715 ", report)
        self.assertIn("the receipt publisher account could not be read", report)
        self.assertIn([h.RA, 2715],
                      self.says_so(sb, "Could not read the receipt publisher account since ")["unknown_prs"])

    def test_an_ssh_that_never_answers_ends_with_a_view_and_says_the_heartbeat_was_not_written(self):
        sb = h.Sandbox(self)
        sb.flag("ssh.hang")
        self.cycle_ends(sb=sb, edits=[("board_outbox.py", "SSH_TIMEOUT = 60", "SSH_TIMEOUT = 3")], deadline=20)
        self.assertIn("Could not read the board since ", sb.view())
        self.assertNotIn("Nothing needs you", sb.view())
        # the heartbeat travels the same way: it cannot be written, and the wrapper says that
        self.assertIsNone(sb.heartbeat())
        self.assertIn("the heartbeat was not written", self.stderr)

    def test_a_policy_read_that_never_answers_leaves_that_repo_unknown(self):
        sb = h.Sandbox(self)
        sb.checkout("RestoreAssist", h.RA)
        sb.prs(h.ready())
        for named in ("CleanExpo/CARSI", "CleanExpo/Pi-Dev-Ops"):
            sb.prs(repo=named)
        self.cycle_ends(h.RA + "/rules/branches/main", [("pr_shepherd.py", "POLICY_LIMIT = 60", "POLICY_LIMIT = 3")],
                        sb=sb, repos=None, deadline=30)
        beat = self.says_so(sb, "Could not read %s since " % h.RA)
        self.assertIn(h.RA, beat["repos_unknown"])
        self.assertIn("CleanExpo/CARSI", beat["repos_read"], "the other repositories were not walked")

    def test_an_attest_that_never_ends_is_said_in_the_view_and_the_heartbeat(self):
        sb = h.Sandbox(self)
        local = self.signed_locally(sb, "hang()")
        self.cycle_ends(sb=sb, repos="%s:%s" % (h.RA, local))
        self.says_so(sb, "A step for #2715 did not finish")

    def test_mutant_without_the_exit_trap_leaves_no_heartbeat(self):
        sb, _ = self.cycle_ends("pr list", [("pr_shepherd_all.sh", "trap heartbeat EXIT\n", "\n")])
        with self.assertRaisesRegex(AssertionError, "the cycle left no heartbeat"):
            self.says_so(sb, "Could not read %s since " % h.RA)

    def test_mutant_reading_the_publisher_outside_the_limited_runner_waits(self):
        sb = h.Sandbox(self)
        sb.prs(h.ready())
        sb.world["hang"] = ["api user"]
        sb.save_world()
        sb.edit("pr_shepherd.py", "    autopublish()\n    return pr_merge_ready.publisher_id()",
                "    return pr_merge_ready.publisher_id()")
        sb.edit("pr_shepherd.py", "BACKSTOP = 60", "BACKSTOP = 600")
        with self.assertRaisesRegex(AssertionError, "the shepherd was still waiting"):
            self.bounded(sb, [sys.executable, sb.scripts / "pr_shepherd.py", "--repo", h.RA, "--local", "/nowhere"],
                         30, "the shepherd", PR_OWNER_DEADLINE=str(time.time() + 8))

    # ---- attest ---------------------------------------------------------------------------

    def signed_locally(self, sb, gate_body):
        """A local clone whose worktree holds a receipt for a green, unpublished head."""
        local = sb.root / "local"
        git = ["git", "-C", local, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        for argv in (["git", "init", "-q", local], git + ["commit", "-q", "--allow-empty", "-m", "one"]):
            self.assertEqual(sb.run(argv).returncode, 0)
        head = sb.run(git + ["rev-parse", "HEAD"]).stdout.strip()
        (local / ".git/pr-release-gate.json").write_text("{}")
        gate = sb.home / ".claude/skills/pr-release-gate/scripts/pr_release_gate.py"
        gate.parent.mkdir(parents=True)
        gate.write_text(FAKE_GATE % {"root": str(sb.root), "body": gate_body})
        sb.prs(h.pr(head=head))
        return local

    def shepherd(self, sb, local, limit=60, **env):
        return self.bounded(sb, [sys.executable, sb.scripts / "pr_shepherd.py", "--repo", h.RA,
                                 "--local", local], limit, "the shepherd", **env)

    def attest_is_stopped(self, sb, local, **env):
        r = self.shepherd(sb, local, limit=40, **env)
        self.assertIn("UNKNOWN: attest did not finish", r.stdout, r.stderr)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertEqual(sb.hung_children(), [], "the attest's grandchild was left running")

    def test_an_attest_that_never_ends_is_stopped_at_the_deadline(self):
        sb = h.Sandbox(self)
        local = self.signed_locally(sb, "hang()")
        self.attest_is_stopped(sb, local, PR_OWNER_DEADLINE=str(time.time() + 12))

    def test_an_attest_that_never_ends_is_stopped_at_its_own_limit(self):
        sb = h.Sandbox(self)
        local = self.signed_locally(sb, "hang()")
        sb.edit("pr_shepherd.py", "ATTEST_FLOOR = 600", "ATTEST_FLOOR = 3")
        self.attest_is_stopped(sb, local)

    def test_mutant_without_the_deadline_cap_waits_out_the_attest(self):
        sb = h.Sandbox(self)
        local = self.signed_locally(sb, "hang()")
        sb.edit("pr_shepherd.py", "own = min(READ_LIMIT if limit is None else limit, time_left())",
                "own = READ_LIMIT if limit is None else limit")
        sb.edit("pr_shepherd.py", "BACKSTOP = 60", "BACKSTOP = 600")
        with self.assertRaisesRegex(AssertionError, "the shepherd was still waiting"):
            self.attest_is_stopped(sb, local, PR_OWNER_DEADLINE=str(time.time() + 12))

    def test_mutant_ending_only_the_attest_leaves_what_it_started_running(self):
        sb = h.Sandbox(self)
        local = self.signed_locally(sb, "hang()")
        sb.edit("pr_shepherd.py", "return board_outbox.run_group(cmd, own, cwd=cwd, env=env)",
                "return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=own)")
        sb.edit("pr_shepherd.py", "ATTEST_FLOOR = 600", "ATTEST_FLOOR = 3")
        with self.assertRaisesRegex(AssertionError, "grandchild was left running"):
            self.attest_is_stopped(sb, local)

    def slow_attest(self, sb):
        local = self.signed_locally(sb, "time.sleep(4)\nprint('attested')")
        sb.edit("pr_shepherd.py", "ATTEST_FLOOR = 600", "ATTEST_FLOOR = 1")
        sb.state.mkdir(parents=True)
        (sb.state / "attest-seconds.json").write_text('{"longest": 8}')
        return local

    def test_the_attest_limit_grows_with_the_longest_run_seen_and_each_run_is_timed(self):
        sb = h.Sandbox(self)
        r = self.shepherd(sb, self.slow_attest(sb))
        self.assertRegex(r.stdout, r"attest exit 0 in \d+ s: attested", r.stderr)
        self.assertEqual((sb.state / "attest-seconds.json").read_text(), '{"longest": 8}')

    def test_mutant_with_a_fixed_attest_limit_stops_a_run_this_machine_needs(self):
        sb = h.Sandbox(self)
        local = self.slow_attest(sb)
        sb.edit("pr_shepherd.py", "limit=max(ATTEST_FLOOR, 2 * longest)", "limit=ATTEST_FLOOR")
        self.assertIn("UNKNOWN: attest did not finish", self.shepherd(sb, local).stdout)

    # ---- the alarm backstop ---------------------------------------------------------------

    def test_a_wait_no_limit_covers_is_ended_by_the_alarm(self):
        sb = h.Sandbox(self)
        sb.edit("pr_shepherd.py", "BACKSTOP = 60", "BACKSTOP = 2")
        sb.edit("pr_shepherd.py", "def cycle(a):\n", "def cycle(a):\n    time.sleep(600)\n")
        r = self.bounded(sb, [sys.executable, sb.scripts / "pr_shepherd.py", "--repo", h.RA, "--local",
                              "/nowhere"], 40, "the shepherd", PR_OWNER_DEADLINE=str(time.time() + 3))
        self.assertIn("passed its deadline and was stopped", r.stdout, r.stderr)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    strict_main.main()
