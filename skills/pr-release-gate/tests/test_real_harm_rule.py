"""Every reviewer is told what blocks a release, from one file (UNI-4315, ruling 22.1).

The briefs said any P0 or P1 is a FAIL and never said what a P0 or P1 is, so each reviewer
decided alone. These tests read the prompt the lane actually sends, not the template: a
definition nobody is sent changes nothing. What the rule MEANS cannot be tested by phrase
("does not block" contains "block"), so its text is pinned to a grading run by real models.
"""
from __future__ import annotations

import contextlib
import inspect
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_discovery_first as flow  # noqa: E402  (its stub lane and throwaway repository)

import bot_receipt  # noqa: E402  (test_discovery_first puts scripts/ on the path)
import grade_what_blocks as grading  # noqa: E402

runner, sweep, gate = flow.runner, flow.sweep, flow.gate
SKILL = Path(__file__).resolve().parents[1]
REFS = SKILL / "references"
RULE = (REFS / "what-blocks.md").read_text(encoding="utf-8")
HARMS = ("lose money", "leak data", "wrong figures or a wrong report", "lose someone's work",
         "lock a customer out", "break the law")
P2 = {"severity": "P2", "title": "copied date helper", "file": "one.py", "line": 1}
CONTRADICTION = "Block (P1) on any correctness defect.\n"


class EveryLanePromptEndsWithTheRule(flow._RepoCase):
    """One test per live lane, on the text handed to the reviewer. Nothing may follow the rule."""

    def _assert_last(self, prompt):
        self.assertEqual(prompt.count("THE ONLY DEFINITION OF P0 AND P1"), 1)
        self.assertTrue(prompt.endswith(RULE), prompt[-300:])
        self.assertLess(prompt.index(CONTRADICTION), prompt.index(RULE))

    def _shell_lane(self, lane, sent):
        out = self.root / "out" / "report.json"
        out.parent.mkdir()
        with contextlib.redirect_stderr(io.StringIO()):
            lane(CONTRADICTION, self.repo, out, self.base, self.head)
        self.assertEqual(len(sent), 1, "the lane was not launched")
        self._assert_last(sent[0])

    def test_cursor(self):
        sent, real = [], subprocess.run

        def run(cmd, *a, **k):
            if cmd[0] != "/fake/cursor-agent":
                return real(cmd, *a, **k)
            sent.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch.object(runner, "which", lambda _n: "/fake/cursor-agent"), \
                patch.object(runner.subprocess, "run", run):
            self._shell_lane(runner.lane_cursor, sent)

    def test_codex(self):
        sent = []

        def run(cmd, text, *a, **k):
            sent.append(text)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch.object(runner, "resolve_codex", lambda *_a, **_k: ("/fake/codex", "test codex")), \
                patch.object(runner.stdin_bytes, "run", run):
            self._shell_lane(runner.lane_codex, sent)

    def _api_lane(self, lane, text_of, *patches):
        """The payload the lane posts, caught where it leaves: a prompt this test built itself
        could not notice text a lane adds after the rule."""
        sent = []

        def post(_url, payload, *_a, **_k):
            sent.append(text_of(payload))
            raise RuntimeError("stop here: nothing leaves this test")

        with contextlib.ExitStack() as stack:
            for p in (patch.object(runner, "_http_json", post), *patches):
                stack.enter_context(p)
            self._shell_lane(lane, sent)

    def test_openrouter(self):
        self._api_lane(runner.lane_openrouter, lambda p: p["messages"][-1]["content"],
                       patch.object(runner, "resolve_secret_source", lambda _n: ("placeholder", "test")),
                       patch.object(runner, "_openrouter_scope_refusal", lambda *a: None),
                       patch.object(runner, "_openrouter_cap_refusal", lambda *a: None))

    def test_gemini(self):
        self._api_lane(runner.lane_gemini, lambda p: p["contents"][-1]["parts"][-1]["text"],
                       patch.object(runner, "resolve_secret", lambda _n: "placeholder"))

    def test_minimax_and_its_repair_rounds(self):
        sent = []

        def run(cmd, text, *a, **k):
            sent.append(text)
            return subprocess.CompletedProcess(cmd, 0, "{}", "")

        out = self.root / "out" / "report.json"
        out.parent.mkdir()
        with patch.object(runner, "resolve_secret", lambda _n: "placeholder"), \
                patch.object(runner, "which", lambda _n: "/fake/claude"), \
                patch.object(runner, "_minimax_quota", lambda _k: (True, "quota")), \
                patch.object(runner.stdin_bytes, "run", run), contextlib.redirect_stderr(io.StringIO()):
            runner.lane_minimax(CONTRADICTION, self.repo, out, self.base, self.head)
        self.assertEqual(len(sent), 1 + runner.MINIMAX_REPAIR_ROUNDS)
        self._assert_last(sent[0])
        for repair in sent[1:]:
            self.assertTrue(repair.endswith(RULE), repair[-300:])

    def test_every_lane_is_covered_above(self):
        # A lane added later without its own captured prompt is red here, not silently uncovered.
        # lane_codex_checked only wraps lane_codex.
        lanes = {n for n, f in vars(runner).items() if n.startswith("lane_") and callable(f)
                 and "brief" in inspect.signature(f).parameters}
        self.assertEqual(lanes, {"lane_cursor", "lane_codex", "lane_codex_checked", "lane_minimax",
                                 "lane_openrouter", "lane_gemini"})

    def test_claude_b2(self):
        # B2 builds its own prompt; the files under review follow it as data, one JSON line each,
        # and nothing else may.
        import b2_review
        run_dir = self.root / "b2"
        run_dir.mkdir()
        with patch.object(b2_review, "evidence_problem", lambda *a: None):
            _changed, prompt = b2_review.prepare(self.repo, run_dir, {"tests": []}, self.base, self.head,
                                                 CONTRADICTION, "s")
        cut = prompt.index('\n{"file": ')
        self._assert_last(prompt[:cut])
        for line in prompt[cut:].split("\n"):
            if line:
                self.assertEqual(set(json.loads(line)), {"file", "contents"}, line[:200])


