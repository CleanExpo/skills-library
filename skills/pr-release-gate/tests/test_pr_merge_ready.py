import contextlib
import copy
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import pr_merge_ready  # noqa: E402
from pr_merge_ready import evaluate  # noqa: E402

SHA = "a" * 40
PUBLISHER = 161467050  # the account pr_release_gate.py publish posts as (gh api user)


def receipt(description="PASS reviewer=codex review=bffd795cb92f", state="success", creator=PUBLISHER):
    """The status pr_release_gate.py publish writes on the exact head (Unite-Group #1409, 16/11/2026),
    as the status LIST endpoint returns it: with its creator."""
    return {"context": "nexus/release-receipt", "state": state, "description": description,
            "creator": {"id": creator, "login": "gate" if creator == PUBLISHER else "someone-else"}}


def pr_with(receipts):
    return dict(PR, receiptStatuses=receipts)


PR = {
    "state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN", "headRefOid": SHA,
    "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [
        {"isResolved": True, "path": "x.ts", "line": 1, "comments": {"nodes": []}}]},
    "receiptStatuses": [receipt()], "publisherId": PUBLISHER,
}
RUNS = [{"name": "Build Check", "status": "completed", "conclusion": "success"},
        {"name": "Smoke Test", "status": "completed", "conclusion": "skipped"}]


def combined(r):
    """The same status as the combined-status endpoint returns it: no creator."""
    return {k: r[k] for k in ("context", "state", "description")}


STATUSES = [combined(receipt())]


def run(pr=None, runs=None, statuses=None, head=None):
    return evaluate(pr or PR, RUNS if runs is None else runs, STATUSES if statuses is None else statuses, head,
                    workflow_runs=[])


class CursorCheckApps(unittest.TestCase):
    def test_cursor_queued_check_is_ignored(self):
        check = {"name": "Cursor Bugbot", "status": "queued", "conclusion": None,
                 "app": {"slug": "cursor"}}
        self.assertEqual(pr_merge_ready.check_blockers([check], [], []), ([], []))

    def test_cursor_in_progress_check_is_ignored(self):
        check = {"name": "Cursor Approval Agent: Pull Request Router and Approver",
                 "status": "in_progress", "conclusion": None, "app": {"slug": "cursor"}}
        self.assertEqual(pr_merge_ready.check_blockers([check], [], []), ([], []))

    def test_cursor_failed_check_is_ignored(self):
        check = {"name": "Cursor Security Agent: Security Reviewer", "status": "completed",
                 "conclusion": "failure", "app": {"slug": "cursor"}}
        self.assertEqual(pr_merge_ready.check_blockers([check], [], []), ([], []))

    def test_cursor_name_from_other_app_is_pending(self):
        check = {"name": "Cursor Bugbot", "status": "in_progress", "conclusion": None,
                 "app": {"slug": "github-actions"}}
        self.assertEqual(pr_merge_ready.check_blockers([check], [], []),
                         ([], ["check running: Cursor Bugbot"]))

    def test_check_without_app_is_judged_normally(self):
        for app_fields in ({}, {"app": None}, {"app": {}}):
            for status, conclusion, expected in (
                    ("queued", None, ([], ["check running: Cursor Bugbot"])),
                    ("in_progress", None, ([], ["check running: Cursor Bugbot"])),
                    ("completed", "failure", (["check failure: Cursor Bugbot"], [])),
                    ("completed", "success", ([], []))):
                with self.subTest(app_fields=app_fields, status=status, conclusion=conclusion):
                    check = {"name": "Cursor Bugbot", "status": status,
                             "conclusion": conclusion, **app_fields}
                    self.assertEqual(pr_merge_ready.check_blockers([check], [], []), expected)


class MergeReady(unittest.TestCase):
    def test_clean_pr_is_ready(self):
        self.assertEqual(run(head=SHA), ([], []))

    def test_unstable_with_in_progress_cursor_check_is_ready(self):
        pr = dict(PR, mergeStateStatus="UNSTABLE")
        cursor = {"name": "Cursor Bugbot", "status": "in_progress", "conclusion": None,
                  "app": {"slug": "cursor"}}
        self.assertEqual(run(pr, runs=RUNS + [cursor], head=SHA), ([], []))

    def test_unstable_with_every_check_green_still_blocks(self):
        pr = dict(PR, mergeStateStatus="UNSTABLE")
        self.assertEqual(run(pr, head=SHA), (["mergeStateStatus UNSTABLE"], []))

    def test_unstable_with_failed_cursor_name_from_actions_still_blocks(self):
        pr = dict(PR, mergeStateStatus="UNSTABLE")
        check = {"name": "Cursor Bugbot", "status": "completed", "conclusion": "failure",
                 "app": {"slug": "github-actions"}}
        self.assertEqual(run(pr, runs=RUNS + [check], head=SHA),
                         (["check failure: Cursor Bugbot"], []))

    def test_blocked_with_in_progress_cursor_check_still_blocks(self):
        pr = dict(PR, mergeStateStatus="BLOCKED")
        cursor = {"name": "Cursor Bugbot", "status": "in_progress", "conclusion": None,
                  "app": {"slug": "cursor"}}
        self.assertEqual(run(pr, runs=RUNS + [cursor], head=SHA),
                         (["mergeStateStatus BLOCKED"], []))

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


