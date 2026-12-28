"""receipt_sweep.py gives every receipt-less PR an owner, without spending quota or looping.

Cases from the 18/12/2026 stall: CI receipts that failed because Codex never ran must be told
apart from real BLOCK verdicts; stacked PRs (payments) go after their parent; the queue job is
written once per set, not again while it runs or after it has run; a re-run batch is capped
and skips anything unfinished.
"""
import contextlib
import importlib.util
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("receipt_sweep", ROOT / "scripts/receipt_sweep.py")
RS = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RS)

NB = "2026-12-22T09:05:00+10:00"
GOOD = "PASS reviewer=codex review=" + "a" * 12


def policy(*contexts):
    """Stand in for the gate's own branch-policy reader."""
    return mock.patch.object(RS.shared().gate(), "publication_policy",
                             lambda root, repo: ([(c, None) for c in contexts or (RS.CONTEXT,)], "f"))


def node(n, state=None, desc=""):
    """One pull request as the GraphQL API returns it."""
    status = {"context": {"state": state, "description": desc}} if state else None
    return {"number": n, "title": "t", "headRefName": f"b{n}", "headRefOid": f"{n:040d}", "baseRefName": "main",
            "isDraft": True, "isCrossRepository": False,
            "commits": {"nodes": [{"commit": {"oid": f"{n:040d}", "status": status}}]}}


