import contextlib
import copy
import io
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import pr_merge_ready  # noqa: E402
from pr_merge_ready import evaluate  # noqa: E402

SHA = "a" * 40
RABBIT = {"author": {"login": "coderabbitai"}}
# What CodeRabbit leaves on every pull request it sees, drafts included: one comment, seconds after
# the pull request opens. RECENT is the repository's latest pull requests as fetch() attaches them.
RECENT = [{"number": n, "comments": {"nodes": [{"author": {"login": "vercel"}}, RABBIT]}} for n in (7, 8, 9)]
PR = {
    "state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN", "headRefOid": SHA,
    "comments": {"nodes": [RABBIT]},
    "timelineItems": {"nodes": []},  # opened ready: there is no ready-for-review event
    "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [
        {"isResolved": True, "path": "x.ts", "line": 1, "comments": {"nodes": []}}]},
    "reviews": {"nodes": [RABBIT]},
    "recentPullRequests": RECENT,
}
RUNS = [{"name": "Build Check", "status": "completed", "conclusion": "success"},
        {"name": "Smoke Test", "status": "completed", "conclusion": "skipped"}]
STATUSES = [{"context": "CodeRabbit", "state": "success", "description": "Review completed"}]


def run(pr=None, runs=None, statuses=None, head=None):
    return evaluate(pr or PR, RUNS if runs is None else runs, STATUSES if statuses is None else statuses, head,
                    workflow_runs=[])


class MergeReady(unittest.TestCase):
    def test_clean_pr_is_ready(self):
        self.assertEqual(run(head=SHA), ([], []))

    def test_open_thread_blocks_even_with_green_checks(self):
        pr = copy.deepcopy(PR)
        pr["mergeStateStatus"] = "BLOCKED"
        pr["reviewThreads"]["nodes"][0]["isResolved"] = False
        hard, _ = run(pr)
        self.assertEqual(len(hard), 1)
        self.assertIn("open thread x.ts:1", hard[0])

    def test_failed_and_running_checks(self):
        hard, pending = run(runs=RUNS + [{"name": "Lint", "status": "completed", "conclusion": "failure"},
                                         {"name": "E2E", "status": "in_progress", "conclusion": None}])
        self.assertEqual(hard, ["check failure: Lint"])
        self.assertEqual(pending, ["check running: E2E"])

    def test_coderabbit_not_started_on_head_is_pending(self):
        hard, pending = run(statuses=[])
        self.assertEqual(hard, [])
        self.assertEqual(len(pending), 1)

    def test_rate_limited_coderabbit_is_not_a_review(self):
        hard, _ = run(statuses=[{"context": "CodeRabbit", "state": "success", "description": "Review rate limited"}])
        self.assertEqual(len(hard), 1)
        self.assertIn("Review rate limited", hard[0])

    def test_draft_wrong_head_and_blocked_state(self):
        pr = copy.deepcopy(PR)
        pr["isDraft"] = True
        self.assertIn("PR is a draft", run(pr)[0])
        self.assertIn("expected bbbbbbbb", run(head="b" * 40)[0][0])
        pr = copy.deepcopy(PR)
        pr["mergeStateStatus"] = "BLOCKED"
        self.assertEqual(run(pr)[0], ["mergeStateStatus BLOCKED"])

    # A label-gated workflow (e.g. Protected paths) fails when the PR opens, then passes once the
    # founder labels it: two workflow runs of one workflow on one head. The later-TRIGGERED run is
    # the current answer, as GitHub's own rollup treats it. A rerun of the older run keeps its
    # original trigger time and payload, so it never supersedes the newer one.
    def _wf(self, suite, created, conclusion, completed, wf=7, name="Protected paths"):
        return {"name": name, "status": "completed", "conclusion": conclusion, "completed_at": completed,
                "app": {"slug": "github-actions"}, "check_suite": {"id": suite},
                "workflow": {"id": wf, "created_at": created}}

    def test_newer_triggered_green_run_supersedes_older_red_one(self):
        old = self._wf(1, "2026-10-20T07:42:04Z", "failure", "2026-10-20T09:50:32Z")  # rerun, finished last
        new = self._wf(2, "2026-10-20T09:47:13Z", "success", "2026-10-20T09:47:35Z")
        self.assertEqual(run(runs=RUNS + [old, new]), ([], []))

    def test_newer_triggered_red_run_still_blocks(self):
        old = self._wf(1, "2026-10-20T07:42:04Z", "success", "2026-10-20T07:43:00Z")
        new = self._wf(2, "2026-10-20T09:47:13Z", "failure", "2026-10-20T09:47:35Z")
        self.assertEqual(run(runs=RUNS + [old, new])[0], ["check failure: Protected paths"])

    def test_green_from_a_different_workflow_does_not_hide_a_red(self):
        red = self._wf(1, "2026-10-20T07:42:04Z", "failure", "2026-10-20T07:43:00Z", wf=7, name="Lint")
        green = self._wf(2, "2026-10-20T09:47:13Z", "success", "2026-10-20T09:47:35Z", wf=8, name="Lint")
        self.assertEqual(run(runs=RUNS + [red, green])[0], ["check failure: Lint"])

    def test_red_run_without_workflow_identity_is_never_superseded(self):
        red = {"name": "Ext", "status": "completed", "conclusion": "failure", "app": {"slug": "x"}}
        green = {"name": "Ext", "status": "completed", "conclusion": "success", "app": {"slug": "x"}}
        self.assertEqual(run(runs=RUNS + [red, green])[0], ["check failure: Ext"])