# Founder, 16/11/2026: "USE CODEX, and stop using CODERABBIT". Unite-Group #1409 head 0416b072 was
# CLEAN with a published Codex receipt, and the old check still said NOT_READY because CodeRabbit's
# status read "Review rate limited". Codex's SHA-bound review, attested by the release receipt, is
# the review READY needs; CodeRabbit's status is ignored whatever it says.
class CodexNotCodeRabbit(unittest.TestCase):
    def test_coderabbit_rate_limited_does_not_block(self):
        rabbit = {"context": "CodeRabbit", "state": "success", "description": "Review rate limited"}
        self.assertEqual(run(statuses=STATUSES + [rabbit], head=SHA), ([], []))

    def test_coderabbit_pending_or_failed_does_not_block(self):
        for state in ("pending", "failure", "error"):
            rabbit = {"context": "CodeRabbit", "state": state, "description": "x"}
            with self.subTest(state=state):
                self.assertEqual(run(statuses=STATUSES + [rabbit], head=SHA), ([], []))

    def test_coderabbit_absent_does_not_block(self):
        self.assertEqual(run(statuses=STATUSES, head=SHA), ([], []))

    def test_missing_codex_receipt_is_pending(self):
        hard, pending = run(pr_with([]), statuses=[], head=SHA)
        self.assertEqual(hard, [])
        self.assertEqual(len(pending), 1)
        self.assertIn(f"no independent release receipt on head {SHA[:8]}", pending[0])

    def test_receipt_from_other_reviewer_blocks(self):
        for desc in ("PASS reviewer=kimi review=0123456789ab", "PASS reviewer=codexish review=0123456789ab",
                     "", "FAIL reviewer=codex review=0123456789ab"):
            with self.subTest(desc=desc):
                r = receipt(desc)
                hard, _ = run(pr_with([r]), statuses=[combined(r)], head=SHA)
                self.assertEqual(len(hard), 1)
                self.assertIn("not a registered subscription review PASS", hard[0])

    # Codex review of d62de9b9, finding 1: the publisher always writes "review=<12 hex>", so a bare
    # label or any other shape is not a published receipt.
    def test_bare_or_junk_codex_label_blocks(self):
        for desc in ("PASS reviewer=codex", "PASS reviewer=codex review=0123456789ab extra",
                     "PASS reviewer=codex review=0123456789", "PASS reviewer=codex review=0123456789AB",
                     " PASS reviewer=codex review=0123456789ab"):
            with self.subTest(desc=desc):
                r = receipt(desc)
                hard, _ = run(pr_with([r]), statuses=[combined(r)], head=SHA)
                self.assertEqual(len(hard), 1, hard)
                self.assertIn("not a registered subscription review PASS", hard[0])

    # Codex review of d62de9b9, finding 2: a same-context status from any other writer proves nothing.
    def test_receipt_from_foreign_creator_blocks(self):
        r = receipt(creator=0)
        hard, _ = run(pr_with([r]), statuses=[combined(r)], head=SHA)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("was not created by the gate publisher (created by someone-else)", hard[0])

    def test_only_the_latest_receipt_counts(self):
        older_good, newer_foreign = receipt(), receipt(creator=0)
        hard, _ = run(pr_with([newer_foreign, older_good]), statuses=[combined(newer_foreign)], head=SHA)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("not created by the gate publisher", hard[0])

    def test_failed_receipt_blocks(self):
        for state in ("failure", "error", "weird", None):
            r = receipt(state=state)
            with self.subTest(state=state):
                hard, _ = run(pr_with([r]), statuses=[combined(r)], head=SHA)
                self.assertEqual(len(hard), 1, hard)
                self.assertIn(f"release receipt on head {SHA[:8]} is ", hard[0])

    def test_pending_receipt_is_pending(self):
        r = receipt(state="pending")
        hard, pending = run(pr_with([r]), statuses=[combined(r)], head=SHA)
        self.assertEqual(hard, [])
        self.assertEqual(pending, [f"release receipt on head {SHA[:8]} is pending"])

    # Codex review of 47820c31: the list said a newer receipt was pending or failed while the combined
    # answer still carried the older success, and READY came out. The receipt has one reader now.
    def test_newer_non_success_receipt_wins_over_combined_success(self):
        old_ok = receipt()
        for state in ("pending", "failure", "error"):
            with self.subTest(state=state):
                hard, pending = run(pr_with([receipt(state=state), old_ok]), statuses=[combined(old_ok)], head=SHA)
                self.assertNotEqual((hard, pending), ([], []))
                self.assertTrue(any("changed between reads" in b for b in pending), pending)

    # Codex review of 975364f3 (kind K2 again): the list said success, the LATER combined read said
    # failed, and READY came out. Two reads that disagree, either way round, are never judged.
    def test_reads_that_disagree_either_way_are_never_ready(self):
        ok = receipt()
        cases = {
            "list ok, combined failed": ([ok], [combined(receipt(state="failure"))]),
            "list ok, combined pending": ([ok], [combined(receipt(state="pending"))]),
            "list ok, combined other text": ([ok], [combined(receipt("PASS reviewer=codex review=ffffffffffff"))]),
            "list ok, combined none": ([ok], []),
            "list none, combined ok": ([], [combined(ok)]),
        }
        for name, (listed, comb) in cases.items():
            with self.subTest(name):
                hard, pending = run(pr_with(listed), statuses=comb, head=SHA)
                self.assertNotEqual((hard, pending), ([], []))
                self.assertTrue(any("changed between reads" in b for b in pending), (hard, pending))

    def test_reads_that_agree_are_judged(self):
        self.assertEqual(run(head=SHA), ([], []))

    def test_codex_receipt_on_clean_head_is_ready(self):
        self.assertEqual(run(head=SHA), ([], []))

    def test_codex_rule_uses_the_publishers_own_shape(self):
        # One owner: the receipt shape and publisher come from receipt_autopublish, not a copy.
        import receipt_autopublish
        self.assertIs(pr_merge_ready.RECEIPT_DESCRIPTION, receipt_autopublish.RECEIPT_DESCRIPTION)
        self.assertIs(pr_merge_ready.publisher_id, receipt_autopublish.publisher_id)
        self.assertEqual(pr_merge_ready.RECEIPT_CONTEXT, "nexus/release-receipt")

    def test_check_blockers_ignores_coderabbit_for_ci_wait_too(self):
        rabbit = {"context": "CodeRabbit", "state": "pending", "description": "x"}
        self.assertEqual(pr_merge_ready.check_blockers(RUNS, [rabbit], []), ([], []))


OTHER_STATUSES = [{"context": "Vercel", "state": "success", "description": "Deployment has completed",
                   "creator": {"id": 9, "login": "vercel"}}]
RECEIPTED = [receipt()] + OTHER_STATUSES  # status lists are newest first


