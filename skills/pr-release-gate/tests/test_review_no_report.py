"""A review lane that exits 0 and leaves no report is a failure, and a review run is not sent to claim
a board job (UNI-3970).

14/12/2026 (RA-8513 review, MacBook): the session-start hook (sot_hook.py start, registered in
~/.codex/hooks.json) told the Codex reviewer to claim a board job first. The reviewer refused its own
temp-folder command and the Codex CLI exited 0 with no report. The rerun passed only after a card was
claimed by hand. Two halves, both pinned here:

  1. Runner half (already true on main, proved here): exit 0 with no report, or an empty one, makes the
     lane fail with a named cause, and main() exits 2, never 0.
  2. Hook half (new): the lane puts SOT_REVIEWER_RUN=1 in the reviewer's environment, sot_hook.py then
     leaves out the claim-a-job rule, and the brief tells the reviewer board work is not its job.

The end-to-end cases use a fake `codex` that runs the REAL sot_hook.py the way Codex's hook does (inside
the child's environment) and, when the hook's output tells it to claim a job, exits 0 with no report: the
incident. Not proved here: that Codex 0.177.3 passes its environment to the SessionStart hook. That needs
one real CLI session after installation.

    python3 skills/pr-release-gate/tests/test_review_no_report.py
"""
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
HOOK = Path(__file__).resolve().parents[2] / "shared-knowledge" / "scripts" / "sot_hook.py"
sys.path.insert(0, str(SCRIPTS))
import independent_review as review  # noqa: E402

BASE = "a" * 40
CLAIM_RULE = "claim a job (status doing + claimed_by)"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True).stdout


def make_repo(root):
    repo = Path(root) / "candidate"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "i")
    return repo, git(repo, "rev-parse", "HEAD").strip()