class NoReviewStartsWithoutTheRule(flow.VerdictNeedsDiscoveryTests):
    def _unreadable(self):
        empty, binary = self.root / "empty.md", self.root / "binary.md"
        empty.write_text(" \n")
        binary.write_bytes(b"\xff\xfe\x00")
        return self.root / "absent.md", empty, binary

    def test_the_runner_refuses(self):
        for path in self._unreadable():
            for mode in (("--skip-discovery", "test"), ("--mode", "discover")):
                with self.subTest(path=path.name, mode=mode[0]), \
                        patch.object(runner, "WHAT_BLOCKS", path):
                    code, text = self.run_main(*mode)
                    self.assertEqual((code, self.briefs), (3, []))
                    self.assertIn("cannot read what blocks a release", text)

    def test_the_sweep_refuses_once_before_any_lane(self):
        for path in self._unreadable():
            buf = io.StringIO()
            with self.subTest(path=path.name), patch.object(runner, "WHAT_BLOCKS", path), \
                    patch.object(sweep, "run_job", side_effect=AssertionError("a lane started")), \
                    contextlib.redirect_stdout(buf):
                code = sweep.main(["--brief", str(self.brief), "--base", self.base, "--head", self.head,
                                   "--repo", str(self.repo), "--out-dir", str(self.root / "sweep"),
                                   "--skip-static-check", "test", "--skip-tests", "test"])
            self.assertEqual(code, 3)
            self.assertIn("cannot read what blocks a release", buf.getvalue())

    def _verdict_with(self, **fields) -> str:
        make = self.good_review
        with patch.object(self, "good_review", lambda: {**make(), **fields}):
            code, text = self.run_main("--skip-discovery", "test")
        self.assertEqual(code, 0, text)
        return text

    def test_a_pass_prints_its_non_blocking_findings(self):
        text = self._verdict_with(warnings=[P2])
        self.assertIn("1 non-blocking finding(s) need ONE ticket", text)
        self.assertIn("ALREADY ON MAIN goes on the owner's private list instead, never on GitHub", text)
        self.assertIn("one.py: copied date helper", text)

    def test_a_pass_with_none_prints_nothing_about_them(self):
        self.assertNotIn("[P2]", self._verdict_with(warnings=[]))

    def test_a_blocking_finding_without_its_harm_line_is_pointed_out_and_still_blocks(self):
        self.lane_verdict = "FAIL"
        text = self._verdict_with()
        self.assertIn("names no harm; check it against what-blocks.md: stub defect", text)
        self.assertEqual(self.report()["verdict"], "FAIL")