# UNI-3419. Pi-Dev-Ops pull request 1023, 15/11/2026: marked ready at 00:10:51Z, the ready line was
# printed about two minutes later, CodeRabbit's finding arrived at 00:18:10Z. CodeRabbit posts no
# "pending" status while it works: the head carries no CodeRabbit status at all until the review
# ends, then one success status "Review completed". These tests drive main() through a stand-in
# for `gh`, so the same file runs against the old script (which reports ready) and the new one.
READY_AT = "2026-11-15T00:10:51Z"
JUST_READIED = {  # no CodeRabbit review yet, zero open threads, merge state CLEAN
    "state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN", "headRefOid": SHA,
    "comments": {"nodes": [{"author": {"login": "vercel"}}, RABBIT]},
    "timelineItems": {"nodes": [{"createdAt": READY_AT}]},
    "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
    "reviews": {"nodes": []},
}
OTHER_STATUSES = [  # the two statuses the head did carry at that moment
    {"context": "Vercel", "state": "success", "description": "Deployment has completed",
     "updated_at": "2026-11-14T23:40:13Z"},
    {"context": "Pi-Dev-Ops - Pi-Dev-Ops", "state": "success", "description": "Success",
     "updated_at": "2026-11-14T23:58:20Z"}]


def rabbit_status(description, updated_at, state="success"):
    return {"context": "CodeRabbit", "state": state, "description": description, "updated_at": updated_at}


REVIEWED = OTHER_STATUSES + [rabbit_status("Review completed", "2026-11-15T00:18:17Z")]


class FakeGitHub:
    """Stands in for pr_merge_ready.gh. `polls` is one status list per poll; the last one repeats."""

    def __init__(self, pr=None, polls=(OTHER_STATUSES,), recent=None, status_count=None, drop=None):
        self.pr = JUST_READIED if pr is None else pr
        self.recent = RECENT if recent is None else recent
        self.polls, self.status_count, self.drop, self.reads = list(polls), status_count, drop, 0

    def __call__(self, args):
        path = args[1]
        if path == "graphql":
            self.reads += 1
            repository = {"pullRequests": {"nodes": copy.deepcopy(self.recent)},
                          "pullRequest": copy.deepcopy(self.pr)}
            if self.drop:
                del repository[self.drop]
            return {"data": {"repository": repository}}
        if "/check-runs" in path:
            return {"total_count": len(RUNS), "check_runs": copy.deepcopy(RUNS)}
        if "/status?" in path:
            statuses = copy.deepcopy(self.polls[min(self.reads, len(self.polls)) - 1])
            count = len(statuses) if self.status_count is None else self.status_count
            return {"state": "success" if statuses else "pending", "total_count": count, "statuses": statuses}
        if "/actions/runs" in path:
            return {"total_count": 0, "workflow_runs": []}
        raise AssertionError(f"unexpected gh call: {args}")


class Clock:
    """time.time and time.sleep for the wait loop: sleeping moves the clock, nothing really waits."""

    def __init__(self):
        self.now, self.sleeps = 1000.0, []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def run_main(github, wait=0):
    clock, out = Clock(), io.StringIO()
    argv = ["pr_merge_ready.py", "--repo", "o/r", "--pr", "1", "--head", SHA, "--wait", str(wait)]
    with mock.patch.object(pr_merge_ready, "gh", github), mock.patch.object(sys, "argv", argv), \
            mock.patch.object(pr_merge_ready.time, "time", clock.time), \
            mock.patch.object(pr_merge_ready.time, "sleep", clock.sleep), contextlib.redirect_stdout(out):
        code = pr_merge_ready.main()
    return code, out.getvalue(), clock


