"""ci_wait.py: wait on GitHub CI for one exact SHA without spending the shared API allowance.

Every test drives main() through a fake `gh` at the subprocess boundary (rc, stdout, stderr)
and a fake clock, so the 403 test sees the same refusal text the real CLI printed on
12/11/2026 and asserts on the exit code and the printed line, never on an internal exception.
"""
import io
import json
import pathlib
import re
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import ci_wait  # noqa: E402
import pr_merge_ready  # noqa: E402

REPO = "owner/repo"
SHA = "f" * 40
T0 = 1_000_000
# The text `gh` printed when the account's core allowance ran out (user ID replaced).
REFUSAL_403 = ("gh: API rate limit exceeded for user ID 1. If you reach out to GitHub Support for help, "
               "please include the request ID EB7D:0000:0000000:0000000:00000000 and timestamp "
               "2026-11-12 10:10:09 UTC. (HTTP 403)")
REFUSAL_429 = "gh: You have exceeded a secondary rate limit. Please wait a few minutes. (HTTP 429)"

GREEN_RUN = {"name": "Build", "status": "completed", "conclusion": "success", "check_suite": {"id": 1}}
RUNNING_RUN = {"name": "Build", "status": "in_progress", "conclusion": None, "check_suite": {"id": 1}}
FAILED_RUN = {"name": "Build", "status": "completed", "conclusion": "failure", "check_suite": {"id": 1}}
WF_DONE = {"id": 501, "check_suite_id": 1, "workflow_id": 10, "created_at": "2026-11-12T10:00:00Z", "status": "completed",
           "conclusion": "success"}
WF_QUEUED = {"id": 502, "check_suite_id": 2, "workflow_id": 11, "created_at": "2026-11-12T10:00:01Z", "status": "queued"}


def ok(obj):
    return (0, json.dumps(obj), "")


def allowance(remaining=4000, reset=T0 + 3600):
    return ok({"resources": {"core": {"limit": 5000, "remaining": remaining, "reset": reset}}})


def checks(runs):
    return ok({"total_count": len(runs), "check_runs": runs})


def statuses(items=()):
    return ok({"state": "success", "total_count": len(items), "statuses": list(items)})


def workflows(items=(WF_DONE,)):
    return ok({"total_count": len(items), "workflow_runs": list(items)})


class FakeGh:
    """Answers each `gh api <endpoint>` from a per-endpoint queue; the last answer repeats.
    Annotation pages are the exception: they are served by (check-run id, page) from `notes_by`, and a
    request for any other id or page fails the test, so a reader that asks for the wrong run or the
    wrong page is caught instead of being handed a plausible answer."""

    def __init__(self, notes_by=None, files=None, **queues):
        self.queues = {k: list(v) for k, v in queues.items()}
        # The declared workflow file on the default branch ("base") and at the head ("head").
        self.files = dict(files or {})
        self.file_reads = []
        self.workflow_url = WORKFLOW_FILE  # the file's path as it appears in the request (URL-encoded)
        self.notes_by = dict(notes_by or {})
        self.notes_read = []  # (check-run id, page) in request order
        self.calls = []
        self.sleeps = []
        self.clock = T0

    def kind(self, args):
        path = args[1] if len(args) > 1 else ""
        # "annotations" first: its path, repos/o/r/check-runs/<id>/annotations, also holds "/check-runs".
        for key, frag in (("annotations", "/annotations?"), ("rate", "rate_limit"), ("job", "/actions/jobs/"), ("checks", "/check-runs"),
                          ("status", "/status"),
                          ("workflows", "/actions/runs"),
                          ("founder", "/contents/.github/pr-release-gate-founder-steps"),
                          ("workflowfile", "/contents/.github/workflows/")):
            if frag in path:
                return key
        raise AssertionError("unexpected gh call: %r" % (args,))

    def run(self, args):
        assert args[0] == "api", args
        k = self.kind(args)
        self.calls.append(k)
        if k == "founder" and k not in self.queues:  # no declaration: the answer almost every repository gives
            return (1, "", "gh: Not Found (HTTP 404)")
        if k == "job":  # it ran and failed; test_never_started.py covers a job that never started
            return ok({"steps": [{"name": "Set up job"}], "runner_name": "runner-1"})
        if k == "workflowfile":
            m = re.fullmatch(r"repos/%s/contents/([^?]+)(\?ref=(.*))?" % REPO, args[1])
            assert m and m.group(1) == self.workflow_url and len(args) == 2, "unexpected file read: %r" % (args,)
            assert m.group(3) in (None, SHA), "the head copy is read at the exact head: %r" % (args,)
            which = "head" if m.group(3) else "base"
            if which not in self.files:
                raise AssertionError("workflow file %s copy was not served: %r" % (which, args))
            self.file_reads.append(which)
            return self.files[which]
        if k == "annotations":
            m = re.fullmatch(r"repos/%s/check-runs/([0-9]+)/annotations\?per_page=100&page=([0-9]+)" % REPO, args[1])
            assert m and len(args) == 2, "unexpected annotations request: %r" % (args,)
            key = (int(m.group(1)), int(m.group(2)))
            if key not in self.notes_by:
                raise AssertionError("annotations of run %d page %d were not served: %r" % (key + (args,)))
            self.notes_read.append(key)
            return self.notes_by[key]
        if k not in self.queues:  # fail loudly: the waiter would report a KeyError as UNKNOWN
            raise AssertionError("no answer queued for %r: %r" % (k, args))
        q = self.queues[k]
        return q.pop(0) if len(q) > 1 else q[0]

    def sleep(self, s):
        if len(self.sleeps) >= 50:  # a waiter that never stops fails here instead of hanging the suite
            raise AssertionError("runaway wait loop: 50 sleeps")
        self.sleeps.append(s)
        self.clock += s

    def now(self):
        return self.clock


def go(fake, *extra):
    req = () if "--require" in extra or "--no-require-default" in extra else ("--require", "Build")
    extra = tuple(x for x in extra if x != "--no-require-default")
    argv = ["--repo", REPO, "--sha", SHA, *req, *extra]
    out = io.StringIO()
    with redirect_stdout(out):
        code = ci_wait.main(argv, run=fake.run, sleep=fake.sleep, now=fake.now)
    return code, out.getvalue()


def green_fake(**over):
    q = dict(rate=[allowance()], checks=[checks([GREEN_RUN])], status=[statuses()], workflows=[workflows()])
    q.update(over)
    return FakeGh(**q)


class RateLimitIsUnknown(unittest.TestCase):
    def test_403_rate_limit_is_unknown_never_failed_or_green(self):
        fake = green_fake(checks=[(1, "", REFUSAL_403)])
        code, out = go(fake)
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)
        self.assertIn("rate limit", out.lower())
        self.assertNotIn("CI_WAIT_FAILED", out)
        self.assertNotIn("CI_WAIT_GREEN", out)

    def test_429_secondary_limit_is_unknown(self):
        fake = green_fake(status=[(1, "", REFUSAL_429)])
        code, out = go(fake)
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)

    def test_403_on_the_allowance_read_itself_is_unknown(self):
        fake = green_fake(rate=[(1, "", REFUSAL_403)])
        code, out = go(fake)
        self.assertEqual(code, 3, out)
        self.assertNotIn("checks", fake.calls)

    def test_any_other_read_failure_is_unknown(self):
        fake = green_fake(workflows=[(1, "", "gh: Not Found (HTTP 404)")])
        code, out = go(fake)
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)

    def test_unparseable_answer_is_unknown(self):
        fake = green_fake(checks=[(0, "<html>", "")])
        code, out = go(fake)
        self.assertEqual(code, 3, out)


class StrictShapes(unittest.TestCase):
    """Green needs positive evidence: an answer whose shape is not exactly what GitHub sends is a read
    error (UNKNOWN), never an empty list. Round 1 found a failed workflow read as green; round 4 found a
    status answer with no `statuses` key read as green. Same kind, so every page goes through one
    strict reader instead of `.get(key, [])` defaults."""

    def assert_unknown(self, fake):
        code, out = go(fake)
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)

    def test_status_answer_without_statuses_key_is_unknown(self):
        self.assert_unknown(green_fake(status=[ok({"state": "failure", "total_count": 0})]))

    def test_combined_failure_with_no_failed_status_is_unknown(self):
        self.assert_unknown(green_fake(status=[ok({"state": "failure", "total_count": 0, "statuses": []})]))

    def test_answer_without_total_count_is_unknown(self):
        self.assert_unknown(green_fake(checks=[ok({"check_runs": [GREEN_RUN]})]))

    def test_check_runs_answer_without_its_list_is_unknown(self):
        self.assert_unknown(green_fake(checks=[ok({"total_count": 0})]))

    def test_workflow_answer_without_its_list_is_unknown(self):
        self.assert_unknown(green_fake(workflows=[ok({"total_count": 0})]))

    def test_partial_workflow_run_page_is_unknown(self):
        self.assert_unknown(green_fake(workflows=[ok({"total_count": 101, "workflow_runs": [WF_DONE]})]))

    def test_count_below_the_list_length_is_unknown(self):
        self.assert_unknown(green_fake(checks=[ok({"total_count": 0, "check_runs": [GREEN_RUN]})]))

    def test_allowance_answer_missing_a_key_is_unknown(self):
        fake = green_fake(rate=[ok({"resources": {"core": {"limit": 5000}}})])
        self.assert_unknown(fake)
        self.assertNotIn("checks", fake.calls)

    def test_merge_ready_reads_through_the_same_strict_reader(self):
        fake = green_fake(status=[ok({"state": "failure", "total_count": 0})])
        with self.assertRaises(pr_merge_ready.ReadError):
            pr_merge_ready.read_checks(REPO, SHA, call=ci_wait.make_call(fake.run))

    def test_status_answer_without_combined_state_is_unknown(self):
        self.assert_unknown(green_fake(status=[ok({"total_count": 0, "statuses": []})]))

    def test_status_answer_with_an_unknown_combined_state_is_unknown(self):
        self.assert_unknown(green_fake(status=[ok({"state": "weird", "total_count": 0, "statuses": []})]))

    def test_failed_workflow_missing_its_trigger_time_is_never_superseded_to_green(self):
        failed = {"id": 503, "check_suite_id": 3, "workflow_id": 10, "status": "completed", "conclusion": "failure"}
        later = dict(WF_DONE, check_suite_id=4)
        code, out = go(green_fake(workflows=[workflows((failed, later))]))
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("CI_WAIT_GREEN", out)

    def test_failed_workflow_missing_its_workflow_id_is_never_superseded_to_green(self):
        failed = {"id": 503, "check_suite_id": 3, "created_at": "2026-11-12T09:00:00Z", "status": "completed",
                  "conclusion": "failure"}
        later = {"id": 504, "check_suite_id": 4, "created_at": "2026-11-12T10:00:00Z", "status": "completed",
                 "conclusion": "success"}
        code, out = go(green_fake(workflows=[workflows((failed, later))]))
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("CI_WAIT_GREEN", out)

    def test_the_strict_reader_raises_read_error_for_every_bad_shape(self):
        # ReadError is the reader's one contract; a stray KeyError would depend on every caller catching it
        for bad in ({"check_runs": [GREEN_RUN]}, {"total_count": 1}, [], {"total_count": 2, "check_runs": [GREEN_RUN]}):
            with self.subTest(bad=bad), self.assertRaises(pr_merge_ready.ReadError):
                pr_merge_ready.page(bad, "check_runs", SHA)


