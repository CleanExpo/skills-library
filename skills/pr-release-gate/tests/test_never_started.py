"""A job GitHub never started is named as that, not as a failed test (UNI-3706).

From 02/12/2026 GitHub refused to start jobs because of account billing. Each refused job ended in about
three seconds with no steps, and our tools printed it as an ordinary failure for six hours. Check runs
143266248958 and 143256909952 are recorded in fixtures/never_started_billing.json.

CATCHES: a refused job printed as an ordinary failure by any of the three readers; an ordinary failure, or
a job that could not be read, called "not started"; the explanation changing a verdict or hiding another
red check; reads made for a head that is not red, or beyond the API allowance.
MISSES: GitHub rewording its billing sentence (the job is then named "never started", cause not stated).
"""
import io
import json
import pathlib
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import ci_wait  # noqa: E402
import pr_merge_ready  # noqa: E402
import pr_release_gate  # noqa: E402

RECORDS = json.loads((HERE / "fixtures/never_started_billing.json").read_text(encoding="utf-8"))["records"]
SHA = RECORDS[0]["check_run"]["head_sha"]
REPO = "owner/repo"
ACTIONS = {"slug": "github-actions"}
FIRST = "JOB NOT STARTED: ACCOUNT BILLING (GitHub refused to start %d job(s);"
HTTP_502 = (1, "", "gh: Bad Gateway (HTTP 502)")


def red(run_id, name, conclusion="failure", app=ACTIONS, **more):
    return dict({"id": run_id, "name": name, "status": "completed", "conclusion": conclusion, "app": app,
                 "head_sha": SHA, "check_suite": {"id": 900}}, **more)


RAN = red(77, "Lint")
RAN_JOB = {"id": 77, "head_sha": SHA, "steps": [{"name": "eslint"}], "runner_name": "mini"}
IDLE_JOB = {"id": 77, "head_sha": SHA, "steps": [], "runner_name": ""}


