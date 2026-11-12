import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
from pr_merge_ready import evaluate  # noqa: E402

SHA = "a" * 40
PR = {
    "state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN", "headRefOid": SHA,
    "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [
        {"isResolved": True, "path": "x.ts", "line": 1, "comments": {"nodes": []}}]},
    "reviews": {"nodes": [{"author": {"login": "coderabbitai"}}]},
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


if __name__ == "__main__":
    unittest.main()
