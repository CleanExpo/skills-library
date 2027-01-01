"""UNI-3874: the general lane earns a release receipt for any green PR its builder left.

Founder, 11/12/2026: "EVERY PR is still getting hungup behind this nexus/release-receipt".
Unite-Group #1487 sat 15 hours with every check green and no receipt: only the builder session
ran the review, and when it stopped the shepherd raised a board card nobody picked up.

The general lane runs the review a builder runs. What it must never do:
  * race a builder still at work (a head younger than QUIET_S),
  * let Codex review a PR Codex or Cursor built (not independent),
  * touch CCW-CRM (founder lock),
  * take the pin-only lane's shortcuts (skipped discovery, a check-diff bound test).
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("test_bot_receipt_shared", HERE / "test_bot_receipt.py")
shared = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(shared)
bot, sh, wf, NEW = shared.bot, shared.sh, shared.wf, shared.NEW

CLAUDE = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"


def c(message, an="Phill", ae="p@x", cn="Phill", ce="p@x", parents=1, sha="a" * 40):
    """One commit row as commits_between returns it."""
    return {"sha": sha, "parents": ["b" * 40] * parents, "an": an, "ae": ae, "cn": cn, "ce": ce,
            "message": message}


class BuilderIndependence(unittest.TestCase):
    """The rule is an allow-list (UNI-3874, verdict round on 4c700a0f): a head reaches the Codex
    reviewer only when every commit positively shows a non-Codex builder. A block-list of
    Codex names failed three times, each time on a Codex build that carried no Codex name."""

    def test_a_claude_built_pr_is_independent_of_the_codex_reviewer(self):
        self.assertIsNone(bot.builder_problem("fix/uni-3838", [c(f"fix(cards): count\n\nUNI-3838\n\n{CLAUDE}")]))
        self.assertIsNone(bot.builder_problem(
            "fix/x", [c("fix\n\nCo-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>")]), "any Claude model")

    def test_a_message_that_names_the_codex_lane_is_not_a_codex_build(self):
        self.assertIsNone(bot.builder_problem("fix/x", [c(f"fix: the codex review lane retries once\n\n{CLAUDE}")]))

    def test_a_commit_with_no_builder_mark_is_refused(self):
        # The verdict round's case: generic identities, no trailer, an ordinary branch.
        commits = [c("feat: complete work", an="Maintainer", ae="maintainer@example.test",
                     cn="GitHub", ce="noreply@github.com")]
        self.assertIsNotNone(bot.builder_problem("feature/work", commits))
        for trailer in ("Co-authored-by: Alice <alice@example.test>",
                        "Co-Authored-By: Claude <claude@example.test>",
                        "Co-Authored-By: Claudette <noreply@anthropic.com>"):
            self.assertIsNotNone(bot.builder_problem("fix/x", [c(f"feat\n\n{trailer}")]),
                                 f"{trailer!r} is not the Claude builder mark")
        mixed = [c(f"one\n\n{CLAUDE}"), c("two, no mark", sha="c" * 40)]
        self.assertIn("c" * 12, bot.builder_problem("fix/x", mixed) or "", "names the unmarked commit")

    def test_dependabot_commits_and_github_update_branch_merges_are_known_builders(self):
        dep = c("Bump x", an="dependabot[bot]", ae="49699333+dependabot[bot]@users.noreply.github.com",
                cn="GitHub", ce="noreply@github.com")
        merge = c("Merge branch 'main' into fix/x", cn="GitHub", ce="noreply@github.com", parents=2)
        self.assertIsNone(bot.builder_problem("dependabot/npm/x", [dep]))
        self.assertIsNone(bot.builder_problem("fix/x", [c(f"fix\n\n{CLAUDE}"), merge]))
        self.assertIsNotNone(bot.builder_problem("fix/x", [c("Merge local work", parents=2)]),
                             "a merge made off GitHub carries no builder mark")

    def test_codex_or_cursor_builders_are_refused_even_with_a_claude_mark(self):
        cases = [
            ("cursor/brisbane-presence", [c(f"feat\n\n{CLAUDE}")], ""),
            ("codex/fix", [c(f"feat\n\n{CLAUDE}")], ""),
            ("fix/x", [c(f"feat\n\n{CLAUDE}\nCo-authored-by: Codex <codex@openai.com>")], ""),
            ("fix/x", [c(f"feat\n\n{CLAUDE}", an="Cursor Agent", ae="cursoragent@cursor.com")], ""),
            ("fix/x", [c(f"feat\n\n{CLAUDE}", cn="Codex", ce="codex@openai.com")], ""),
            ("fix/x", [c(f"feat\n\n{CLAUDE}")], "chatgpt-codex-connector"),
            ("fix/x", [c(f"feat\n\n{CLAUDE}")], "app/cursor"),
        ]
        for branch, commits, author in cases:
            self.assertIsNotNone(bot.builder_problem(branch, commits, author), (branch, commits, author))

    def test_no_commits_is_refused(self):
        self.assertIsNotNone(bot.builder_problem("fix/x", []))


class BriefContract(unittest.TestCase):
    def test_the_general_brief_passes_the_gates_own_brief_check(self):
        # Sweep of bc15c607: discovery_sweep refused the general brief (no failure-path
        # inventory) and the stand-in sweep in these tests could not see it. The check is
        # independent_review.brief_problem, the one every caller runs; call it, never copy it.
        import independent_review as ir
        with tempfile.TemporaryDirectory() as tmp:
            for tier in (1, 2):
                p = Path(tmp) / f"brief-{tier}.md"
                p.write_text(bot.general_brief("o/r", 7, "t", "b" * 40, "h" * 40, tier, ["x"], ["a.py"]))
                self.assertIsNone(ir.brief_problem(p), tier)


class Tier(unittest.TestCase):
    def test_tier_comes_from_tier_classify_and_fails_safe(self):
        self.assertEqual(bot.tier_for(["prisma/schema.prisma"], "")[0], 1)
        self.assertEqual(bot.tier_for(["docs/readme.md"], "")[0], 2)
        self.assertEqual(bot.tier_for(["docs/readme.md"], None)[0], 1, "no committed list is Tier 1")

    def test_the_brief_carries_the_tier_and_the_independence_fields(self):
        brief = bot.general_brief("o/r", 7, "t", "b" * 40, "h" * 40, 1, ["x: auth"], ["a.py"])
        self.assertIn("Tier 1 change", brief)
        self.assertIn("implementation_agent: claude", brief)
        self.assertIn(f"head_sha: {'h' * 40}", brief)
        self.assertIn("- a.py", brief)
        self.assertIn("Tier 2 change", bot.general_brief("o/r", 7, "t", "b", "h", 2, ["ok"], ["a"]))


class Excluded(unittest.TestCase):
    def test_ccw_crm_is_refused_before_any_git_or_gate_call(self):
        with mock.patch.object(bot, "git", side_effect=AssertionError("git was called")), \
                mock.patch.object(bot, "_run_gate", side_effect=AssertionError("gate was called")):
            for repo in ("CleanExpo/CCW-CRM", "cleanexpo/ccw-crm"):
                result, why = bot.attempt(repo, "/nonexistent", 1, "a" * 40, "fix/x", "t", lane=bot.GENERAL)
                self.assertEqual(result, "skipped")
                self.assertIn("excluded", why)


class GeneralAttempt(shared.RealRepoCase):
    def commit(self, branch, message):
        sh(self.local, "git", "checkout", "-q", "-b", branch, "origin/main")
        (self.local / "app.py").write_text("print('x')\n")
        sh(self.local, "git", "add", "-A")
        sh(self.local, "git", "commit", "-qm", message)
        sh(self.local, "git", "push", "-q", "origin", branch)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.local, capture_output=True,
                              text=True, check=True).stdout.strip()

    def go(self, head, branch, **kw):
        kw.setdefault("last_activity", 0.0)  # GitHub last saw a check start long ago
        return bot.attempt("o/r", str(self.local), 9, head, branch, "t", lane=bot.GENERAL, **kw)

    def test_an_old_commit_pushed_just_now_is_left_to_its_builder(self):
        # Sweep of bc15c607: commit time says nothing about when the builder pushed.
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        with mock.patch.object(bot, "_run_gate") as gate, \
                mock.patch.object(bot, "head_age_s", return_value=86400.0), \
                mock.patch.object(bot, "board_card", return_value=(True, "stub")):
            result, why = self.go(head, "fix/a", last_activity=bot.time.time() - 60)
        self.assertEqual(result, "skipped", why)
        self.assertIn("min", why)
        gate.assert_not_called()

    def test_no_check_start_time_is_not_quiet(self):
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        with mock.patch.object(bot, "_run_gate") as gate, mock.patch.object(bot, "QUIET_S", 0), \
                mock.patch.object(bot, "board_card", return_value=(True, "stub")):
            result, why = self.go(head, "fix/a", last_activity=None)
        self.assertEqual(result, "skipped", why)
        gate.assert_not_called()

    def test_the_verdict_rounds_case_gets_a_person_card_and_no_review(self):
        # Verdict round on 4c700a0f: a Codex PR author, an ordinary branch, generic commit
        # identities and no trailer reached the Codex reviewer.
        head = self.commit("feature/work", "feat: complete work")
        for author in ("chatgpt-codex-connector", "phill"):
            with mock.patch.object(bot, "_run_gate") as gate, mock.patch.object(bot, "QUIET_S", 0), \
                    mock.patch.object(bot, "board_card", return_value=(True, "stub")):
                bot.STATE.joinpath("attempts.json").unlink(missing_ok=True)
                result, why = self.go(head, "feature/work", pr_author=author)
            self.assertEqual(result, "needs-person", (author, why))
            gate.assert_not_called()

    def test_a_codex_committer_gets_a_person_card(self):
        sh(self.local, "git", "checkout", "-q", "-b", "fix/c", "origin/main")
        (self.local / "app.py").write_text("print('c')\n")
        sh(self.local, "git", "add", "-A")
        subprocess.run(["git", "-c", "user.name=Codex", "-c", "user.email=codex@openai.com", "commit", "-qm",
                        f"fix\n\n{CLAUDE}"], cwd=self.local, check=True,
                       env={**__import__("os").environ, "GIT_AUTHOR_NAME": "Phill", "GIT_AUTHOR_EMAIL": "p@x"})
        sh(self.local, "git", "push", "-q", "origin", "fix/c")
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.local, capture_output=True,
                              text=True, check=True).stdout.strip()
        with mock.patch.object(bot, "_run_gate") as gate, mock.patch.object(bot, "QUIET_S", 0), \
                mock.patch.object(bot, "board_card", return_value=(True, "stub")):
            result, why = self.go(head, "fix/c")
        self.assertEqual(result, "needs-person", why)
        gate.assert_not_called()

    def test_a_non_pin_dependabot_head_with_a_codex_commit_gets_a_person_card(self):
        # Sweep of bc15c607: the bot lane skipped the independence check when the diff was
        # not pin-only, so a Codex commit pushed onto a Dependabot branch went to Codex.
        head = self.commit("dependabot/d", "bump\n\nCo-authored-by: Codex <codex@openai.com>")
        with mock.patch.object(bot, "_run_gate") as gate, mock.patch.object(bot, "QUIET_S", 0), \
                mock.patch.object(bot, "board_card", return_value=(True, "stub")):
            result, why = bot.attempt("o/r", str(self.local), 9, head, "dependabot/d", "t", last_activity=0.0)
        self.assertEqual(result, "needs-person", why)
        gate.assert_not_called()

    def test_a_fresh_head_is_left_to_its_builder(self):
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        with mock.patch.object(bot, "_run_gate") as gate, \
                mock.patch.object(bot, "board_card", return_value=(True, "stub")) as card:
            result, why = self.go(head, "fix/a")
        self.assertEqual(result, "skipped", why)
        self.assertIn("min ago", why)
        gate.assert_not_called()
        card.assert_not_called()

    def test_a_quiet_claude_head_reaches_the_gate_as_general(self):
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        with mock.patch.object(bot, "_run_gate", return_value=("published", "ok")) as gate, \
                mock.patch.object(bot, "QUIET_S", 0), \
                mock.patch.object(bot, "board_card", return_value=(True, "stub")) as card:
            result, why = self.go(head, "fix/a")
        self.assertEqual(result, "published", why)
        self.assertEqual(gate.call_args.args[-1], bot.GENERAL)
        self.assertEqual(card.call_args.args[2], "done")

    def test_a_codex_built_head_gets_a_person_card_and_no_review(self):
        head = self.commit("fix/b", "fix\n\nCo-authored-by: Codex <codex@openai.com>")
        with mock.patch.object(bot, "_run_gate") as gate, \
                mock.patch.object(bot, "QUIET_S", 0), \
                mock.patch.object(bot, "board_card", return_value=(True, "stub")) as card:
            result, why = self.go(head, "fix/b")
            again, _ = self.go(head, "fix/b")
        self.assertEqual((result, again), ("needs-person", "done-before"), why)
        gate.assert_not_called()
        self.assertEqual(card.call_args.args[2], "todo")
        self.assertIn("not be independent", card.call_args.args[3])

    def test_dry_run_runs_nothing(self):
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        with mock.patch.object(bot, "_run_gate") as gate, mock.patch.object(bot, "QUIET_S", 0), \
                mock.patch.object(bot, "board_card") as card:
            result, why = self.go(head, "fix/a", dry_run=True)
        self.assertEqual(result, "skipped")
        self.assertIn("would run the gate", why)
        gate.assert_not_called()
        card.assert_not_called()

    def test_an_old_not_pin_only_row_no_longer_parks_the_head(self):
        # #1479 was stored needs-person under the old rule; that row is not a verdict now.
        head = self.commit("dependabot/c", f"bump\n\n{CLAUDE}")
        bot.STATE.mkdir(parents=True, exist_ok=True)
        (bot.STATE / "attempts.json").write_text(json.dumps({"o/r#9": {
            "head": head, "result": "needs-person", "at": "t",
            "reason": "not a pin-only bump (app.py is outside the dependency-only allowlist): needs a person"}}))
        with mock.patch.object(bot, "_run_gate", return_value=("published", "ok")) as gate, \
                mock.patch.object(bot, "QUIET_S", 0), \
                mock.patch.object(bot, "board_card", return_value=(True, "stub")):
            result, why = bot.attempt("o/r", str(self.local), 9, head, "dependabot/c", "t", last_activity=0.0)
        self.assertEqual(result, "published", why)
        gate.assert_called_once()

    # ---- the real _run_gate with stand-in reviewer and gate scripts

    def run_general_gate(self, head, branch, verdict, kind=None, sweep=None, sweep_exit=0):
        """The real lane, with a reviewer that records its argv and writes `verdict`, a
        discovery sweep that records its argv and writes `sweep` (default: no findings) as
        discovery-findings.json, and a gate that records its argv and exits 0.
        Returns (result, why, review argvs, gate argvs, brief); sweep calls are in self.sweeps."""
        sweep = {"groups": []} if sweep is None else sweep
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            log = t / "calls.jsonl"
            discovery = t / "discovery.py"
            discovery.write_text(
                "import json, os, sys\n"
                f"open({str(log)!r}, 'a').write(json.dumps(['sweep'] + sys.argv[1:]) + '\\n')\n"
                "out = sys.argv[sys.argv.index('--out-dir') + 1]\n"
                "os.makedirs(out, exist_ok=True)\n"
                f"open(os.path.join(out, 'discovery-findings.json'), 'w').write({json.dumps(sweep)!r})\n"
                f"sys.exit({sweep_exit})\n")
            reviewer = t / "reviewer.py"
            reviewer.write_text(
                "import json, sys\n"
                f"open({str(log)!r}, 'a').write(json.dumps(['review'] + sys.argv[1:]) + '\\n')\n"
                "out = sys.argv[sys.argv.index('--out') + 1]\n"
                f"open(out, 'w').write({json.dumps(verdict)!r})\n")
            gate = t / "gate.py"
            gate.write_text(
                "import json, sys\n"
                f"open({str(log)!r}, 'a').write(json.dumps(['gate'] + sys.argv[1:]) + '\\n')\n")
            state = t / "state"
            with mock.patch.object(bot, "WORKTREES", t / "wt"), \
                    mock.patch.object(bot, "STATE", state), \
                    mock.patch.object(bot, "REVIEW", reviewer), \
                    mock.patch.object(bot, "DISCOVERY", discovery), \
                    mock.patch.object(bot, "GATE", gate):
                base = subprocess.run(["git", "merge-base", head, "origin/main"], cwd=self.local,
                                      capture_output=True, text=True, check=True).stdout.strip()
                result, why = bot._run_gate("o/r", str(self.local), 9, head, branch, "t", base,
                                            kind or bot.GENERAL)
            calls = [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []
            brief = next(state.glob("*/brief.md")).read_text()
        reviews = [c[1:] for c in calls if c[0] == "review"]
        gates = [c[1:] for c in calls if c[0] == "gate"]
        self.sweeps = [c[1:] for c in calls if c[0] == "sweep"]
        self.order = [c[0] for c in calls]
        return result, why, reviews, gates, brief

    def test_a_clean_sweep_runs_first_then_the_verdict_round(self):
        # independent_review refuses a verdict round with no recorded sweep (exit 3); the lane
        # hit that on its first real run, 11/12/2026.
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        result, why, _, _, _ = self.run_general_gate(head, "fix/a", {"verdict": "PASS", "blocking_findings": []})
        self.assertEqual(result, "published", why)
        self.assertEqual(self.order, ["sweep", "review", "gate", "gate"])
        sweep = self.sweeps[0]
        self.assertEqual(sweep[sweep.index("--head") + 1], head)
        self.assertEqual(sweep[sweep.index("--lane") + 1], bot.REVIEW_LANE)

    def test_a_pass_with_non_blocking_findings_says_so_in_its_result(self):
        # Nobody reads this lane's log, so a P2 only it printed would be lost (UNI-4315).
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        result, why, _, _, _ = self.run_general_gate(
            head, "fix/a", {"verdict": "PASS", "blocking_findings": [], "warnings": [{"title": "copied helper"}]})
        self.assertEqual(result, "published", why)
        self.assertIn("1 non-blocking finding(s) need ONE ticket", why)

    def test_an_old_fault_only_the_sweep_saw_reaches_the_result(self):
        # The private list is filled from this result, and the verdict round may not repeat it.
        sweep = {"groups": [{"findings": [
            {"title": "ALREADY ON MAIN: total ignores GST", "bucket": "other_findings"},
            {"title": "copied helper", "bucket": "other_findings"}]}]}
        fail = {"verdict": "FAIL", "blocking_findings": [{"title": "drops the auth check"}]}
        for verdict, expected in (({"verdict": "PASS", "blocking_findings": []}, "published"), (fail, "needs-person"),
                                  ({"verdict": "UNSURE"}, "failed")):
            with self.subTest(expected=expected):
                head = self.commit(f"fix/{expected}", f"fix\n\n{CLAUDE}")
                result, why, _, _, _ = self.run_general_gate(head, f"fix/{expected}", verdict, sweep=sweep)
                self.assertEqual(result, expected, why)
                self.assertIn("the first sweep lists 1 already on main: put on the owner's private list", why)
                self.assertIn("discovery-findings.json", why)
        sweep["groups"][0]["findings"].append({"title": "token logged", "bucket": "blocking_findings"})
        head = self.commit("fix/swept", f"fix\n\n{CLAUDE}")
        result, why, _, _, _ = self.run_general_gate(head, "fix/swept", fail, sweep=sweep)
        self.assertEqual(result, "needs-person", why)
        self.assertIn("found 1 blocking: token logged", why)
        self.assertIn("1 already on main: put on the owner's private list", why)

    def test_a_sweep_with_blocking_findings_is_the_verdict(self):
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        sweep = {"groups": [{"findings": [
            {"title": "token logged in plain text", "bucket": "blocking_findings"},
            {"title": "naming nit", "bucket": "other_findings"}]}]}
        result, why, reviews, gates, _ = self.run_general_gate(
            head, "fix/a", {"verdict": "PASS", "blocking_findings": []}, sweep=sweep)
        self.assertEqual(result, "needs-person", why)
        self.assertIn("token logged in plain text", why)
        self.assertNotIn("naming nit", why, "only blocking findings stop the lane")
        self.assertEqual((reviews, gates), ([], []), "no verdict round, issue or publish")

    def test_a_sweep_that_fails_is_a_fault_to_retry(self):
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        result, why, reviews, _, _ = self.run_general_gate(
            head, "fix/a", {"verdict": "PASS", "blocking_findings": []}, sweep_exit=2)
        self.assertEqual(result, "failed", why)
        self.assertIn("discovery sweep", why)
        self.assertEqual(reviews, [])

    def test_pass_runs_the_full_review_then_issue_with_affected_tests_then_publish(self):
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        result, why, reviews, gates, brief = self.run_general_gate(
            head, "fix/a", {"verdict": "PASS", "blocking_findings": []})
        self.assertEqual(result, "published", why)
        self.assertEqual(len(reviews), 1)
        self.assertNotIn("--skip-discovery", reviews[0], "the general lane takes no review shortcut")
        self.assertNotIn("--skip-static-check", reviews[0])
        self.assertNotIn("--skip-tests", reviews[0])
        self.assertIn("--heavy-lock", reviews[0], "the review runs the affected tests first")
        self.assertIn("--heavy-lock", self.sweeps[0], "the sweep runs the affected tests first")
        self.assertEqual(reviews[0][reviews[0].index("--head") + 1], head)
        self.assertEqual([g[0] for g in gates], ["issue", "publish"])
        issue = gates[0]
        self.assertIn("--affected-tests", issue)
        self.assertIn("--heavy-lock", issue)
        self.assertFalse(any("check-diff" in a for a in issue), "never the pin-only bound test")
        self.assertIn("Tier 1 change", brief, "no committed tier list: fail safe to Tier 1")
        self.assertIn("- app.py", brief)

    def test_the_pin_only_lane_keeps_its_recorded_skips_and_check_diff(self):
        # The refactor that built the general lane must not change the narrow lane.
        head = self.branch("dependabot/a", wf(NEW))
        result, why, reviews, gates, _ = self.run_general_gate(
            head, "dependabot/a", {"verdict": "PASS", "blocking_findings": []}, kind="actions")
        self.assertEqual(result, "published", why)
        self.assertIn("--skip-discovery", reviews[0])
        self.assertIn("--skip-static-check", reviews[0])
        self.assertIn("--skip-tests", reviews[0])
        self.assertTrue(any("check-diff" in a for a in gates[0]))
        self.assertNotIn("--affected-tests", gates[0])
        self.assertEqual(self.sweeps, [], "the pin-only lane records its discovery skip instead")

    def test_fail_names_every_blocking_finding_and_publishes_nothing(self):
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        result, why, _, gates, _ = self.run_general_gate(head, "fix/a", {
            "verdict": "FAIL", "blocking_findings": [{"title": "drops the auth check"},
                                                     {"title": "migration has no rollback"}]})
        self.assertEqual(result, "needs-person", why)
        self.assertIn("drops the auth check", why)
        self.assertIn("migration has no rollback", why)
        self.assertEqual(gates, [], "a FAIL never reaches issue or publish")
        self.assertIn("reviewer-report.json", why, "the card points at the whole report")

    def test_the_card_points_at_every_sweep_finding(self):
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        sweep = {"groups": [{"findings": [{"title": f"defect {i}", "bucket": "blocking_findings"}
                                          for i in range(7)]}]}
        result, why, _, _, _ = self.run_general_gate(
            head, "fix/a", {"verdict": "PASS", "blocking_findings": []}, sweep=sweep)
        self.assertEqual(result, "needs-person", why)
        self.assertIn("7 blocking", why)
        self.assertIn("discovery-findings.json", why, "findings past the fifth are in the file it names")

    def test_each_try_gets_its_own_sweep_folder(self):
        # Sweep of bc15c607: a reused folder can block the retry after a later fault.
        head = self.commit("fix/a", f"fix\n\n{CLAUDE}")
        self.run_general_gate(head, "fix/a", {"verdict": "PASS", "blocking_findings": []})
        first = self.sweeps[0][self.sweeps[0].index("--out-dir") + 1]
        self.run_general_gate(head, "fix/a", {"verdict": "PASS", "blocking_findings": []})
        second = self.sweeps[0][self.sweeps[0].index("--out-dir") + 1]
        self.assertNotEqual(Path(first).name, Path(second).name)

    def test_a_binary_file_in_the_diff_still_reaches_the_review(self):
        sh(self.local, "git", "checkout", "-q", "-b", "fix/bin", "origin/main")
        (self.local / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe\x00\x80" * 8)
        sh(self.local, "git", "add", "-A")
        sh(self.local, "git", "commit", "-qm", f"logo\n\n{CLAUDE}")
        sh(self.local, "git", "push", "-q", "origin", "fix/bin")
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.local, capture_output=True,
                              text=True, check=True).stdout.strip()
        result, why, _, _, brief = self.run_general_gate(head, "fix/bin", {"verdict": "PASS", "blocking_findings": []})
        self.assertEqual(result, "published", why)
        self.assertIn("- logo.png", brief)


if __name__ == "__main__":
    unittest.main()