CURSOR_NEUTRAL = {"name": "Cursor Bugbot", "status": "completed", "conclusion": "neutral", "check_suite": {"id": 9}}


class RequiredChecks(unittest.TestCase):
    """Green needs the checks the caller waits for, not just 'everything listed so far'. On 12/11 Cursor's
    check run finished neutral ('failed to start') seconds after a push, before the Actions workflow was
    listed: everything listed was green, and the waiter said CI_WAIT_GREEN with estate-checks never started
    (hot/tmp/claude-501/waiter-red-partial-set-f4c3a243.log)."""

    def test_lone_neutral_robot_run_with_no_workflow_is_never_green(self):
        fake = green_fake(checks=[checks([CURSOR_NEUTRAL])], workflows=[workflows(())])
        code, out = go(fake, "--require", "Build", "--timeout", "0")
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)
        self.assertIn("required check not seen yet: Build", out)

    def test_require_is_mandatory(self):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            ci_wait.main(["--repo", REPO, "--sha", SHA], run=lambda a: (1, "", "no call expected"),
                         sleep=lambda s: None, now=lambda: T0)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("--require", err.getvalue())

    def test_required_check_present_and_green_is_green(self):
        code, out = go(green_fake(checks=[checks([GREEN_RUN, CURSOR_NEUTRAL])]), "--require", "Build")
        self.assertEqual(code, 0, out)

    def test_a_required_commit_status_counts(self):
        st = ok({"state": "success", "total_count": 1, "statuses": [{"context": "ci/x", "state": "success"}]})
        code, out = go(green_fake(status=[st]), "--require", "ci/x")
        self.assertEqual(code, 0, out)

    def test_every_required_name_must_be_present(self):
        code, out = go(green_fake(), "--require", "Build", "--require", "Lint", "--timeout", "0")
        self.assertEqual(code, 3, out)
        self.assertIn("required check not seen yet: Lint", out)

    def test_required_check_finished_neutral_is_unknown_at_once(self):
        neutral_build = dict(GREEN_RUN, conclusion="neutral")
        fake = green_fake(checks=[checks([neutral_build])])
        code, out = go(fake, "--require", "Build")
        self.assertEqual(code, 3, out)
        self.assertIn("required check Build finished neutral, not success", out)
        self.assertEqual(fake.sleeps, [], "a finished required check that is not success needs no more reads")

    def test_check_blockers_needs_the_workflow_runs_argument(self):
        with self.assertRaises(TypeError):
            pr_merge_ready.check_blockers([GREEN_RUN], [])  # pylint: disable=no-value-for-parameter
        with self.assertRaises(TypeError):
            pr_merge_ready.evaluate({}, [GREEN_RUN], [], None)  # pylint: disable=missing-kwoa

    def test_required_check_still_running_keeps_waiting(self):
        fake = green_fake(checks=[checks([RUNNING_RUN]), checks([GREEN_RUN])])
        code, out = go(fake, "--require", "Build")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(fake.sleeps), 1, fake.sleeps)

    def test_required_check_finished_skipped_is_never_green(self):
        # A required name that never finished success is not evidence, whatever else is listed.
        skipped = dict(GREEN_RUN, conclusion="skipped")
        code, out = go(green_fake(checks=[checks([skipped])]), "--require", "Build")
        self.assertEqual(code, 3, out)
        self.assertIn("required check Build finished skipped, not success", out)

    def test_empty_require_name_is_refused(self):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            ci_wait.main(["--repo", REPO, "--sha", SHA, "--require", " "], run=lambda a: (1, "", "x"),
                         sleep=lambda s: None, now=lambda: T0)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("--require needs a check name", err.getvalue())

    def test_merge_ready_reports_a_malformed_answer_as_unreadable_not_not_ready(self):
        def broken(repo, pr):
            raise TypeError("'NoneType' object is not subscriptable")
        old_fetch, old_argv = pr_merge_ready.fetch, sys.argv
        pr_merge_ready.fetch, sys.argv = broken, ["pr_merge_ready.py", "--repo", REPO, "--pr", "1"]
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                code = pr_merge_ready.main()
        finally:
            pr_merge_ready.fetch, sys.argv = old_fetch, old_argv
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("PR_MERGE_UNREADABLE", out.getvalue())


class Floor(unittest.TestCase):
    def test_interval_below_the_floor_is_raised_to_it(self):
        fake = green_fake(checks=[checks([RUNNING_RUN]), checks([RUNNING_RUN]), checks([GREEN_RUN])])
        code, out = go(fake, "--interval", "30")
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.sleeps, [ci_wait.FLOOR, ci_wait.FLOOR])
        self.assertIn("raised", out)

    def test_floor_is_at_least_five_minutes(self):
        self.assertGreaterEqual(ci_wait.FLOOR, 300)

    def test_interval_above_the_floor_is_kept(self):
        fake = green_fake(checks=[checks([RUNNING_RUN]), checks([GREEN_RUN])])
        code, out = go(fake, "--interval", "600")
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.sleeps, [600])


class Allowance(unittest.TestCase):
    def test_allowance_is_read_before_every_check_read(self):
        fake = green_fake(checks=[checks([RUNNING_RUN]), checks([GREEN_RUN])])
        go(fake)
        reads = [c for c in fake.calls if c in ("rate", "checks")]
        self.assertEqual(reads, ["rate", "checks", "rate", "checks"])

    def test_spent_allowance_waits_for_the_reset_instead_of_calling(self):
        fake = green_fake(rate=[allowance(remaining=0, reset=T0 + 600), allowance()])
        code, out = go(fake)
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.calls[:2], ["rate", "rate"])
        self.assertGreaterEqual(fake.sleeps[0], 600)

    def test_a_reset_time_already_past_does_not_spin(self):
        # Review round 1 P2: remaining 0 with a reset in the past looped on zero-second sleeps.
        fake = green_fake(rate=[allowance(remaining=0, reset=T0 - 1)])
        code, out = go(fake, "--timeout", "900")
        self.assertEqual(code, 3, out)
        self.assertNotIn("checks", fake.calls)
        self.assertTrue(fake.sleeps and min(fake.sleeps) >= ci_wait.MIN_ALLOWANCE_WAIT, fake.sleeps)
        self.assertLessEqual(sum(fake.sleeps), 900)

    def test_reset_after_the_deadline_is_unknown_without_sleeping_past_it(self):
        fake = green_fake(rate=[allowance(remaining=0, reset=T0 + 7200)])
        code, out = go(fake, "--timeout", "3600")
        self.assertEqual(code, 3, out)
        self.assertNotIn("checks", fake.calls)
        self.assertEqual(fake.sleeps, [])


