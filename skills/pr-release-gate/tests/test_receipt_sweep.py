"""receipt_sweep.py gives every receipt-less PR an owner, without spending quota or looping.

Cases from the 18/12/2026 stall: CI receipts that failed because Codex never ran must be told
apart from real BLOCK verdicts; stacked PRs (payments) go after their parent; the queue job is
written once per set, not again while it runs or after it has run; a re-run batch is capped
and skips anything unfinished.
"""
import importlib.util
import json
import os
import plistlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("receipt_sweep", ROOT / "scripts/receipt_sweep.py")
RS = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RS)

NB = "2026-12-22T09:05:00+10:00"


def row(n, branch, base="main", kind="review-did-not-run", repo="CleanExpo/RestoreAssist", head=None):
    return {"repo": repo, "number": n, "title": f"t{n}", "branch": branch, "base": base,
            "head": head or f"{n:040d}", "draft": True, "state": "failure", "desc": "Codex exited 1",
            "kind": kind}


class Kinds(unittest.TestCase):
    def test_codex_exit_is_review_did_not_run(self):
        self.assertEqual(RS.kind_of("failure", "Codex exited 1"), "review-did-not-run")

    def test_block_verdict_is_blocked_not_rerun(self):
        self.assertEqual(RS.kind_of("failure", "BLOCK reviewer=codex 1 P0/P1 finding(s)"), "blocked")

    def test_absent_is_no_receipt(self):
        self.assertEqual(RS.kind_of("absent", ""), "no-receipt")

    def test_success_is_not_listed(self):
        self.assertIsNone(RS.kind_of("success", "PASS reviewer=cursor"))

    def test_unknown_failure_is_other_not_rerun(self):
        self.assertEqual(RS.kind_of("failure", "verdict tests failed"), "other")


class MergeOrder(unittest.TestCase):
    def rows(self):
        return [row(2905, "s500-0"), row(2931, "excess", base="feat/payment-terms"),
                row(2914, "xero", base="feat/payments-every-licence"), row(2840, "misc"),
                row(2919, "feat/payment-terms", base="feat/payments-every-licence"),
                row(2912, "feat/payments-every-licence")]

    def test_stack_parents_first_and_first_list_respected(self):
        got = [r["number"] for r in RS.merge_order(self.rows(), [2912, 2905])]
        self.assertEqual(got, [2912, 2914, 2919, 2931, 2905, 2840])

    def test_without_first_list_children_still_follow_parent(self):
        got = [r["number"] for r in RS.merge_order(self.rows())]
        self.assertLess(got.index(2912), got.index(2919))
        self.assertLess(got.index(2919), got.index(2931))

    def test_cycle_does_not_hang_or_drop(self):
        rs = [row(1, "a", base="b"), row(2, "b", base="a")]
        self.assertEqual(sorted(r["number"] for r in RS.merge_order(rs)), [1, 2])

    def test_same_branch_name_in_other_repo_is_not_a_parent(self):
        rs = [row(5, "feat/x"), row(6, "y", base="feat/x", repo="CleanExpo/Unite-Group")]
        got = RS.merge_order(rs, [6])
        self.assertEqual([r["number"] for r in got], [6, 5])


class QueueJob(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name)
        (self.q / "claims").mkdir()
        (self.q / "done").mkdir()
        self.rows = [row(2912, "feat/payments-every-licence"), row(1513, "c", kind="no-receipt",
                                                                 repo="CleanExpo/Unite-Group")]

    def tearDown(self):
        self.tmp.cleanup()

    def test_writes_one_job_with_not_before_and_every_pr(self):
        out = RS.write_job(self.rows, self.q, NB)
        self.assertIn("queued 2", out)
        text = (self.q / RS.JOB_NAME).read_text()
        self.assertTrue(text.startswith(f"NOT-BEFORE: {NB}\n"))
        self.assertIn("RestoreAssist #2912", text)
        self.assertIn("Unite-Group #1513", text)
        self.assertIn("never merge", text)

    def test_same_set_is_not_rewritten(self):
        RS.write_job(self.rows, self.q, NB)
        self.assertIn("already queued", RS.write_job(self.rows, self.q, "2026-12-23T09:00:00+10:00"))
        self.assertIn(NB, (self.q / RS.JOB_NAME).read_text())

    def test_set_that_already_ran_is_not_requeued(self):
        dig = RS.digest(self.rows)
        (self.q / "done" / f"20261222-0905-{RS.JOB_NAME}").write_text(f"NOT-BEFORE: {NB}\nSWEEP-SET: {dig}\n")
        self.assertIn("already queued or run", RS.write_job(self.rows, self.q, NB))
        self.assertFalse((self.q / RS.JOB_NAME).exists())

    def test_new_head_makes_a_new_set(self):
        RS.write_job(self.rows, self.q, NB)
        moved = [dict(self.rows[0], head="f" * 40), self.rows[1]]
        self.assertIn("queued 2", RS.write_job(moved, self.q, NB))

    def test_not_written_while_the_job_is_claimed(self):
        (self.q / "claims" / "_shared_.claim").write_text(f"pid=1\njob={RS.JOB_NAME}\n")
        self.assertIn("running now", RS.write_job(self.rows, self.q, NB))
        self.assertFalse((self.q / RS.JOB_NAME).exists())

    def test_not_before_without_offset_is_refused(self):
        with self.assertRaises(ValueError):
            RS.write_job(self.rows, self.q, "2026-12-22T09:05:00")

    def test_empty_set_writes_nothing(self):
        self.assertEqual(RS.write_job([], self.q, NB), "nothing to queue")
        self.assertFalse((self.q / RS.JOB_NAME).exists())


