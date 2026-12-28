"""auto_merge.py decisions, tested as pure functions over fixtures (founder ruling 24/11/2026, R2).

The workflow is a thin shell around decide_pr and decide_queue; these tests hold the rules:
CARSI refused, a draft released only when nothing else is wrong, a receipt on a different head refused, Tier 1 gets exactly one
comment, and the merge-queue receipt is carried only for the exact receipted PR head.
They fail on main, where no auto_merge.py exists.
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


am = load("auto_merge")
mr = load("pr_merge_ready")
LIST = (REPO / ".github" / "tier1-paths.txt").read_text(encoding="utf-8")
HEAD = "a" * 40
OTHER = "b" * 40
PUBLISHER = 7


def pr_facts(**over):
    """A real pr_merge_ready.evaluate() verdict over a green, receipted, non-draft PR."""
    pr = {"state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN", "headRefOid": HEAD,
          "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
          "publisherId": PUBLISHER,
          "receiptStatuses": [{"context": "nexus/release-receipt", "state": "success",
                               "description": "PASS reviewer=codex review=0123456789ab",
                               "creator": {"id": PUBLISHER, "login": "CleanExpo"}}]}
    pr.update(over.pop("pr", {}))
    runs = over.pop("runs", [{"name": "checks", "status": "completed", "conclusion": "success",
                              "app": {"slug": "github-actions"}}])
    statuses = [{"context": r["context"], "state": r["state"], "description": r["description"]}
                for r in pr["receiptStatuses"][:1]]
    want = over.get("want_head", HEAD)
    facts = {"repo": "CleanExpo/skills-library", "number": 5, "head_sha": HEAD, "want_head": want,
             "cross_repo": False, "paths": ["skills/seo/SKILL.md"], "tier1_list": LIST,
             "auto_merge_on": False, "tier1_commented": False, "switched_on": True,
             "base_is_default": True, "title": "docs: tidy the seo skill", "labels": [],
             "put_back_by": None, "merge_state": pr["mergeStateStatus"],
             "live_head": HEAD, "live_draft": pr["isDraft"], "ci_missing": [],
             "receipt": (pr["receiptStatuses"] or [{}])[0].get("description"),
             "merge_ready": mr.evaluate(pr, runs, statuses, want, workflow_runs=[])}
    facts.update(over)
    return facts


class DecidePr(unittest.TestCase):
    def test_tier2_green_receipted_is_enabled(self):
        d = am.decide_pr(pr_facts())
        self.assertEqual((d["action"], d["tier"], d["disable"]), ("enable", 2, False), d)

    def test_already_enabled_is_left_alone(self):
        d = am.decide_pr(pr_facts(auto_merge_on=True))
        self.assertEqual((d["action"], d["disable"]), ("none", False), d)

    def test_carsi_is_refused_whatever_the_tier(self):
        for repo in ("CleanExpo/CARSI", "CleanExpo/carsi-lms", "Other/Carsi"):
            d = am.decide_pr(pr_facts(repo=repo))
            self.assertEqual(d["action"], "none", repo)
            self.assertIn("CARSI", d["reasons"][0])
        self.assertTrue(am.decide_pr(pr_facts(repo="CleanExpo/CARSI", auto_merge_on=True))["disable"])

    def test_receipt_for_a_different_head_is_refused(self):
        """The event named OTHER; the PR head is HEAD. A receipt for one never covers the other."""
        d = am.decide_pr(pr_facts(want_head=OTHER))
        self.assertEqual(d["action"], "none", d)
        self.assertTrue(any("expected" in r for r in d["reasons"]), d)

    def test_no_named_head_is_refused(self):
        d = am.decide_pr(pr_facts(want_head=None))
        self.assertEqual(d["action"], "none", d)

    def test_receipt_from_another_account_is_refused(self):
        forged = [{"context": "nexus/release-receipt", "state": "success",
                   "description": "PASS reviewer=codex review=0123456789ab",
                   "creator": {"id": 99, "login": "github-actions[bot]"}}]
        d = am.decide_pr(pr_facts(pr={"receiptStatuses": forged}))
        self.assertEqual(d["action"], "none", d)

    def test_no_receipt_is_refused(self):
        d = am.decide_pr(pr_facts(pr={"receiptStatuses": []}))
        self.assertEqual(d["action"], "none", d)

    def test_failing_check_is_refused_and_disables(self):
        runs = [{"name": "checks", "status": "completed", "conclusion": "failure",
                 "app": {"slug": "github-actions"}}]
        d = am.decide_pr(pr_facts(runs=runs, auto_merge_on=True))
        self.assertEqual((d["action"], d["disable"]), ("none", True), d)

    def test_not_evaluated_is_refused(self):
        self.assertEqual(am.decide_pr(pr_facts(merge_ready=None))["action"], "none")

    def test_fork_is_refused(self):
        for cross in (True, None):
            self.assertEqual(am.decide_pr(pr_facts(cross_repo=cross))["action"], "none")

    def test_tier1_comments_once_and_never_enables(self):
        d = am.decide_pr(pr_facts(paths=["supabase/migrations/1.sql"]))
        self.assertEqual((d["action"], d["tier"]), ("tier1_comment", 1), d)
        d = am.decide_pr(pr_facts(paths=["supabase/migrations/1.sql"], tier1_commented=True))
        self.assertEqual(d["action"], "none", d)

    def test_tier1_push_onto_an_enabled_pr_disables(self):
        """Auto-merge was on for a Tier 2 head; a later push added a migration."""
        d = am.decide_pr(pr_facts(paths=["README.md", "prisma/migrations/2.sql"], auto_merge_on=True))
        self.assertTrue(d["disable"], d)
        self.assertNotEqual(d["action"], "enable")

    def test_unreadable_file_list_is_tier1(self):
        d = am.decide_pr(pr_facts(paths=None))
        self.assertEqual(d["tier"], 1)

    def test_tier1_comment_text(self):
        self.assertEqual(am.TIER1_COMMENT, "Tier 1: waits for Phill")

    def test_base_other_than_the_default_branch_is_refused(self):
        """Both trust lists are read from the PR's base; only main's copies are trusted."""
        for value in (False, None):
            d = am.decide_pr(pr_facts(base_is_default=value, auto_merge_on=True))
            self.assertEqual((d["action"], d["disable"]), ("none", True), d)

    def test_a_shadowing_module_in_the_scripts_folder_is_not_loaded(self):
        """A datetime.py beside receipt_autopublish.py must not replace the standard library."""
        import shutil
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            copy = Path(d) / "scripts"
            shutil.copytree(ROOT / "scripts", copy)
            (copy / "datetime.py").write_text("raise SystemExit('shadow module was loaded')\n", encoding="utf-8")
            out = subprocess.run([sys.executable, "-I", str(copy / "auto_merge.py"), "--help"],
                                 capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr + out.stdout)
            self.assertNotIn("shadow module", out.stderr + out.stdout)

    def test_settings_off_is_a_logged_no_op(self):
        """Before Phill switches auto-merge or the queue on, nothing is done and nothing fails."""
        for value in (False, None):
            d = am.decide_pr(pr_facts(switched_on=value))
            self.assertEqual(d["action"], "none", d)
            self.assertTrue(any("settings" in r for r in d["reasons"]), d)


DRAFT_PR = {"isDraft": True, "mergeStateStatus": "BLOCKED"}


class DifferentModelFamily(unittest.TestCase):
    """Ruling 22.2: a PASS from a different model family than the builder. The receipt names the
    reviewer, never the builder, and Claude builds here, so a Claude review cannot show it."""

    def test_a_claude_reviewed_pr_waits_for_phill(self):
        receipt = [{"context": "nexus/release-receipt", "state": "success",
                    "description": "PASS reviewer=claude review=0123456789ab",
                    "creator": {"id": PUBLISHER, "login": "CleanExpo"}}]
        for extra in ({}, DRAFT_PR):
            f = pr_facts(pr={**extra, "receiptStatuses": receipt}, auto_merge_on=True)
            self.assertIn(f["merge_ready"][0], ([], [mr.DRAFT]))  # the receipt itself is a real one
            d = am.decide_pr(f)
            self.assertEqual((d["action"], d["disable"]), ("none", True), d)
            self.assertTrue(any("model family" in r for r in d["reasons"]), d)

    def test_every_claude_name_is_refused(self):
        for name in ("claude", "claudeai", "claude-opus"):
            self.assertEqual(am.decide_pr(pr_facts(receipt=f"PASS reviewer={name} review=0123456789ab"))["action"],
                             "none", name)

    def test_a_receipt_that_was_not_carried_over_is_refused(self):
        self.assertEqual(am.decide_pr(pr_facts(receipt=None))["action"], "none")


class ReleaseDraft(unittest.TestCase):
    """Phill's ruling 22.2 (25/12/2026): the workflow, never an agent, marks a Tier 2 draft
    ready, and only when being a draft is the one thing left."""

    def assert_kept(self, d, words):
        self.assertEqual(d["action"], "none", d)
        self.assertTrue(any(words in r for r in d["reasons"]), d)

    def test_green_receipted_tier2_draft_is_marked_ready(self):
        for state in ("BLOCKED", "DRAFT", "CLEAN"):
            d = am.decide_pr(pr_facts(pr={"isDraft": True, "mergeStateStatus": state}))
            self.assertEqual((d["action"], d["tier"], d["disable"]), ("ready", 2, False), d)

    def test_tier1_draft_is_never_marked_ready(self):
        d = am.decide_pr(pr_facts(pr=DRAFT_PR, paths=["README.md", "prisma/schema.prisma"]))
        self.assertEqual((d["action"], d["tier"]), ("tier1_comment", 1), d)

    def test_carsi_draft_is_never_marked_ready(self):
        self.assert_kept(am.decide_pr(pr_facts(pr=DRAFT_PR, repo="CleanExpo/CARSI")), "CARSI")

    def test_draft_with_a_red_or_running_check_stays_a_draft(self):
        for run in ({"status": "completed", "conclusion": "failure"},
                    {"status": "in_progress", "conclusion": None}):
            runs = [{"name": "checks", "app": {"slug": "github-actions"}, **run}]
            self.assert_kept(am.decide_pr(pr_facts(pr=DRAFT_PR, runs=runs)), "checks")

    def test_draft_without_a_real_receipt_stays_a_draft(self):
        forged = [{"context": "nexus/release-receipt", "state": "success",
                   "description": "PASS reviewer=codex review=0123456789ab",
                   "creator": {"id": 99, "login": "github-actions[bot]"}}]
        for statuses in ([], forged):
            self.assert_kept(am.decide_pr(pr_facts(pr={**DRAFT_PR, "receiptStatuses": statuses})), "receipt")

    def test_draft_with_an_open_thread_stays_a_draft(self):
        threads = {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"isResolved": False, "path": "a.md", "line": 1, "comments": {"nodes": []}}]}
        self.assert_kept(am.decide_pr(pr_facts(pr={**DRAFT_PR, "reviewThreads": threads})), "open thread")

    def test_draft_that_conflicts_or_has_an_unknown_merge_state_stays_a_draft(self):
        for state in ("DIRTY", "UNKNOWN", "BEHIND", "UNSTABLE", None):
            d = am.decide_pr(pr_facts(pr={"isDraft": True, "mergeStateStatus": state}))
            self.assertEqual(d["action"], "none", state)

    def test_draft_at_another_or_an_unnamed_head_stays_a_draft(self):
        for want in (OTHER, None):
            self.assertEqual(am.decide_pr(pr_facts(pr=DRAFT_PR, want_head=want))["action"], "none")

    def test_draft_is_left_alone_until_the_repository_is_switched_on(self):
        self.assert_kept(am.decide_pr(pr_facts(pr=DRAFT_PR, switched_on=False)), "settings")

    def test_a_draft_parked_by_its_title_stays_a_draft(self):
        for title in ("[Do not merge until the database change is applied] docs", "docs: x (DO NOT MERGE)",
                      "docs: x, don't merge", "wip(docs): x", "WIP: x", "[UNPROVEN] docs: x", "[draft] docs",
                      "[hold] docs", "docs: x (merge last)", "docs: merge after #12", "", None,
                      "[DO-NOT-MERGE] docs", "do_not_merge: docs", "Do not auto-merge until reviewed",
                      "docs: x, don\u2019t automerge", "on-hold: docs", "[on-hold] docs", "Hold: docs"):
            self.assert_kept(am.decide_pr(pr_facts(pr=DRAFT_PR, title=title)), "held")

    def test_ordinary_titles_are_not_a_hold(self):
        for title in ("fix(portal): hold the client's report", "docs: how a draft is reviewed",
                      "test: swipe gestures", "chore: unproven claims removed",
                      "docs: put a job on hold", "docs: how to merge two jobs"):
            self.assertEqual(am.decide_pr(pr_facts(pr=DRAFT_PR, title=title))["action"], "ready", title)

    def test_a_draft_parked_by_a_label_stays_a_draft(self):
        for label in ("do-not-merge", "Do Not Merge", "hold", "on-hold", "WIP", "blocked", "don't merge",
                      "dont-merge", "do not auto-merge", "status: do not merge"):
            self.assert_kept(am.decide_pr(pr_facts(pr=DRAFT_PR, labels=["docs", label])), "held")
        self.assert_kept(am.decide_pr(pr_facts(pr=DRAFT_PR, labels=None)), "held")

    def test_a_hold_stops_a_ready_pr_too(self):
        """The workflow itself made it ready a moment ago, so a hold added since must still count."""
        for hold in ({"title": "do not merge: docs"}, {"labels": ["hold"]}, {"labels": None}):
            d = am.decide_pr(pr_facts(auto_merge_on=True, **hold))
            self.assert_kept(d, "held")
            self.assertTrue(d["disable"], d)

    def test_state_that_changed_between_reads_is_refused(self):
        for changed in ({"live_draft": True}, {"live_draft": None}, {"live_head": OTHER}, {"live_head": None}):
            self.assert_kept(am.decide_pr(pr_facts(**changed)), "changed while")
        self.assert_kept(am.decide_pr(pr_facts(pr=DRAFT_PR, live_draft=False)), "changed while")

    def test_a_receipt_without_the_declared_ci_is_not_enough(self):
        for pr in ({}, DRAFT_PR):
            for missing in (["checks"], None):
                self.assert_kept(am.decide_pr(pr_facts(pr=pr, ci_missing=missing)), "GitHub")

    def test_a_malformed_merge_state_is_refused(self):
        for state in ([], {}, 7):
            self.assertIs(mr.draft_only([mr.DRAFT], [], state), False)

    def test_a_pr_a_person_put_back_to_draft_stays_a_draft(self):
        self.assert_kept(am.decide_pr(pr_facts(pr=DRAFT_PR, put_back_by="CleanExpo")), "CleanExpo")


class RunDraft(unittest.TestCase):
    """run_pr end to end over a fake GitHub: ready first, then judged again from scratch."""

    def run_with(self, reads, mark_error=None, marked=None, enable_error=None, in_workflow=True, state="open"):
        """`reads` is what gather_pr answers in turn; the last one repeats."""
        calls, self.said = [], []

        def gather(repo, number, want):
            facts = reads[0] if len(reads) == 1 else reads.pop(0)
            return {"node_id": "PR_1", "state": "open", **facts}, {}

        def mark(node_id):
            calls.append("ready")
            if mark_error:
                raise mark_error
            return marked or {"headRefOid": HEAD, "isDraft": False}

        def enable(node_id, head):
            calls.append(f"merge {head}")
            if enable_error:
                raise enable_error
            return "merged"

        with mock.patch.object(am, "gather_pr", gather), mock.patch.object(am, "mark_ready", mark), \
                mock.patch.object(am, "enable", enable), \
                mock.patch.object(am, "in_workflow", lambda: in_workflow), \
                mock.patch.object(am, "back_to_draft", lambda n: calls.append("draft")), \
                mock.patch.object(am, "pr_state", lambda r, n: state), \
                mock.patch.object(am, "disable", lambda n: calls.append("disable")), \
                mock.patch.object(am, "gh_json", lambda a: calls.append("comment")), \
                mock.patch.object(am.time, "sleep", lambda s: None), \
                mock.patch.object(am, "summary", lambda lines: self.said.extend(lines)):
            rc = am.run_pr("CleanExpo/skills-library", 5, HEAD)
        return rc, calls

    def test_draft_is_marked_ready_once_then_merged_at_the_same_head(self):
        unknown = pr_facts(pr={"mergeStateStatus": "UNKNOWN"})
        rc, calls = self.run_with([pr_facts(pr=DRAFT_PR), pr_facts(pr=DRAFT_PR), unknown, pr_facts()])
        self.assertEqual((rc, calls), (0, ["ready", f"merge {HEAD}"]))

    def test_a_check_that_turns_red_after_ready_stops_the_merge(self):
        red = pr_facts(runs=[{"name": "checks", "status": "completed", "conclusion": "failure",
                              "app": {"slug": "github-actions"}}])
        self.assertEqual(self.run_with([pr_facts(pr=DRAFT_PR), red]), (0, ["ready"]))

    def test_a_push_after_ready_stops_the_merge(self):
        moved = pr_facts(want_head=HEAD, pr={"headRefOid": OTHER}, head_sha=OTHER)
        self.assertEqual(self.run_with([pr_facts(pr=DRAFT_PR), moved]), (0, ["ready", "draft"]))

    def test_a_push_during_ready_goes_straight_back_to_draft(self):
        """The mutation names a PR, not a commit, so its answer says which commit it made ready."""
        self.assertEqual(self.run_with([pr_facts(pr=DRAFT_PR), pr_facts()],
                                       marked={"headRefOid": OTHER, "isDraft": False}), (0, ["ready", "draft"]))

    def test_a_hold_added_while_waiting_stops_the_merge(self):
        for hold in ({"title": "[hold] freeze"}, {"labels": ["do-not-merge"]}):
            self.assertEqual(self.run_with([pr_facts(pr=DRAFT_PR), pr_facts(**hold)]), (0, ["ready"]))

    def test_nothing_is_done_outside_the_workflow(self):
        for facts in (pr_facts(pr=DRAFT_PR), pr_facts(), pr_facts(paths=["prisma/schema.prisma"]),
                      pr_facts(labels=["hold"], auto_merge_on=True)):
            self.assertEqual(self.run_with([facts], in_workflow=False), (0, []))
            self.assertTrue(any("outside" in x for x in self.said), self.said)

    def test_a_pr_another_run_merged_first_is_not_a_failure(self):
        gone = am.pr_merge_ready.ReadError("Pull request is closed")
        self.assertEqual(self.run_with([pr_facts()], enable_error=gone, state="closed")[0], 0)
        with self.assertRaises(am.pr_merge_ready.ReadError):
            self.run_with([pr_facts()], enable_error=gone)

    def test_a_draft_that_stays_a_draft_is_reported_as_one(self):
        self.assertEqual(self.run_with([pr_facts(pr=DRAFT_PR)]), (0, ["ready"]))
        self.assertTrue(any("still a draft" in x for x in self.said), self.said)

    def test_a_pr_closed_after_ready_is_left_alone(self):
        self.assertEqual(self.run_with([pr_facts(pr=DRAFT_PR), pr_facts(state="closed")]), (0, ["ready"]))

    def test_github_refusing_ready_leaves_the_draft_for_phill_without_a_red_run(self):
        """A red run on the head would then block every other reader of the PR's checks."""
        refused = am.pr_merge_ready.ReadError("not accessible")
        self.assertEqual(self.run_with([pr_facts(pr=DRAFT_PR)], refused), (0, ["ready"]))
        self.assertTrue(any("not accessible" in x for x in self.said), self.said)

    def test_a_pr_that_is_not_a_draft_is_not_marked_ready(self):
        self.assertEqual(self.run_with([pr_facts()]), (0, [f"merge {HEAD}"]))