class Verdicts(unittest.TestCase):
    def test_all_finished_green_is_green(self):
        code, out = go(green_fake())
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("CI_WAIT_GREEN"), out)
        self.assertIn(SHA[:12], out)

    def test_a_failed_check_is_failed_at_once(self):
        fake = green_fake(checks=[checks([GREEN_RUN, dict(FAILED_RUN, name="Lint")])])
        code, out = go(fake)
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)
        self.assertIn("Lint", out)
        self.assertEqual(fake.sleeps, [])

    def test_a_failed_commit_status_is_failed(self):
        fake = green_fake(status=[statuses([{"context": "nexus/release-receipt", "state": "failure"}])])
        code, out = go(fake)
        self.assertEqual(code, 1, out)

    def test_green_check_with_a_queued_workflow_keeps_waiting(self):
        fake = green_fake(workflows=[workflows([WF_DONE, WF_QUEUED]), workflows([WF_DONE])])
        code, out = go(fake)
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.sleeps, [ci_wait.FLOOR])

    def test_a_finished_failed_workflow_is_failed_even_with_green_check_runs(self):
        # Review round 1 P1: a workflow that fails at startup has no failed check run under it.
        fake = green_fake(workflows=[workflows([dict(WF_DONE, conclusion="startup_failure")])])
        code, out = go(fake)
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)

    # UNI-3856, 10/12/2026: a run GitHub cancelled for a newer one read as CI_WAIT_FAILED while the
    # newer run was still queued. Suite 1 is the cancelled run, suite 2 its replacement.
    CANCELLED_WF = dict(WF_DONE, conclusion="cancelled")
    NEWER_WF = dict(WF_QUEUED, workflow_id=10, created_at="2026-11-12T10:01:00Z")
    CANCELLED_JOB = dict(GREEN_RUN, conclusion="cancelled")

    def replaced(self, newer, jobs=(), old=None):
        return green_fake(checks=[checks([self.CANCELLED_JOB, *jobs])],
                          workflows=[workflows([old or self.CANCELLED_WF, newer])])

    def test_a_cancelled_run_waits_for_its_unfinished_replacement_then_goes_green(self):
        job = dict(GREEN_RUN, check_suite={"id": 2})
        for status in ("queued", "in_progress"):
            with self.subTest(status=status):
                newer = dict(self.NEWER_WF, status=status)
                fake = green_fake(checks=[checks([self.CANCELLED_JOB]), checks([self.CANCELLED_JOB, job])],
                                  workflows=[workflows([self.CANCELLED_WF, newer]),
                                             workflows([self.CANCELLED_WF,
                                                        dict(newer, status="completed", conclusion="success")])])
                code, out = go(fake, "--require", "Build")
                self.assertEqual(code, 0, out)
                self.assertEqual(fake.sleeps, [ci_wait.FLOOR])

    def test_waiting_for_a_replacement_is_never_green(self):
        code, out = go(self.replaced(self.NEWER_WF), "--require", "Build", "--timeout", "0")
        self.assertEqual(code, 3, out)
        self.assertIn("required check cancelled, newer workflow run unfinished: Build", out)
        job = dict(self.CANCELLED_JOB, workflow={"id": 10, "created_at": WF_DONE["created_at"]})
        hard, pending = pr_merge_ready.check_blockers([job], [], [self.CANCELLED_WF, self.NEWER_WF])
        self.assertEqual((hard, pending), ([], [
            "workflow run cancelled, newer run unfinished: workflow 10", "workflow run queued: workflow 10",
            "check cancelled, newer workflow run unfinished: Build"]))

    def test_a_finished_replacement_leaves_the_ordinary_rule(self):
        for conclusion, jobs in (("failure", ()), ("cancelled", ()), ("success", ())):
            with self.subTest(conclusion=conclusion):
                code, out = go(self.replaced(dict(self.NEWER_WF, status="completed", conclusion=conclusion), jobs),
                               "--require", "Build")
                self.assertEqual(code, 1, out)
                self.assertIn("check cancelled: Build", out)

    def test_only_a_cancelled_run_is_deferred_and_a_real_failure_beside_it_still_fails(self):
        for conclusion in ("failure", "timed_out", "action_required"):
            with self.subTest(conclusion=conclusion):
                fake = green_fake(checks=[checks([dict(GREEN_RUN, conclusion=conclusion)])],
                                  workflows=[workflows([dict(WF_DONE, conclusion=conclusion), self.NEWER_WF])])
                code, out = go(fake, "--require", "Build")
                self.assertEqual(code, 1, out)
        lint = dict(FAILED_RUN, name="Lint", check_suite={"id": 2})
        code, out = go(self.replaced(self.NEWER_WF, [lint]), "--require", "Build")
        self.assertEqual(code, 1, out)
        self.assertIn("check failure: Lint", out)

    def test_an_unproven_replacement_defers_nothing(self):
        for why, newer in (("another workflow", dict(self.NEWER_WF, workflow_id=11)),
                           ("the same time", dict(self.NEWER_WF, created_at=WF_DONE["created_at"])),
                           ("an earlier time", dict(self.NEWER_WF, created_at="2026-11-12T09:00:00Z"))):
            with self.subTest(why):
                hard, _ = pr_merge_ready.check_blockers([], [], [self.CANCELLED_WF, newer])
                self.assertEqual(len(hard), 1, hard)
                code, out = go(self.replaced(newer), "--require", "Build")
                self.assertEqual(code, 1, out)
        for field in ("workflow_id", "created_at"):
            for value in ("", "soon"):  # a null time never gets here: read_checks refuses it
                for side in ("old", "newer"):
                    with self.subTest(field=field, value=value, side=side):
                        old, newer = dict(self.CANCELLED_WF), dict(self.NEWER_WF)
                        (old if side == "old" else newer)[field] = value
                        if field == "workflow_id":  # equal but malformed ids prove nothing either
                            old[field] = newer[field] = value
                        hard, _ = pr_merge_ready.check_blockers([], [], [old, newer])
                        self.assertEqual(len(hard), 1, hard)

    def test_a_failed_workflow_rerun_green_later_is_superseded(self):
        old = dict(WF_DONE, conclusion="failure")
        new = dict(WF_DONE, id=505, check_suite_id=3, created_at="2026-11-12T10:05:00Z", conclusion="success")
        fake = green_fake(workflows=[workflows([old, new])])
        code, out = go(fake)
        self.assertEqual(code, 0, out)

    def test_merge_ready_also_blocks_on_a_finished_failed_workflow(self):
        hard, _ = pr_merge_ready.check_blockers(
            [GREEN_RUN], [], [dict(WF_DONE, conclusion="startup_failure")])
        self.assertEqual(len(hard), 1, hard)

    def test_no_check_runs_until_the_timeout_is_unknown(self):
        fake = green_fake(checks=[checks([])], workflows=[workflows([])])
        code, out = go(fake, "--timeout", "900")
        self.assertEqual(code, 3, out)
        self.assertIn("no check runs", out)

    def test_still_running_at_the_timeout_is_unknown(self):
        fake = green_fake(checks=[checks([RUNNING_RUN])])
        code, out = go(fake, "--timeout", "900")
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)
        self.assertLessEqual(sum(fake.sleeps), 900)

    def test_partial_check_run_page_is_unknown(self):
        fake = green_fake(checks=[ok({"total_count": 150, "check_runs": [GREEN_RUN]})])
        code, out = go(fake)
        self.assertEqual(code, 3, out)

    def test_partial_status_page_is_unknown(self):
        fake = green_fake(status=[ok({"state": "success", "total_count": 150, "statuses": []})])
        code, out = go(fake)
        self.assertEqual(code, 3, out)


class Usage(unittest.TestCase):
    def refused(self, argv, why):
        err = io.StringIO()
        with self.assertRaises(SystemExit) as e, redirect_stdout(io.StringIO()), redirect_stderr(err):
            ci_wait.main(argv + ["--require", "Build"], run=None, sleep=None, now=None)
        self.assertEqual(e.exception.code, 2)
        self.assertIn(why, err.getvalue())

    def test_short_sha_is_refused(self):
        self.refused(["--repo", REPO, "--sha", "abc123"], "--sha must be")

    def test_repo_without_owner_is_refused(self):
        self.refused(["--repo", "repo", "--sha", SHA], "--repo must be")


class OneOwner(unittest.TestCase):
    def test_check_rules_come_from_pr_merge_ready(self):
        self.assertIs(ci_wait.check_blockers, pr_merge_ready.check_blockers)
        self.assertIs(ci_wait.read_checks, pr_merge_ready.read_checks)
        self.assertIs(ci_wait.classify_checks, pr_merge_ready.classify_checks)
        # judge's verdict must come from that one rule: replace it and the verdict follows.
        self.assertEqual(ci_wait.judge([GREEN_RUN], [], [WF_DONE], ["Build"]), ("GREEN", []))  # control
        from unittest import mock
        with mock.patch.object(ci_wait, "classify_checks", return_value=(["sentinel hard"], [], [], [])):
            self.assertEqual(ci_wait.judge([GREEN_RUN], [], [WF_DONE], ["Build"]), ("FAILED", ["sentinel hard"]))
        with mock.patch.object(ci_wait, "classify_checks", return_value=([], [], [], ["sentinel unread"])):
            self.assertEqual(ci_wait.judge([GREEN_RUN], [], [WF_DONE], ["Build"]), ("UNKNOWN", ["sentinel unread"]))


# Board card ONEPCT-CIWAIT-MIGRATION-RED-HIDES-PENDING-20261123. The fixture is a real migration pull request
# head read through pr_merge_ready.read_checks, trimmed to the fields the judge reads, ids renumbered. Its
# "Migration applied on production" check is red by design until the migration is applied.
FIXTURE = pathlib.Path(__file__).resolve().parent / "fixtures" / "ra_migration_founder_step.json"
# The annotation title the check writes only when it is red for the designed reason (migration not applied).
MARKER = "Founder step: migration not applied on production"
# The title the check wrote for EVERY non-pass before the marker existed, including "could not check".
OLD_TITLE = "Migration not applied on production"
MIGRATION = "Migration applied on production"
DECLARED = ("Migration merge gate", MIGRATION, MARKER)
WORKFLOW_FILE = ".github/workflows/migration-merge-gate.yml"
BLOB = "b" * 40
FOUNDER_PATH = "repos/owner/repo/contents/.github/pr-release-gate-founder-steps.json"


def real_head():
    data = json.loads(FIXTURE.read_text())
    return data["check_runs"], data["statuses"], data["workflow_runs"]


def only_the_designed_red():
    """The same real head without its three unrelated startup_failure workflow runs: what a migration PR
    looks like once everything else is green."""
    runs, sts, wf = real_head()
    return runs, sts, [w for w in wf if w["conclusion"] != "startup_failure"]


def marked(runs, titles=frozenset({MARKER})):
    """Copies of the runs with the annotation titles read_founder_markers attaches to the declared check,
    for tests that call judge or classify_checks directly, without the fake."""
    return [dict(r, annotation_titles=titles, workflow_pinned=True) if r["name"] == MIGRATION else r
            for r in runs]


def blob(sha=BLOB):
    """The contents-API answer for the workflow file: GitHub names its blob in `sha`."""
    return ok({"type": "file", "encoding": "base64", "path": WORKFLOW_FILE, "sha": sha, "content": ""})


def notes(*titles):
    """The annotations-API answer for one check run: one failure note per title. An empty title is the
    runner's own note, as GitHub returned it for the real check."""
    return ok([{"title": t, "annotation_level": "failure",
                "message": "Process completed with exit code 1." if not t else "red by design"} for t in titles])


# Two notes, as the real check carried: the runner's untitled exit note and the gate's titled one.
DESIGNED_NOTES = notes("", MARKER)


def declaration(*steps):
    """The contents-API answer for a .github/pr-release-gate-founder-steps.json declaring these steps."""
    import base64
    doc = {"founder_steps": [{"workflow": w, "check": c, "marker": m, "why": "red by design"} for w, c, m in steps]}
    return ok({"type": "file", "encoding": "base64", "content": base64.b64encode(json.dumps(doc).encode()).decode()})