# The fake codex. MODE: "silent" exits 0 with nothing; "empty" leaves a zero-byte report; "hook"
# runs the real hook with the environment it was given and behaves as the incident did when told
# to claim a job; otherwise it writes a valid FAIL report. It records what the hook printed.
FAKE = """import json, os, subprocess, sys
mode = os.environ["FAKE_CODEX_MODE"]
brief = sys.stdin.buffer.read().decode("utf-8", "replace")
open(os.environ["FAKE_CODEX_LOG"], "w").write(json.dumps({{"brief": brief, "env": os.environ.get("SOT_REVIEWER_RUN")}}))
def valid_report(head, **extra):
    return dict({{"schema": 2, "base_sha": {base!r}, "head_sha": head, "reviewer_agent": "codex",
                 "verdict": "FAIL", "blocking_findings": [{{"id": "F1", "title": "x", "file": "a.txt",
                 "severity": "P1", "class": "x", "evidence": "x"}}]}}, **extra)
if os.environ.get("FAKE_WINNER"):
    # another run on the same --out finishing first (a discovery run): a report the contract accepts
    wh = [l.split(": ", 1)[1] for l in brief.splitlines() if l.startswith("head_sha: ")][-1]
    json.dump(valid_report(wh, other_run=True), open(os.environ["FAKE_WINNER"], "w"))
if mode in ("silent", "msg"):
    if mode == "msg" or os.environ.get("FAKE_MSG"):
        argv = sys.argv
        open(argv[argv.index("--output-last-message") + 1], "w").write(os.environ["FAKE_MSG"])
    sys.stderr.write(os.environ.get("FAKE_ERR", ""))
    sys.exit(0)
if mode in ("array", "null"):
    open("reviewer-report.json", "w").write("[]" if mode == "array" else "null")
    sys.exit(0)
if mode == "empty":
    open("reviewer-report.json", "w").close()
    sys.exit(0)
if mode == "hook":
    hook = subprocess.run([{python!r}, {hook!r}, "start", "--tool", "codex", "--machine", "Test"],
                          capture_output=True, text=True, env=os.environ)
    open(os.environ["FAKE_CODEX_LOG"] + ".hook", "w").write(hook.stdout)
    if {rule!r} in hook.stdout:
        sys.exit(0)   # the incident: the model went to claim a job and never wrote a report
head = [l.split(": ", 1)[1] for l in brief.splitlines() if l.startswith("head_sha: ")][-1]
json.dump({{"schema": 2, "base_sha": {base!r}, "head_sha": head, "reviewer_agent": "codex",
           "verdict": "FAIL", "blocking_findings": [{{"id": "F1", "title": "x", "file": "a.txt",
           "severity": "P1", "class": "x", "evidence": "x"}}]}}, open("reviewer-report.json", "w"))
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.root = Path(self.t.name).resolve()
        self.repo, self.head = make_repo(self.root)
        self.outdir = self.root / "reports"
        self.outdir.mkdir()
        self.out = self.outdir / "report.json"
        self.log = self.root / "fake.log"
        self.extra_env = {}
        self.ops = self.root / "ops"
        self.ops.mkdir()
        (self.ops / "SHARED-KNOWLEDGE.md").write_text("## HARD RULE - Phill: base\n\nBase rule.\n")
        (self.ops / "jobs.json").write_text(json.dumps({"jobs": []}))
        fake = self.root / "bin dir" / "codex"
        fake.parent.mkdir()
        body = fake.parent / "fake_codex.py"
        body.write_text(FAKE.format(python=sys.executable, hook=str(HOOK), rule=CLAIM_RULE, base=BASE))
        # a /bin/sh launcher, so an interpreter path with spaces survives (the shebang splits at spaces)
        fake.write_text("#!/bin/sh\nexec %s %s \"$@\"\n" % (shlex.quote(sys.executable), shlex.quote(str(body))))
        fake.chmod(0o755)
        self.fake = str(fake)

    def run_lane(self, mode, lane="lane_codex", brief="brief"):
        env = {"FAKE_CODEX_MODE": mode, "FAKE_CODEX_LOG": str(self.log), "SOT_OPS": str(self.ops),
               "SOT_STATE": str(self.root / "state"), "SOT_DEBUG_DIR": str(self.root)}
        env.update(self.extra_env)
        # The suite may itself run inside a review (the flag is then already 1). Only the runner may set
        # it for the child, so the test starts from an environment without it.
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(review, "which", return_value=self.fake), \
                mock.patch.object(review, "_codex_limit_reached", return_value=None), \
                mock.patch.object(review, "_codex_tmp_preflight", return_value=None):
            os.environ.pop("SOT_REVIEWER_RUN", None)
            return getattr(review, lane)(brief, self.repo, self.out, BASE, self.head)


class RunnerHalfTests(Base):
    def test_exit_0_with_no_report_fails_and_names_the_cause(self):
        ok, why = self.run_lane("silent")
        self.assertFalse(ok)
        self.assertIn("exit 0", why)
        self.assertIn("left no report at the repository root", why)
        self.assertIn("not a pass", why)
        self.assertFalse(self.out.exists())

    def test_exit_0_with_an_empty_report_fails_and_names_the_cause(self):
        ok, why = self.run_lane("empty")
        self.assertFalse(ok)
        self.assertIn("report written but rejected", why)
        self.assertIn("not readable JSON", why)
        self.assertFalse(self.out.exists())

    def test_a_report_that_is_not_a_json_object_is_rejected_not_a_crash(self):
        for mode in ("array", "null"):
            ok, why = self.run_lane(mode)
            self.assertFalse(ok, mode)
            self.assertIn("report written but rejected: report is not a JSON object", why)
            self.assertFalse(self.out.exists())

    def test_the_cause_is_this_runs_output_never_an_earlier_runs_last_message(self):
        self.extra_env = {"FAKE_MSG": "first run only"}
        ok, why = self.run_lane("msg")
        self.assertIn("last message: first run only", why)
        self.extra_env = {"FAKE_ERR": "second run only"}
        ok, why = self.run_lane("silent")
        self.assertFalse(ok)
        self.assertNotIn("first run only", why)
        self.assertIn("process output: second run only", why)

    def test_the_checked_lane_reports_a_missing_review_report_after_a_good_preflight(self):
        ok, why = self.run_lane("silent", lane="lane_codex_checked")
        self.assertFalse(ok)
        self.assertIn("no valid report (exit 0)", why)

    def test_a_failed_preflight_is_its_own_refusal(self):
        with mock.patch.object(review, "_codex_tmp_preflight", return_value="mkdir left no folder"):
            ok, why = review.lane_codex_checked("b", self.repo, self.out, BASE, self.head)
        self.assertEqual((ok, why), (False, "codex not launched: mkdir left no folder"))

    def test_main_exits_2_and_prints_the_failure_never_0(self):
        brief = self.root / "brief.md"
        brief.write_text("FAILURE-PATH INVENTORY: not applicable - test brief\n")
        out = self.root / "main-out" / "report.json"
        argv = ["independent_review.py", "--brief", str(brief), "--base", self.head, "--head", self.head,
                "--repo", str(self.repo), "--out", str(out), "--lane", "codex",
                "--skip-discovery", "test", "--skip-static-check", "test"]
        env = {"FAKE_CODEX_MODE": "silent", "FAKE_CODEX_LOG": str(self.log)}
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", argv), \
                mock.patch.object(review, "which", return_value=self.fake), \
                mock.patch.object(review, "_codex_limit_reached", return_value=None), \
                mock.patch.object(review, "_codex_tmp_preflight", return_value=None), \
                contextlib.redirect_stdout(buf):
            code = review.main()
        self.assertEqual(code, 2, buf.getvalue())
        self.assertIn("NO LANE PRODUCED A VALID REPORT", buf.getvalue())
        self.assertIn("left no report at the repository root", buf.getvalue())
        self.assertFalse(out.exists())


class SharedOutIsNeverThisRunsReportTests(Base):
    """UNI-3970 round 1 (P1): a file at --out belongs to whoever wrote it. The lane judges only the
    report in its own copy, and publishes it create-only, so it can neither adopt nor replace another
    run's report."""

    def winner_env(self):
        self.extra_env = {"FAKE_WINNER": str(self.out)}

    def other_run_bytes(self):
        return self.out.read_bytes()

    def test_a_silent_reviewer_is_not_answered_by_another_runs_report_at_out(self):
        self.winner_env()
        ok, why = self.run_lane("silent")
        self.assertFalse(ok, why)
        self.assertIn("left no report at the repository root", why)
        self.assertTrue(json.loads(self.other_run_bytes())["other_run"])
        self.assertNotIn("review_copy_deps", json.loads(self.other_run_bytes()))   # never stamped as ours

    def test_a_rejected_report_is_not_answered_by_another_runs_report_at_out(self):
        self.winner_env()
        for mode in ("array", "null", "empty"):
            if self.out.exists():
                self.out.unlink()
            ok, why = self.run_lane(mode)
            self.assertFalse(ok, mode)
            self.assertIn("report written but rejected", why)
            self.assertNotIn("review_copy_deps", json.loads(self.other_run_bytes()), mode)

    def test_a_valid_report_never_replaces_a_file_that_appeared_at_out(self):
        self.winner_env()
        ok, why = self.run_lane("fail")
        self.assertFalse(ok, why)
        self.assertIn("another file appeared", why)
        data = json.loads(self.other_run_bytes())
        self.assertTrue(data["other_run"])
        self.assertNotIn("review_copy_deps", data)

    def test_with_no_other_writer_the_valid_report_is_published(self):
        ok, why = self.run_lane("fail")
        self.assertTrue(ok, why)
        self.assertIn("review_copy_deps", json.loads(self.out.read_text()))