class FakeGitHub:
    """Stands in for pr_merge_ready.gh. `polls` is one status list per poll, newest first, as the status
    list endpoint returns it; the combined endpoint gets the same statuses without their creator."""

    def __init__(self, pr=None, polls=(OTHER_STATUSES,), status_count=None, combined_polls=None):
        self.pr = {k: v for k, v in (PR if pr is None else pr).items()
                   if k not in ("receiptStatuses", "publisherId")}  # fetch() adds these itself
        self.polls, self.status_count, self.reads = list(polls), status_count, 0
        self.combined_polls = combined_polls  # a combined answer that disagrees with the list

    def _current(self):
        return copy.deepcopy(self.polls[min(self.reads, len(self.polls)) - 1])

    def __call__(self, args):
        path = args[1]
        if path == "graphql":
            self.reads += 1
            return {"data": {"repository": {"pullRequest": copy.deepcopy(self.pr)}}}
        if "/actions/jobs/" in path:  # it ran and failed; test_never_started.py covers one that never started
            return {"steps": [{"name": "Set up job"}], "runner_name": "runner-1"}
        if "/annotations?" in path:  # checked before "/check-runs", which its path also holds
            raise AssertionError(f"no annotations expected without a declaration: {args}")
        if "/check-runs" in path:
            return {"total_count": len(RUNS), "check_runs": copy.deepcopy(RUNS)}
        if "/statuses?" in path:
            return self._current()
        if "/status?" in path:
            source = self._current() if self.combined_polls is None else copy.deepcopy(
                self.combined_polls[min(self.reads, len(self.combined_polls)) - 1])
            statuses = [combined(s) for s in source]
            count = len(statuses) if self.status_count is None else self.status_count
            return {"state": "success" if statuses else "pending", "total_count": count, "statuses": statuses}
        if "/actions/runs" in path:
            return {"total_count": 0, "workflow_runs": []}
        if "/contents/.github/pr-release-gate-founder-steps" in path:  # no declaration: the answer almost every repository gives
            raise pr_merge_ready.ReadError("gh api repos/o/r/contents exit 1: gh: Not Found (HTTP 404)", status=404)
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
            mock.patch.object(pr_merge_ready, "publisher_id", lambda: PUBLISHER), \
            mock.patch.object(pr_merge_ready.time, "time", clock.time), \
            mock.patch.object(pr_merge_ready.time, "sleep", clock.sleep), contextlib.redirect_stdout(out):
        code = pr_merge_ready.main()
    return code, out.getvalue(), clock


class MainLoop(unittest.TestCase):
    def test_head_without_receipt_is_not_ready(self):
        code, out, _ = run_main(FakeGitHub())
        self.assertEqual(code, 1, out)
        self.assertIn("PR_MERGE_NOT_READY", out)
        self.assertIn(f"no independent release receipt on head {SHA[:8]}", out)

    def test_wait_keeps_polling_until_the_receipt_is_published(self):
        code, out, clock = run_main(FakeGitHub(polls=[OTHER_STATUSES, OTHER_STATUSES, RECEIPTED]), wait=900)
        self.assertEqual(code, 0, out)
        self.assertEqual(clock.sleeps, [30, 30])
        self.assertIn("PR_MERGE_READY", out)
        self.assertIn("review=codex", out)
        self.assertNotIn("coderabbit", out.lower())

    def test_window_ending_without_the_receipt_exits_1_and_names_what_is_missing(self):
        github = FakeGitHub()
        code, out, clock = run_main(github, wait=90)
        self.assertEqual(code, 1, out)
        self.assertEqual(clock.sleeps, [30, 30, 30])
        self.assertEqual(github.reads, 4)
        self.assertIn("no independent release receipt", out)

    def test_rate_limited_coderabbit_with_codex_receipt_is_ready(self):
        rabbit = {"context": "CodeRabbit", "state": "success", "description": "Review rate limited"}
        rabbit["creator"] = {"id": 7, "login": "coderabbitai[bot]"}
        code, out, _ = run_main(FakeGitHub(polls=[RECEIPTED + [rabbit]]))
        self.assertEqual(code, 0, out)
        self.assertIn("PR_MERGE_READY", out)

    def test_divergent_reads_through_main_are_not_ready(self):
        for state, code_want in (("pending", 1), ("failure", 1)):
            with self.subTest(state=state):
                listed = [receipt(state=state), receipt()] + OTHER_STATUSES
                code, out, _ = run_main(FakeGitHub(polls=[listed], combined_polls=[RECEIPTED]))
                self.assertEqual(code, code_want, out)
                self.assertIn(f"release receipt on head {SHA[:8]} is {state}", out)

    def test_later_combined_failure_through_main_is_not_ready(self):
        # The reproduction from the 975364f3 review: list read first says success, combined read
        # second says failure (published in between).
        failed_later = [receipt(state="failure")] + OTHER_STATUSES
        code, out, _ = run_main(FakeGitHub(polls=[RECEIPTED], combined_polls=[failed_later]))
        self.assertEqual(code, 1, out)
        self.assertIn("changed between reads", out)

    def test_wait_reads_again_until_the_reads_agree(self):
        failed_later = [receipt(state="failure")] + OTHER_STATUSES
        github = FakeGitHub(polls=[RECEIPTED], combined_polls=[failed_later, RECEIPTED])
        code, out, clock = run_main(github, wait=900)
        self.assertEqual((code, clock.sleeps), (0, [30]), out)
        self.assertIn("PR_MERGE_READY", out)

    def test_foreign_receipt_through_main_is_not_ready(self):
        code, out, _ = run_main(FakeGitHub(polls=[[receipt(creator=0)] + OTHER_STATUSES]))
        self.assertEqual(code, 1, out)
        self.assertIn("not created by the gate publisher", out)

    def test_unknown_publisher_is_unreadable_never_ready(self):
        def broken():
            raise RuntimeError("could not establish the authenticated GitHub account")
        clock, out = Clock(), io.StringIO()
        argv = ["pr_merge_ready.py", "--repo", "o/r", "--pr", "1"]
        with mock.patch.object(pr_merge_ready, "gh", FakeGitHub(polls=[RECEIPTED])), \
                mock.patch.object(sys, "argv", argv), mock.patch.object(pr_merge_ready, "publisher_id", broken), \
                contextlib.redirect_stdout(out):
            code = pr_merge_ready.main()
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("PR_MERGE_UNREADABLE", out.getvalue())

    def test_a_partial_status_page_is_unreadable_never_ready(self):
        code, out, _ = run_main(FakeGitHub(polls=[RECEIPTED], status_count=4))
        self.assertEqual(code, 2, out)
        self.assertIn("PR_MERGE_UNREADABLE", out)


def run_verdict(github, head=SHA, publisher=lambda: PUBLISHER):
    with mock.patch.object(pr_merge_ready, "gh", github), \
            mock.patch.object(pr_merge_ready, "publisher_id", publisher):
        return pr_merge_ready.verdict("o/r", 1, head)


