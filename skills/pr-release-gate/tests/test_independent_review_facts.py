"""The shell lanes are told the run's real base, head and report path (25/09/2026).

Two review rounds were lost to the brief: one named an --out path it never gave, and one
still carried round 1's base at the top, which both reviewers copied, so the runner rejected
both reports. The runner now appends the facts last, where they override the brief.
"""
import contextlib
import io
import json
import os
import subprocess
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402

BASE, HEAD = "a" * 40, "b" * 40
STALE_BRIEF = "Review this.\nbase_sha: " + "f" * 40 + "\nWRITE THE REPORT ONLY TO THE --out PATH.\n"


@contextlib.contextmanager
def _plain_review_copy(candidate, commit, out):
    """Stands in for the git review copy (UNI-3363), which needs a real commit and is covered by
    test_review_lane_tmpdir.py. These tests are about run facts and quota, so the reviewer just
    gets an empty folder of its own as its working directory."""
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


class RunFactsTests(unittest.TestCase):
    def setUp(self):
        p = patch.object(runner, "review_copy", _plain_review_copy)
        p.start()
        self.addCleanup(p.stop)

    def _capture(self, lane: str) -> str:
        """Run the lane against a fake CLI that records what it was given, then exits."""
        root = Path(tempfile.mkdtemp())
        seen = root / "seen.txt"
        fake = root / "fake-cli"
        fake.write_text(f'#!/bin/sh\nprintf "%s" "$*" > "{seen}"\ncat >> "{seen}"\nexit 0\n')
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        work = root / "work"
        work.mkdir()
        old, old_resolve = runner.which, runner.resolve_codex
        runner.which = lambda name: str(fake)
        runner.resolve_codex = lambda *a, **k: (str(fake), "test codex")
        try:
            getattr(runner, f"lane_{lane}")(STALE_BRIEF, work, root / "out.json", BASE, HEAD)
        finally:
            runner.which, runner.resolve_codex = old, old_resolve
        return seen.read_text()

    def test_a_written_but_rejected_codex_report_is_not_called_quota(self):
        """28/09/2026: a FAIL-with-no-blockers report was logged as "quota exhausted", because
        the quota guess matches the word anywhere in the output, brief echo included."""
        root = Path(tempfile.mkdtemp())
        work = root / "work"
        work.mkdir()
        fake = root / "fake-codex"
        fake.write_text('#!/bin/sh\ncat > /dev/null\necho "{}" > reviewer-report.json\n'
                        'echo "brief echo: quota"\nexit 0\n')
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        old, old_resolve = runner.which, runner.resolve_codex
        runner.which = lambda name: str(fake)
        runner.resolve_codex = lambda *a, **k: (str(fake), "test codex")
        try:
            ok, why = runner.lane_codex("review", work, root / "out.json", BASE, HEAD)
        finally:
            runner.which, runner.resolve_codex = old, old_resolve
        self.assertFalse(ok)
        self.assertTrue(why.startswith("report written but rejected:"), why)

    def _codex_without_report(self, reached, used, *, fresh=True):
        """A codex that writes no report, says "quota" in its output (as a brief about quota
        readers does), and records the given rate limits in its own session file."""
        import json
        root = Path(tempfile.mkdtemp())
        work, home = root / "work", root / "codex-home"
        work.mkdir()
        day = home / "sessions" / "2026" / "10" / "27"
        day.mkdir(parents=True)
        record = json.dumps({"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
            "primary": {"used_percent": used, "window_minutes": 10080, "resets_at": 1793599756},
            "rate_limit_reached_type": reached}}})
        # Control both wall-clock admission and fixture mtime. On a fast Linux
        # filesystem an immediate write can have a coarse mtime before lane startup.
        # Keep the real freshness reader; a stale-record control below must reject it.
        from shlex import quote
        now = 1_800_000_000.0
        recorded = now + 60 if fresh else now - 60
        record_path = day / "rollout-2026-10-27T08-06-41-x.jsonl"
        code = ("import os, sys; from pathlib import Path; sys.stdin.read(); "
                f"p=Path({str(record_path)!r}); p.write_text({record!r}); "
                f"os.utime(p, ({recorded!r}, {recorded!r})); "
                "print('reviewing quota_statusline.py'); "
                "print('The pre-tool scope check timed out; no report written.')")
        fake = root / "fake-codex"
        fake.write_text("#!/bin/sh\nexec " + quote(sys.executable) + " -c " + quote(code) + "\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        old, old_home = runner.which, os.environ.get("CODEX_HOME")
        old_resolve = runner.resolve_codex
        runner.which = lambda name: str(fake)
        runner.resolve_codex = lambda *a, **k: (str(fake), "test codex")
        os.environ["CODEX_HOME"] = str(home)
        try:
            instant = runner.datetime.fromtimestamp(now)
            with patch.object(runner, "datetime", wraps=runner.datetime) as clock:
                clock.now.return_value = instant
                return runner.lane_codex("review", work, root / "out.json", BASE, HEAD)
        finally:
            runner.which, runner.resolve_codex = old, old_resolve
            if old_home is None:
                os.environ.pop("CODEX_HOME", None)
            else:
                os.environ["CODEX_HOME"] = old_home

    def test_the_word_quota_in_codex_output_is_not_quota_exhaustion(self):
        """27/10/2026: a review of a quota reader was logged as "quota exhausted" at 10% weekly
        use; the real cause (a hook timing out) was in codex's last message, unread."""
        ok, why = self._codex_without_report(reached=None, used=10.0)
        self.assertFalse(ok)
        self.assertNotIn("quota exhausted", why)
        self.assertIn("pre-tool scope check timed out", why)

    def test_a_limit_codex_recorded_as_reached_is_quota_exhaustion(self):
        ok, why = self._codex_without_report(reached="primary", used=100.0)
        self.assertFalse(ok)
        self.assertTrue(why.startswith("quota exhausted (primary 100.0% used, resets 2026-11-"), why)

    def test_a_stale_reached_limit_is_not_this_runs_quota(self):
        ok, why = self._codex_without_report(reached="primary", used=100.0, fresh=False)
        self.assertFalse(ok)
        self.assertNotIn("quota exhausted", why)
        self.assertIn("pre-tool scope check timed out", why)

    def test_each_shell_lane_ends_with_the_runs_own_facts(self):
        for lane in ("cursor", "codex", "minimax"):
            if lane == "minimax":
                saved = (runner.resolve_secret, runner._minimax_quota)
                runner.resolve_secret = lambda name: "mm-test-key"
                runner._minimax_quota = lambda key: (True, "quota 90%")
            try:
                given = self._capture(lane)
            finally:
                if lane == "minimax":
                    runner.resolve_secret, runner._minimax_quota = saved
            facts = given[given.rindex("RUN FACTS"):]
            self.assertIn(f"base_sha: {BASE}", facts, lane)
            self.assertIn(f"head_sha: {HEAD}", facts, lane)
            self.assertIn(f"reviewer_agent: {lane}", facts, lane)
            self.assertIn("reviewer-report.json", facts, lane)
            # 16/10/2026 lib3-1016i/j: a brief with no report contract left MiniMax to
            # invent the schema twice. The run facts carry the shape themselves.
            self.assertIn('"schema": 2', facts, lane)
            # 16/10/2026 dr900-1016h: a reviewer that cd'd into apps/web wrote its report
            # there, and the runner moved it away as a leftover.
            self.assertIn("REPOSITORY ROOT", facts, lane)
            for item in ("coverage-ledger", "plan-conformance", "weakened-checks",
                         "mutation-control", "guard-falsification", "clean-environment-suite",
                         "blast-radius", "outbound-actions"):
                self.assertIn(item, facts, lane)
            # 16/10/2026 sec-1016g/h: MiniMax put a correct mutants array at the report's top
            # level, which validate_report never reads. The facts say where it goes.
            self.assertIn('"mutants": [...]` INSIDE the mutation-control checklist', facts, lane)


class MiniMaxLaneTests(unittest.TestCase):
    """16/10/2026: Cursor and Codex were both down and the remaining lanes had no shell. The
    minimax lane runs MiniMax-M3 inside the Claude Code CLI, so it must (a) name itself, since
    the model may call itself claude, (b) talk to MiniMax and never to an Anthropic key from
    the caller's environment, and (c) not spend a Token Plan window below its floor."""

    def _run(self, quota=(True, "quota 90%")):
        root = Path(tempfile.mkdtemp())
        work = root / "work"
        work.mkdir()
        seen = root / "env.txt"
        report = ('{"schema": 2, "base_sha": "%s", "head_sha": "%s", "reviewer_agent": "claude", '
                  '"verdict": "FAIL", "blocking_findings": [{"id": "P1-X"}]}' % (BASE, HEAD))
        fake = root / "fake-claude"
        fake.write_text(
            "#!/bin/sh\ncat > /dev/null\n"
            f'env | grep "^ANTHROPIC_" | cut -d= -f1 | sort > "{seen}"\n'
            f'echo "BASE_URL=$ANTHROPIC_BASE_URL" >> "{seen}"\n'
            f"echo '{report}' > reviewer-report.json\n"
            'echo \'{"session_id": "sess-123"}\'\nexit 0\n')
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        saved = (runner.which, runner.resolve_secret, runner._minimax_quota,
                 os.environ.get("ANTHROPIC_API_KEY"))
        runner.which = lambda name: str(fake)
        runner.resolve_secret = lambda name: "mm-test-key"
        runner._minimax_quota = lambda key: quota
        os.environ["ANTHROPIC_API_KEY"] = "must-not-reach-the-reviewer"
        try:
            ok, why = runner.lane_minimax("review", work, root / "out.json", BASE, HEAD)
        finally:
            runner.which, runner.resolve_secret, runner._minimax_quota = saved[:3]
            if saved[3] is None:
                os.environ.pop("ANTHROPIC_API_KEY", None)
            else:
                os.environ["ANTHROPIC_API_KEY"] = saved[3]
        return ok, why, root, seen

    def test_the_lane_names_itself_even_when_the_model_writes_claude(self):
        import json
        ok, why, root, _ = self._run()
        self.assertTrue(ok, why)
        report = json.loads((root / "out.json").read_text())
        self.assertEqual(report["reviewer_agent"], f"minimax/{runner.MINIMAX_MODEL}")
        self.assertEqual(report["reviewer_session_id"], "sess-123")
        self.assertFalse((root / "work" / "reviewer-report.json").exists())

    def test_the_reviewer_talks_to_minimax_and_never_gets_an_anthropic_key(self):
        _, _, _, seen = self._run()
        lines = seen.read_text().split()
        self.assertIn("BASE_URL=https://api.minimax.io/anthropic", lines)
        self.assertIn("ANTHROPIC_AUTH_TOKEN", lines)
        self.assertNotIn("ANTHROPIC_API_KEY", lines)

    def test_below_the_quota_floor_the_cli_is_never_started(self):
        ok, why, _, seen = self._run(quota=(False, "quota 5% is below the 20% floor"))
        self.assertFalse(ok)
        self.assertIn("below the 20% floor", why)
        self.assertFalse(seen.exists())


class MiniMaxRepairTests(unittest.TestCase):
    """16/10/2026: six MiniMax stages failed on the report's shape and each cost a full restage.
    A refused report now goes back to the same session with the refusal text; every round is
    checked by validate_report, and a CLI that failed is never resumed."""

    BAD = {"schema": 2, "base_sha": BASE, "head_sha": HEAD, "verdict": "FAIL",
           "blocking_findings": []}  # a FAIL that names no blocker: always refused
    GOOD = dict(BAD, blocking_findings=[{"id": "P1-X"}])

    def _run(self, good_on_resume: bool, exit_code: int = 0):
        import json
        root = Path(tempfile.mkdtemp())
        work = root / "work"
        work.mkdir()
        calls = root / "calls.jsonl"
        fake = root / "fake-claude"
        fake.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            f"stdin = sys.stdin.read()\nwith open({str(calls)!r}, 'a') as f:\n"
            "    f.write(json.dumps({'argv': sys.argv[1:], 'stdin': stdin}) + '\\n')\n"
            f"good = {good_on_resume!r} and '--resume' in sys.argv\n"
            f"report = {self.GOOD!r} if good else {self.BAD!r}\n"
            "open('reviewer-report.json', 'w').write(json.dumps(report))\n"
            f"print(json.dumps({{'session_id': 'sess-123'}}))\nsys.exit({exit_code})\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        saved = (runner.which, runner.resolve_secret, runner._minimax_quota)
        runner.which = lambda name: str(fake)
        runner.resolve_secret = lambda name: "mm-test-key"
        runner._minimax_quota = lambda key: (True, "quota 90%")
        try:
            ok, why = runner.lane_minimax("review", work, root / "out.json", BASE, HEAD)
        finally:
            runner.which, runner.resolve_secret, runner._minimax_quota = saved
        seen = [json.loads(line) for line in calls.read_text().splitlines()]
        return ok, why, seen

    def test_a_refused_report_is_repaired_in_the_same_session(self):
        ok, why, seen = self._run(good_on_resume=True)
        self.assertTrue(ok, why)
        self.assertIn("after 1 repair round(s)", why)
        self.assertEqual(len(seen), 2)
        first, second = seen[0]["argv"], seen[1]["argv"]
        session = first[first.index("--session-id") + 1]
        self.assertEqual(second[second.index("--resume") + 1], session)
        self.assertIn("zero blocking_findings", seen[1]["stdin"])
        self.assertIn("REPAIR IT IN THIS SAME SESSION", seen[1]["stdin"])

    def test_repair_rounds_are_capped_and_the_refusal_is_returned(self):
        ok, why, seen = self._run(good_on_resume=False)
        self.assertFalse(ok)
        self.assertEqual(len(seen), 1 + runner.MINIMAX_REPAIR_ROUNDS)
        self.assertIn("zero blocking_findings", why)

    def test_a_cli_that_failed_is_not_resumed(self):
        ok, _, seen = self._run(good_on_resume=True, exit_code=1)
        self.assertFalse(ok)
        self.assertEqual(len(seen), 1)


class ChecklistInstructionTests(unittest.TestCase):
    """DR-900 1016b: Gemini wrote N/A items with a reason and no evidence, as the prompt
    allowed, and validate_report rejected a PASS. The prompt states the rule it enforces."""

    def test_the_prompt_asks_for_evidence_on_na_items(self):
        text = runner._report_instruction(BASE, HEAD, "test")
        self.assertIn('EVERY item, N/A included, also carries a non-empty "evidence"', text)


class EvictAcrossVolumesTests(unittest.TestCase):
    """sec-1016e (16/10): the clone was on the SSD and --out on the internal disk, so
    os.replace raised EXDEV and the lane failed with the reviewer's work done."""

    def test_leftovers_move_when_rename_cannot_cross_volumes(self):
        import errno
        from unittest import mock
        root = Path(tempfile.mkdtemp())
        work, out = root / "work", root / "rel" / "review.json"
        work.mkdir()
        out.parent.mkdir()
        (work / "review-mutants.json").write_text("{}")

        def exdev(*_a, **_k):
            raise OSError(errno.EXDEV, "Cross-device link")
        with mock.patch.object(runner, "_untracked", return_value={"review-mutants.json"}), \
             mock.patch("os.replace", exdev), mock.patch("os.rename", exdev):
            runner._evict_new_untracked(work, set(), out)
        self.assertFalse((work / "review-mutants.json").exists())
        self.assertEqual((root / "rel" / "review-evidence" / "review-mutants.json").read_text(), "{}")


class RestoreHeadTests(unittest.TestCase):
    """deps-1016h (16/10): the reviewer checked out base and head to run mutants and left
    HEAD detached, so the receipt refused with 'ref HEAD is not a symbolic ref'."""

    def test_each_shell_lane_puts_the_clone_back_on_its_branch(self):
        import subprocess
        for lane in ("cursor", "codex", "minimax"):
            with self.subTest(lane):
                root = Path(tempfile.mkdtemp())
                work = root / "work"
                work.mkdir()
                git = ["git", "-C", str(work), "-c", "user.name=t", "-c", "user.email=t@t"]
                subprocess.run(git[:3] + ["init", "-q", "-b", "rel-branch"], check=True)
                subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "x"], check=True)
                # a real head, so the codex lane really launches (in its review copy, UNI-3363)
                head = subprocess.run(git[:3] + ["rev-parse", "HEAD"], capture_output=True,
                                      text=True, check=True).stdout.strip()
                fake = root / "fake-cli"
                fake.write_text("#!/bin/sh\ngit checkout -q --detach\ncat >/dev/null\nexit 0\n")
                fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
                saved = (runner.which, runner.resolve_secret, runner._minimax_quota,
                         runner.resolve_codex)
                runner.which = lambda name: str(fake)
                runner.resolve_codex = lambda *a, **k: (str(fake), "test codex")
                runner.resolve_secret = lambda name: "mm-test-key"
                runner._minimax_quota = lambda key: (True, "quota 90%")
                try:
                    getattr(runner, f"lane_{lane}")("brief", work, root / "out.json", BASE, head)
                finally:
                    (runner.which, runner.resolve_secret, runner._minimax_quota,
                     runner.resolve_codex) = saved
                ref = subprocess.run(["git", "-C", str(work), "symbolic-ref", "-q", "HEAD"],
                                     capture_output=True, text=True).stdout.strip()
                self.assertEqual(ref, "refs/heads/rel-branch")