class HookHalfTests(Base):
    def hook_text(self):
        return Path(str(self.log) + ".hook").read_text()

    def test_with_the_fix_a_hook_that_says_claim_a_job_cannot_stop_the_review(self):
        ok, why = self.run_lane("hook")
        self.assertTrue(ok, why)
        self.assertTrue(self.out.exists())
        self.assertNotIn(CLAIM_RULE, self.hook_text())
        self.assertIn("do not claim, create or update board jobs", self.hook_text())
        self.assertIn("Base rule.", self.hook_text())   # founder rules still arrive
        self.assertEqual(json.loads(self.log.read_text())["env"], "1")

    def test_mutation_without_the_environment_flag_the_incident_returns_and_is_loud(self):
        with mock.patch.object(review, "REVIEWER_RUN_ENV", "SOT_NOT_THE_FLAG"):
            ok, why = self.run_lane("hook")
        self.assertIn(CLAIM_RULE, self.hook_text())   # the planted instruction did reach the model
        self.assertFalse(ok)
        self.assertIn("left no report at the repository root", why)   # and it fails loudly, not as a pass
        self.assertFalse(self.out.exists())

    def test_the_brief_tells_the_reviewer_board_work_is_not_its_job(self):
        self.run_lane("hook")
        brief = json.loads(self.log.read_text())["brief"]
        self.assertIn("Board administration belongs to the calling agent", brief)
        self.assertIn("Complete every required review check", brief)

    def test_the_preflight_prompt_says_the_same(self):
        self.assertIn("Do not claim, create or update any board job", review._preflight_prompt("n1"))
        self.assertIn("Do not claim, create or update any board job",
                      review._preflight_prompt("n1", platform="win32"))

    def test_lane_environment_sets_the_flag_once_for_every_shell_lane(self):
        with review.lane_environment(self.repo, self.out) as (env, _tmp):
            self.assertEqual(env[review.REVIEWER_RUN_ENV], "1")
        self.assertEqual(review.REVIEWER_RUN_ENV, "SOT_REVIEWER_RUN")


if __name__ == "__main__":
    unittest.main()