def founder_fake(runs, sts, wf, founder=None, checks_queue=None, notes_queue=None, notes_by=None, files=None):
    """notes_queue gives each declared-name run (with an id) the same pages: page n is notes_queue[n-1].
    notes_by, when given, is served as it is: {(check-run id, page): answer}."""
    q = dict(rate=[allowance()], checks=checks_queue or [checks(runs)], status=[statuses(sts)],
             workflows=[workflows(wf)])
    if founder is not None:
        q["founder"] = [founder]
    if notes_by is None and founder is not None:
        pages = notes_queue or [DESIGNED_NOTES]
        notes_by = {(r["id"], n): answer for r in runs if r["name"] == MIGRATION and "id" in r
                    for n, answer in enumerate(pages, 1)}
    if files is None:  # by default the PR leaves the declared workflow file as the default branch has it
        files = {"base": blob(), "head": blob()}
    return FakeGh(notes_by=notes_by, files=files, **q)


class FounderStepTests(unittest.TestCase):
    MIGRATION = ("--require", "Migration applied on production")

    def test_only_the_designed_red_left_is_founder_step_exit_4_never_green(self):
        fake = founder_fake(*only_the_designed_red(), founder=declaration(DECLARED))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 4, out)
        self.assertTrue(out.startswith("CI_WAIT_FOUNDER_STEP"), out)
        self.assertIn("check failure: Migration applied on production", out)
        self.assertNotIn("GREEN", out)

    def test_a_required_founder_step_is_named_not_unknown(self):
        fake = founder_fake(*only_the_designed_red(), founder=declaration(DECLARED))
        code, out = go(fake, *self.MIGRATION)
        self.assertEqual(code, 4, out)

    def test_other_checks_still_running_keep_the_wait_going_then_founder_step(self):
        runs, sts, wf = only_the_designed_red()
        running = [dict(r, status="in_progress", conclusion=None) if r["name"] == "Unit Tests" else r
                   for r in runs]
        fake = founder_fake(runs, sts, wf, founder=declaration(DECLARED),
                            checks_queue=[checks(running), checks(runs)])
        verdict, reasons = ci_wait.judge(marked(running), sts, wf, ["Unit Tests"], frozenset({DECLARED}))
        self.assertEqual(verdict, "PENDING", reasons)
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 4, out)
        self.assertEqual(len(fake.sleeps), 1, "it waited for the running check instead of stopping")
        self.assertEqual(fake.calls.count("founder"), 1, "the declaration is read once per run")

    def test_the_real_head_with_its_startup_failures_is_still_failed(self):
        fake = founder_fake(*real_head(), founder=declaration(DECLARED))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 1, out)
        self.assertIn("workflow run startup_failure: Migration additive-only check", out)
        self.assertIn("founder step (also red): check failure: Migration applied on production (suite ", out)

    def test_no_declaration_behaves_exactly_as_before(self):
        fake = founder_fake(*only_the_designed_red())  # the fake answers HTTP 404
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 1, out)
        self.assertIn("check failure: Migration applied on production", out)

    def test_a_same_named_check_in_another_workflow_is_not_covered(self):
        fake = founder_fake(*only_the_designed_red(),
                            founder=declaration(("Some other workflow", MIGRATION, MARKER)))
        code, _ = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 1)

    def test_a_cancelled_or_timed_out_declared_check_is_a_failure(self):
        # The workflow run stays `failure` and the run carries the marker, so only the check's own
        # conclusion decides: a rule that excused every non-green conclusion would say FOUNDER_STEP.
        self.assertEqual(ci_wait.judge(marked(only_the_designed_red()[0]), [], only_the_designed_red()[2],
                                       ["Unit Tests"], frozenset({DECLARED}))[0], "FOUNDER_STEP")  # control
        for conclusion in ("cancelled", "timed_out"):
            with self.subTest(conclusion):
                runs, sts, wf = only_the_designed_red()
                runs = [dict(r, conclusion=conclusion) if r["name"] == MIGRATION else r for r in runs]
                verdict, reasons = ci_wait.judge(marked(runs), sts, wf, ["Unit Tests"], frozenset({DECLARED}))
                self.assertEqual(verdict, "FAILED", reasons)
                self.assertIn(f"check {conclusion}: {MIGRATION}", reasons)
                code, _ = go(founder_fake(runs, sts, wf, founder=declaration(DECLARED)), "--require", "Unit Tests")
                self.assertEqual(code, 1)

    def test_a_declared_required_check_that_finished_skipped_is_unknown_not_green(self):
        runs, sts, wf = only_the_designed_red()
        runs = [dict(r, conclusion="skipped") if r["name"] == "Migration applied on production" else r
                for r in runs]
        wf = [dict(w, conclusion="success") if w["name"] == "Migration merge gate" else w for w in wf]
        code, out = go(founder_fake(runs, sts, wf, founder=declaration(DECLARED)), *self.MIGRATION)
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)

    def test_an_unreadable_declaration_is_unknown_never_an_empty_list(self):
        fake = founder_fake(*only_the_designed_red(), founder=(1, "", "gh: Server Error (HTTP 502)"))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 3, out)
        self.assertIn("could not read the founder-step declaration", out)

    def test_the_declaration_is_read_from_the_default_branch_not_the_head(self):
        seen = []
        fake = founder_fake(*only_the_designed_red(), founder=declaration(DECLARED))
        inner = fake.run

        def run(args):
            if "/contents/.github/pr-release-gate-founder-steps" in args[1]:  # the declaration only
                seen.append(args[1])
            return inner(args)
        fake.run = run
        go(fake, "--require", "Unit Tests")
        self.assertEqual(seen, [FOUNDER_PATH], "no ?ref=: GitHub answers from the default branch")


class FounderStepSweepGuards(unittest.TestCase):
    """One guard per finding class from the discovery sweep on c7e24a6e."""

    def test_a_same_named_neutral_check_keeps_the_required_name_unproven(self):  # ambiguous-name-match
        runs, sts, wf = only_the_designed_red()
        runs = marked(runs) + [{"name": "Migration applied on production", "status": "completed", "conclusion": "neutral",
                        "app": {"slug": "other-robot"}, "check_suite": {"id": 9001}}]
        verdict, reasons = ci_wait.judge(runs, sts, wf, ["Migration applied on production"], frozenset({DECLARED}))
        self.assertEqual(verdict, "UNKNOWN", reasons)

    def test_a_superseded_red_with_a_skipped_rerun_is_unknown_never_green(self):  # inactive-founder-exemption
        runs, sts, wf = only_the_designed_red()
        runs = marked(runs)
        mig = next(r for r in runs if r["name"] == "Migration applied on production")
        gate = next(w for w in wf if w["check_suite_id"] == mig["check_suite"]["id"])
        runs = runs + [dict(mig, conclusion="skipped", check_suite={"id": 9002})]
        wf = wf + [dict(gate, check_suite_id=9002, conclusion="success", created_at="2026-12-31T10:00:00Z")]
        for r in runs:
            r.pop("workflow", None)
        by = {w["check_suite_id"]: {"id": w["workflow_id"], "created_at": w["created_at"]} for w in wf}
        for r in runs:
            r["workflow"] = by.get(r["check_suite"]["id"])
        verdict, reasons = ci_wait.judge(runs, sts, wf, ["Migration applied on production"], frozenset({DECLARED}))
        self.assertNotEqual(verdict, "GREEN", reasons)
        self.assertEqual(verdict, "UNKNOWN", reasons)

    def test_a_missing_suite_id_excuses_nothing(self):  # invalid-suite-join
        runs, sts, wf = only_the_designed_red()
        runs = marked([dict(r, check_suite={"id": None}) if r["name"] == "Migration applied on production" else r
                       for r in runs])
        wf = [dict(w, check_suite_id=None) if w["name"] == "Migration merge gate" else w for w in wf]
        verdict, _ = ci_wait.judge(runs, sts, wf, ["Unit Tests"], frozenset({DECLARED}))
        self.assertEqual(verdict, "FAILED")

    def test_a_suite_claimed_by_two_workflows_excuses_nothing_in_either_order(self):  # invalid-suite-join
        runs, sts, wf = only_the_designed_red()
        gate = next(w for w in wf if w["name"] == "Migration merge gate")
        other = dict(gate, name="Some other workflow", workflow_id=999)
        runs = marked(runs)
        self.assertEqual(ci_wait.judge(runs, sts, wf, ["Unit Tests"], frozenset({DECLARED}))[0], "FOUNDER_STEP")
        for order in ([other] + wf, wf + [other]):
            with self.subTest(first=order[0]["name"]):
                verdict, _ = ci_wait.judge(runs, sts, order, ["Unit Tests"], frozenset({DECLARED}))
                self.assertEqual(verdict, "FAILED")

    def test_an_unreadable_declaration_never_prints_the_answer(self):  # diagnostic-disclosure
        fake = founder_fake(*only_the_designed_red(), founder=ok({"type": "dir", "content": "PRIVATE_SENTINEL"}))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 3, out)
        self.assertNotIn("PRIVATE_SENTINEL", out)

    def test_a_404_inside_another_error_is_unknown_not_absence(self):  # invalid-declaration
        fake = founder_fake(*only_the_designed_red(), founder=(1, "", "gh: upstream (HTTP 404) (HTTP 502)"))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 3, out)

    def test_the_public_fixture_names_no_private_source(self):  # private-source-metadata
        # The provenance is stated generically; this test names no identifier itself, it rules out
        # their shapes: a pull request number (#123), a commit or hex id (7+ hex characters), or an
        # owner/repository path.
        text = FIXTURE.read_text()
        source = json.loads(text)["source"]
        self.assertEqual(source, "A real migration pull request head, trimmed to the fields the gate reads; "
                                 "every id renumbered. The annotation count on each declared check mirrors a "
                                 "real run of that check.")
        self.assertIsNone(re.search(r"#\s*[0-9]", text))
        self.assertIsNone(re.search(r"[0-9a-fA-F]{7,}", text))
        self.assertIsNone(re.search(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", source))



class FounderStepTier1Guards(unittest.TestCase):
    """One guard per kind the Tier 1 round on d1205eda found again (the kinds the sweep found first)."""

    def test_a_suite_carried_by_two_runs_of_the_same_workflow_excuses_nothing(self):  # suite join
        runs, sts, wf = only_the_designed_red()
        gate = next(w for w in wf if w["name"] == "Migration merge gate")
        twin = dict(gate, name="Other", conclusion="success")
        runs = marked(runs)
        for order in ([twin] + wf, wf + [twin]):
            with self.subTest(first=order[0]["name"]):
                verdict, _ = ci_wait.judge(runs, sts, order, ["Unit Tests"], frozenset({DECLARED}))
                self.assertEqual(verdict, "FAILED")

    def test_a_pair_excuses_only_its_exact_workflow_and_check(self):  # declaration parse
        runs, sts, wf = only_the_designed_red()
        gate = next(w for w in wf if w["name"] == "Migration merge gate")
        runs = [dict(r, name="B / X") if r["name"] == "Migration applied on production" else r
                for r in marked(runs)]
        wf = [dict(w, name="W") if w is gate or w["name"] == "Migration merge gate" else w for w in wf]
        for step in (("W / B", "X", MARKER), ("W", "B /", MARKER), ("W /", "X", MARKER),
                     ("W", "B / X", MARKER[:-1]), ("W", "B / X", MARKER + " ")):
            with self.subTest(step=step):
                verdict, _ = ci_wait.judge(runs, sts, wf, ["Unit Tests"], frozenset({step}))
                self.assertEqual(verdict, "FAILED")
        self.assertEqual(ci_wait.judge(runs, sts, wf, ["Unit Tests"], frozenset({("W", "B / X", MARKER)}))[0],
                         "FOUNDER_STEP")

    def test_a_404_cut_off_by_truncation_is_unknown_not_absence(self):  # 404 detection
        fake = founder_fake(*only_the_designed_red(), founder=(1, "", "x" * 290 + "(HTTP 404) (HTTP 502)"))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 3, out)

    def test_a_long_genuine_404_is_still_absence(self):  # 404 detection
        fake = founder_fake(*only_the_designed_red(), founder=(1, "", "y" * 400 + "\ngh: Not Found (HTTP 404)"))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 1, out)  # no declaration: the designed red is a failure, as before

    def test_http_status_reads_only_the_final_line(self):
        self.assertEqual(ci_wait.http_status("gh: Not Found (HTTP 404)\n"), 404)
        self.assertIsNone(ci_wait.http_status("gh: upstream (HTTP 404) (HTTP 502)"))  # two statuses: ambiguous
        self.assertIsNone(ci_wait.http_status("gh: Not Found (HTTP 404)\nretrying"))
        self.assertIsNone(ci_wait.http_status(""))


