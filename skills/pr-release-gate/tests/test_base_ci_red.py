"""The gate refuses early when main's own push CI is red on its tip commit (5/12/2026).

CARSI main had failed ci.yml on every push since 29/11/2026. A branch ran `issue`, waited
42 minutes on the machine-wide mirror lock and was then refused for lint errors in three
files it never touched. GitHub had the answer the whole time. `issue` and `preflight` now ask
for it in the cheap checks, before the lock, the mirror or any test.

What these tests hold:

1. The real CARSI answer (the runs GitHub listed on 7522ffb2 on 5/12/2026) is RED and refuses,
   naming each failed workflow, its run URL and the main SHA, and saying the branch inherits it.
2. Only `push` runs on branch `main` for that exact SHA count. Scheduled and workflow_run runs
   share the SHA and are ignored; the request itself filters on `head_sha` and `event=push`.
3. UNKNOWN is never a pass: a failed or hung call, garbage, an incomplete or paged list, a run
   for another SHA and a run missing a field all refuse.
4. Not-red states (GREEN, PENDING, INCOMPLETE, NONE) do not refuse and say what they are.
5. The waiver is explicit and narrow: it needs the exact 40-hex SHA and a reason, applies to
   RED only, never to UNKNOWN or to a different main tip, and is recorded.
6. End to end, as the real command: against a real git origin and a stand-in `gh`, a red main
   makes `preflight` and `issue --heavy-lock` exit 2 in seconds, with no lock taken and no
   test run; the waiver lets `preflight` through; a green main passes.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "pr_release_gate.py"
sys.path.insert(0, str(ROOT / "tests"))
from test_pr_release_gate import passing_checklist  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = _load("pr_release_gate_base_ci_under_test", SCRIPT)

CARSI_MAIN = "7522ffb2524358557d51bcdc733ddd71d8127f8b"
OTHER_MAIN = "0123456789abcdef0123456789abcdef01234567"
RUN_URL = "https://github.com/CleanExpo/CARSI/actions/runs/"


def run(name, workflow_id, number, status="completed", conclusion="success", event="push",
        branch="main", sha=CARSI_MAIN, run_id=1):
    return {"name": name, "workflow_id": workflow_id, "run_number": number, "status": status,
            "conclusion": conclusion, "event": event, "head_branch": branch, "head_sha": sha,
            "html_url": f"{RUN_URL}{run_id}"}


def listing(*runs, total=None):
    return {"total_count": len(runs) if total is None else total, "workflow_runs": list(runs)}


# The rows GitHub listed for CARSI main on 5/12/2026 (gh api .../actions/runs?head_sha=7522ffb2),
# push rows first, then the scheduled and workflow_run rows that share the SHA. Names, numbers,
# workflow ids, conclusions and URLs are the real ones.
CARSI_PUSH = [
    run("CI", 240849741, 2619, conclusion="failure", run_id=46639299793),
    run("CodeQL", 417993848, 199, conclusion="failure", run_id=46639300046),
    run("Main Rewrite Guard", 427281421, 93, run_id=46639299850),
    run("Security Scanning", 240849742, 2468, conclusion="failure", run_id=46639299923),
]
CARSI_SHARING_THE_SHA = [
    run("Deploy Production for 7522ffb2524358557d51bcdc733ddd71d8127f8b", 426993406, 126,
        conclusion="skipped", event="workflow_run", run_id=46640688988),
    run("Live CEC Compliance Guard", 311370975, 153, conclusion="failure", event="schedule",
        run_id=46793835120),
    run("Homepage cache purge at Brisbane midnight", 348957351, 187, event="schedule",
        run_id=47352378260),
]
CARSI_ALL = listing(*CARSI_PUSH, *CARSI_SHARING_THE_SHA)


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True,
                          check=True).stdout.strip()


class FakeApi:
    """Stands in for gate._publication_api and records what was asked."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, path, root, timeout=None):
        self.calls.append((path, timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class BaseCiStateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "remote", "add", "origin", "https://github.com/CleanExpo/CARSI.git")
        saved = gate._publication_api
        self.addCleanup(setattr, gate, "_publication_api", saved)

    def read(self, answer, sha=CARSI_MAIN):
        gate._publication_api = self.api = FakeApi(answer)
        return gate.base_ci_state(self.root, sha)

    def refused(self, answer, needle="UNKNOWN"):
        with self.assertRaises(ValueError) as caught:
            self.read(answer)
        self.assertIn(needle, str(caught.exception))
        self.assertIn("nothing was queued", str(caught.exception))
        return str(caught.exception)

    # 1 and 2: the real CARSI answer ------------------------------------------------------

    def test_the_real_carsi_answer_is_red_and_names_the_three_failed_workflows(self):
        state = self.read(CARSI_ALL)
        self.assertEqual(state["verdict"], "RED")
        self.assertEqual([r["workflow"] for r in state["failed"]],
                         ["CI", "CodeQL", "Security Scanning"])

    def test_scheduled_and_workflow_run_runs_on_the_same_sha_are_not_counted(self):
        # The Live CEC Compliance Guard failure is a scheduled run, not a push to main.
        state = self.read(listing(*CARSI_SHARING_THE_SHA))
        self.assertEqual((state["verdict"], state["runs"]), ("NONE", []))

    def test_a_push_run_on_another_branch_is_not_a_run_on_main(self):
        feature = run("CI", 240849741, 9, conclusion="failure", branch="feature")
        self.assertEqual(self.read(listing(feature))["verdict"], "NONE")

    def test_the_request_asks_github_for_this_sha_and_push_events_only(self):
        self.read(CARSI_ALL)
        path, timeout = self.api.calls[0]
        self.assertIn("repos/CleanExpo/CARSI/actions/runs?", path)
        self.assertIn(f"head_sha={CARSI_MAIN}", path)
        self.assertIn("event=push", path)
        self.assertEqual(timeout, gate.BASE_CI_TIMEOUT_SECONDS)

    def test_the_latest_run_of_a_workflow_decides(self):
        old_red = run("CI", 1, 5, conclusion="failure", run_id=5)
        new_green = run("CI", 1, 6, run_id=6)
        self.assertEqual(self.read(listing(old_red, new_green))["verdict"], "GREEN")
        self.assertEqual(self.read(listing(new_green, old_red))["verdict"], "GREEN")
        new_red = run("CI", 1, 7, conclusion="timed_out", run_id=7)
        self.assertEqual(self.read(listing(new_green, new_red))["verdict"], "RED")

    # 4: states that are not red ----------------------------------------------------------

    def test_green_pending_incomplete_and_none_are_each_named(self):
        self.assertEqual(self.read(listing(run("CI", 1, 1), run("Lint", 2, 1)))["verdict"],
                         "GREEN")
        # skipped and neutral prove nothing ran green: never labelled GREEN.
        for conclusion in ("skipped", "neutral"):
            self.assertEqual(self.read(listing(run("CI", 1, 1, conclusion=conclusion)))["verdict"],
                             "INCOMPLETE")
        self.assertEqual(self.read(listing(run("CI", 1, 1, status="in_progress",
                                               conclusion=None)))["verdict"], "PENDING")
        self.assertEqual(self.read(listing(run("CI", 1, 1, conclusion="cancelled")))["verdict"],
                         "INCOMPLETE")
        self.assertEqual(self.read(listing())["verdict"], "NONE")

    def test_red_wins_over_pending(self):
        pending = run("CI", 1, 1, status="queued", conclusion=None)
        red = run("CodeQL", 2, 1, conclusion="startup_failure")
        self.assertEqual(self.read(listing(pending, red))["verdict"], "RED")

    # 3: UNKNOWN is never a pass ----------------------------------------------------------

    def test_a_failed_call_is_unknown(self):
        self.refused(ValueError("could not read publication prerequisite: HTTP 502"))

    def test_garbage_and_incomplete_answers_are_unknown(self):
        for answer in ([], "not json", {"workflow_runs": "x", "total_count": 0},
                       {"total_count": 0}, listing(*CARSI_PUSH, total=250),
                       listing(run("CI", 1, 1), total=0)):
            with self.subTest(answer=answer):
                self.refused(answer)

    def test_a_run_for_another_commit_is_unknown(self):
        self.refused(listing(run("CI", 1, 1, sha=OTHER_MAIN)))

    def test_a_run_missing_or_nulling_any_field_the_check_reads_is_unknown(self):
        # The field list is written out here, not read from the code under test: a list the
        # check owns would lose a field in the same edit that stops validating it. A field
        # added to the check later makes the equality below fail until it is listed here.
        # Both a failed push-on-main row (would be RED) and a non-push row are tried: an
        # incomplete row must never be skipped as "some other run" (round 1 P1: event and
        # head_branch were read for the skip, not validated).
        fields = ("head_sha", "event", "head_branch", "name", "status", "conclusion",
                  "html_url", "run_number", "workflow_id")
        self.assertEqual(set(gate.BASE_CI_RUN_FIELDS), set(fields))
        samples = (run("CI", 1, 1, conclusion="failure"),
                   run("CI", 1, 1, event="schedule", conclusion="failure"),
                   run("CI", 1, 1, branch="feature", conclusion="failure"))
        for sample in samples:
            for field in fields:
                gone = dict(sample)
                del gone[field]
                with self.subTest(sample=sample["event"] + "/" + sample["head_branch"],
                                  field=field, how="missing"):
                    self.refused(listing(gone))
                if field != "conclusion":  # a null conclusion is only valid while unfinished
                    nulled = dict(sample, **{field: None})
                    with self.subTest(sample=sample["event"], field=field, how="null"):
                        self.refused(listing(nulled))
        self.refused(listing(run("CI", 1, 1, conclusion=None)))  # finished without a conclusion
        bad_rows = ["not a run", None]
        for field, value in (("status", "weird"), ("name", " "), ("event", ""),
                             ("head_branch", 7), ("html_url", "http://elsewhere/x"),
                             ("run_number", 1.5), ("run_number", True), ("run_number", 0),
                             ("run_number", "7"), ("workflow_id", True), ("conclusion", 5)):
            row = run("CI", 1, 1, conclusion="failure")
            row[field] = value
            bad_rows.append(row)
        for bad in bad_rows:
            with self.subTest(bad=bad):
                self.refused(listing(bad))

    def test_an_origin_that_is_not_github_is_unknown(self):
        git(self.root, "remote", "set-url", "origin", "https://example.com/x/y.git")
        self.refused(CARSI_ALL)

    def test_a_hung_call_is_unknown_not_a_hang(self):
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "gh"
        fake.write_text("#!/bin/sh\nsleep 30\n")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        saved = os.environ["PATH"]
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{saved}"
        self.addCleanup(os.environ.__setitem__, "PATH", saved)
        started = time.monotonic()
        with self.assertRaises(ValueError) as caught:
            gate._publication_api("repos/a/b/actions/runs", self.root, 1)
        self.assertIn("no answer within 1s", str(caught.exception))
        self.assertLess(time.monotonic() - started, 20)

    def test_a_missing_gh_is_unknown_not_a_traceback(self):
        only_git = self.root / "only-git"
        only_git.mkdir()
        (only_git / "git").symlink_to(shutil.which("git"))
        saved = os.environ["PATH"]
        os.environ["PATH"] = str(only_git)
        self.addCleanup(os.environ.__setitem__, "PATH", saved)
        with self.assertRaises(ValueError) as caught:
            gate._publication_api("repos/a/b/actions/runs", self.root, 5)
        self.assertIn("gh could not run", str(caught.exception))
        self.refused_for_real_reader()

    def refused_for_real_reader(self):
        # the whole chain, with the real reader: base_ci_state turns that into UNKNOWN
        with self.assertRaises(ValueError) as caught:
            gate.base_ci_state(self.root, CARSI_MAIN)
        self.assertIn("UNKNOWN", str(caught.exception))

    # 5: the refusal and the waiver -------------------------------------------------------

    def ensure(self, answer, override=None, sha=CARSI_MAIN):
        gate._publication_api = FakeApi(answer)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            state = gate.ensure_base_not_red(self.root, sha, override)
        return state, out.getvalue()

    def test_a_red_main_refuses_naming_workflow_run_sha_and_the_consequence(self):
        with self.assertRaises(ValueError) as caught:
            self.ensure(CARSI_ALL)
        text = str(caught.exception)
        for fact in (CARSI_MAIN, "CI (failure)", f"{RUN_URL}46639299793", "CodeQL (failure)",
                     f"{RUN_URL}46639300046", "Security Scanning (failure)",
                     f"{RUN_URL}46639299923", "inherit", "Fix main first",
                     "no --test command ran"):
            self.assertIn(fact, text)
        self.assertNotIn("Main Rewrite Guard", text, "a passing workflow was named as failed")
        self.assertIn("--allow-red-base", text)

    def test_a_pending_none_or_green_main_goes_ahead_and_says_so(self):
        state, said = self.ensure(listing(run("CI", 1, 1, status="in_progress", conclusion=None)))
        self.assertIn("PENDING", said)
        self.assertIn("not proof main is green", said)
        state, said = self.ensure(listing())
        self.assertIn("NONE", said)
        state, said = self.ensure(listing(run("CI", 1, 1)))
        self.assertEqual(state["verdict"], "GREEN")
        self.assertIn("GREEN", said)
        self.assertNotIn("not proof", said)

    def test_the_exact_sha_and_a_reason_waive_a_red_main_and_are_recorded(self):
        override = gate.red_base_override(argparse.Namespace(
            allow_red_base=CARSI_MAIN, red_base_reason="this branch is the repair for main"))
        state, said = self.ensure(CARSI_ALL, override)
        self.assertEqual(state["verdict"], "RED")
        self.assertEqual(state["override"], {"allowed_sha": CARSI_MAIN, "used": True,
                                             "reason": "this branch is the repair for main"})
        self.assertIn("Waived by --allow-red-base", said)
        self.assertIn("this branch is the repair for main", said)

    def test_a_waiver_for_another_main_tip_does_not_apply(self):
        with self.assertRaises(ValueError) as caught:
            self.ensure(CARSI_ALL, (OTHER_MAIN, "the repair for an older main"))
        self.assertIn(f"names {OTHER_MAIN[:12]}", str(caught.exception))

    def test_a_waiver_never_covers_an_unreadable_answer(self):
        with self.assertRaises(ValueError) as caught:
            self.ensure(ValueError("HTTP 502"), (CARSI_MAIN, "the repair for main"))
        self.assertIn("UNKNOWN", str(caught.exception))

    def test_a_waiver_on_a_green_main_is_recorded_as_unused(self):
        state, _ = self.ensure(listing(run("CI", 1, 1)), (CARSI_MAIN, "the repair for main"))
        self.assertFalse(state["override"]["used"])

    def test_the_waiver_flags_are_checked_before_anything_is_read(self):
        def ns(**kw):
            return argparse.Namespace(allow_red_base=kw.get("sha"), red_base_reason=kw.get("why"))
        self.assertIsNone(gate.red_base_override(ns()))
        for bad in (ns(sha=CARSI_MAIN), ns(why="the repair for main"),
                    ns(sha=CARSI_MAIN[:12], why="the repair for main"),
                    ns(sha=CARSI_MAIN.upper(), why="the repair for main"),
                    ns(sha="main", why="the repair for main"), ns(sha=CARSI_MAIN, why="  too "),
                    ns(sha=CARSI_MAIN, why="   "), ns(why="   "), ns(sha="")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                gate.red_base_override(bad)
        self.assertEqual(gate.red_base_override(ns(sha=CARSI_MAIN, why="  the repair for main ")),
                         (CARSI_MAIN, "the repair for main"))

    def test_the_run_under_the_lock_gets_the_waiver_or_it_would_refuse_after_the_wait(self):
        args = argparse.Namespace(primary_agent="claude", review_report="/tmp/r.json", test=[],
                                  heavy_lock="/tmp/x.lock", lock_timeout=60.0,
                                  allow_red_base=CARSI_MAIN, red_base_reason="the repair for main")
        command = gate.issue_command(args)
        self.assertEqual(command[command.index("--allow-red-base") + 1], CARSI_MAIN)
        self.assertEqual(command[command.index("--red-base-reason") + 1], "the repair for main")
        args.allow_red_base = args.red_base_reason = None
        self.assertNotIn("--allow-red-base", gate.issue_command(args))

    def test_the_receipt_and_the_ledger_carry_the_verdict_and_the_waiver(self):
        source = SCRIPT.read_text()
        issue = source.split("def issue_after_preflight(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn('"base_ci": found["base_ci"]', issue)
        self.assertIn('"base_ci_verdict": found["base_ci"]["verdict"]', issue)
        self.assertIn("base_ci_override_reason", issue)


# 6: the real command, a real origin, a stand-in gh -----------------------------------------

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys, time
argv = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(argv) + "\n")
if argv[:2] == ["pr", "list"]:
    print("[]")
elif argv[:1] == ["api"] and "/actions/runs" in argv[1]:
    mode = os.environ["FAKE_GH_MODE"]
    if mode == "fail":
        sys.stderr.write("HTTP 502: Bad Gateway\n")
        sys.exit(1)
    if mode == "hang":
        time.sleep(60)
    sys.stdout.write(open(os.environ["FAKE_GH_RUNS"]).read())
else:
    sys.stderr.write("unexpected gh call: " + " ".join(argv) + "\n")
    sys.exit(9)
'''


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tmp = Path(tmp.name).resolve()
        self.tmp = tmp
        origin = tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        self.repo = tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test")
        (self.repo / "base.txt").write_text("base\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        # The origin URL is the GitHub one the gate reads; git itself fetches from the bare repo.
        git(self.repo, "remote", "add", "origin", "https://github.com/example/widget.git")
        git(self.repo, "config", f"url.{origin}.insteadOf", "https://github.com/example/widget.git")
        git(self.repo, "push", "-q", "origin", "main")
        self.main = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "switch", "-qc", "feature")
        (self.repo / "change.txt").write_text("change\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "change")
        head = git(self.repo, "rev-parse", "HEAD")
        review = {
            "schema": gate.REVIEW_SCHEMA, "implementation_agent": "claude",
            "reviewer_agent": "codex", "reviewer_session_id": "independent",
            "base_sha": self.main, "head_sha": head, "verdict": "PASS", "blocking_findings": [],
            "checklist": passing_checklist("change.txt"),
            "coverage": {"reviewed": ["change.txt"], "not_reviewed": []},
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
        }
        self.review = tmp / "review.json"
        self.review.write_text(json.dumps(review))
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "gh"
        fake.write_text(FAKE_GH)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.log = tmp / "gh.log"
        self.runs = tmp / "runs.json"
        self.env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                        FAKE_GH_LOG=str(self.log), FAKE_GH_RUNS=str(self.runs),
                        FAKE_GH_MODE="ok", PR_RELEASE_GATE_MIN_FREE_GB="0")
        self.marker = tmp / "tests-ran"
        self.lock = tmp / "heavy.lock"

    def main_runs(self, *runs):
        self.runs.write_text(json.dumps(listing(*[dict(r, head_sha=self.main) for r in runs])))

    def command(self, action, *extra, **env):
        argv = [sys.executable, str(SCRIPT), action, "--primary-agent", "claude",
                "--review-report", str(self.review), "--test", f"touch {self.marker}", *extra]
        started = time.monotonic()
        done = subprocess.run(argv, cwd=self.repo, env=dict(self.env, **env), text=True,
                              capture_output=True, timeout=120)
        self.elapsed = time.monotonic() - started
        return done

    def assert_nothing_queued_or_run(self):
        self.assertFalse(self.marker.exists(), "a --test command ran")
        self.assertFalse(self.lock.exists(), "the heavy lock was taken")

    def test_a_red_main_stops_preflight_in_seconds(self):
        self.main_runs(*CARSI_PUSH)
        done = self.command("preflight")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("PR release gate BLOCKED: main (example/widget " + self.main + ") is red",
                      done.stderr)
        self.assertIn("CI (failure)", done.stderr)
        self.assertLess(self.elapsed, 60)
        self.assert_nothing_queued_or_run()

    def test_a_red_main_stops_issue_before_it_queues_on_the_heavy_lock(self):
        self.main_runs(*CARSI_PUSH)
        done = self.command("issue", "--heavy-lock", str(self.lock), "--lock-timeout", "30")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("is red", done.stderr)
        self.assertNotIn("queueing on the heavy lock", done.stdout)
        self.assertLess(self.elapsed, 60)
        self.assert_nothing_queued_or_run()

    def test_the_exact_sha_waiver_lets_preflight_through_and_says_so(self):
        self.main_runs(*CARSI_PUSH)
        done = self.command("preflight", "--allow-red-base", self.main, "--red-base-reason",
                            "this branch repairs main")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Waived by --allow-red-base", done.stdout)
        self.assertIn("this branch repairs main", done.stdout)
        done = self.command("preflight", "--allow-red-base", OTHER_MAIN, "--red-base-reason",
                            "this branch repairs main")
        self.assertEqual(done.returncode, 2)
        self.assertIn("is red", done.stderr)

    def test_a_green_main_passes_preflight(self):
        self.main_runs(run("CI", 1, 1), run("Lint", 2, 1))
        done = self.command("preflight")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("CI is GREEN on GitHub (2 push run(s))", done.stdout)
        asked = [json.loads(line) for line in self.log.read_text().splitlines()]
        runs_call = next(a for a in asked if a[0] == "api")
        self.assertRegex(runs_call[1], rf"repos/example/widget/actions/runs\?head_sha={self.main}"
                                       r"&event=push&per_page=\d+")

    def test_an_unreadable_answer_stops_preflight_as_unknown(self):
        self.main_runs(run("CI", 1, 1))
        done = self.command("preflight", FAKE_GH_MODE="fail")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("UNKNOWN", done.stderr)
        self.assertNotIn("preflight OK", done.stdout)
        done = self.command("preflight", "--allow-red-base", self.main, "--red-base-reason",
                            "this branch repairs main", FAKE_GH_MODE="fail")
        self.assertEqual(done.returncode, 2)
        self.assertIn("UNKNOWN", done.stderr)

    def test_a_half_given_waiver_stops_preflight(self):
        self.main_runs(run("CI", 1, 1))
        done = self.command("preflight", "--allow-red-base", self.main)
        self.assertEqual(done.returncode, 2)
        self.assertIn("go together", done.stderr)


if __name__ == "__main__":
    unittest.main()
