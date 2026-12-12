"""tier_gate.py: a Tier 1 PR cannot merge until Phill approves it (UNI-3855 follow-up).

Replays Unite-Group PR 1493 (12/12/2026): a Tier 1 Stripe card-checkout branch was pushed,
its checks and nexus/release-receipt went green on the branch head, and then a ready
(non-draft) PR was opened through GitHub's web pull-request screen and squash-merged 11
seconds later, before the builder's own draft step ran. Nothing in GitHub knew the change
was Tier 1. These tests hold that the tier gate posts a failing nexus/tier-gate on such a
PR however and whenever it was opened, and puts it back to draft.

They fail on main, where no tier_gate.py exists and tier_classify does not treat it as part
of the judge.
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


tg = load("tier_gate")
tc = load("tier_classify")

# The 12 changed paths of CleanExpo/Unite-Group PR 1493, as GitHub listed them.
PR_1493_PATHS = [
    "apps/web/src/app/api/cards/checkout/__tests__/route.test.ts",
    "apps/web/src/app/api/cards/checkout/route.ts",
    "apps/web/src/app/cards/__tests__/checkout-wiring.test.tsx",
    "apps/web/src/app/cards/order/order-view.tsx",
    "apps/web/src/app/grow/living-card.ts",
    "apps/web/src/lib/cards/__tests__/checkout.test.ts",
    "apps/web/src/lib/cards/checkout.ts",
    "apps/web/src/lib/cards/products.ts",
    "apps/web/src/lib/integrations/stripe/__tests__/client.test.ts",
    "apps/web/src/lib/integrations/stripe/client.ts",
    "apps/web/src/lib/public-pricing.ts",
    "scripts/check-env.mjs",
]
# Unite-Group's list as this change commits it (cards and pricing are Tier 1 by name).
UG_LIST = ("apps/web/src/lib/cards/\napps/web/src/app/api/cards/\napps/web/src/app/cards/order/\n"
           "apps/web/src/lib/integrations/\napps/web/src/lib/public-pricing.ts\n")
HEAD = "a" * 40
OTHER = "b" * 40


def facts(**over):
    f = {"paths": PR_1493_PATHS, "tier1_list": UG_LIST, "labels": [], "draft": False,
         "event": "opened"}
    f.update(over)
    return f


class Decide(unittest.TestCase):
    def test_pr_1493_replay_is_blocked_and_put_back_to_draft(self):
        # A ready PR opened by automation before the builder's draft step: the exact shape of 1493.
        d = tg.decide(facts())
        self.assertEqual((d["tier"], d["state"], d["to_draft"]), (1, "failure", True))
        self.assertIn("waits for Phill", d["description"])

    def test_pr_1493_is_blocked_even_where_the_repo_has_no_tier1_list(self):
        # Unite-Group had no .github/tier1-paths.txt on 12/12/2026: unknown input is Tier 1.
        d = tg.decide(facts(tier1_list=None))
        self.assertEqual((d["tier"], d["state"]), (1, "failure"))

    def test_blocked_whatever_event_opened_or_moved_it(self):
        for event in ("opened", "reopened", "ready_for_review", "synchronize", "edited"):
            with self.subTest(event=event):
                self.assertEqual(tg.decide(facts(event=event))["state"], "failure")

    def test_a_tier1_draft_is_blocked_but_left_as_a_draft(self):
        d = tg.decide(facts(draft=True))
        self.assertEqual((d["state"], d["to_draft"]), ("failure", False))

    def test_phill_approval_label_lifts_the_gate(self):
        d = tg.decide(facts(labels=[tg.APPROVAL_LABEL], event="labeled"))
        self.assertEqual((d["state"], d["to_draft"], d["remove_label"]), ("success", False, False))

    def test_a_new_head_after_approval_needs_approval_again(self):
        for event in ("synchronize", "reopened"):
            with self.subTest(event=event):
                d = tg.decide(facts(labels=[tg.APPROVAL_LABEL], event=event))
                self.assertEqual((d["state"], d["remove_label"]), ("failure", True))

    def test_another_label_is_not_approval(self):
        self.assertEqual(tg.decide(facts(labels=["approved", "tier1-approved"]))["state"], "failure")

    def test_tier2_passes(self):
        d = tg.decide(facts(paths=["docs/README.md", "apps/web/src/app/about/page.tsx"]))
        self.assertEqual((d["tier"], d["state"], d["to_draft"]), (2, "success", False))

    def test_a_fork_never_passes_even_as_tier2_with_the_label(self):
        d = tg.decide(facts(paths=["docs/README.md"], labels=[tg.APPROVAL_LABEL], cross_repo=True))
        self.assertEqual(d["state"], "failure")

    def test_unreadable_file_list_is_blocked(self):
        self.assertEqual(tg.decide(facts(paths=None))["state"], "failure")

    def test_the_gate_itself_is_part_of_the_judge(self):
        # A PR that edits tier_gate.py changes what judges it: Tier 1 even without a list line.
        r = tc.classify(["skills/pr-release-gate/scripts/tier_gate.py"], "")
        self.assertEqual(r["tier"], 1, r["reasons"])


class Run(unittest.TestCase):
    """The GitHub layer: the status is posted first, on the exact head, then the draft flip."""

    def _run(self, pr_head=HEAD, labels=(), draft=False, event="opened"):
        calls = []
        pr = {"state": "open", "head": {"sha": pr_head, "repo": {"full_name": "CleanExpo/Unite-Group"}},
              "base": {"ref": "main"},
              "changed_files": len(PR_1493_PATHS), "node_id": "PR_x", "draft": draft,
              "labels": [{"name": n} for n in labels]}

        def gh(args):
            calls.append(("gh", args))
            return pr if args[-1].endswith("/pulls/1493") else {}

        with mock.patch.object(tg.auto_merge, "gh_json", side_effect=gh), \
             mock.patch.object(tg.auto_merge, "changed_paths", return_value=PR_1493_PATHS), \
             mock.patch.object(tg.auto_merge, "read_base_file", return_value=UG_LIST), \
             mock.patch.object(tg.auto_merge, "graphql", side_effect=lambda q, **v: calls.append(("gql", q))), \
             mock.patch.object(tg.auto_merge, "summary"):
            rc = tg.run("CleanExpo/Unite-Group", 1493, HEAD, event)
        return rc, calls

    @staticmethod
    def _statuses(calls):
        return [a for kind, a in calls if kind == "gh" and "-X" in a and "POST" in a
                and any(str(x).startswith("repos/CleanExpo/Unite-Group/statuses/") for x in a)]

    def test_replay_posts_failure_on_the_head_before_the_draft_flip(self):
        rc, calls = self._run()
        self.assertEqual(rc, 0)
        st = self._statuses(calls)
        self.assertEqual(len(st), 1)
        self.assertIn(f"repos/CleanExpo/Unite-Group/statuses/{HEAD}", st[0])
        self.assertIn("state=failure", st[0])
        self.assertIn(f"context={tg.CONTEXT}", st[0])
        kinds = [k for k, _ in calls]
        self.assertLess(calls.index(("gh", st[0])), kinds.index("gql"))

    def test_moved_head_gets_failure_on_the_old_head_and_no_success(self):
        _, calls = self._run(pr_head=OTHER)
        st = self._statuses(calls)
        self.assertEqual(len(st), 1)
        self.assertIn(f"repos/CleanExpo/Unite-Group/statuses/{HEAD}", st[0])
        self.assertIn("state=failure", st[0])

    def test_new_head_removes_the_approval_label(self):
        _, calls = self._run(labels=[tg.APPROVAL_LABEL], event="synchronize")
        self.assertTrue(any("DELETE" in a and a[-1].endswith(f"/labels/{tg.APPROVAL_LABEL}")
                            for k, a in calls if k == "gh"))
        self.assertIn("state=failure", self._statuses(calls)[0])

    def _run_unreadable(self, state, pr_head):
        """The file and base-list reads raise: a run that never needs them must not make them."""
        calls = []
        pr = {"state": state, "head": {"sha": pr_head, "repo": {"full_name": "CleanExpo/Unite-Group"}},
              "base": {"ref": "main"}, "changed_files": 1, "node_id": "PR_x", "labels": []}

        def gh(args):
            calls.append(("gh", args))
            return pr if args[-1].endswith("/pulls/1493") else {}

        unreadable = tg.pr_merge_ready.ReadError("files unavailable")
        with mock.patch.object(tg.auto_merge, "gh_json", side_effect=gh), \
             mock.patch.object(tg.auto_merge, "changed_paths", side_effect=unreadable) as paths, \
             mock.patch.object(tg.auto_merge, "read_base_file", side_effect=unreadable) as base, \
             mock.patch.object(tg.auto_merge, "summary"):
            rc = tg.main(["--repo", "CleanExpo/Unite-Group", "--pr", "1493", "--head", HEAD,
                          "--event", "opened"])
        return rc, calls, paths, base

    def test_closed_pr_reads_nothing_more_and_posts_nothing(self):
        for state in ("closed", "merged"):
            with self.subTest(state=state):
                rc, calls, paths, base = self._run_unreadable(state, HEAD)
                self.assertEqual(rc, 0)
                paths.assert_not_called()
                base.assert_not_called()
                self.assertEqual(self._statuses(calls), [])

    def test_moved_head_posts_failure_without_reading_files(self):
        rc, calls, paths, base = self._run_unreadable("open", OTHER)
        self.assertEqual(rc, 0)
        paths.assert_not_called()
        base.assert_not_called()
        st = self._statuses(calls)
        self.assertEqual(len(st), 1)
        self.assertIn(f"repos/CleanExpo/Unite-Group/statuses/{HEAD}", st[0])
        self.assertIn("state=failure", st[0])

    def test_bad_head_is_refused_without_posting(self):
        with mock.patch.object(tg.auto_merge, "gh_json") as gh, \
             mock.patch.object(tg.auto_merge, "summary"):
            rc = tg.main(["--repo", "CleanExpo/Unite-Group", "--pr", "1493", "--head", "abc",
                          "--event", "opened"])
        self.assertEqual(rc, 2)
        gh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
