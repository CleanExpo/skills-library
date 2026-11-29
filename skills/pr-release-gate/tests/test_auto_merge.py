"""auto_merge.py decisions, tested as pure functions over fixtures (founder ruling 24/11/2026, R2).

The workflow is a thin shell around decide_pr and decide_queue; these tests hold the rules:
CARSI refused, drafts refused, a receipt on a different head refused, Tier 1 gets exactly one
comment, and the merge-queue receipt is carried only for the exact receipted PR head.
They fail on main, where no auto_merge.py exists.
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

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
             "base_is_default": True,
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

    def test_draft_is_refused(self):
        d = am.decide_pr(pr_facts(pr={"isDraft": True}))
        self.assertEqual(d["action"], "none")
        self.assertTrue(any("draft" in r for r in d["reasons"]), d)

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
             "receipt": ([], [])}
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
    def test_workflow_alone_enables(self):
        """The hook refuses every agent `gh pr merge`; this script enables auto-merge through
        GraphQL with expectedHeadOid, never through `gh pr merge`."""
        src = (ROOT / "scripts" / "auto_merge.py").read_text(encoding="utf-8")
        self.assertIn("expectedHeadOid", src)
        self.assertNotIn('"merge", "--auto"', src)


if __name__ == "__main__":
    unittest.main()