def raw_declaration(text):
    """A contents-API answer carrying exactly this text, for shapes declaration() cannot write."""
    import base64
    return ok({"type": "file", "encoding": "base64", "content": base64.b64encode(text.encode()).decode()})


def ambiguous_suite_head(other_first):
    """Round 2's reproduction: suite 1 is carried by two workflow runs (Other green, W red) and holds
    a red X; suite 2 is a later green run of W with a green X. Only the record order differs."""
    t1, t2 = "2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z"
    runs = [{"name": "X", "status": "completed", "conclusion": "failure", "check_suite": {"id": 1},
             "app": {"slug": "github-actions"}},
            {"name": "X", "status": "completed", "conclusion": "success", "check_suite": {"id": 2},
             "app": {"slug": "github-actions"}}]
    suite1 = [{"id": 1, "workflow_id": 2, "name": "Other", "check_suite_id": 1, "status": "completed",
               "conclusion": "success", "created_at": t1},
              {"id": 2, "workflow_id": 1, "name": "W", "check_suite_id": 1, "status": "completed",
               "conclusion": "failure", "created_at": t1}]
    if not other_first:
        suite1.reverse()
    wf = suite1 + [{"id": 3, "workflow_id": 1, "name": "W", "check_suite_id": 2, "status": "completed",
                    "conclusion": "success", "created_at": t2}]
    return runs, [], wf


class FounderStepRound2Guards(unittest.TestCase):
    """One guard per kind the Tier 1 round on 5d49a0ec found, driven through the GitHub adapters.
    The shared kind: an ambiguous input was resolved to one reading instead of being refused."""

    def test_a_suite_two_workflow_runs_carry_is_never_superseded_to_green(self):  # one join owner
        for other_first in (True, False):
            with self.subTest(other_first=other_first):
                runs, sts, wf = ambiguous_suite_head(other_first)
                code, out = go(founder_fake(runs, sts, wf, founder=declaration(("W", "X", MARKER))), "--require", "X")
                self.assertEqual(code, 1, out)
                self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)
                read = pr_merge_ready.read_checks(REPO, SHA, call=ci_wait.make_call(
                    founder_fake(runs, sts, wf).run))
                self.assertEqual(pr_merge_ready.check_blockers(*read)[0], ["check failure: X"])

    def test_the_release_gate_supersession_filter_uses_the_same_join(self):  # one join owner
        import pr_release_gate
        for other_first in (True, False):
            with self.subTest(other_first=other_first):
                runs, _, wf = ambiguous_suite_head(other_first)
                kept = pr_release_gate.without_superseded_runs(runs, {"total_count": len(wf), "workflow_runs": wf},
                                                               SHA)
                self.assertIn(runs[0], kept)

    def test_repeated_keys_and_non_json_constants_are_unreadable(self):  # declaration parse
        # Each text is the valid declaration below with one defect, so only that defect is refused.
        step = '"workflow":"Migration merge gate","check":"Migration applied on production","marker":"%s"' % MARKER
        code, out = go(founder_fake(*only_the_designed_red(), founder=raw_declaration(
            '{"founder_steps":[{%s,"why":"x"}]}' % step)), "--require", "Unit Tests")
        self.assertEqual(code, 4, out)  # control: the same text without a defect is read
        bad = {
            "repeated entry key": '{"founder_steps":[{"check":"Y",%s}]}' % step,
            "repeated top key": '{"founder_steps":[],"founder_steps":[{%s}]}' % step,
            "repeated marker": '{"founder_steps":[{%s,"marker":"Other"}]}' % step,
            "NaN why": '{"founder_steps":[{%s,"why":NaN}]}' % step,
            "number why": '{"founder_steps":[{%s,"why":1}]}' % step,
        }
        for label, text in bad.items():
            with self.subTest(label):
                code, out = go(founder_fake(*only_the_designed_red(), founder=raw_declaration(text)),
                               "--require", "Unit Tests")
                self.assertEqual(code, 3, out)

    def test_a_declared_name_two_workflows_share_excuses_nothing(self):  # workflow identity
        runs, sts, wf = only_the_designed_red()
        runs = runs + [{"id": 7999, "name": "Migration applied on production", "status": "completed",
                        "conclusion": "failure", "check_suite": {"id": 1999}, "app": {"slug": "github-actions"},
                        "output": {"annotations_count": 2}}]
        wf = wf + [{"id": 6999, "workflow_id": 199, "name": "Migration merge gate", "check_suite_id": 1999,
                    "status": "completed", "conclusion": "failure", "created_at": "2026-12-09T12:08:00Z"}]
        code, out = go(founder_fake(runs, sts, wf, founder=declaration(DECLARED)), "--require", "Unit Tests")
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)

    def test_a_workflow_run_missing_its_identity_is_unread_not_skipped(self):  # one join owner
        runs, sts, wf = only_the_designed_red()
        wf = [dict(w) for w in wf]
        del wf[0]["workflow_id"]
        code, out = go(founder_fake(runs, sts, wf, founder=declaration(DECLARED)), "--require", "Unit Tests")
        self.assertEqual(code, 3, out)


def red_then_green_head(failed_at, green_at, green_run_id=2):
    """Workflow 1 ran twice on the head: red X in suite 1, then green X in suite 2."""
    runs = [{"name": "X", "status": "completed", "conclusion": "failure", "check_suite": {"id": 1},
             "app": {"slug": "github-actions"}},
            {"name": "X", "status": "completed", "conclusion": "success", "check_suite": {"id": 2},
             "app": {"slug": "github-actions"}}]
    wf = [{"id": 1, "workflow_id": 1, "name": "W", "check_suite_id": 1, "status": "completed",
           "conclusion": "failure", "created_at": failed_at},
          {"id": green_run_id, "workflow_id": 1, "name": "W", "check_suite_id": 2, "status": "completed",
           "conclusion": "success", "created_at": green_at}]
    return runs, [], wf


class GithubEvidenceStrictReaderGuards(unittest.TestCase):
    """Before round 3 (pairing check): every GitHub answer goes through one strict reader, so
    evidence with two meanings is unread (UNKNOWN), never resolved to one reading."""

    def test_a_trigger_time_outside_githubs_utc_form_is_unknown(self):  # supersession by time
        for failed_at, green_at in (("2026-12-01T00:00:00Z", "2026-12-01T01:00:00+02:00"),
                                    ("", "2026-12-01T01:00:00Z")):
            with self.subTest(green_at=green_at, failed_at=failed_at):
                code, out = go(founder_fake(*red_then_green_head(failed_at, green_at)), "--require", "X")
                self.assertEqual(code, 3, out)

    def test_the_well_formed_rerun_is_still_superseded(self):  # behaviour kept
        code, out = go(founder_fake(*red_then_green_head("2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z")),
                       "--require", "X")
        self.assertEqual(code, 0, out)

    def test_one_workflow_run_described_twice_is_unknown(self):  # unique run identity
        code, out = go(founder_fake(*red_then_green_head("2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z",
                                                         green_run_id=1)), "--require", "X")
        self.assertEqual(code, 3, out)

    def test_a_repeated_key_in_a_github_answer_is_unknown_in_either_order(self):  # strict JSON
        for first, second in (("failure", "success"), ("success", "failure")):
            with self.subTest(first=first):
                text = ('{"total_count":1,"check_runs":[{"name":"X","status":"completed",'
                        f'"conclusion":"{first}","conclusion":"{second}"}}]}}')
                fake = green_fake(checks=[(0, text, "")], workflows=[workflows(())])
                code, out = go(fake, "--require", "X")
                self.assertEqual(code, 3, out)
        with self.assertRaises(ValueError):
            pr_merge_ready.strict_json('{"a":1,"a":2}')

    def test_the_release_filter_supersedes_nothing_from_an_incomplete_or_invalid_page(self):
        import pr_release_gate
        runs, _, wf = red_then_green_head("2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z")
        whole = pr_release_gate.without_superseded_runs(runs, {"total_count": 2, "workflow_runs": wf}, SHA)
        self.assertNotIn(runs[0], whole)  # a complete, valid page still supersedes
        for label, answer in (("partial page", {"total_count": 3, "workflow_runs": wf}),
                              ("one run twice", {"total_count": 2, "workflow_runs": [wf[0], dict(wf[1], id=1)]}),
                              ("local time", {"total_count": 2, "workflow_runs": [
                                  wf[0], dict(wf[1], created_at="2026-12-01T01:00:00+02:00")]})):
            with self.subTest(label):
                self.assertIn(runs[0], pr_release_gate.without_superseded_runs(runs, answer, SHA))