class CodeRabbitEvidence(unittest.TestCase):
    def test_just_readied_head_without_coderabbit_status_is_not_ready(self):
        code, out, _ = run_main(FakeGitHub())
        self.assertEqual(code, 1, out)
        self.assertIn("PR_MERGE_NOT_READY", out)
        self.assertIn(f"CodeRabbit has not reviewed head {SHA[:8]}", out)
        self.assertIn("no CodeRabbit status", out)

    def test_wait_keeps_polling_until_the_review_completes(self):
        github = FakeGitHub(polls=[OTHER_STATUSES, OTHER_STATUSES, REVIEWED])
        code, out, clock = run_main(github, wait=900)
        self.assertEqual(code, 0, out)
        self.assertEqual(clock.sleeps, [30, 30])
        self.assertIn("PR_MERGE_READY", out)
        self.assertIn("coderabbit=reviewed", out)

    def test_window_ending_without_the_review_exits_1_and_names_what_is_missing(self):
        github = FakeGitHub()
        code, out, clock = run_main(github, wait=90)
        self.assertEqual(code, 1, out)
        self.assertEqual(clock.sleeps, [30, 30, 30])
        self.assertEqual(github.reads, 4)
        self.assertIn(f"CodeRabbit has not reviewed head {SHA[:8]}", out)

    def test_coderabbit_seen_only_on_other_recent_pull_requests_is_still_required(self):
        pr = copy.deepcopy(JUST_READIED)
        pr["comments"]["nodes"] = []
        code, out, _ = run_main(FakeGitHub(pr=pr))
        self.assertEqual(code, 1, out)
        self.assertIn("CodeRabbit has not reviewed head", out)

    def test_repository_without_coderabbit_is_ready_and_the_line_says_so(self):
        pr = copy.deepcopy(JUST_READIED)
        pr["comments"]["nodes"] = [{"author": {"login": "vercel"}}]
        recent = [{"number": n, "comments": {"nodes": [{"author": None}, {"author": {"login": "vercel"}}]}}
                  for n in (7, 8, 9)]
        code, out, _ = run_main(FakeGitHub(pr=pr, recent=recent))
        self.assertEqual(code, 0, out)
        self.assertIn("coderabbit=not-detected(0 of 3 recent pull requests)", out)

    def test_a_partial_status_page_is_unreadable_never_ready(self):
        code, out, _ = run_main(FakeGitHub(polls=[REVIEWED], status_count=4))
        self.assertEqual(code, 2, out)
        self.assertIn("PR_MERGE_UNREADABLE", out)

    def test_an_answer_without_the_recent_pull_requests_is_unreadable_never_ready(self):
        pr = copy.deepcopy(JUST_READIED)
        pr["comments"]["nodes"] = []  # nothing on this pull request says CodeRabbit is in use
        code, out, _ = run_main(FakeGitHub(pr=pr, drop="pullRequests"))
        self.assertEqual(code, 2, out)
        self.assertIn("PR_MERGE_UNREADABLE", out)

    # RestoreAssist 2541: reviewed at 2026-11-12T01:51:36Z, then set to draft and marked ready again
    # on the same head. CodeRabbit does not review a commit twice, so the status never moves; the
    # review of this exact commit is still the evidence.
    def test_completed_review_of_this_head_from_before_the_last_ready_event_counts(self):
        statuses = OTHER_STATUSES + [rabbit_status("Review completed", "2026-11-14T22:00:00Z")]
        code, out, _ = run_main(FakeGitHub(polls=[statuses]))
        self.assertEqual(code, 0, out)
        self.assertIn("coderabbit=reviewed", out)

    # Pi-Dev-Ops 1020: "Review skipped: draft pull request" at 02:15:37Z, marked ready 02:17:28Z,
    # "Review completed" 02:24:16Z. The skip was true of the draft; it says nothing about the head
    # once ready, so it is waited through, not read as CodeRabbit's answer.
    def test_a_skip_status_from_before_the_ready_event_is_pending(self):
        stale = OTHER_STATUSES + [rabbit_status("Review skipped: draft pull request", "2026-11-14T23:52:49Z")]
        pr = dict(JUST_READIED, recentPullRequests=RECENT)
        hard, pending = evaluate(pr, RUNS, stale, SHA, workflow_runs=[])
        self.assertEqual(hard, [])
        self.assertEqual(len(pending), 1)
        self.assertIn("since the pull request was marked ready", pending[0])
        code, out, clock = run_main(FakeGitHub(polls=[stale, REVIEWED]), wait=900)
        self.assertEqual((code, clock.sleeps), (0, [30]), out)

    def test_a_skip_status_from_after_the_ready_event_is_final(self):
        skipped = OTHER_STATUSES + [rabbit_status("Review skipped: 313 files exceed the limit of 100",
                                                  "2026-11-15T00:11:05Z")]
        code, out, clock = run_main(FakeGitHub(polls=[skipped]), wait=900)
        self.assertEqual((code, clock.sleeps), (1, []), out)
        self.assertIn("CodeRabbit did not review head", out)

    def test_a_status_time_that_cannot_be_read_is_unreadable_never_ready(self):
        odd = OTHER_STATUSES + [rabbit_status("Review skipped: draft pull request", "yesterday")]
        code, out, _ = run_main(FakeGitHub(polls=[odd]))
        self.assertEqual(code, 2, out)
        self.assertIn("PR_MERGE_UNREADABLE", out)


if __name__ == "__main__":
    unittest.main()