class LastLook(unittest.TestCase):
    """The one live read made last, straight before a decision is acted on."""

    def look(self, **over):
        node = {"headRefOid": HEAD, "isDraft": True, "title": "docs: x",
                "labels": {"nodes": [{"name": "docs"}], "pageInfo": {"hasNextPage": False}},
                "timelineItems": {"nodes": []}}
        node.update(over)
        with mock.patch.object(am, "gh_json", lambda a: {"data": {"node": node}}):
            return am.last_look("PR_1")

    def back(self, *nodes):
        return self.look(timelineItems={"nodes": list(nodes)})["put_back_by"]

    def test_a_whole_answer(self):
        self.assertEqual(self.look(), {"live_head": HEAD, "live_draft": True, "title": "docs: x",
                                       "labels": ["docs"], "put_back_by": None})

    def test_only_a_put_back_by_someone_other_than_a_workflow_is_named(self):
        def event(login):
            return {"__typename": "ConvertToDraftEvent", "actor": login and {"login": login}}
        self.assertIsNone(self.back({"__typename": "ReadyForReviewEvent"}))
        for bot in ("github-actions", "github-actions[bot]"):
            self.assertIsNone(self.back(event(bot)))
        self.assertEqual(self.back(event("CleanExpo")), "CleanExpo")
        self.assertEqual(self.back(event(None)), "an unknown account")

    def test_anything_unread_is_a_hold(self):
        for over in ({"labels": None}, {"labels": {}}, {"labels": {"nodes": [{"name": None}], "pageInfo": {"hasNextPage": False}}},
                     {"labels": {"nodes": [{}], "pageInfo": {"hasNextPage": False}}},
                     {"labels": {"nodes": [], "pageInfo": {"hasNextPage": True}}},
                     {"timelineItems": None}, {"timelineItems": {"nodes": None}}, {"timelineItems": {"nodes": [{}]}},
                     {"timelineItems": {"nodes": [None]}}, {"timelineItems": {"nodes": [{"__typename": "Other"}]}},
                     {"title": None}):
            self.assertIsNotNone(am.hold_reason(self.look(**over)), over)

    def test_a_pr_that_is_gone_is_a_hold_not_a_crash(self):
        for answer in ({"data": {"node": None}}, {"data": None}, {}):
            with mock.patch.object(am, "gh_json", lambda a: answer):
                look = am.last_look("PR_1")
            self.assertIsNotNone(am.hold_reason(look))
            self.assertIsNone(look["live_head"])