class NothingIsLost(flow._RepoCase):
    def test_the_receipt_prints_the_non_blocking_findings(self):
        path, buf = self.root / "report.json", io.StringIO()
        path.write_text(json.dumps({**self.good_review(), "warnings": [P2]}))
        with contextlib.redirect_stdout(buf):
            gate.load_review(path, "claude", self.base, self.head, self.repo)
        self.assertIn("one.py: copied date helper", buf.getvalue())

    def test_a_blocker_filed_as_a_warning_cannot_pass(self):
        path = self.root / "report.json"
        for name in ("warnings", "other_findings"):
            ungraded = {k: v for k, v in P2.items() if k != "severity"}
            for finding in ({**P2, "severity": "P0"}, {**P2, "severity": " p1 "}, {**P2, "severity": None},
                            ungraded, "copied date helper"):
                with self.subTest(name=name, finding=finding):
                    path.write_text(json.dumps({**self.good_review(), name: [finding]}))
                    ok, why = runner.validate_report(path, self.base, self.head, "codex")
                    self.assertFalse(ok)
                    self.assertIn("as a warning: copied date helper", why)
                    with self.assertRaisesRegex(ValueError, "belongs in blocking_findings"):
                        gate.load_review(path, "claude", self.base, self.head, self.repo)

    def test_a_p2_under_either_name_passes_and_is_printed(self):
        path = self.root / "report.json"
        for name in ("warnings", "other_findings"):
            with self.subTest(name=name):
                review = {**self.good_review(), name: [P2]}
                path.write_text(json.dumps(review))
                self.assertTrue(runner.validate_report(path, self.base, self.head, "codex")[0])
                self.assertIn("one.py: copied date helper", "\n".join(gate.open_warnings(review)))

    def test_the_sweep_keeps_a_finding_a_lane_put_under_warnings(self):
        path = self.root / "lane.json"
        path.write_text(json.dumps({"mode": "discover", "base_sha": "b", "head_sha": "h", "warnings": [P2]}))
        merged = sweep.merge([{"job": "x", "lane": "x", "status": "report", "report": str(path)}], "b", "h")
        self.assertEqual((merged["findings_total"], merged["report_problems"]), (1, []))

    def test_the_example_a_reviewer_copies_shows_both(self):
        example = runner._report_shape("4" * 40, "7" * 40, "codex").split("RULES THAT ARE CHECKED")[0]
        self.assertIn('"warnings": [', example)
        self.assertIn("HARM: <which> | WHO: <who is hurt> | STEPS:", example)


class OneOwner(unittest.TestCase):
    """No other text a reviewer is given says what a P0 or P1 is."""

    # Each is wording a brief really carried beside the rule.
    OLD = re.compile(r"Default FAIL when uncertain|[Bb]lock \(P|cite it \(then FAIL\)|broken build or test suite"
                     r"|A real failure is a blocking finding|a defect is a blocking finding"
                     r"|item is a blocking\s+finding", re.S)

    def texts(self):
        for name in ("reviewer-brief.md", "discovery-brief.md", "reviewer-report-schema.md"):
            yield name, (REFS / name).read_text(encoding="utf-8")
        yield "report shape", runner._report_shape("4" * 40, "7" * 40, "codex").replace(RULE, "")
        yield "b2_review.py", (SKILL / "scripts" / "b2_review.py").read_text(encoding="utf-8")
        for tier in (1, 2):
            yield f"general brief tier {tier}", bot_receipt.general_brief(
                "o/r", 7, "t", "b" * 40, "h" * 40, tier, ["why"], ["a.py"])
        yield "bot brief", bot_receipt.build_brief("o/r", 7, "t", "b" * 40, "h" * 40, "npm", ["- fact"])

    def test_no_other_text_defines_it(self):
        for name, text in self.texts():
            with self.subTest(name=name):
                self.assertIsNone(self.OLD.search(text))
                for words in HARMS:
                    self.assertNotIn(words, text)

    def test_the_briefs_and_schema_point_at_the_file(self):
        for name in ("reviewer-brief.md", "discovery-brief.md", "reviewer-report-schema.md"):
            self.assertIn("what-blocks.md", (REFS / name).read_text(encoding="utf-8"), name)