class Verdict(unittest.TestCase):
    """verdict() is how a caller that reports on many PRs (the PR shepherd) reads the rule: one
    word, so no caller works out "ready" from the blocker lists a second time (UNI-3620)."""

    def github(self, **change):
        return FakeGitHub(pr=dict(PR, **change), polls=[RECEIPTED])

    def test_verdict_clean_pr_is_ready(self):
        self.assertEqual(run_verdict(self.github()), ("ready", SHA, []))

    def test_verdict_and_the_command_line_always_agree(self):
        cases = {"clean": self.github, "blocked": lambda: self.github(mergeStateStatus="BLOCKED"),
                 "draft": lambda: self.github(isDraft=True, mergeStateStatus="BLOCKED"),
                 "merge state unknown": lambda: self.github(mergeStateStatus="UNKNOWN"),
                 "closed": lambda: self.github(state="CLOSED"), "no receipt": FakeGitHub,
                 "partial page": lambda: FakeGitHub(polls=[RECEIPTED], status_count=4),
                 "no such PR": lambda: (lambda args: {"data": {"repository": None}})}
        for name, github in cases.items():
            with self.subTest(name):
                code, out, _ = run_main(github())
                state = run_verdict(github())[0]
                self.assertEqual((state == "ready", state == "unreadable"), (code == 0, code == 2), out)

    def test_verdict_draft_that_passes_everything_else_is_draft_only_never_ready(self):
        for merge_state in ("BLOCKED", "DRAFT", "CLEAN"):
            with self.subTest(merge_state):
                self.assertEqual(run_verdict(self.github(isDraft=True, mergeStateStatus=merge_state)),
                                 ("draft_only", SHA, ["PR is a draft"]))

    def test_verdict_draft_in_any_other_merge_state_is_not_ready(self):
        # evaluate() does not judge the merge state once something else blocks, so a draft that
        # conflicts with main would otherwise look like "only a draft".
        for merge_state in ("DIRTY", "BEHIND", "UNSTABLE", "HAS_HOOKS", "SOMETHING_NEW"):
            with self.subTest(merge_state):
                self.assertEqual(run_verdict(self.github(isDraft=True, mergeStateStatus=merge_state)),
                                 ("not_ready", SHA, ["PR is a draft", f"mergeStateStatus {merge_state}"]))

    def test_verdict_draft_with_anything_else_wrong_is_not_ready(self):
        threaded = copy.deepcopy(PR)
        threaded.update(isDraft=True, mergeStateStatus="BLOCKED")
        threaded["reviewThreads"]["nodes"][0]["isResolved"] = False
        for name, github in (("open thread", FakeGitHub(pr=threaded, polls=[RECEIPTED])),
                             ("no receipt", FakeGitHub(pr=dict(PR, isDraft=True, mergeStateStatus="BLOCKED"))),
                             ("merge state unknown", self.github(isDraft=True, mergeStateStatus="UNKNOWN"))):
            with self.subTest(name):
                state, head, why = run_verdict(github)
                self.assertEqual((state, head), ("not_ready", SHA))
                self.assertIn("PR is a draft", why)
                self.assertGreater(len(why), 1)

    def test_verdict_not_ready_names_hard_and_pending_blockers(self):
        state, head, why = run_verdict(FakeGitHub(), head="b" * 40)
        self.assertEqual((state, head), ("not_ready", SHA))
        self.assertIn("head is aaaaaaaa, expected bbbbbbbb", why)
        self.assertTrue(any("no independent release receipt" in w for w in why), why)

    def test_verdict_failed_or_wrong_shape_read_is_unreadable_never_ready_or_not_ready(self):
        def down(args):
            raise pr_merge_ready.ReadError("gh api graphql exit 1: HTTP 502")

        def no_account():
            raise RuntimeError("could not establish the authenticated GitHub account")
        for name, github, publisher in (("gh failed", down, lambda: PUBLISHER),
                                        ("no such PR", lambda args: {"data": {"repository": None}}, lambda: PUBLISHER),
                                        ("partial page", FakeGitHub(polls=[RECEIPTED], status_count=4), lambda: PUBLISHER),
                                        ("unknown publisher", self.github(), no_account)):
            with self.subTest(name):
                state, head, why = run_verdict(github, publisher=publisher)
                self.assertEqual((state, head, len(why)), ("unreadable", None, 1), why)


FIXTURE = pathlib.Path(__file__).resolve().parent / "fixtures" / "ra_migration_founder_step.json"
# The annotation title the check writes only when it is red for the designed reason (migration not applied).
MARKER = "Founder step: migration not applied on production"
MIGRATION = "Migration applied on production"
DECLARED = ("Migration merge gate", MIGRATION, MARKER)
WORKFLOW_FILE = ".github/workflows/migration-merge-gate.yml"  # the path its workflow runs carry
BLOB = "b" * 40  # the workflow file's blob on the default branch


def blob(sha=BLOB, path=WORKFLOW_FILE):
    """The contents-API answer for one file: GitHub names its blob in `sha`."""
    return {"type": "file", "encoding": "base64", "path": path, "sha": sha, "content": ""}


def designed_red_head():
    """A real migration pull request head, without its unrelated startup failures."""
    import json
    data = json.loads(FIXTURE.read_text())
    return data["check_runs"], [w for w in data["workflow_runs"] if w["conclusion"] != "startup_failure"]


def marked(runs, titles=frozenset({MARKER})):
    """Copies of the runs with the annotation titles read_founder_markers attaches to the declared check,
    for tests that call evaluate or classify_checks directly."""
    return [dict(r, annotation_titles=titles, workflow_pinned=True) if r["name"] == MIGRATION else r
            for r in runs]


def step_json(workflow=DECLARED[0], check=DECLARED[1], marker=DECLARED[2], **extra):
    return dict({"workflow": workflow, "check": check, "marker": marker}, **extra)