class GitHub:
    """Answers gh by path. Any request it was not given an answer for fails the test. Like GitHub, it takes
    one off the hourly allowance for each answer except the allowance itself."""

    def __init__(self, runs, jobs=None, notes=None, remaining=4000):
        self.runs, self.remaining = runs, remaining
        self.jobs = {r["job"]["id"]: r["job"] for r in RECORDS}
        self.jobs.update(jobs or {})
        self.notes = {r["job"]["id"]: r["annotations"] for r in RECORDS}
        self.notes.update(notes or {})
        self.looked = []  # the job and note reads, in order
        self.balances = None  # how many times the allowance can still be read; None is always

    def answer(self, path):
        if path == "rate_limit":
            if self.balances is not None:
                self.balances -= 1
                if self.balances < 0:
                    return HTTP_502
            return {"resources": {"core": {"remaining": self.remaining, "reset": 0}}}
        self.remaining -= 1
        path = path.split("/", 3)[3]  # below repos/<owner>/<repo>/
        if path.startswith("contents/"):
            return (1, "", "gh: Not Found (HTTP 404)")
        if path.startswith("actions/jobs/"):
            self.looked.append(path)
            return self.jobs[int(path.rsplit("/", 1)[1])]
        if "/annotations?" in path:
            self.looked.append(path)
            return self.notes[int(path.split("/")[1])]
        if path.startswith(f"commits/{SHA}/check-runs"):
            return {"total_count": len(self.runs), "check_runs": self.runs}
        if path.startswith(f"commits/{SHA}/statuses"):
            return []
        if path.startswith(f"commits/{SHA}/status"):
            return {"state": "pending", "total_count": 0, "statuses": []}
        if path.startswith("actions/runs?"):
            return {"total_count": 0, "workflow_runs": []}
        raise AssertionError(f"unexpected read: {path}")

    def run(self, args):
        if args[:2] == ["api", "graphql"]:
            got = {"data": {"repository": {"pullRequest": {
                "state": "OPEN", "isDraft": False, "mergeStateStatus": "BLOCKED", "headRefOid": SHA,
                "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []}}}}}
        else:
            got = self.answer(args[1])
        return got if isinstance(got, tuple) else (0, json.dumps(got), "")


def wait(github, *extra):
    out = io.StringIO()
    with redirect_stdout(out):
        code = ci_wait.main(["--repo", REPO, "--sha", SHA, "--require", "Unit Tests", "--timeout", "0", *extra],
                            run=github.run, sleep=lambda s: None, now=lambda: 0)
    return code, out.getvalue().splitlines()


def merge_ready(github):
    out = io.StringIO()
    with redirect_stdout(out), mock.patch.object(pr_merge_ready, "gh_run", github.run), \
            mock.patch.object(pr_merge_ready, "publisher_id", lambda: 1), \
            mock.patch.object(sys, "argv", ["pr_merge_ready.py", "--repo", REPO, "--pr", "1"]):
        code = pr_merge_ready.main()
    return code, out.getvalue().splitlines()


def before_pr(github):
    def api(path, cwd):
        got = github.answer(path.replace("{owner}/{repo}", REPO))
        if isinstance(got, tuple):
            raise ValueError(got[2])
        return got
    with mock.patch.object(pr_release_gate, "full_suite_problems", lambda *a: []), \
            mock.patch.object(pr_release_gate, "hand_start_hint", lambda *a: ""):
        return pr_release_gate.head_github_problems(SHA, ".", api=api)


REFUSED = [r["check_run"] for r in RECORDS]


class BillingIsSaidFirst(unittest.TestCase):
    def test_both_scripts_print_it_first_with_their_own_exit_code(self):
        for name, script in (("ci_wait", wait), ("pr_merge_ready", merge_ready)):
            with self.subTest(name):
                code, lines = script(GitHub(REFUSED))
                self.assertEqual(code, 5, lines)
                self.assertTrue(lines[0].startswith(FIRST % 2), lines)
                self.assertIn("founder action, see RA-8831", lines[0])
                self.assertIn("  - GitHub never started this job (account billing): Unit Tests", lines)

    def test_the_line_is_first_even_beside_the_interval_note(self):
        _, lines = wait(GitHub(REFUSED), "--interval", "30")
        self.assertTrue(lines[0].startswith("JOB NOT STARTED"), lines)
        self.assertTrue(any("raised to the" in x for x in lines), lines)

    def test_the_check_before_a_pull_request_names_billing(self):
        problems = before_pr(GitHub(REFUSED))
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("Unit Tests: GitHub never started it", problems[0])
        self.assertIn("account billing; re-running will not help", problems[0])

    def test_a_real_failure_beside_it_is_still_listed_and_not_counted(self):
        for script in (wait, merge_ready):
            code, lines = script(GitHub([*REFUSED, RAN], {77: RAN_JOB}))
            self.assertEqual(code, 5, lines)
            self.assertTrue(lines[0].startswith(FIRST % 2), lines)
            self.assertIn("  - check failure: Lint", lines)
            self.assertFalse(any("never started" in x and "Lint" in x for x in lines), lines)


class OtherwiseItIsAnOrdinaryFailure(unittest.TestCase):
    def test_a_job_that_ran_and_failed(self):
        for script in (wait, merge_ready):
            github = GitHub([RAN], {77: RAN_JOB})
            code, lines = script(github)
            self.assertEqual(code, 1, lines)
            self.assertNotIn("tarted", "".join(lines))
            self.assertEqual(github.looked, ["actions/jobs/77"])  # it was asked, and its notes were not needed
        self.assertEqual(before_pr(GitHub([RAN], {77: RAN_JOB})), ["Lint: FAILURE"])

    def test_a_job_with_a_runner_or_with_steps_did_start(self):
        for job in (dict(IDLE_JOB, runner_name="mini"), dict(IDLE_JOB, steps=[{"name": "Set up job"}])):
            code, lines = wait(GitHub([RAN], {77: job}))
            self.assertEqual(code, 1, lines)
            self.assertNotIn("tarted", "".join(lines))

    def test_a_job_that_cannot_be_read_is_never_called_not_started(self):
        no_runner_key = {k: v for k, v in IDLE_JOB.items() if k != "runner_name"}
        answers = {"failed read": HTTP_502, "empty": {}, "list": [], "no runner name": no_runner_key,
                   "null steps": dict(IDLE_JOB, steps=None), "another job": dict(IDLE_JOB, id=78),
                   "another commit": dict(IDLE_JOB, head_sha="b" * 40)}
        for name, job in answers.items():
            with self.subTest(name):
                for script in (wait, merge_ready):
                    code, lines = script(GitHub([RAN], {77: job}, {77: RECORDS[0]["annotations"]}))
                    self.assertEqual(code, 1, lines)
                    self.assertTrue(any("could not read whether GitHub started Lint" in x for x in lines), lines)
                    self.assertFalse(any("never started" in x for x in lines), lines)
                self.assertEqual(before_pr(GitHub([RAN], {77: job})), ["Lint: FAILURE"])

    def test_another_cause_or_unread_notes_is_never_started_but_not_billing(self):
        quoted = [{"message": "Docs: " + pr_merge_ready.BILLING_TEXT}]
        for notes in ([], [{"message": "The runner has gone away"}], [{"message": None}], quoted, {}, HTTP_502):
            with self.subTest(notes=notes):
                for script in (wait, merge_ready):
                    code, lines = script(GitHub([RAN], {77: dict(IDLE_JOB, runner_name=None)}, {77: notes}))
                    self.assertEqual(code, 1, lines)
                    self.assertFalse(lines[0].startswith("JOB NOT STARTED"), lines)
                    self.assertTrue(any("GitHub never started this job (no runner, 0 steps" in x for x in lines), lines)
                self.assertIn("runner offline or billing", before_pr(GitHub([RAN], {77: IDLE_JOB}, {77: notes}))[0])


class ItOnlyExplainsARedHead(unittest.TestCase):
    def test_a_head_that_is_not_red_costs_no_extra_read(self):
        running = red(5, "Unit Tests", None, status="in_progress")
        passed = red(5, "Unit Tests", "success")
        skipped = red(6, "Deploy", "skipped")
        for runs, code in (([running], 3), ([passed, skipped], 0)):
            github = GitHub(runs)
            self.assertEqual(wait(github)[0], code)
            self.assertEqual(merge_ready(github)[0], 1)  # no receipt yet
            self.assertEqual(github.looked, [])

    def test_merge_ready_asks_nothing_while_the_head_is_only_waiting(self):
        github = GitHub(REFUSED)
        with mock.patch.object(pr_merge_ready, "evaluate", lambda *a, **k: ([], ["founder step: apply it"])):
            code, lines = merge_ready(github)
        self.assertEqual((code, github.looked), (1, []), lines)

    def test_another_apps_check_has_no_job_to_ask_about(self):
        github = GitHub([red(77, "Vercel", app={"slug": "vercel"})])
        self.assertEqual(wait(github)[0], 1)
        self.assertEqual(before_pr(github)[-1], "Vercel: FAILURE")
        self.assertEqual(github.looked, [])

    def test_a_red_job_that_a_later_green_run_replaced_is_not_reported(self):
        old = dict(REFUSED[0], workflow={"id": 3, "created_at": "2026-12-02T06:00:00Z"})
        new = red(8, "Unit Tests", "success", workflow={"id": 3, "created_at": "2026-12-02T07:00:00Z"})
        self.assertEqual(pr_merge_ready.never_started_candidates([old]), [old])  # control
        self.assertEqual(pr_merge_ready.never_started_candidates([old, new]), [])

    def test_only_ten_jobs_are_looked_at_and_the_rest_are_counted(self):
        runs = [red(i, f"job {i}") for i in range(1, 13)]
        github = GitHub(runs, {i: dict(IDLE_JOB, id=i) for i in range(1, 13)},
                        {i: RECORDS[0]["annotations"] for i in range(1, 13)})
        code, lines = wait(github)
        self.assertEqual((code, len(github.looked)), (5, 20), lines)
        self.assertTrue(lines[0].startswith(FIRST % 10), lines)
        self.assertIn("  - 2 more red job(s) were not looked at for this", lines)

    def test_the_check_before_a_pull_request_has_the_same_limit_and_still_lists_every_red(self):
        github = GitHub([red(i, f"job {i}") for i in range(1, 13)], {i: dict(IDLE_JOB, id=i) for i in range(1, 13)},
                        {i: RECORDS[0]["annotations"] for i in range(1, 13)})
        problems = before_pr(github)
        self.assertEqual((len(problems), len(github.looked)), (12, 20), problems)
        self.assertEqual(sum("GitHub never started it" in x for x in problems), 10, problems)
        self.assertEqual(problems[10:], ["job 11: FAILURE", "job 12: FAILURE"])

    def test_the_wait_never_spends_the_allowance_other_sessions_need(self):
        # One poll costs four reads before the jobs are looked at; two refused jobs cost four more.
        for spare, code, reads in ((4, 1, 0), (7, 1, 0), (8, 5, 4)):
            with self.subTest(spare=spare):
                github = GitHub(REFUSED, remaining=ci_wait.RESERVE + spare)
                got, lines = wait(github)
                self.assertEqual((got, len(github.looked)), (code, reads), lines)
                self.assertGreaterEqual(github.remaining, ci_wait.RESERVE)
                self.assertEqual(any("allowance is low" in x for x in lines), not reads, lines)

    def test_an_allowance_that_cannot_be_read_again_leaves_an_ordinary_failure(self):
        github = GitHub(REFUSED)
        github.balances = 1
        code, lines = wait(github)
        self.assertEqual((code, github.looked), (1, []), lines)
        self.assertTrue(any("could not be read: whether GitHub started" in x for x in lines), lines)


if __name__ == "__main__":
    unittest.main()