class PublicationErrorStrictReaderGuard(unittest.TestCase):
    def test_a_repeated_message_key_never_reads_as_branch_not_protected(self):  # strict JSON
        import subprocess
        from unittest import mock
        import pr_release_gate
        for first, second in (("Not Found", "Branch not protected"), ("Branch not protected", "Not Found")):
            with self.subTest(first=first):
                answer = subprocess.CompletedProcess([], 1, f'{{"message":"{first}","message":"{second}"}}', "HTTP 404")
                with mock.patch.object(pr_release_gate.subprocess, "run", return_value=answer):
                    with self.assertRaises(ValueError):
                        pr_release_gate._publication_api(
                            "repos/o/r/branches/main/protection/required_status_checks", pathlib.Path("."))


def with_output(runs, **output):
    """Copies of the runs with the declared check's `output` (its annotation count) replaced."""
    return [dict(r, output=output) if r["name"] == MIGRATION else r for r in runs]


class WorkflowPinGuards(unittest.TestCase):
    """RA-9118. GitHub runs the head's copy of a workflow on pull_request, so the marker counts only
    when the declared workflow file is the same blob on the default branch and at the head."""

    def run_with(self, files):
        fake = founder_fake(*only_the_designed_red(), founder=declaration(DECLARED), files=files)
        return (*go(fake, "--require", "Unit Tests"), fake)

    def test_an_unchanged_workflow_file_is_founder_step(self):  # positive control
        code, out, fake = self.run_with({"base": blob(), "head": blob()})
        self.assertEqual(code, 4, out)
        self.assertEqual(sorted(set(fake.file_reads)), ["base", "head"])

    def test_a_head_that_changes_the_workflow_file_is_failed(self):
        code, out, fake = self.run_with({"base": blob(), "head": blob("c" * 40)})
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)
        self.assertIn(f"check failure: {MIGRATION}", out)
        self.assertNotIn("founder step", out)
        self.assertNotIn("annotations", fake.calls, "a changed workflow's annotations prove nothing")

    def test_a_workflow_file_missing_on_either_side_is_failed(self):
        for side, reason in (("base", "is not on the default branch"), ("head", "is not on this head")):
            with self.subTest(missing=side):
                files = {"base": blob(), "head": blob()}
                files[side] = (1, "", "gh: Not Found (HTTP 404)")
                code, out, fake = self.run_with(files)
                self.assertEqual(code, 1, out)
                self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)
                self.assertIn(reason, out)
                self.assertNotIn("founder step", out)
                self.assertNotIn("annotations", fake.calls)

    def test_an_unreadable_workflow_file_is_unknown(self):
        bad = (1, "", "gh: Bad Gateway (HTTP 502)")
        cases = {"base read fails": {"base": bad, "head": blob()},
                 "head read fails": {"base": blob(), "head": bad},
                 "not a file": {"base": ok({"type": "dir", "sha": BLOB}), "head": blob()},
                 "malformed blob sha": {"base": blob(), "head": blob("C" * 40)}}
        for label, files in cases.items():
            with self.subTest(label):
                code, out, fake = self.run_with(files)
                self.assertEqual(code, 3, out)
                self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)
                self.assertIn("founder-step marker unread", out)
                self.assertNotIn("annotations", fake.calls)

    def test_an_empty_workflow_path_is_unknown(self):
        runs, sts, wf = only_the_designed_red()
        wf = [dict(w, path="") if w.get("name") == "Migration merge gate" else w for w in wf]
        fake = founder_fake(runs, sts, wf, founder=declaration(DECLARED))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 3, out)
        self.assertEqual(fake.file_reads, [])

    def test_any_yaml_file_directly_in_the_workflows_folder_is_compared(self):
        for name, url in (("Build App.yml", "Build%20App.yml"), ("-build.yaml", "-build.yaml")):
            with self.subTest(name=name):
                runs, sts, wf = only_the_designed_red()
                wf = [dict(w, path=".github/workflows/" + name) if w.get("name") == "Migration merge gate" else w
                      for w in wf]
                fake = founder_fake(runs, sts, wf, founder=declaration(DECLARED))
                fake.workflow_url = ".github/workflows/" + url
                code, out = go(fake, "--require", "Unit Tests")
                self.assertEqual(code, 4, out)
                self.assertEqual(sorted(set(fake.file_reads)), ["base", "head"])

    def test_marker_titles_without_a_pinned_workflow_are_not_excused(self):
        runs, sts, wf = only_the_designed_red()
        runs = [dict(r, annotation_titles=frozenset({MARKER})) if r["name"] == MIGRATION else r for r in runs]
        verdict, reasons = ci_wait.judge(runs, sts, wf, ["Unit Tests"], frozenset({DECLARED}))
        self.assertEqual(verdict, "FAILED", reasons)


class MarkerEvidenceGuards(unittest.TestCase):
    """Round 3, kind K1: a name proves which check ran, never why it failed. Only the declared marker,
    read in full from the check's annotations, excuses a red; anything less is FAILED or UNKNOWN."""

    def test_the_designed_red_with_its_marker_is_founder_step(self):  # positive control for this class
        fake = founder_fake(*only_the_designed_red(), founder=declaration(DECLARED))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 4, out)
        self.assertEqual(fake.calls.count("annotations"), 2, "one page for each of the two declared runs")

    def test_a_declared_red_without_the_marker_is_failed(self):  # guard 1
        cases = {"the old shared title (the real answer today)": (2, notes("", OLD_TITLE)),
                 "only the runner's exit note": (1, notes(""))}
        for label, (count, answer) in cases.items():
            with self.subTest(label):
                runs, sts, wf = only_the_designed_red()
                code, out = go(founder_fake(with_output(runs, annotations_count=count), sts, wf,
                                            founder=declaration(DECLARED), notes_queue=[answer]),
                               "--require", "Unit Tests")
                self.assertEqual(code, 1, out)
                self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)
                self.assertIn(f"check failure: {MIGRATION}", out)
                self.assertNotIn("founder step", out)

    def test_two_same_named_checks_in_one_suite_excuse_neither(self):  # guard 2
        runs, sts, wf = only_the_designed_red()
        mig = next(r for r in runs if r["name"] == MIGRATION)
        twin = dict(mig, id=7999)
        verdict, reasons = ci_wait.judge(marked(runs + [twin]), sts, wf, ["Unit Tests"], frozenset({DECLARED}))
        self.assertEqual(verdict, "FAILED", reasons)
        self.assertEqual(reasons.count(f"check failure: {MIGRATION}"), 2, reasons)
        code, out = go(founder_fake(runs + [twin], sts, wf, founder=declaration(DECLARED)), "--require", "Unit Tests")
        self.assertEqual(code, 1, out)

    def test_a_check_from_another_app_is_never_excused(self):  # guard 3
        runs, sts, wf = only_the_designed_red()
        runs = [dict(r, app={"slug": "other"}) if r["name"] == MIGRATION else r for r in runs]
        verdict, reasons = ci_wait.judge(marked(runs), sts, wf, ["Unit Tests"], frozenset({DECLARED}))
        self.assertEqual(verdict, "FAILED", reasons)
        self.assertNotIn("founder step", " ".join(reasons))
        fake = founder_fake(runs, sts, wf, founder=declaration(DECLARED))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 1, out)
        self.assertNotIn("annotations", fake.calls, "another app's check is not a candidate, so nothing is read")

    def test_an_unread_marker_is_unknown(self):  # guard 4
        runs, sts, wf = only_the_designed_red()
        cases = {
            "a page short of the count": (runs, [notes(MARKER), ok([])]),
            "a page that is not a list": (runs, [ok({"message": "Not Found"})]),
            "a note whose title is not text": (runs, [ok([{"title": 5}, {"title": MARKER}])]),
            "a page longer than the count": (runs, [notes("", MARKER, "extra")]),
            "no annotation count": (with_output(runs), [DESIGNED_NOTES]),
            "a count that is not an int": (with_output(runs, annotations_count="2"), [DESIGNED_NOTES]),
            "no check-run id": ([{k: v for k, v in r.items() if k != "id"} for r in runs], [DESIGNED_NOTES]),
        }
        for label, (these, answers) in cases.items():
            with self.subTest(label):
                code, out = go(founder_fake(these, sts, wf, founder=declaration(DECLARED), notes_queue=answers),
                               "--require", "Unit Tests")
                self.assertEqual(code, 3, out)
                self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)
                self.assertIn("founder-step marker unread", out)

    def test_an_unread_marker_never_hides_a_proven_failure(self):  # sweep 4 P1 (Astra, Codex, Claude)
        # The real head keeps its three unrelated startup_failure workflow runs: proven failures.
        runs, sts, wf = real_head()
        code, out = go(founder_fake(runs, sts, wf, founder=declaration(DECLARED),
                                    notes_queue=[(1, "", "gh: Bad Gateway (HTTP 502)")]), "--require", "Unit Tests")
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)
        self.assertIn("workflow run startup_failure: Migration additive-only check", out)
        self.assertIn("founder-step marker unread (also red)", out)

    def test_a_note_without_a_title_is_no_marker_not_an_unread_page(self):
        # GitHub's annotation title is nullable; a missing or null title is simply not the marker.
        runs, sts, wf = only_the_designed_red()
        code, out = go(founder_fake(runs, sts, wf, founder=declaration(DECLARED),
                                    notes_queue=[ok([{"message": "x"}, {"title": None}])]), "--require", "Unit Tests")
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)
        code, out = go(founder_fake(runs, sts, wf, founder=declaration(DECLARED),
                                    notes_queue=[ok([{"title": None}, {"title": MARKER}])]), "--require", "Unit Tests")
        self.assertEqual(code, 4, out)  # control: the same page with the marker is the founder step