class FounderGitHub(FakeGitHub):
    """FakeGitHub answering with the real migration head and a founder-step declaration."""

    def __init__(self, declared=(DECLARED,), full=False, notes_by=None, files=None, workflow_url=WORKFLOW_FILE, **kw):
        """full keeps the head's three unrelated startup_failure workflow runs. notes_by serves
        annotation pages by (check-run id, page); an answer that is an exception is raised. By
        default each declared-name run has one page: the runner's note and the marker."""
        super().__init__(**kw)
        self.declared = declared
        if full:
            data = json.loads(FIXTURE.read_text())
            self.runs, self.wf = data["check_runs"], data["workflow_runs"]
        else:
            self.runs, self.wf = designed_red_head()
        two_notes = [{"title": "", "message": "Process completed with exit code 1."},
                     {"title": MARKER, "message": "red by design"}]
        self.notes_by = notes_by if notes_by is not None else {
            (r["id"], 1): two_notes for r in self.runs if r["name"] == MIGRATION}
        self.notes_read = []
        # The workflow file as the default branch ("base") and the head ("head") hold it; an answer
        # that is an exception is raised. By default both are the same blob: the PR leaves it alone.
        self.files = files if files is not None else {"base": blob(), "head": blob()}
        self.file_reads = []
        self.workflow_url = workflow_url  # the file's path as it appears in the request (URL-encoded)

    def __call__(self, args):
        import base64
        import re
        path = args[1]
        if "/annotations?" in path:  # before "/check-runs", which this path also holds
            m = re.fullmatch(r"repos/o/r/check-runs/([0-9]+)/annotations\?per_page=100&page=([0-9]+)", path)
            key = (int(m.group(1)), int(m.group(2))) if m else None
            if key not in self.notes_by:
                raise AssertionError(f"annotations request not served: {args}")
            self.notes_read.append(key)
            answer = self.notes_by[key]
            if isinstance(answer, Exception):
                raise answer
            return copy.deepcopy(answer)
        if "/check-runs" in path:
            return {"total_count": len(self.runs), "check_runs": copy.deepcopy(self.runs)}
        if "/actions/runs" in path:
            return {"total_count": len(self.wf), "workflow_runs": copy.deepcopy(self.wf)}
        if "/contents/.github/workflows/" in path:
            m = re.fullmatch(r"repos/o/r/contents/([^?]+)(\?ref=(.*))?", path)
            assert m and m.group(1) == self.workflow_url, f"only the run's own workflow file is read: {args}"
            assert m.group(3) in (None, SHA), f"the head copy is read at the exact head: {args}"
            which = "head" if m.group(3) else "base"
            self.file_reads.append(which)
            answer = self.files[which]
            if isinstance(answer, Exception):
                raise answer
            return copy.deepcopy(answer)
        if "/contents/.github/pr-release-gate-founder-steps" in path:
            assert "?ref=" not in path, "the declaration is read from the default branch"
            doc = {"founder_steps": [{"workflow": w, "check": c, "marker": m} for w, c, m in self.declared]}
            body = base64.b64encode(json.dumps(doc).encode()).decode()
            return {"type": "file", "encoding": "base64", "content": body}
        return super().__call__(args)


class FounderStepTests(unittest.TestCase):
    def test_a_founder_step_is_a_named_blocker_never_ready(self):
        runs, wf = designed_red_head()
        runs = marked(runs)
        p = dict(PR, founderSteps=frozenset({DECLARED}))
        hard, pending = evaluate(p, runs, STATUSES, SHA, workflow_runs=wf)
        self.assertEqual(hard, [])
        self.assertTrue(pending)
        self.assertTrue(all(b.startswith(pr_merge_ready.FOUNDER_STEP) for b in pending), pending)
        self.assertTrue(any(b.startswith("founder step: check failure: Migration applied on production (suite ")
                            for b in pending), pending)

    def test_without_a_declaration_it_is_a_failure_as_before(self):
        runs, wf = designed_red_head()
        hard, _ = evaluate(PR, runs, STATUSES, SHA, workflow_runs=wf)
        self.assertIn("check failure: Migration applied on production", hard)

    def test_wait_keeps_going_while_other_items_pend_and_stops_when_only_founder_steps_remain(self):
        code, out, clock = run_main(FounderGitHub(polls=[OTHER_STATUSES, RECEIPTED]), wait=900)
        self.assertEqual(code, 1, out)
        self.assertEqual(clock.sleeps, [30], "waited once for the receipt, then stopped: only the founder is left")
        self.assertIn("PR_MERGE_NOT_READY", out)
        self.assertIn("founder step: check failure: Migration applied on production", out)
        self.assertNotIn("PR_MERGE_READY", out)

    def test_read_founder_steps_reads_exact_json_pairs(self):
        import base64
        import json
        text = json.dumps({"founder_steps": [step_json(why="RA-8529")]})
        b64 = base64.b64encode(text.encode()).decode()
        answer = {"type": "file", "encoding": "base64", "content": b64[:20] + "\n" + b64[20:]}  # GitHub wraps
        seen = []

        def call(args):
            seen.append(args)
            return answer
        self.assertEqual(pr_merge_ready.read_founder_steps("o/r", call), frozenset({DECLARED}))
        self.assertEqual(seen, [["api", "repos/o/r/contents/.github/pr-release-gate-founder-steps.json"]])

    def test_read_founder_steps_404_is_none_anything_else_is_unreadable(self):
        def missing(args):
            raise pr_merge_ready.ReadError("gh api repos/o/r exit 1: gh: Not Found (HTTP 404)", status=404)

        def text_only(args):  # a 404 in the text but no status from the adapter is not absence
            raise pr_merge_ready.ReadError("gh api repos/o/r exit 1: gh: Not Found (HTTP 404)")

        def broken(args):
            raise pr_merge_ready.ReadError("gh api repos/o/r exit 1: gh: Server Error (HTTP 502)")
        self.assertEqual(pr_merge_ready.read_founder_steps("o/r", missing), frozenset())
        for call in (broken, text_only):
            with self.assertRaises(pr_merge_ready.ReadError):
                pr_merge_ready.read_founder_steps("o/r", call)
        with self.assertRaises(pr_merge_ready.ReadError):
            pr_merge_ready.read_founder_steps("o/r", lambda args: [{"type": "dir"}])