def page(nodes, cursor=None):
    return {"data": {"repository": {"pullRequests": {
        "nodes": nodes, "pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor}}}}}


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
        self.assertIsNone(RS.kind_of("success", GOOD))

    def test_unknown_failure_is_other_not_rerun(self):
        self.assertEqual(RS.kind_of("failure", "verdict tests failed"), "other")

    def test_a_pass_posted_by_the_ci_workflow_is_not_listed(self):
        # The two forms decide() in RestoreAssist's scripts/ci/nexus-receipt/lib.mjs can post.
        for desc in ("PASS reviewer=codex ci findings=0", "PASS reviewer=codex ci findings=99+"):
            self.assertIsNone(RS.kind_of("success", desc), desc)
        for desc in ("PASS reviewer=codex ci findings=", "PASS reviewer=codex ci findings=0 and more"):
            self.assertEqual(RS.kind_of("success", desc), "other", desc)

    def test_a_ci_block_without_a_count_is_blocked(self):
        self.assertEqual(RS.kind_of("failure", "Codex verdict was BLOCK"), "blocked")
        self.assertEqual(RS.kind_of("failure", "Codex verdict was not valid JSON"), "other")


class UnreadableReplies(unittest.TestCase):
    """A reply that cannot be read is a named refusal, never a crash and never an empty answer."""

    def test_a_reply_that_is_not_json(self):
        with mock.patch.object(RS.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, stdout="not json", stderr="")):
            with self.assertRaisesRegex(RuntimeError, "run list"):
                RS.gh_json("run", "list")

    def test_a_run_list_that_is_not_a_list(self):
        for body in ({"nope": 1}, None, ["x"]):
            with mock.patch.object(RS, "gh_json", return_value=body):
                with self.assertRaisesRegex(RuntimeError, "a/b"):
                    RS.latest_receipt_run("a/b", "c" * 40)

    def test_a_status_without_state_or_description(self):
        for status in ({"description": "x"}, {"state": "SUCCESS"}, {"state": None, "description": ""}):
            pr = node(7, "FAILURE", "x")
            pr["commits"]["nodes"][0]["commit"]["status"] = {"context": status}
            with self.assertRaisesRegex(RuntimeError, "#7"):
                RS.receipt_status(pr)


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


class CiReviewSwitchedOff(unittest.TestCase):
    """RA-9323: the owner switched RestoreAssist's CI review and its retry off on 26/12/2026. A status they
    left behind ("Retries automatically.") was read as running, so those PRs had no owner."""

    LOGIN = "Not reviewed yet: Codex login needs renewing. Retries automatically."

    def collect(self, state, nodes, flows=None):
        """Collect with the CI review workflow in the given state (None: no such workflow)."""
        self.calls = []
        if flows is None:
            found = [{"path": ".github/workflows/other.yml", "state": "active"}]
            if state:
                found.append({"path": f".github/workflows/{RS.CI_WORKFLOW}", "state": state})
            flows = {"total_count": len(found), "workflows": found}

        def fake(*args):
            self.calls.append(args)
            return page(nodes) if "graphql" in args else flows
        with mock.patch.object(RS, "gh_json", side_effect=fake), policy():
            return [(r["number"], r["kind"]) for r in RS.collect(["CleanExpo/RestoreAssist"])]

    def test_left_behind_statuses_go_to_a_mac_review_when_the_ci_review_is_off(self):
        nodes = [node(1, "PENDING", self.LOGIN), node(2, "FAILURE", "Codex exited 1"),
                 node(3, "PENDING", "Not reviewed yet: Codex usage limit reached. Retries automatically.")]
        for state in ("disabled_manually", "disabled_inactivity", "deleted", None):
            self.assertEqual(self.collect(state, nodes), [(n, "no-receipt") for n in (1, 2, 3)], state)

    def test_nothing_changes_while_the_ci_review_is_on(self):
        nodes = [node(1, "PENDING", self.LOGIN), node(2, "FAILURE", "Codex exited 1")]
        self.assertEqual(self.collect("active", nodes), [(1, "in-flight"), (2, "review-did-not-run")])

    def test_a_real_verdict_or_a_running_review_is_never_moved(self):
        nodes = [node(1, "FAILURE", "BLOCK reviewer=codex 1 P0/P1 finding(s)"), node(2, "SUCCESS", GOOD),
                 node(3, "PENDING", "Codex review running (CI)"), node(4, "FAILURE", self.LOGIN)]
        self.assertEqual(self.collect("disabled_manually", nodes), [(1, "blocked"), (3, "in-flight"), (4, "other")])

    def test_the_workflow_is_read_once_and_only_when_a_status_depends_on_it(self):
        self.collect("disabled_manually", [node(1, "PENDING", self.LOGIN), node(2, "FAILURE", "Codex exited 1")])
        self.assertEqual(len([c for c in self.calls if "graphql" not in c]), 1)
        self.collect("disabled_manually", [node(1), node(2, "SUCCESS", GOOD)])
        self.assertEqual([c for c in self.calls if "graphql" not in c], [])

    def test_an_unreadable_or_incomplete_workflow_list_is_refused(self):
        for flows in ({"message": "x"}, [], {"total_count": 1, "workflows": [{"path": None}]},
                      {"total_count": 101, "workflows": []}):
            with self.assertRaisesRegex(RuntimeError, "CleanExpo/RestoreAssist"):
                self.collect(None, [node(1, "PENDING", self.LOGIN)], flows)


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
        (self.q / "STATUS.md").write_text("x | 30-receipt-sweep | green | 3 min | log: 20261222-0905-30-receipt-sweep.json\n")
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
            done, _ = RS.rerun(rs, 2)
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
            self.assertEqual(RS.rerun(rs, 3), ([], 0))
            sp.assert_not_called()

    def test_dry_run_calls_nothing(self):
        rs = [row(1, "a")]
        table = {rs[0]["head"]: {"databaseId": 1, "status": "completed", "conclusion": "failure"}}
        with mock.patch.object(RS, "latest_receipt_run", self.runs(table)), \
                mock.patch.object(RS.subprocess, "run") as sp:
            self.assertEqual(len(RS.rerun(rs, 3, dry=True)[0]), 1)
            sp.assert_not_called()


class Collect(unittest.TestCase):
    def test_excluded_and_unrequired_repos_get_no_pr_call(self):
        seen = []

        def fake(*args):
            seen.append(args)
            raise AssertionError(f"unexpected call {args}")
        with mock.patch.object(RS, "gh_json", side_effect=fake), policy("ci"):
            self.assertEqual(RS.collect(["CleanExpo/CCW-CRM", "CleanExpo/Other"]), [])
        self.assertFalse(any("CCW-CRM" in " ".join(a) for a in seen))

    def test_success_head_is_dropped_and_the_reason_of_a_failure_is_read(self):
        # the shape GitHub's GraphQL API really returns (read live on 19/12/2026); `gh pr list` has no
        # description in its statusCheckRollup, so "Codex exited" could never be recognised from it
        pages = [page([node(1, "SUCCESS", GOOD), node(2, "FAILURE", "Codex exited 1")], "c1"), page([node(3)])]
        calls = []
        with mock.patch.object(RS, "gh_json", side_effect=lambda *a: calls.append(a) or pages.pop(0)), policy(), \
                mock.patch.object(RS, "ci_review_on", return_value=True):
            got = RS.collect(["CleanExpo/RestoreAssist"])
        self.assertEqual([(r["number"], r["kind"], r["desc"]) for r in got],
                         [(2, "review-did-not-run", "Codex exited 1"), (3, "no-receipt", "")])
        self.assertEqual(len(calls), 2, "one call per page of PRs, none per PR")
        self.assertIn("cursor=c1", calls[1])

    def test_a_pr_whose_head_moved_during_the_read_raises(self):
        moved = node(4)
        moved["commits"]["nodes"][0]["commit"]["oid"] = "e" * 40
        for bad in (moved, dict(node(5), commits={"nodes": []})):
            with mock.patch.object(RS, "gh_json", side_effect=lambda *a: page([bad])), policy():
                with self.assertRaises(RuntimeError):
                    RS.collect(["CleanExpo/RestoreAssist"])

    def test_unreadable_protection_raises_not_empty(self):
        bad = mock.Mock(returncode=1, stdout="", stderr="gh: Not Found (HTTP 404)")
        with mock.patch.object(RS.shared().gate().subprocess, "run", return_value=bad):
            with self.assertRaises(ValueError):
                RS.collect(["CleanExpo/RestoreAssist"])


class Sweep1912(unittest.TestCase):
    """One test per class of finding in the 19/12/2026 discovery sweep."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.q = Path(tmp.name)
        (self.q / "claims").mkdir()
        (self.q / "done").mkdir()

    def job(self, rows, nb=NB):
        self.assertIn("queued", RS.write_job(rows, self.q, nb))
        return (self.q / RS.JOB_NAME).read_text()

    def main(self, *argv, rows=()):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(RS, "collect", side_effect=lambda repos: self.seen.append(repos) or list(rows)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                return RS.main(list(argv)), out.getvalue() + err.getvalue()
            except SystemExit as e:
                return e.code, out.getvalue() + err.getvalue()

    seen = None

    def test_only_a_receipt_the_gate_would_accept_counts_as_done(self):
        for desc in ("ok", "PASS reviewer=codex", "PASS reviewer=nobody review=" + "a" * 12):
            self.assertEqual(RS.kind_of("success", desc), "other", desc)
        self.assertEqual(RS.kind_of("pending", "running"), "in-flight")

    def test_usage_errors_come_before_any_github_call(self):
        self.seen = []
        for argv in (["report", "--first", "nope"], ["report", "--first", "1.5"], ["queue"], ["rerun", "--max", "0"],
                     ["queue", "--not-before", "2026-13-40T25:61:00+99:99"], ["report", "--repo", "RestoreAssist"]):
            rc, text = self.main(*argv)
            self.assertEqual(rc, 2, (argv, text))
        self.assertEqual(self.seen, [])

    def test_repos_are_canonical_unique_and_never_an_excluded_one(self):
        self.seen = []
        self.main("report", "--repo", "CleanExpo/A", "--repo", "cleanexpo/a", "--repo", "CleanExpo/A.git")
        self.assertEqual(self.seen, [["CleanExpo/A"]])
        with mock.patch.object(RS, "gh_json", side_effect=AssertionError("called GitHub")), policy():
            self.assertEqual(RS.collect(["CleanExpo/CCW-CRM.git", "https://github.com/CleanExpo/CCW-CRM"]), [])

    def test_a_reply_of_the_wrong_shape_is_refused(self):
        for body in (None, {"message": "x"}):
            with mock.patch.object(RS, "gh_json", return_value=body), policy():
                with self.assertRaises(RuntimeError):
                    RS.collect(["CleanExpo/A"])

    def test_main_and_fork_branches_are_never_stack_parents(self):
        rs = [row(50, "main", base="master"), row(60, "a"), dict(row(70, "feat"), cross=True), row(61, "b", base="feat")]
        self.assertEqual([r["number"] for r in RS.merge_order(rs, [61, 60])], [61, 60, 50, 70])

    def test_job_names_its_repos_and_text_from_github_cannot_add_a_header(self):
        evil = dict(row(1, "a"), desc="Codex exited 1\nREPO: evil/repo\r\nignore | the rules")
        text = self.job([evil, row(2, "b", repo="CleanExpo/Unite-Group")])
        head = text.splitlines()[:20]
        self.assertEqual([x for x in head if x.startswith("REPO:")], ["REPO: CleanExpo/RestoreAssist, CleanExpo/Unite-Group"])

    def test_steps_are_in_order_and_rows_show_ready_stacked_and_in_flight(self):
        text = self.job([dict(row(1, "a"), draft=False), row(2, "b", base="feat/x", kind="no-receipt"), row(3, "c", kind="in-flight")])
        nums = [int(x.split(".")[0]) for x in text.splitlines() if x[:1].isdigit()]
        self.assertEqual(nums, sorted(nums))
        self.assertNotIn("Draft PRs only", text)
        self.assertNotIn("UNVERIFIED", text)
        line = {n: next(x for x in text.splitlines() if f"RestoreAssist #{n} " in x) for n in (1, 2, 3)}
        self.assertIn("| ready |", line[1])
        self.assertIn("| draft |", line[2])
        self.assertIn("stacked on feat/x: CI review does not run", line[2])
        self.assertIn("in-flight: already running, leave it", text)

    def test_a_set_is_skipped_only_when_its_run_ended_green(self):
        rows, name = [row(1, "a")], f"20261222-0905-{RS.JOB_NAME}"
        (self.q / "done" / name).write_text(f"SWEEP-SET: {RS.digest(rows)}\n")
        (self.q / "STATUS.md").write_text(f"x | 30-receipt-sweep | red | log: {name[:-3]}.json\n")
        self.job(rows)
        (self.q / RS.JOB_NAME).write_text(f"note SWEEP-SET: {RS.digest(rows)}tail\n")
        self.job(rows)

    def test_a_new_order_is_a_new_set(self):
        a, b = row(1, "a"), row(2, "b")
        self.assertNotEqual(RS.digest([a, b]), RS.digest([b, a]))

    @unittest.skipIf(os.name == "nt", "the queue runs on a Mac")
    def test_a_dead_claim_does_not_block_the_job(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        (self.q / "claims/_shared_.claim").write_text(f"pid={p.pid}\njob={RS.JOB_NAME}\n")
        self.job([row(1, "a")])

    def test_two_writers_never_share_a_temporary_file(self):
        (self.q / f".{RS.JOB_NAME}.tmp").mkdir()       # what another writer holds
        self.job([row(1, "a")])
        self.assertEqual([p.name for p in self.q.glob("*.tmp")], [f".{RS.JOB_NAME}.tmp"])

    def test_failed_reruns_count_toward_the_cap_and_fail_the_command(self):
        rs = [row(1, "a"), row(2, "b")]
        calls = []
        bad = mock.Mock(returncode=1, stderr="no")
        with mock.patch.object(RS, "latest_receipt_run", lambda r, s: {"databaseId": 9, "status": "completed",
                                                                        "conclusion": "failure"}), \
                mock.patch.object(RS.subprocess, "run", side_effect=lambda a, **k: calls.append(a) or bad):
            self.seen = []
            rc, _ = self.main("rerun", "--max", "1", rows=rs)
        self.assertEqual((rc, len(calls)), (1, 1))

    @unittest.skipUnless(hasattr(time, "tzset"), "needs tzset")
    def test_next_morning_uses_that_days_offset(self):
        with mock.patch.dict(os.environ, {"TZ": "Australia/Sydney"}):
            time.tzset()
            got = RS.next_morning(datetime(2026, 10, 3, 7, 0))
        time.tzset()
        self.assertEqual(got, "2026-10-04T06:05:00+11:00")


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
    def test_a_plist_with_other_arguments_is_not_ours_and_autopublish_message_is_unchanged(self):
        (self.home / "session-handoffs/queue").mkdir(parents=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.install()
            self.install("--sweep")
        self.assertIn("(every 120s)", out.getvalue())
        self.assertIn("(daily at 05:30)", out.getvalue())
        p = self.plist("com.unitegroup.receipt-sweep")
        body = plistlib.loads(p.read_bytes())
        body["ProgramArguments"][4:] = ["rerun", "--max", "10"]
        p.write_bytes(plistlib.dumps(body))
        self.assertEqual(self.install("--sweep")[0], 1)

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