class TheWordingWasGraded(unittest.TestCase):
    def test_the_committed_rule_was_graded_as_agreed(self):
        self.assertEqual(grading.problems(), [])

    def _problems_after(self, name, change):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / getattr(grading, name).name
            path.write_text(change(getattr(grading, name).read_text(encoding="utf-8")), encoding="utf-8")
            with patch.object(grading, name, path):
                return "\n".join(grading.problems())

    def test_a_reversed_rule_is_red_until_it_is_graded_again(self):
        # The first three survived the phrase test this replaces (challenge, 26/12/2026).
        for old, new in (("P0 and P1 both block.", "P1 does not block."), ("Never drop it", "Drop it"),
                         ("it happens, it blocks.", "it happens, it does not block."),
                         ("EVEN IF THEY HAVE\n  TO TRY", "without trying")):
            with self.subTest(new=new):
                self.assertIn(old, RULE)
                self.assertIn("changed since it was graded",
                              self._problems_after("RULE", lambda t: t.replace(old, new)))

    def test_a_changed_case_a_wrong_grade_and_a_missing_run_are_red(self):
        def regrade(grade):
            def change(text):
                d = json.loads(text)
                d["runs"][0]["grades"]["sql-injection"] = grade
                return json.dumps(d)
            return change

        def one_run(text):
            d = json.loads(text)
            d["runs"] = d["runs"][:1]
            return json.dumps(d)

        self.assertIn("changed since it was graded", self._problems_after("CASES", lambda t: t + "\n"))
        self.assertIn("agreed answer is blocks", self._problems_after("RECORD", regrade("P2")))
        self.assertIn("agreed answer is blocks", self._problems_after("RECORD", regrade(None)))
        self.assertIn("needs 3", self._problems_after("RECORD", one_run))
        self.assertIn("unreadable", self._problems_after("RECORD", lambda _t: "{}"))

    def test_the_reviewer_that_uses_the_rule_is_one_that_graded_it(self):
        self.assertEqual(grading.CODEX, runner.CODEX_REVIEW_MODEL)

    def test_nothing_is_asked_unless_the_app_says_it_is_on_a_subscription(self):
        def says(out):
            return lambda cmd, **_k: subprocess.CompletedProcess(cmd, 0, out, "")

        asked = patch.object(grading.stdin_bytes, "run", side_effect=AssertionError("a model was asked"))
        for model, out in ((grading.CODEX, "Logged in using an API key"), (grading.CODEX, "Not logged in"),
                           (grading.CLAUDE, '{"authMethod": "api_key"}'), (grading.CLAUDE, "{}")):
            with self.subTest(model=model, out=out), asked, \
                    patch.object(grading.shutil, "which", lambda n: f"/fake/{n}"), \
                    patch.object(grading.subprocess, "run", says(out)), \
                    self.assertRaisesRegex(ValueError, "nothing was asked"):
                grading.ask(model)
        for model, out in ((grading.CODEX, "Logged in using ChatGPT"),
                           (grading.CLAUDE, '{"authMethod": "claude.ai"}')):
            with self.subTest(model=model, out=out), asked, \
                    patch.object(grading.shutil, "which", lambda n: f"/fake/{n}"), \
                    patch.object(grading.subprocess, "run", says(out)), \
                    self.assertRaisesRegex(AssertionError, "a model was asked"):
                grading.ask(model)

    def test_an_incomplete_answer_is_not_a_grade(self):
        ids = [c["id"] for c in json.loads(grading.CASES.read_text(encoding="utf-8"))]
        self.assertEqual(len(grading.parse(json.dumps({i: "P2" for i in ids}))), len(ids))
        for bad in ({i: "P2" for i in ids[1:]}, {i: "maybe" for i in ids}):
            with self.assertRaises(ValueError):
                grading.parse(json.dumps(bad))
        with self.assertRaises(ValueError):
            grading.parse("I cannot answer")


def load_tests(loader, _tests, _pattern):
    """Only this file's tests: the borrowed base class runs in its own suite."""
    suite = unittest.TestSuite(NoReviewStartsWithoutTheRule(n) for n in vars(NoReviewStartsWithoutTheRule)
                               if n.startswith("test_"))
    for case in (EveryLanePromptEndsWithTheRule, NothingIsLost, OneOwner, TheWordingWasGraded):
        suite.addTests(loader.loadTestsFromTestCase(case))
    return suite


if __name__ == "__main__":
    unittest.main()