class DeclaredCi(unittest.TestCase):
    """A receipt says the code was reviewed; GitHub's own checks must say it was tested."""
    OK = {"name": "Unit Tests", "status": "completed", "conclusion": "success", "app": {"slug": "github-actions"}}

    def test_the_declared_check_must_have_succeeded(self):
        self.assertEqual(am.missing_ci(["Unit Tests"], [self.OK]), [])
        for runs in ([], [{**self.OK, "name": "lint"}], [{**self.OK, "conclusion": "skipped"}],
                     [{**self.OK, "status": "in_progress", "conclusion": None}],
                     [{**self.OK, "app": {"slug": "someone-else"}}]):
            self.assertEqual(am.missing_ci(["Unit Tests"], runs), ["Unit Tests"], runs)

    def test_a_repository_that_declares_none_is_never_green(self):
        self.assertTrue(am.missing_ci([], [self.OK]))

    def test_the_file_name_is_the_release_gates_own(self):
        self.assertEqual(am.FULL_SUITE_FILE, load("affected_tests").FULL_SUITE_DECLARATION)


class OwnRunIsNotACheck(unittest.TestCase):
    """The decision job's own in-progress run sits on the head it judges. Counted, it is a
    pending blocker and no run could ever enable."""

    def fixture(self):
        own_wf = {"id": 900, "workflow_id": 3, "name": "tier2-auto-merge", "status": "in_progress",
                  "conclusion": None, "check_suite_id": 55, "created_at": "2026-11-24T00:00:00Z",
                  "path": ".github/workflows/tier2-auto-merge.yml"}
        ci_wf = {"id": 800, "workflow_id": 1, "name": "estate-checks", "status": "completed",
                 "conclusion": "success", "check_suite_id": 44, "created_at": "2026-11-23T23:00:00Z",
                 "path": ".github/workflows/estate-checks.yml"}
        runs = [{"name": "checks", "status": "completed", "conclusion": "success",
                 "app": {"slug": "github-actions"}, "check_suite": {"id": 44}},
                {"name": "auto-merge / decide", "status": "in_progress", "conclusion": None,
                 "app": {"slug": "github-actions"}, "check_suite": {"id": 55}}]
        return runs, [ci_wf, own_wf]

    def test_without_the_filter_the_own_run_blocks(self):
        runs, wf = self.fixture()
        pr = {"state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN", "headRefOid": HEAD,
              "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
              "publisherId": PUBLISHER, "receiptStatuses": []}
        hard, pending = mr.evaluate(pr, runs, [], HEAD, workflow_runs=wf)
        self.assertTrue(any("tier2-auto-merge" in p or "auto-merge / decide" in p for p in pending), pending)

    def test_filter_drops_only_the_own_run(self):
        runs, wf = self.fixture()
        kept_runs, kept_wf = am.drop_own_runs(runs, wf, "900")
        self.assertEqual([r["name"] for r in kept_runs], ["checks"])
        self.assertEqual([w["name"] for w in kept_wf], ["estate-checks"])
        # Another workflow still running is never dropped.
        other = dict(wf[0], id=801, check_suite_id=46, status="in_progress", path=".github/workflows/x.yml")
        _, kept_wf = am.drop_own_runs(runs, wf + [other], "900")
        self.assertIn(other, kept_wf)