class OneValidatorGuards(unittest.TestCase):
    """Round 3, kind K2: one validator for every GitHub page. Evidence with two readings is unread
    (UNKNOWN in the waiter; the release filter supersedes nothing), never resolved to one."""

    GOOD = ("2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z")

    def assert_unread(self, runs, wf):
        import pr_release_gate
        code, out = go(founder_fake(runs, [], wf), "--require", "X")
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)
        return pr_release_gate.without_superseded_runs(runs, {"total_count": len(wf), "workflow_runs": wf}, SHA)

    def test_control_a_well_formed_rerun_is_superseded_by_both_readers(self):
        import pr_release_gate
        runs, _, wf = red_then_green_head(*self.GOOD)
        self.assertEqual(go(founder_fake(runs, [], wf), "--require", "X")[0], 0)
        self.assertNotIn(runs[0], pr_release_gate.without_superseded_runs(
            runs, {"total_count": 2, "workflow_runs": wf}, SHA))

    def test_an_impossible_or_non_ascii_trigger_time_supersedes_nothing(self):  # guard 5
        for green_at in ("2026-13-99T99:99:99Z", "２０２６-12-01T01:00:00Z"):
            with self.subTest(green_at=green_at):
                runs, _, wf = red_then_green_head(self.GOOD[0], green_at)
                self.assertIn(runs[0], self.assert_unread(runs, wf))

    def test_a_workflow_run_of_another_head_supersedes_nothing(self):  # guard 6
        runs, _, wf = red_then_green_head(*self.GOOD)
        wf = [dict(wf[0], head_sha=SHA), dict(wf[1], head_sha="e" * 40)]
        self.assertIn(runs[0], self.assert_unread(runs, wf))

    def test_a_check_run_of_another_head_is_unknown(self):  # guard 6, check-run side
        runs, _, wf = red_then_green_head(*self.GOOD)
        code, out = go(founder_fake([runs[0], dict(runs[1], head_sha="e" * 40)], [], wf), "--require", "X")
        self.assertEqual(code, 3, out)

    def test_one_check_run_id_described_twice_is_unknown(self):  # guard 7
        import pr_release_gate
        runs, _, wf = red_then_green_head(*self.GOOD)
        page = {"total_count": len(wf), "workflow_runs": wf}
        distinct = [dict(runs[0], id=7), dict(runs[1], id=8)]
        self.assertNotIn(distinct[0], pr_release_gate.without_superseded_runs(distinct, page, SHA))  # control
        twice = [dict(runs[0], id=7), dict(runs[1], id=7)]
        self.assertIn(twice[0], pr_release_gate.without_superseded_runs(twice, page, SHA),
                      "the release filter dropped a red run whose id another run also claims")
        self.assertEqual(go(founder_fake([dict(runs[0], id=7), dict(runs[1], id=8)], [], wf), "--require", "X")[0],
                         0)  # control: distinct ids
        for ids in ((7, 7), (True, 8), ("7", 8), (0, 8)):
            with self.subTest(ids=ids):
                code, out = go(founder_fake([dict(runs[0], id=ids[0]), dict(runs[1], id=ids[1])], [], wf),
                               "--require", "X")
                self.assertEqual(code, 3, out)


class AmbiguousAbsenceGuards(unittest.TestCase):
    """Round 3, kind K3: only gh's own single, final "(HTTP 404)" line means the file is absent, and a
    declaration that cannot be read is UNKNOWN, never a crash or an empty list."""

    def test_http_status_counts_only_one_final_gh_line(self):  # guard 8
        self.assertIsNone(ci_wait.http_status("gh: Bad Gateway (HTTP 502)\nupstream said (HTTP 404)"))
        self.assertEqual(ci_wait.http_status("gh: Not Found (HTTP 404)"), 404)
        self.assertIsNone(ci_wait.http_status("error (HTTP 404)"))

    def test_an_ambiguous_404_through_the_waiter_is_unknown_not_absence(self):  # guard 8
        fake = founder_fake(*only_the_designed_red(),
                            founder=(1, "", "gh: Bad Gateway (HTTP 502)\nupstream said (HTTP 404)"))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 3, out)
        self.assertIn("could not read the founder-step declaration", out)

    def test_a_declaration_nested_too_deep_is_unknown_not_a_crash(self):  # guard 10
        # Python 3.14 parses 2000 levels; its JSON parser hits RecursionError only near a million.
        for depth in (2000, 10 ** 6):
            with self.subTest(depth=depth):
                fake = founder_fake(*only_the_designed_red(), founder=raw_declaration("[" * depth + "]" * depth))
                code, out = go(fake, "--require", "Unit Tests")
                self.assertEqual(code, 3, out)
                self.assertIn("could not read the founder-step declaration", out)

    def test_nan_inside_a_github_answer_is_unknown(self):  # mutation guard: strict_json keeps parse_constant
        # NaN sits in a field nothing else validates, on an otherwise green answer.
        text = ('{"total_count":1,"check_runs":[{"name":"Build","status":"completed","conclusion":"success",'
                '"check_suite":{"id":1},"started_at":NaN}]}')
        self.assertEqual(go(green_fake(checks=[(0, text.replace("NaN", '"x"'), "")]))[0], 0)  # control
        code, out = go(green_fake(checks=[(0, text, "")]))
        self.assertEqual(code, 3, out)


class ReportingGuards(unittest.TestCase):
    """Round 3, kind K4: a founder note is added to the other reasons, never instead of them."""

    def test_an_unproven_required_check_still_names_the_founder_red(self):  # guard 12
        runs, sts, wf = only_the_designed_red()
        runs = [dict(r, conclusion="skipped") if r["name"] == "Unit Tests" else r for r in runs]
        verdict, reasons = ci_wait.judge(marked(runs), sts, wf, ["Unit Tests"], frozenset({DECLARED}))
        self.assertEqual(verdict, "UNKNOWN", reasons)
        self.assertIn("required check Unit Tests finished skipped, not success", reasons)
        self.assertTrue(any(r.startswith(f"founder step (also red): check failure: {MIGRATION} (suite ")
                            for r in reasons), reasons)


def one_designed_red():
    """The designed-red head with one declared run only (suite 1002): the suite-1011 run and its
    workflow run are left out, so a test can say exactly which run may be read."""
    runs, sts, wf = only_the_designed_red()
    return ([r for r in runs if (r["check_suite"]["id"], r["name"]) != (1011, MIGRATION)], sts,
            [w for w in wf if w["check_suite_id"] != 1011])


def run_id(runs, suite):
    return next(r["id"] for r in runs if r["name"] == MIGRATION and r["check_suite"]["id"] == suite)


class MarkerReadGuards(unittest.TestCase):
    """Round 4: which runs are read, and that the reader asks for the right run and the right page."""

    def test_only_a_candidate_is_read(self):  # item 1
        runs, sts, wf = one_designed_red()
        fake = founder_fake(runs, sts, wf, founder=declaration(DECLARED))
        self.assertEqual(go(fake, "--require", "Unit Tests")[0], 4)  # control: the lone candidate is read
        self.assertEqual(fake.notes_read, [(run_id(runs, 1002), 1)])
        twin = dict(next(r for r in runs if r["name"] == MIGRATION), id=7999)
        fake = founder_fake(runs + [twin], sts, wf, founder=declaration(DECLARED))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 1, out)
        self.assertNotIn("annotations", fake.calls, "two same-named checks in one suite: neither is a candidate")

    def test_a_superseded_declared_red_is_not_read(self):  # item 1
        runs, sts, wf = only_the_designed_red()
        green = {"id": 7998, "name": MIGRATION, "status": "completed", "conclusion": "success",
                 "app": {"slug": "github-actions"}, "check_suite": {"id": 9002}}
        rerun = {"id": 5998, "workflow_id": 102, "name": "Migration merge gate", "check_suite_id": 9002,
                 "status": "completed", "conclusion": "success", "created_at": "2026-12-09T13:00:00Z"}
        fake = founder_fake(runs + [green], sts, wf + [rerun], founder=declaration(DECLARED))
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 0, out)
        self.assertNotIn("annotations", fake.calls)

    def test_each_candidate_is_judged_by_its_own_annotations(self):  # item 2
        runs, sts, wf = only_the_designed_red()
        a, b = run_id(runs, 1002), run_id(runs, 1011)
        for marked_id, marked_suite, plain_suite in ((a, 1002, 1011), (b, 1011, 1002)):
            with self.subTest(marked_suite=marked_suite):
                plain_id = b if marked_id == a else a
                fake = founder_fake(runs, sts, wf, founder=declaration(DECLARED),
                                    notes_by={(marked_id, 1): DESIGNED_NOTES, (plain_id, 1): notes("", OLD_TITLE)})
                code, out = go(fake, "--require", "Unit Tests")
                self.assertEqual(code, 1, out)
                self.assertIn(f"founder step (also red): check failure: {MIGRATION} (suite {marked_suite})", out)
                self.assertNotIn(f"(suite {plain_suite}", out)
                self.assertIn(f"\n  - check failure: {MIGRATION}\n", out)
                self.assertEqual(sorted(fake.notes_read), sorted([(a, 1), (b, 1)]))

    def test_the_marker_on_page_two_is_found(self):  # item 2
        runs, sts, wf = only_the_designed_red()
        runs = with_output(runs, annotations_count=101)
        first = ok([{"title": "", "message": "noise"}] * 100)
        by = {}
        for r in runs:
            if r["name"] == MIGRATION:
                by[(r["id"], 1)], by[(r["id"], 2)] = first, notes(MARKER)
        fake = founder_fake(runs, sts, wf, founder=declaration(DECLARED), notes_by=by)
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 4, out)
        a, b = run_id(runs, 1002), run_id(runs, 1011)
        self.assertEqual(sorted(fake.notes_read), sorted([(a, 1), (a, 2), (b, 1), (b, 2)]))

    def test_a_run_claiming_over_a_thousand_notes_is_unread_after_ten_pages(self):  # item 8
        runs, sts, wf = only_the_designed_red()
        runs = with_output(runs, annotations_count=1500)
        full = ok([{"title": ""}] * 100)
        by = {(r["id"], n): full for r in runs if r["name"] == MIGRATION for n in range(1, 16)}
        fake = founder_fake(runs, sts, wf, founder=declaration(DECLARED), notes_by=by)
        code, out = go(fake, "--require", "Unit Tests")
        self.assertEqual(code, 3, out)
        self.assertIn("founder-step marker unread", out)
        for rid in (run_id(runs, 1002), run_id(runs, 1011)):
            self.assertEqual([p for i, p in fake.notes_read if i == rid], list(range(1, 11)))