class Rerun(unittest.TestCase):
    def runs(self, table):
        return lambda repo, sha: table.get(sha)

    def test_batch_capped_in_order_and_only_did_not_run(self):
        rs = [row(1, "a"), row(2, "b", kind="blocked"), row(3, "c"), row(4, "d"), row(5, "e")]
        done_run = {"databaseId": 9, "status": "completed", "conclusion": "failure"}
        table = {r["head"]: done_run for r in rs}
        calls = []
        ok = mock.Mock(returncode=0, stderr="")
        with mock.patch.object(RS, "latest_receipt_run", self.runs(table)), \
                mock.patch.object(RS.subprocess, "run", side_effect=lambda a, **k: calls.append(a) or ok):
            done = RS.rerun(rs, 2)
        self.assertEqual(len(done), 2)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(c[:3] == ["gh", "run", "rerun"] and "--failed" in c for c in calls))
        self.assertTrue(done[0].startswith("CleanExpo/RestoreAssist #1 "))
        self.assertTrue(done[1].startswith("CleanExpo/RestoreAssist #3 "))

    def test_unfinished_or_missing_run_is_skipped(self):
        rs = [row(1, "a"), row(2, "b"), row(3, "c")]
        table = {rs[0]["head"]: {"databaseId": 1, "status": "in_progress", "conclusion": None},
                 rs[2]["head"]: {"databaseId": 3, "status": "completed", "conclusion": "success"}}
        with mock.patch.object(RS, "latest_receipt_run", self.runs(table)), \
                mock.patch.object(RS.subprocess, "run") as sp:
            self.assertEqual(RS.rerun(rs, 3), [])
            sp.assert_not_called()

    def test_dry_run_calls_nothing(self):
        rs = [row(1, "a")]
        table = {rs[0]["head"]: {"databaseId": 1, "status": "completed", "conclusion": "failure"}}
        with mock.patch.object(RS, "latest_receipt_run", self.runs(table)), \
                mock.patch.object(RS.subprocess, "run") as sp:
            self.assertEqual(len(RS.rerun(rs, 3, dry=True)), 1)
            sp.assert_not_called()


class Collect(unittest.TestCase):
    def test_excluded_and_unrequired_repos_get_no_pr_call(self):
        seen = []

        def fake(*args):
            seen.append(args)
            if "protection/required_status_checks" in args[1]:
                return {"contexts": ["ci"]}
            if args[1].endswith("rules/branches/main"):
                return []
            raise AssertionError(f"unexpected call {args}")
        with mock.patch.object(RS, "gh_json", side_effect=fake):
            self.assertEqual(RS.collect(["CleanExpo/CCW-CRM", "CleanExpo/Other"]), [])
        self.assertFalse(any("CCW-CRM" in " ".join(a) for a in seen))

    def test_success_head_is_dropped_and_failure_kept(self):
        prs = [{"number": 1, "title": "a", "headRefName": "a", "headRefOid": "a" * 40, "baseRefName": "main",
                "isDraft": True, "statusCheckRollup": [
                    {"__typename": "StatusContext", "context": RS.CONTEXT, "state": "SUCCESS", "description": "PASS"}]},
               {"number": 2, "title": "b", "headRefName": "b", "headRefOid": "b" * 40, "baseRefName": "main",
                "isDraft": True, "statusCheckRollup": [
                    {"__typename": "CheckRun", "name": RS.CONTEXT, "conclusion": "SUCCESS"},
                    {"__typename": "StatusContext", "context": RS.CONTEXT, "state": "FAILURE",
                     "description": "Codex exited 1"}]},
               {"number": 3, "title": "c", "headRefName": "c", "headRefOid": "c" * 40, "baseRefName": "main",
                "isDraft": True, "statusCheckRollup": []}]
        calls = []

        def fake(*args):
            calls.append(args)
            if "protection/required_status_checks" in args[1]:
                return {"contexts": [RS.CONTEXT]}
            if args[1].endswith("rules/branches/main"):
                return []
            if args[0] == "pr":
                return prs
            raise AssertionError(f"per-PR call {args}: the receipt must come from the PR list")
        with mock.patch.object(RS, "gh_json", side_effect=fake):
            got = RS.collect(["CleanExpo/RestoreAssist"])
        self.assertEqual([(r["number"], r["kind"]) for r in got], [(2, "review-did-not-run"), (3, "no-receipt")])
        self.assertEqual(len(calls), 3)

    def test_missing_rollup_raises_not_absent(self):
        pr = {"number": 4, "title": "d", "headRefName": "d", "headRefOid": "d" * 40, "baseRefName": "main",
              "isDraft": True}

        def fake(*args):
            if "protection/required_status_checks" in args[1]:
                return {"contexts": [RS.CONTEXT]}
            if args[1].endswith("rules/branches/main"):
                return []
            return [pr]
        with mock.patch.object(RS, "gh_json", side_effect=fake):
            with self.assertRaises(RuntimeError):
                RS.collect(["CleanExpo/RestoreAssist"])

    def test_unreadable_protection_raises_not_empty(self):
        def fake(*args):
            raise RuntimeError("gh api: HTTP 502")
        with mock.patch.object(RS, "gh_json", side_effect=fake):
            with self.assertRaises(RuntimeError):
                RS.collect(["CleanExpo/RestoreAssist"])