class FounderStepSweepGuards(unittest.TestCase):
    """One guard per finding class from the discovery sweep on c7e24a6e."""

    @staticmethod
    def answer(content):
        return {"type": "file", "encoding": "base64", "content": content}

    @classmethod
    def steps(cls, *entries):
        import base64
        return cls.answer(base64.b64encode(json.dumps({"founder_steps": list(entries)}).encode()).decode())

    def test_bad_content_is_unreadable_never_an_empty_declaration(self):  # invalid-declaration
        import base64
        cases = {"missing": {"type": "file", "encoding": "base64"}, "null": self.answer(None),
                 "list": self.answer([]), "not base64": self.answer("!!!!"),
                 "trailing junk": self.answer("VyAvIFg=!!!"),
                 "not utf-8": self.answer(base64.b64encode(b"\xff\xfe").decode()),
                 "old line format": self.answer(base64.b64encode(b"W / X").decode()),
                 "not an object": self.answer(base64.b64encode(b"[]").decode()),
                 "extra key": self.answer(base64.b64encode(b'{"founder_steps": [], "x": 1}').decode()),
                 "empty file": self.answer("")}
        # Each entry below is the valid step with one defect, so only that defect is refused.
        self.assertEqual(pr_merge_ready.read_founder_steps("o/r", lambda args: self.steps(step_json())),
                         frozenset({DECLARED}))  # control
        for name, step in {"empty check": step_json(check=" "), "number check": step_json(check=1),
                           "unknown entry key": step_json(job="Y"), "no marker": step_json(marker=None),
                           "empty marker": step_json(marker=" "), "number marker": step_json(marker=1),
                           "list marker": step_json(marker=[MARKER]), "number why": step_json(why=1)}.items():
            if step.get("marker") is None and "marker" in step:
                del step["marker"]
            cases[name] = self.steps(step)
        for name, answer in cases.items():
            with self.subTest(name):
                with self.assertRaises(pr_merge_ready.ReadError):
                    pr_merge_ready.read_founder_steps("o/r", lambda args, a=answer: a)

    def test_an_empty_list_declares_nothing(self):
        import base64
        empty = self.answer(base64.b64encode(b'{"founder_steps": []}').decode())
        self.assertEqual(pr_merge_ready.read_founder_steps("o/r", lambda args: empty), frozenset())

    def test_each_founder_run_is_named_apart(self):  # ambiguous-run-output
        runs, wf = designed_red_head()
        runs = marked(runs)
        p = dict(PR, founderSteps=frozenset({DECLARED}))
        _, pending = evaluate(p, runs, STATUSES, SHA, workflow_runs=wf)
        self.assertEqual(len(pending), len(set(pending)), pending)

    def test_merge_wait_reads_the_declaration_on_every_poll_by_design(self):  # declaration-refresh
        github = FounderGitHub(polls=[OTHER_STATUSES, RECEIPTED])
        reads = []
        inner = github.__call__

        class Counting:
            def __call__(self, args):
                if "/contents/.github/pr-release-gate-founder-steps" in args[1]:  # the declaration only
                    reads.append(args[1])
                return inner(args)
        run_main(Counting(), wait=900)
        self.assertEqual(len(reads), 2, "one read per fetch: a --wait loop sees a declaration change")


class FounderStepRound3Guards(unittest.TestCase):
    """One guard per kind of the round-3 kind table that pr_merge_ready owns."""

    @staticmethod
    def contents(text):
        import base64
        return {"type": "file", "encoding": "base64", "content": base64.b64encode(text.encode()).decode()}

    def test_base64_is_split_by_newlines_only(self):  # guard 9 (K3)
        # A declaration both the old and the new reader accept, so only the whitespace decides.
        b64 = self.contents('{"founder_steps": []}')["content"]
        wrapped = dict(self.contents(""), content=b64[:8] + "\n" + b64[8:] + "\n")
        self.assertEqual(pr_merge_ready.read_founder_steps("o/r", lambda args: wrapped), frozenset())  # control
        for gap in (" ", "\t", "\r\n", "\x0b"):
            with self.subTest(gap=gap):
                answer = dict(wrapped, content=b64[:8] + gap + b64[8:])
                with self.assertRaises(pr_merge_ready.ReadError):
                    pr_merge_ready.read_founder_steps("o/r", lambda args, a=answer: a)

    def test_a_declaration_nested_too_deep_is_a_read_error(self):  # guard 10 (K3)
        # Python 3.14 parses 2000 levels; its JSON parser hits RecursionError only near a million.
        for depth in (2000, 10 ** 6):
            with self.subTest(depth=depth):
                answer = self.contents("[" * depth + "]" * depth)
                with self.assertRaises(pr_merge_ready.ReadError):
                    pr_merge_ready.read_founder_steps("o/r", lambda args, a=answer: a)

    def test_a_founder_step_never_hides_a_merge_conflict(self):  # guard 11 (K4)
        runs, wf = designed_red_head()
        p = dict(PR, founderSteps=frozenset({DECLARED}))
        hard, pending = evaluate(p, marked(runs), STATUSES, SHA, workflow_runs=wf)
        self.assertEqual(hard, [])  # control: CLEAN with only the founder red left
        self.assertTrue(pending and all(b.startswith(pr_merge_ready.FOUNDER_STEP) for b in pending), pending)
        hard, pending = evaluate(dict(p, mergeStateStatus="DIRTY"), marked(runs), STATUSES, SHA, workflow_runs=wf)
        self.assertIn("mergeStateStatus DIRTY", hard)
        self.assertTrue(any(b.startswith(pr_merge_ready.FOUNDER_STEP) for b in pending), pending)

    def test_a_founder_suite_needs_every_red_in_it_to_be_a_founder_step(self):  # mutation guard: all, not any
        runs, wf = designed_red_head()
        gate = next(w for w in wf if w["name"] == "Migration merge gate")
        lint = {"id": 7998, "name": "Lint", "status": "completed", "conclusion": "failure",
                "app": {"slug": "github-actions"}, "check_suite": {"id": gate["check_suite_id"]}}
        hard, _, founder, _ = pr_merge_ready.classify_checks(marked(runs), [], wf, frozenset({DECLARED}))
        self.assertIn(f"workflow run failure: Migration merge gate (suite {gate['check_suite_id']})",
                      founder)  # control: alone, the designed red's workflow run is a founder item
        hard, _, founder, _ = pr_merge_ready.classify_checks(marked(runs + [lint]), [], wf, frozenset({DECLARED}))
        self.assertIn("workflow run failure: Migration merge gate", hard)
        self.assertNotIn(f"workflow run failure: Migration merge gate (suite {gate['check_suite_id']})", founder)
        self.assertIn("check failure: Lint", hard)