class AllowanceForMarkersGuard(unittest.TestCase):
    def test_marker_reads_are_budgeted_before_every_poll_including_the_first(self):  # item 10
        runs, sts, wf = only_the_designed_red()
        running = [dict(r, status="in_progress", conclusion=None) if r["name"] == "Unit Tests" else r for r in runs]
        # One declared step: up to 20 annotation pages and 4 workflow-file reads (RA-9118) a poll.
        self.assertEqual((ci_wait.PIN_READS + ci_wait.MARKER_PAGES) * 2, 24)
        # One short of the marker budget: no check is read at all, not even on the first poll.
        for spare, want_code, want_reads in ((23, 3, 0), (24, 4, 2)):
            with self.subTest(spare=spare):
                fake = founder_fake(runs, sts, wf, founder=declaration(DECLARED),
                                    checks_queue=[checks(running), checks(runs)])
                fake.queues["rate"] = [allowance(remaining=ci_wait.RESERVE + spare)]
                code, out = go(fake, "--require", "Unit Tests")
                self.assertEqual(code, want_code, out)
                self.assertEqual(fake.calls.count("checks"), want_reads, out)
                if spare == 23:
                    self.assertIn("API allowance", out)
                    self.assertEqual(fake.calls.count("annotations"), 0, out)


class HttpStatusCountGuard(unittest.TestCase):
    def test_two_gh_status_lines_are_ambiguous(self):  # item 6
        self.assertIsNone(ci_wait.http_status("gh: x (HTTP 500)\ngh: Not Found (HTTP 404)"))
        self.assertEqual(ci_wait.http_status("gh: x\ngh: Not Found (HTTP 404)"), 404)  # control


class Round5Guards(unittest.TestCase):
    """Round 5: one GitHub adapter, a nullable workflow name, and a required list read only once."""

    def test_the_waiter_uses_the_one_github_adapter(self):  # item 1
        self.assertIs(ci_wait.make_call, pr_merge_ready.make_call)
        self.assertIs(ci_wait.gh_run, pr_merge_ready.gh_run)

    def test_a_null_workflow_name_is_read_and_its_failure_is_failed(self):  # item 2
        fake = green_fake(checks=[checks([FAILED_RUN])], workflows=[workflows([dict(WF_DONE, name=None,
                                                                                     conclusion="failure")])])
        code, out = go(fake)
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("CI_WAIT_FAILED"), out)
        self.assertIn("workflow run failure: workflow 10", out)
        code, out = go(green_fake(workflows=[workflows([dict(WF_DONE, name=5)])]))
        self.assertEqual(code, 3, out)  # a name that is neither text nor null is still unread

    def test_a_null_named_red_run_is_still_superseded_by_the_release_filter(self):  # item 2
        import pr_release_gate
        runs, _, wf = red_then_green_head("2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z")
        wf = [dict(wf[0], name=None), wf[1]]
        kept = pr_release_gate.without_superseded_runs(runs, {"total_count": 2, "workflow_runs": wf}, SHA)
        self.assertEqual(kept, [runs[1]])

    def test_a_one_shot_required_list_is_never_green(self):  # item 3
        neutral = dict(GREEN_RUN, conclusion="neutral")
        fake = green_fake(checks=[checks([neutral])])
        verdict, reasons, _ = ci_wait.wait(REPO, SHA, iter(["Build"]), ci_wait.FLOOR, 3600, fake.run,
                                           fake.sleep, fake.now)
        self.assertEqual(verdict, "UNKNOWN", reasons)
        self.assertIn("required check Build finished neutral, not success", reasons)
        # Two polls: the required list must survive the first judge call, not only the first read.
        fake = green_fake(checks=[checks([RUNNING_RUN]), checks([neutral])])
        verdict, reasons, _ = ci_wait.wait(REPO, SHA, iter(["Build"]), ci_wait.FLOOR, 3600, fake.run,
                                           fake.sleep, fake.now)
        self.assertEqual((verdict, len(fake.sleeps)), ("UNKNOWN", 1), reasons)
        verdict, reasons = ci_wait.judge([neutral], [], [WF_DONE], iter(["Build"]))
        self.assertEqual(verdict, "UNKNOWN", reasons)
        self.assertEqual(ci_wait.judge([neutral], [], [WF_DONE], ["Build"])[0], "UNKNOWN")  # control: a list

    def test_a_github_answer_nested_too_deep_is_unknown_not_a_crash(self):  # item 6
        # Python 3.14 parses 100000 levels; its JSON parser raises RecursionError near a million.
        deep = "[" * 10 ** 6 + "]" * 10 ** 6
        for label, fake in (("allowance", green_fake(rate=[(0, deep, "")])),
                            ("checks", green_fake(checks=[(0, deep, "")]))):
            with self.subTest(label):
                code, out = go(fake)
                self.assertEqual(code, 3, out)
                self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)
                self.assertNotIn("Traceback", out)

    def test_the_release_filter_judges_unreadable_check_runs_as_they_are(self):  # item 7
        import pr_release_gate
        runs, _, wf = red_then_green_head("2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z")
        page = {"total_count": 2, "workflow_runs": wf}
        self.assertEqual(pr_release_gate.without_superseded_runs(runs, page, SHA), [runs[1]])  # control
        for label, these in (("a run that is not an object", runs + ["not a run"]),
                             ("non-string names", [dict(r, name=5) for r in runs]),
                             ("one check-run id twice", [dict(r, id=7) for r in runs])):
            with self.subTest(label):
                self.assertEqual(pr_release_gate.without_superseded_runs(these, page, SHA), these)



class OneUnreadableSetGuard(unittest.TestCase):
    """Review of ef834b58 (Claude, P1): output from gh that is not UTF-8 raised UnicodeDecodeError
    (a ValueError), which escaped the waiter as a traceback with exit 1, the code of CI_WAIT_FAILED.
    Design: pr_merge_ready.UNREADABLE is the one set of 'could not read' errors, and every except in
    the waiter catches exactly that set; the one adapter turns a decode failure into a failed read."""

    def test_undecodable_gh_output_is_unknown_not_a_crash(self):
        from unittest import mock
        fake = green_fake()

        def bad_bytes(*a, **k):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

        def run(args):
            if "check-runs" in " ".join(args):
                with mock.patch.object(pr_merge_ready.subprocess, "run", bad_bytes):
                    return pr_merge_ready.gh_run(args)  # the real adapter, on the bad answer
            return fake.run(args)
        out = io.StringIO()
        with redirect_stdout(out):
            code = ci_wait.main(["--repo", REPO, "--sha", SHA, "--require", "Build"],
                                run=run, sleep=fake.sleep, now=fake.now)
        self.assertEqual(code, 3, out.getvalue())
        self.assertTrue(out.getvalue().startswith("CI_WAIT_UNKNOWN"), out.getvalue())
        self.assertIn("UnicodeDecodeError", out.getvalue())

    def test_a_malformed_record_that_breaks_the_judge_is_unknown(self):
        from unittest import mock
        with mock.patch.object(ci_wait, "judge", side_effect=AttributeError("'str' object has no attribute 'get'")):
            code, out = go(green_fake())
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("CI_WAIT_UNKNOWN"), out)

    def test_every_except_in_the_waiter_catches_the_one_set(self):
        import ast
        tree = ast.parse(pathlib.Path(ci_wait.__file__).read_text())
        handlers = [h for h in ast.walk(tree) if isinstance(h, ast.ExceptHandler)]
        self.assertTrue(handlers)
        for h in handlers:
            self.assertTrue(isinstance(h.type, ast.Name) and h.type.id == "UNREADABLE",
                            f"line {h.lineno}: a waiter except must catch UNREADABLE, the one owner")
        self.assertIs(ci_wait.UNREADABLE, pr_merge_ready.UNREADABLE)
        self.assertTrue(issubclass(UnicodeDecodeError, pr_merge_ready.UNREADABLE))
        self.assertTrue(issubclass(RecursionError, pr_merge_ready.UNREADABLE))


class DeepJsonIsOrdinaryMalformedJson(unittest.TestCase):
    """Codex sweep of ef834b58: the release readers let RecursionError through. strict_json, the one
    JSON reader, now raises ValueError for nesting too deep to parse, so each reader refuses it on
    the path it already has for malformed JSON."""
    DEEP = "[" * 1000000 + "]" * 1000000

    def test_strict_json_raises_value_error(self):
        with self.assertRaises(ValueError):
            pr_merge_ready.strict_json(self.DEEP)

    def test_the_release_readers_refuse_without_a_recursion_error(self):
        import subprocess
        from unittest import mock
        import pr_release_gate
        answer = subprocess.CompletedProcess([], 0, stdout=self.DEEP, stderr="")
        with mock.patch.object(pr_release_gate.subprocess, "run", return_value=answer):
            problems = pr_release_gate.remote_checks_problems("gh pr ready 1", ".")
            self.assertTrue(problems and "not single-meaning JSON" in problems[0], problems)
            for read in (lambda: pr_release_gate._gh_api("x", "."),
                         lambda: pr_release_gate._publication_api("x", pathlib.Path("."))):
                with self.assertRaises(ValueError):
                    read()

if __name__ == "__main__":
    unittest.main()
