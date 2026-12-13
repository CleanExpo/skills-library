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
import re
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

    def test_phill_approval_label_event_lifts_the_gate_for_its_head(self):
        d = tg.decide(facts(labels=[tg.APPROVAL_LABEL], event="labeled", label=tg.APPROVAL_LABEL))
        self.assertEqual((d["state"], d["to_draft"], d["remove_label"]), ("success", False, False))
        self.assertTrue(d["description"].startswith(tg.APPROVED_PREFIX))

    def test_a_label_that_outlived_its_head_never_yields_success(self):
        # Review round 2, P1: on synchronize the DELETE failed, then an `edited` event on the
        # same new SHA posted success. The label alone is never approval.
        for prior in (None, ("failure", "Tier 1: waits for Phill"), ("success", "Tier 2: no founder")):
            for event, label in (("edited", ""), ("ready_for_review", ""), ("labeled", "docs"),
                                 ("opened", "")):
                with self.subTest(prior=prior, event=event):
                    d = tg.decide(facts(labels=[tg.APPROVAL_LABEL], event=event, label=label,
                                        prior=prior))
                    self.assertEqual((d["state"], d["remove_label"]), ("failure", True))

    def test_an_approved_head_keeps_its_approval_on_an_edit(self):
        prior = ("success", f"{tg.APPROVED_PREFIX} by label {tg.APPROVAL_LABEL}")
        for event, label in (("edited", ""), ("labeled", "docs"), ("ready_for_review", "")):
            with self.subTest(event=event):
                d = tg.decide(facts(labels=[tg.APPROVAL_LABEL], event=event, label=label,
                                    prior=prior))
                self.assertEqual((d["state"], d["remove_label"], d["to_draft"]),
                                 (None, False, False))

    def test_an_approved_head_without_the_label_is_blocked(self):
        prior = ("success", f"{tg.APPROVED_PREFIX} by label {tg.APPROVAL_LABEL}")
        d = tg.decide(facts(event="unlabeled", label=tg.APPROVAL_LABEL, prior=prior))
        self.assertEqual(d["state"], "failure")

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
        d = tg.decide(facts(paths=["docs/README.md"], labels=[tg.APPROVAL_LABEL], cross_repo=True,
                            event="labeled", label=tg.APPROVAL_LABEL))
        self.assertEqual(d["state"], "failure")

    def test_unreadable_file_list_is_blocked(self):
        self.assertEqual(tg.decide(facts(paths=None))["state"], "failure")

    def test_the_gate_itself_is_part_of_the_judge(self):
        # A PR that edits tier_gate.py changes what judges it: Tier 1 even without a list line.
        r = tc.classify(["skills/pr-release-gate/scripts/tier_gate.py"], "")
        self.assertEqual(r["tier"], 1, r["reasons"])


BASE = "c" * 40
REPO = "CleanExpo/Unite-Group"


def _content(text: str) -> dict:
    """A contents API answer; GitHub wraps the base64 body at 60 characters with newlines."""
    import base64
    return {"encoding": "base64", "size": len(text.encode()),
            "content": "\n".join(re.findall(".{1,60}", base64.b64encode(text.encode()).decode()))}