class FounderStepRound4Guards(unittest.TestCase):
    """Round 4: precedence of a proven failure over an unread marker, the merge conflict beside
    other hard blockers, the founder-suite edges, and a refused declaration read."""

    def test_an_unread_marker_beside_a_proven_failure_is_not_ready_never_unreadable(self):  # item 3
        runs = json.loads(FIXTURE.read_text())["check_runs"]
        down = pr_merge_ready.ReadError("gh api repos/o/r/check-runs exit 1: gh: Bad Gateway (HTTP 502)", status=502)
        notes_by = {(r["id"], 1): down for r in runs if r["name"] == MIGRATION}
        state, head, why = run_verdict(FounderGitHub(full=True, notes_by=notes_by, polls=[RECEIPTED]))
        self.assertEqual((state, head), ("not_ready", SHA), why)
        self.assertIn("workflow run startup_failure: Migration additive-only check", why)
        self.assertTrue(any(w.startswith("unknown: check failure: Migration applied on production (suite ")
                            and "founder-step marker unread" in w for w in why), why)
        code, out, _ = run_main(FounderGitHub(full=True, notes_by=notes_by, polls=[RECEIPTED]))
        self.assertEqual(code, 1, out)
        self.assertIn("PR_MERGE_NOT_READY", out)

    def test_a_draft_with_a_founder_step_still_names_its_merge_conflict(self):  # item 4
        runs, wf = designed_red_head()
        p = dict(PR, isDraft=True, mergeStateStatus="DIRTY", founderSteps=frozenset({DECLARED}))
        hard, pending = evaluate(p, marked(runs), STATUSES, SHA, workflow_runs=wf)
        self.assertIn("PR is a draft", hard)
        self.assertIn("mergeStateStatus DIRTY", hard)
        self.assertTrue(any(b.startswith(pr_merge_ready.FOUNDER_STEP) for b in pending), pending)

    def test_a_cancelled_workflow_run_over_a_founder_check_stays_hard(self):  # item 5
        runs, wf = designed_red_head()
        gate = next(w for w in wf if w["name"] == "Migration merge gate" and w["check_suite_id"] == 1002)
        wf = [dict(w, conclusion="cancelled") if w is gate else w for w in wf]
        hard, _, founder, _ = pr_merge_ready.classify_checks(marked(runs), [], wf, frozenset({DECLARED}))
        self.assertIn("workflow run cancelled: Migration merge gate", hard)
        self.assertNotIn("workflow run cancelled: Migration merge gate (suite 1002)", founder)
        self.assertIn(f"check failure: {MIGRATION} (suite 1002)", founder)  # the check itself is still excused

    def test_a_failed_workflow_run_with_no_check_runs_stays_hard(self):  # item 5
        runs, wf = designed_red_head()
        empty = {"id": 5999, "workflow_id": 199, "name": "Empty", "check_suite_id": 1999, "status": "completed",
                 "conclusion": "failure", "created_at": "2026-12-09T12:08:00Z"}
        hard, _, founder, _ = pr_merge_ready.classify_checks(marked(runs), [], wf + [empty], frozenset({DECLARED}))
        self.assertIn("workflow run failure: Empty", hard)
        self.assertTrue(founder)  # control: the founder step beside it is still a founder item

    def test_a_refused_declaration_read_is_unread_never_absence(self):  # item 7
        def refused(args):
            raise pr_merge_ready.ReadError("gh api repos/o/r exit 1: gh: Resource not accessible (HTTP 403)",
                                           status=403)

        def missing(args):
            raise pr_merge_ready.ReadError("gh api repos/o/r exit 1: gh: Not Found (HTTP 404)", status=404)
        self.assertEqual(pr_merge_ready.read_founder_steps("o/r", missing), frozenset())  # control
        with self.assertRaises(pr_merge_ready.ReadError):
            pr_merge_ready.read_founder_steps("o/r", refused)


class FounderStepRound5Guards(unittest.TestCase):
    """Round 5: the one gh adapter end to end, a nullable workflow name, the merge conflict beside an
    unread marker, and marker state that never outlives the read that set it."""

    def test_a_gh_that_cannot_start_for_the_marker_read_is_not_ready_never_a_crash(self):  # item 1
        import subprocess
        github = FounderGitHub(full=True, polls=[RECEIPTED])

        def fake_run(cmd, **kw):
            assert cmd[0] == "gh", cmd
            if "/annotations?" in cmd[2]:
                raise OSError(24, "Too many open files")
            try:
                answer = github(cmd[1:])
            except pr_merge_ready.ReadError as e:
                return subprocess.CompletedProcess(cmd, 1, "", str(e))
            return subprocess.CompletedProcess(cmd, 0, json.dumps(answer), "")
        with mock.patch.object(pr_merge_ready.subprocess, "run", fake_run), \
                mock.patch.object(pr_merge_ready, "publisher_id", lambda: PUBLISHER):
            state, head, why = pr_merge_ready.verdict("o/r", 1)
        self.assertEqual((state, head), ("not_ready", SHA), why)
        self.assertEqual(why.count("workflow run startup_failure: Migration additive-only check"), 2, why)
        self.assertIn("workflow run startup_failure: Nexus release receipt (CI)", why)
        self.assertTrue(any(w.startswith(f"unknown: check failure: {MIGRATION} (suite ")
                            and "founder-step marker unread" in w for w in why), why)

    def test_gh_run_turns_a_gh_that_cannot_answer_into_exit_1(self):  # item 1
        import subprocess
        for err in (OSError(24, "Too many open files"), subprocess.TimeoutExpired(["gh"], 120)):
            with self.subTest(err=type(err).__name__):
                with mock.patch.object(pr_merge_ready.subprocess, "run", side_effect=err):
                    rc, out, msg = pr_merge_ready.gh_run(["api", "rate_limit"])
                self.assertEqual((rc, out), (1, ""))
                self.assertIn("gh did not answer", msg)

    def test_a_null_workflow_name_is_read_and_never_a_founder_step(self):  # item 2
        runs, wf = designed_red_head()
        wf = [dict(w, name=None) if w["name"] == "Migration merge gate" else w for w in wf]
        self.assertIs(pr_merge_ready.checked_workflow_runs(wf, SHA), wf)
        self.assertEqual(pr_merge_ready.founder_check_runs(marked(runs), wf, frozenset({DECLARED})), [])
        with self.assertRaises(pr_merge_ready.ReadError):
            pr_merge_ready.checked_workflow_runs([dict(wf[0], name=5)], SHA)

    def test_an_unread_marker_never_hides_a_merge_conflict(self):  # item 4
        runs, wf = designed_red_head()
        unread = [dict(r, marker_unread="ReadError: gh did not answer") if r["name"] == MIGRATION else r
                  for r in runs]
        p = dict(PR, mergeStateStatus="DIRTY", founderSteps=frozenset({DECLARED}))
        hard, pending = evaluate(p, unread, STATUSES, SHA, workflow_runs=wf)
        self.assertIn("mergeStateStatus DIRTY", hard)
        self.assertTrue(any(b.startswith("unknown: ") for b in pending), pending)
        self.assertFalse(any(b.startswith(pr_merge_ready.FOUNDER_STEP) for b in pending), pending)

    def test_marker_state_never_outlives_the_read_that_set_it(self):  # item 5; RA-9118 sweep
        two_notes = [{"title": ""}, {"title": MARKER}]
        down = pr_merge_ready.ReadError("gh api exit 1: gh: Bad Gateway (HTTP 502)", status=502)

        def reader(base, head, notes):
            def call(args):
                path = args[1]
                answer = (head if "?ref=" in path else base) if "/contents/" in path else notes
                if isinstance(answer, Exception):
                    raise answer
                return copy.deepcopy(answer)
            return call
        outcomes = {  # each read, and the keys it must leave on a declared run
            "pinned": (reader(blob(), blob(), two_notes), {"workflow_pinned", "annotation_titles"}),
            "changed": (reader(blob(), blob("c" * 40), two_notes), {"workflow_changed"}),
            "file unread": (reader(down, blob(), two_notes), {"marker_unread"}),
            "notes unread": (reader(blob(), blob(), down), {"workflow_pinned", "marker_unread"}),
        }
        keys = {"annotation_titles", "marker_unread", "workflow_pinned", "workflow_changed"}
        for first, (call1, _) in outcomes.items():
            for second, (call2, want) in outcomes.items():
                with self.subTest(first=first, second=second):
                    runs, wf = designed_red_head()
                    for call in (call1, call2):
                        pr_merge_ready.read_founder_markers("o/r", runs, wf, frozenset({DECLARED}), call, sha=SHA)
                    for r in (r for r in runs if r["name"] == MIGRATION):
                        self.assertEqual(keys & set(r), want, r)