class Schedule(unittest.TestCase):
    """The guard is live only if something runs it (UNI-4097)."""

    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = mock.patch.dict(os.environ, {"HOME": home.name, "USERPROFILE": home.name})
        env.start()
        self.addCleanup(env.stop)
        self.home = Path(home.name)
        s = importlib.util.spec_from_file_location("inst_t", ROOT / "install/install-receipt-autopublish.py")
        self.inst = importlib.util.module_from_spec(s)
        s.loader.exec_module(self.inst)
        self.inst.LAUNCHER.parent.mkdir(parents=True)
        self.inst.LAUNCHER.write_text("# launcher\n")

    def install(self, *argv):
        calls = []

        def fake(*args):
            calls.append(args)
            return mock.Mock(returncode=0, stderr="")
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(self.inst, "launchctl", fake), \
                mock.patch.object(sys, "argv", ["x", *argv]):
            return self.inst.main(), calls

    def plist(self, label):
        return self.home / "Library/LaunchAgents" / f"{label}.plist"

    @unittest.skipUnless(hasattr(os, "getuid"), "the launchd installer needs a POSIX uid")
    def test_sweep_runs_daily_through_the_release_copy_and_leaves_autopublish_alone(self):
        (self.home / "session-handoffs/queue").mkdir(parents=True)
        self.assertEqual(self.install()[0], 0)
        auto = self.plist("com.unitegroup.receipt-autopublish").read_bytes()
        for _ in range(2):                  # the second run must recognise its own plist
            rc, calls = self.install("--sweep")
            self.assertEqual(rc, 0)
            self.assertFalse([c for c in calls if "autopublish" in " ".join(c)], calls)
        body = plistlib.loads(self.plist("com.unitegroup.receipt-sweep").read_bytes())
        self.assertEqual(body["ProgramArguments"][2:], ["run", "skills/pr-release-gate/scripts/receipt_sweep.py",
                                                        "queue", "--not-before", "next-morning"])
        self.assertEqual(body["StartCalendarInterval"], {"Hour": 5, "Minute": 30})
        self.assertFalse({"StartInterval", "RunAtLoad"} & set(body))
        self.assertEqual(self.plist("com.unitegroup.receipt-autopublish").read_bytes(), auto)
        self.assertEqual(self.install("--sweep", "--uninstall")[0], 0)
        self.assertFalse(self.plist("com.unitegroup.receipt-sweep").exists())
        self.assertEqual(self.plist("com.unitegroup.receipt-autopublish").read_bytes(), auto)

    @unittest.skipUnless(hasattr(os, "getuid"), "the launchd installer needs a POSIX uid")
    def test_sweep_is_not_installed_on_a_mac_without_the_queue(self):
        rc, calls = self.install("--sweep")
        self.assertEqual((rc, calls), (0, []))
        self.assertFalse(self.plist("com.unitegroup.receipt-sweep").exists())

    def test_next_morning_is_the_next_0605_with_an_offset(self):
        tz = timezone(timedelta(hours=10))
        for now, want in ((datetime(2026, 12, 19, 5, 30, tzinfo=tz), "2026-12-19T06:05:00+10:00"),
                          (datetime(2026, 12, 19, 6, 5, tzinfo=tz), "2026-12-20T06:05:00+10:00"),
                          (datetime(2026, 12, 31, 23, 0, tzinfo=tz), "2027-01-01T06:05:00+10:00")):
            self.assertEqual(RS.next_morning(now), want)

    def test_bootstrap_installs_the_sweep(self):
        text = (ROOT.parent.parent / "bootstrap.sh").read_text(encoding="utf-8")
        self.assertIn('install-receipt-autopublish.py" --sweep', text)


if __name__ == "__main__":
    unittest.main()