def queue_facts(**over):
    facts = {"repo": "CleanExpo/skills-library",
             "head_ref": f"gh-readonly-queue/main/pr-5-{HEAD}",
             "queue_sha": "c" * 40, "base_sha": "d" * 40, "parent_sha": "d" * 40,
             "parent_carried": False, "tree_matches": True, "pr_head": HEAD,
             "receipt": ([], []), "receipt_text": "PASS reviewer=codex review=0123456789ab"}
    facts.update(over)
    return facts


class DecideQueue(unittest.TestCase):
    def test_receipted_head_on_base_is_carried(self):
        d = am.decide_queue(queue_facts())
        self.assertTrue(d["post"], d)
        self.assertEqual(d["pr"], 5)

    def test_carsi_never_carried(self):
        self.assertFalse(am.decide_queue(queue_facts(repo="CleanExpo/CARSI"))["post"])

    def test_pr_head_moved_is_refused(self):
        self.assertFalse(am.decide_queue(queue_facts(pr_head=OTHER))["post"])

    def test_receipt_missing_is_refused(self):
        self.assertFalse(am.decide_queue(queue_facts(receipt=(["no receipt"], [])))["post"])
        self.assertFalse(am.decide_queue(queue_facts(receipt=None))["post"])

    def test_a_receipt_the_pr_decision_would_refuse_is_not_carried(self):
        for text in ("PASS reviewer=claude review=0123456789ab", None):
            self.assertFalse(am.decide_queue(queue_facts(receipt_text=text))["post"], text)

    def test_tree_that_is_not_the_pr_head_is_refused(self):
        for tm in (False, None):
            self.assertFalse(am.decide_queue(queue_facts(tree_matches=tm))["post"])

    def test_parent_neither_base_nor_carried_is_refused(self):
        self.assertFalse(am.decide_queue(queue_facts(parent_sha="e" * 40))["post"])
        self.assertTrue(am.decide_queue(queue_facts(parent_sha="e" * 40, parent_carried=True))["post"])

    def test_bad_ref_is_refused(self):
        for ref in ("main", f"gh-readonly-queue/main/pr-5-{HEAD[:12]}", "gh-readonly-queue/main/pr-x-1"):
            self.assertFalse(am.decide_queue(queue_facts(head_ref=ref))["post"], ref)


class AgentCannotUseThisPath(unittest.TestCase):
    def test_only_a_github_actions_run_counts_as_the_workflow(self):
        for env, want in (({}, False), ({"GITHUB_ACTIONS": "true"}, False),
                          ({"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "9"}, True)):
            with mock.patch.dict(am.os.environ, env, clear=True):
                self.assertIs(am.in_workflow(), want, env)

    def test_customer_files_wait_for_phill(self):
        for path in ("data/customers.csv", "docs/customer-records.json"):
            self.assertEqual(am.decide_pr(pr_facts(pr=DRAFT_PR, paths=["README.md", path]))["tier"], 1, path)

    def test_workflow_alone_enables(self):
        """The hook refuses every agent `gh pr merge`; this script enables auto-merge through
        GraphQL with expectedHeadOid, never through `gh pr merge`."""
        src = (ROOT / "scripts" / "auto_merge.py").read_text(encoding="utf-8")
        self.assertIn("expectedHeadOid", src)
        self.assertNotIn('"merge", "--auto"', src)


if __name__ == "__main__":
    unittest.main()