def not_found():
    return pr_merge_ready.ReadError("gh api repos/o/r/contents exit 1: gh: Not Found (HTTP 404)", status=404)


class WorkflowPinTests(unittest.TestCase):
    """RA-9118. On pull_request GitHub runs the HEAD's copy of a workflow file, so a PR could edit
    the declared workflow to write the marker. The marker counts only when the workflow file that
    ran is the same blob on the default branch and at the head."""

    def verdict(self, files):
        github = FounderGitHub(polls=[RECEIPTED], files=files)
        code, out, _ = run_main(github)
        return code, out, github

    def test_an_unchanged_workflow_file_keeps_the_founder_step(self):  # positive control
        code, out, github = self.verdict({"base": blob(), "head": blob()})
        self.assertIn("founder step: check failure: Migration applied on production", out)
        self.assertIn("base", github.file_reads)
        self.assertIn("head", github.file_reads)

    def test_a_head_that_changes_the_workflow_file_is_a_failure_never_founder(self):
        code, out, github = self.verdict({"base": blob(), "head": blob("c" * 40)})
        self.assertEqual(code, 1, out)
        self.assertIn("check failure: Migration applied on production", out)
        self.assertNotIn("founder step:", out)
        self.assertIn(".github/workflows/migration-merge-gate.yml, the workflow that wrote the marker, "
                      "differs between this head and the default branch", out)
        self.assertEqual(github.notes_read, [], "a changed workflow's annotations prove nothing, so none are read")

    def test_a_workflow_file_missing_on_either_side_is_a_failure(self):
        for side in ("base", "head"):
            with self.subTest(missing=side):
                files = {"base": blob(), "head": blob()}
                files[side] = not_found()
                code, out, _ = self.verdict(files)
                self.assertIn("check failure: Migration applied on production", out)
                self.assertNotIn("founder step:", out)

    def test_an_unreadable_workflow_file_is_unknown_never_founder(self):
        bad = pr_merge_ready.ReadError("gh api contents exit 1: gh: Bad Gateway (HTTP 502)", status=502)
        cases = {"base read fails": {"base": bad, "head": blob()},
                 "head read fails": {"base": blob(), "head": bad},
                 "not a file": {"base": {"type": "dir"}, "head": blob()},
                 "no blob sha": {"base": dict(blob(), sha="xyz"), "head": blob()}}
        for label, files in cases.items():
            with self.subTest(label):
                code, out, _ = self.verdict(files)
                self.assertEqual(code, 1, out)
                self.assertNotIn("founder step:", out)
                self.assertIn("founder-step marker unread", out)

    def test_a_run_whose_workflow_is_not_a_repository_file_is_a_failure(self):
        for path in ("dynamic/github-code-scanning/codeql", ".github/workflows/sub/x.yml",
                     "../.github/workflows/migration-merge-gate.yml"):
            with self.subTest(path=path):
                github = FounderGitHub(polls=[RECEIPTED])
                github.wf = [dict(w, path=path) if w.get("name") == "Migration merge gate" else w for w in github.wf]
                code, out, _ = run_main(github)
                self.assertNotIn("founder step:", out)
                self.assertIn("check failure: Migration applied on production", out)
                self.assertEqual(github.file_reads, [], "nothing to compare, so nothing is read")

    def test_a_run_with_no_workflow_path_is_unknown(self):
        for label, path in (("absent", None), ("empty", ""), ("blank", "  ")):
            with self.subTest(label):
                github = FounderGitHub(polls=[RECEIPTED])
                github.wf = [({k: v for k, v in w.items() if k != "path"} if path is None else dict(w, path=path))
                             if w.get("name") == "Migration merge gate" else w for w in github.wf]
                code, out, _ = run_main(github)
                self.assertNotIn("founder step:", out)
                self.assertIn("founder-step marker unread", out)
                self.assertEqual(github.file_reads, [])

    def test_any_yaml_file_directly_in_the_workflows_folder_is_compared(self):  # RA-9118 sweep
        for name, url in (("Build App.yml", "Build%20App.yml"), ("-build.yaml", "-build.yaml")):
            with self.subTest(name=name):
                github = FounderGitHub(polls=[RECEIPTED], workflow_url=".github/workflows/" + url)
                github.wf = [dict(w, path=".github/workflows/" + name) if w.get("name") == "Migration merge gate"
                             else w for w in github.wf]
                code, out, _ = run_main(github)
                self.assertIn("founder step: check failure: Migration applied on production", out)
                self.assertEqual(sorted(set(github.file_reads)), ["base", "head"])

    def test_marker_titles_without_a_pinned_workflow_are_not_excused(self):
        runs, wf = designed_red_head()
        runs = [dict(r, annotation_titles=frozenset({MARKER})) if r["name"] == MIGRATION else r for r in runs]
        hard, pending, founder, unread = pr_merge_ready.classify_checks(runs, STATUSES, wf, frozenset({DECLARED}))
        self.assertEqual(founder, [])
        self.assertIn("check failure: Migration applied on production", hard)


if __name__ == "__main__":
    unittest.main()