class MutantRecordTests(unittest.TestCase):
    """RA-7876: the runner refuses what the gate will refuse, from the SAME case table, so a
    lane round is never spent producing a report the receipt then rejects."""

    def test_runner_mutant_case_table_matches_the_gate(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "mutant_cases", Path(__file__).resolve().parent / "mutant_cases.py")
        cases = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cases)
        for label, entry, reviewer, expected in cases.cases():
            with self.subTest(label):
                review = cases.review_with(entry, reviewer, runner.CHECKLIST_IDS)
                ok, why = runner._check_schema2_pass(review)
                if expected is None:
                    self.assertTrue(ok, why)
                else:
                    self.assertFalse(ok)
                    self.assertIn(expected, why)

    def test_a_refused_mutant_record_stops_the_chain_instead_of_fall_through(self):
        """A malformed record is a reviewer defect, not an outage. Falling through would land
        on the next lane and, at the end of the chain, on metered OpenRouter."""
        calls = []

        def bad_lane(brief, workdir, out, base, head):
            calls.append("cursor")
            return False, runner.MUTANT_REFUSAL + " mutants[0].exit_restored must be 0"

        def next_lane(brief, workdir, out, base, head):
            calls.append("gemini")
            return True, "verdict=PASS blocking=0"

        root = Path(tempfile.mkdtemp())
        brief = root / "brief.md"
        brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief")
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(root), "-c", "user.name=Review Test",
                        "-c", "user.email=review@example.invalid", "commit",
                        "--allow-empty", "-qm", "review fixture"], check=True)
        commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"],
                                         text=True).strip()
        old_lanes, old_argv = runner.LANES, sys.argv
        runner.LANES = [("cursor", bad_lane), ("gemini", next_lane)]
        sys.argv = ["independent_review.py", "--brief", str(brief), "--base", commit,
                    "--head", commit, "--repo", str(root),
                    # --out outside the repo: main() refuses one inside it (UNI-3363)
                    "--out", str(Path(tempfile.mkdtemp()) / "r.json"),
                    "--skip-discovery", "test fixture: mutant chain rule under test",
                    "--skip-tests", "test fixture: the test step has its own suite (test_review_tests_first)"]
        try:
            rc = runner.main()
        finally:
            runner.LANES, sys.argv = old_lanes, old_argv
        self.assertEqual(calls, ["cursor"], "the chain fell through after a mutant refusal")
        self.assertEqual(rc, 3)

    def test_api_lanes_stamp_their_own_identity(self):
        """The lane check reads reviewer_agent, so a reasoning-only lane must not be able to
        name itself `cursor` (setdefault kept whatever the model wrote)."""
        source = (SCRIPTS / "independent_review.py").read_text()
        self.assertNotIn('setdefault("reviewer_agent"', source)



class CommitShaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.work = self.root / "repo"
        self.work.mkdir()
        self.git("init", "-q")
        self.git("-c", "user.name=Review Test", "-c", "user.email=review@example.invalid",
                 "commit", "--allow-empty", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("-c", "user.name=Review Test", "-c", "user.email=review@example.invalid",
                 "commit", "--allow-empty", "-qm", "head")
        self.head = self.git("rev-parse", "HEAD")
        self.brief = self.root / "brief.md"
        self.brief.write_text("Review this diff.\nFAILURE-PATH INVENTORY: not applicable - test fixture brief")
        self.out = self.root / "report.json"
        # Verdict mode needs a discovery sweep on record (20/11/2026). These tests are about
        # SHA resolution, so they get a fixture record rather than a skip.
        env = patch.dict(os.environ, {"PR_GATE_DISCOVERY_DIR": str(self.root / "discovery")})
        env.start()
        self.addCleanup(env.stop)
        self.record = runner.write_discovery_record(
            self.work, self.base, self.head, {"lanes_with_report": ["fixture"]})
        self.stamp = {"mode": "verdict", "discovery": {"record": str(self.record)}}
        # UNI-3540: no package.json here, so the static precheck records that it ran nothing.
        with contextlib.redirect_stdout(io.StringIO()):
            self.stamp["static_precheck"] = runner.run_static_precheck(self.work, "", [], None)[0]
        self.assertEqual(list(self.stamp["static_precheck"]), ["not_applicable"])
        self.stamp["test_precheck"] = {
            "skipped": "test fixture: the test step has its own suite (test_review_tests_first)"}

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.work), *args], text=True).strip()

    def run_main(self, base, head):
        def lane(brief, workdir, out, resolved_base, resolved_head):
            out.write_text(json.dumps({"base_sha": resolved_base, "head_sha": resolved_head}))
            return True, "stub report"

        argv = ["independent_review.py", "--brief", str(self.brief),
                "--repo", str(self.work), "--base", base, "--head", head,
                "--out", str(self.out), "--skip-tests", "test fixture: the test step has its own suite (test_review_tests_first)"]
        stderr = io.StringIO()
        with patch.object(sys, "argv", argv), \
                patch.object(runner, "SCOPE_PATHS", []), \
                patch.object(runner, "LANES", [("stub", Mock(side_effect=lane))]) as lanes, \
                contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = runner.main()
            except SystemExit as exc:
                code = exc.code
        return code, stderr.getvalue(), lanes[0][1]

    def test_abbreviated_shas_are_full_in_report(self):
        code, _, lane = self.run_main(self.base[:8], self.head[:8])
        self.assertEqual(code, 0)
        lane.assert_called_once()
        self.assertEqual(json.loads(self.out.read_text()),
                         {"base_sha": self.base, "head_sha": self.head, **self.stamp})

    def test_unknown_sha_exits_before_lane(self):
        for flag in ("--base", "--head"):
            with self.subTest(flag=flag):
                base, head = ("1234abcd", self.head) if flag == "--base" else (self.base, "1234abcd")
                code, error, lane = self.run_main(base, head)
                self.assertEqual(code, 2)
                self.assertIn(f"{flag} 1234abcd does not name exactly one commit in {self.work}; "
                              "pass the full 40-character SHA", error)
                lane.assert_not_called()
                self.assertFalse(self.out.exists())

    def test_full_shas_pass_through_unchanged(self):
        code, _, lane = self.run_main(self.base, self.head)
        self.assertEqual(code, 0)
        lane.assert_called_once()
        self.assertEqual(json.loads(self.out.read_text()),
                         {"base_sha": self.base, "head_sha": self.head, **self.stamp})


if __name__ == "__main__":
    unittest.main()