class FakeGitHub:
    """Answers tier_gate's reads from fixed data and records every call. A value that is an
    exception is raised, as pr_merge_ready.gh raises on a failed read."""

    def __init__(self, pr_head=HEAD, state="open", labels=(), draft=False, paths=PR_1493_PATHS,
                 tier1=UG_LIST, statuses=(), compare=None, mains=(BASE,), tier1_at=None):
        self.calls = []
        # Successive answers for the default branch tip; the last one repeats.
        self.mains = list(mains)
        # Tier 1 list per commit of the default branch; others get `tier1`.
        self.tier1_at = {sha: _content(text) for sha, text in (tier1_at or {}).items()}
        self.pr = {"state": state, "head": {"sha": pr_head, "repo": {"full_name": REPO}},
                   "base": {"ref": "main", "sha": BASE,
                            "repo": {"full_name": REPO, "default_branch": "main"}},
                   "node_id": "PR_x", "draft": draft,
                   "labels": [{"name": n} for n in labels]}
        self.compare = compare if compare is not None else \
            {"files": [{"filename": p} for p in paths]}
        self.tier1 = tier1 if not isinstance(tier1, str) else _content(tier1)
        self.statuses = list(statuses)

    def gh(self, args):
        self.calls.append(("gh", args))
        url = next((a for a in args if isinstance(a, str) and a.startswith("repos/")), "")
        if "-X" in args:
            return {}
        if url.endswith("/pulls/1493"):
            out = self.pr
        elif url.endswith("/git/ref/heads/main"):
            sha = self.mains.pop(0) if len(self.mains) > 1 else self.mains[0]
            out = sha if isinstance(sha, Exception) else {"object": {"sha": sha}}
        elif "/compare/" in url:
            out = self.compare
        elif "/contents/" in url:
            out = self.tier1_at.get(url.rsplit("?ref=", 1)[-1], self.tier1)
        elif "/statuses?" in url:
            out = self.statuses
        else:
            raise AssertionError(f"unexpected read {args}")
        if isinstance(out, Exception):
            raise out
        return out

    def run(self, event="opened", label="", head=HEAD):
        with mock.patch.object(tg.auto_merge, "gh_json", side_effect=self.gh), \
             mock.patch.object(tg.auto_merge, "graphql",
                               side_effect=lambda q, **v: self.calls.append(("gql", q))), \
             mock.patch.object(tg.auto_merge, "summary"):
            return tg.main(["--repo", REPO, "--pr", "1493", "--head", head, "--event", event,
                            "--label", label])

    def posted(self):
        return [a for kind, a in self.calls if kind == "gh" and "POST" in a
                and any(str(x).startswith(f"repos/{REPO}/statuses/") for x in a)]

    def urls(self):
        return [next((a for a in args if isinstance(a, str) and a.startswith("repos/")), "")
                for kind, args in self.calls if kind == "gh"]


def approved_status():
    return {"context": tg.CONTEXT, "state": "success", "creator": {"login": tg.ACTIONS_LOGIN},
            "description": f"{tg.APPROVED_PREFIX} by label {tg.APPROVAL_LABEL}"}


def read_error(code):
    return tg.pr_merge_ready.ReadError(f"gh api exit 1: gh: Not Found (HTTP {code})")


class Run(unittest.TestCase):
    """The GitHub layer: inputs bound to the base and head SHAs, the status posted first."""

    def test_replay_posts_failure_on_the_head_before_the_draft_flip(self):
        g = FakeGitHub()
        self.assertEqual(g.run(), 0)
        st = g.posted()
        self.assertEqual(len(st), 1)
        self.assertIn(f"repos/{REPO}/statuses/{HEAD}", st[0])
        self.assertIn("state=failure", st[0])
        self.assertIn(f"context={tg.CONTEXT}", st[0])
        kinds = [k for k, _ in g.calls]
        self.assertLess(g.calls.index(("gh", st[0])), kinds.index("gql"))

    def test_paths_come_from_the_base_and_head_shas_never_the_live_pr(self):
        # Review round 2, P1: the PR's live file list could belong to a later revision.
        g = FakeGitHub()
        g.run()
        urls = g.urls()
        self.assertIn(f"repos/{REPO}/compare/{BASE}...{HEAD}", urls)
        self.assertIn(f"repos/{REPO}/contents/.github/tier1-paths.txt?ref={BASE}", urls)
        self.assertFalse([u for u in urls if "/files" in u], urls)

    def test_approval_label_event_posts_success_on_its_head(self):
        g = FakeGitHub(labels=[tg.APPROVAL_LABEL])
        g.run(event="labeled", label=tg.APPROVAL_LABEL)
        self.assertIn("state=success", g.posted()[0])

    def test_failed_label_removal_then_edit_never_posts_success(self):
        # Review round 2, P1 replay: synchronize removes the label but the DELETE fails...
        g = FakeGitHub(labels=[tg.APPROVAL_LABEL])

        def gh(args, inner=g.gh):
            if "DELETE" in args:
                g.calls.append(("gh", args))
                raise tg.pr_merge_ready.ReadError("gh api exit 1: (HTTP 500)")
            return inner(args)
        g.gh = gh
        self.assertEqual(g.run(event="synchronize"), 2)
        self.assertIn("state=failure", g.posted()[0])
        # ...then an edit on the same SHA: the label is still there, the SHA was never approved.
        g.statuses = [{"context": tg.CONTEXT, "state": "failure", "creator": {"login": tg.ACTIONS_LOGIN},
                       "description": "Tier 1: waits for Phill"}]
        g.run(event="edited")
        self.assertTrue(all("state=success" not in p for p in g.posted()), g.posted())

    def test_an_edit_keeps_an_approved_head_and_posts_nothing(self):
        g = FakeGitHub(labels=[tg.APPROVAL_LABEL], statuses=[approved_status()])
        self.assertEqual(g.run(event="edited"), 0)
        self.assertEqual(g.posted(), [])
        self.assertNotIn("gql", [k for k, _ in g.calls])

    def test_an_approval_status_from_anyone_else_is_ignored(self):
        forged = dict(approved_status(), creator={"login": "someone"})
        g = FakeGitHub(labels=[tg.APPROVAL_LABEL], statuses=[forged])
        g.run(event="edited")
        self.assertIn("state=failure", g.posted()[0])

    def test_incomplete_reads_never_post_success(self):
        # Review round 2, P1: a failed base-list read or a short file list gave success.
        cases = {
            "tier list read fails (not 404)": dict(tier1=read_error(500)),
            "compare read fails": dict(compare=read_error(502)),
            "compare has no file list": dict(compare={"files": "x"}),
            "compare entry without a name": dict(compare={"files": [{"status": "added"}]}),
            "tier list is not a file": dict(tier1={"type": "dir"}),
            # Review round 3, P1s: a missing key or a body that decodes to the wrong bytes.
            "compare without a files key": dict(compare={}),
            "tier list content is not base64": dict(
                tier1={"encoding": "base64", "content": "!!!!", "size": 27}),
            "tier list shorter than its size": dict(
                tier1={"encoding": "base64", "content": "", "size": 27}),
            "tier list without a size": dict(
                tier1={"encoding": "base64", "content": "ZG9jcy8K"}),
        }
        for name, kw in cases.items():
            for event, label in (("labeled", tg.APPROVAL_LABEL), ("opened", "")):
                with self.subTest(case=name, event=event):
                    g = FakeGitHub(labels=[tg.APPROVAL_LABEL], paths=["docs/a.md"], **kw)
                    self.assertEqual(g.run(event=event, label=label), 2)
                    self.assertEqual(g.posted(), [])

    def test_a_list_that_may_be_cut_short_is_tier1(self):
        g = FakeGitHub(paths=[f"docs/{i}.md" for i in range(tg.LIST_CAP)])
        g.run()
        self.assertIn("state=failure", g.posted()[0])

    def test_only_a_404_means_the_repo_has_no_tier_list(self):
        g = FakeGitHub(paths=["docs/a.md"], tier1=read_error(404))
        self.assertEqual(g.run(), 0)
        self.assertIn("state=failure", g.posted()[0])   # unknown input: Tier 1

    def test_moved_head_gets_failure_on_the_old_head_and_reads_no_files(self):
        g = FakeGitHub(pr_head=OTHER, compare=read_error(500), tier1=read_error(500))
        self.assertEqual(g.run(), 0)
        st = g.posted()
        self.assertEqual(len(st), 1)
        self.assertIn(f"repos/{REPO}/statuses/{HEAD}", st[0])
        self.assertIn("state=failure", st[0])

    def test_a_pr_into_another_branch_posts_nothing_on_the_shared_head(self):
        # Final round P1: a status belongs to the commit, not the PR. A stacked PR into a
        # feature branch shares its head SHA with the PR into main; its Tier 2 answer must not
        # replace the main PR's Tier 1 failure. Only a PR into the default branch is judged.
        g = FakeGitHub(paths=["docs/a.md"])
        g.pr["base"]["ref"] = "feature/x"
        self.assertEqual(g.run(), 0)
        self.assertEqual(g.posted(), [])
        self.assertEqual(len(g.calls), 1)   # the PR read only

    def test_a_policy_change_on_main_mid_run_is_decided_against_the_new_list(self):
        # Round 5 P1: the list was read once; a policy PR that merged into main during the run
        # left a Tier 2 success on a head the new list makes Tier 1.
        new = "d" * 40
        g = FakeGitHub(paths=["lib/cards/view.ts"], mains=[BASE, new, new, new],
                       tier1_at={BASE: "docs/\n", new: "lib/cards/\n"})
        self.assertEqual(g.run(), 0)
        states = [x for p in g.posted() for x in p if str(x).startswith("state=")]
        self.assertEqual(states, ["state=failure"])
        self.assertIn(f"repos/{REPO}/contents/.github/tier1-paths.txt?ref={new}", g.urls())

    def test_the_list_comes_from_the_tip_of_main_not_the_prs_cached_base(self):
        new = "d" * 40
        g = FakeGitHub(paths=["lib/cards/view.ts"], mains=[new],
                       tier1_at={BASE: "docs/\n", new: "lib/cards/\n"})
        self.assertEqual(g.run(), 0)
        states = [x for p in g.posted() for x in p if str(x).startswith("state=")]
        self.assertEqual(states, ["state=failure"])

    def test_a_main_that_keeps_moving_gets_failure_never_success(self):
        g = FakeGitHub(paths=["docs/a.md"], mains=["1" * 40, "2" * 40, "3" * 40, "4" * 40,
                                                    "5" * 40, "6" * 40, "7" * 40])
        self.assertEqual(g.run(), 0)
        states = [x for p in g.posted() for x in p if str(x).startswith("state=")]
        self.assertEqual(states, ["state=failure"])

    def test_an_unreadable_tip_of_main_posts_nothing(self):
        for bad in (RuntimeError("503"), "not-a-sha"):
            with self.subTest(bad=bad):
                g = FakeGitHub(mains=[bad])
                self.assertEqual(g.run(), 2)
                self.assertEqual(g.posted(), [])

    def test_a_pr_without_a_readable_default_branch_posts_nothing(self):
        g = FakeGitHub()
        del g.pr["base"]["repo"]
        self.assertEqual(g.run(), 2)
        self.assertEqual(g.posted(), [])

    def test_closed_pr_reads_nothing_more_and_posts_nothing(self):
        for state in ("closed", "merged"):
            with self.subTest(state=state):
                g = FakeGitHub(state=state, compare=read_error(500), tier1=read_error(500))
                self.assertEqual(g.run(), 0)
                self.assertEqual(g.posted(), [])
                self.assertEqual(len(g.calls), 1)

    def test_new_head_removes_the_approval_label(self):
        g = FakeGitHub(labels=[tg.APPROVAL_LABEL], statuses=[approved_status()])
        g.run(event="synchronize")
        self.assertTrue(any("DELETE" in a and a[-1].endswith(f"/labels/{tg.APPROVAL_LABEL}")
                            for k, a in g.calls if k == "gh"))
        self.assertIn("state=failure", g.posted()[0])

    def test_bad_head_is_refused_without_posting(self):
        with mock.patch.object(tg.auto_merge, "gh_json") as gh, \
             mock.patch.object(tg.auto_merge, "summary"):
            rc = tg.main(["--repo", REPO, "--pr", "1493", "--head", "abc", "--event", "opened"])
        self.assertEqual(rc, 2)
        gh.assert_not_called()


class RunnerIsGitHubHosted(unittest.TestCase):
    """UNI-3909, Phill 13/12/2026 "Yes, both": the reusable tier gate always runs on GitHub's own
    runner. A caller chose the runner through a `runs-on` input on d63e4749, so a public caller's
    pull_request_target event could put this job on one of our machines, and the fork-runner
    guard (test_fork_runner_guard.py) refused the workflow."""

    def test_the_decide_job_runs_on_ubuntu_latest_and_no_caller_can_change_it(self):
        import yaml
        wf = yaml.safe_load((ROOT.parents[1] / ".github/workflows/tier-gate-reusable.yml")
                            .read_text(encoding="utf-8"))
        call = (wf.get(True) or wf.get("on"))["workflow_call"]
        self.assertNotIn("runs-on", call.get("inputs") or {})
        self.assertEqual(wf["jobs"]["decide"]["runs-on"], "ubuntu-latest")


if __name__ == "__main__":
    unittest.main()
