"""receipt_autopublish.py and its launchd installer fail closed.

Each case plants the bad input the 25/10/2026 review named: missing or running check data
read as green, a foreign same-name status read as the receipt, truncated pagination, and an
installer that overwrites a launch agent it does not own.
"""
import importlib.util
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


AP = load("receipt_autopublish", "scripts/receipt_autopublish.py")
OK = {"__typename": "CheckRun", "name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS",
      "completedAt": "2026-10-25T01:00:00Z"}


class OthersGreen(unittest.TestCase):
    def green(self, rollup):
        return AP.others_green({"statusCheckRollup": rollup})[0]

    def test_complete_success_is_green(self):
        self.assertTrue(self.green([OK]))

    def test_missing_or_empty_rollup_is_not_green(self):
        self.assertFalse(self.green(None))
        self.assertFalse(self.green([]))
        self.assertFalse(AP.others_green({})[0])

    def test_only_our_own_receipt_is_not_green(self):
        self.assertFalse(self.green([{"name": AP.CONTEXT, "status": "COMPLETED", "conclusion": "SUCCESS"}]))

    def test_running_check_is_not_green(self):
        self.assertFalse(self.green([OK, {**OK, "name": "slow", "status": "IN_PROGRESS", "conclusion": None}]))

    def test_unknown_status_context_state_is_not_green(self):
        self.assertFalse(self.green([OK, {"__typename": "StatusContext", "context": "x", "state": "BOGUS"}]))

    def test_failure_is_not_green(self):
        self.assertFalse(self.green([OK, {**OK, "name": "bad", "conclusion": "FAILURE"}]))


GOOD_DESC = "PASS reviewer=codex review=0123456789ab"


class HasReceipt(unittest.TestCase):
    def check(self, creator, desc, state="success"):
        status = [{"context": AP.CONTEXT, "state": state, "creator": {"id": creator}, "description": desc}]
        with mock.patch.object(AP, "gh_json", return_value=status):
            return AP.has_receipt("a" * 40, 1)

    def test_foreign_creator_does_not_count(self):
        self.assertFalse(self.check(999, GOOD_DESC))

    def test_unrelated_description_does_not_count(self):
        self.assertFalse(self.check(1, "unrelated success"))
        self.assertFalse(self.check(1, None))

    def test_our_creator_and_receipt_shape_counts(self):
        self.assertTrue(self.check(1, GOOD_DESC))

    def test_non_success_does_not_count(self):
        self.assertFalse(self.check(1, GOOD_DESC, state="pending"))


class MainPublishes(unittest.TestCase):
    """Where this machine holds the receipt, publish runs even if a success status exists."""

    def run_main(self, desc):
        pr = {"number": 7, "headRefOid": "b" * 40, "headRefName": "x", "isDraft": False,
              "statusCheckRollup": [OK]}
        status = [{"context": AP.CONTEXT, "state": "success", "creator": {"id": 1}, "description": desc}]

        def gh(*args):
            return status if args[0] == "api" and "statuses" in args[1] else {"id": 1}
        calls = []

        def fake_run(cmd, cwd=None, timeout=120):
            calls.append(cmd)
            return mock.Mock(returncode=0, stdout="PR_RELEASE_GATE_PUBLISHED", stderr="")
        with mock.patch.object(AP, "gh_json", side_effect=gh), \
                mock.patch.object(AP, "open_prs", return_value=[pr]), \
                mock.patch.object(AP, "worktrees", return_value={"b" * 40: ["/wt"]}), \
                mock.patch.object(AP, "run", fake_run), mock.patch.object(AP, "THREAD_REPOS", []), \
                mock.patch.object(AP, "repos", return_value=[(AP.REPO, AP.ROOT_GLOBS)]), \
                mock.patch.object(AP, "write_stalls"), mock.patch.object(AP, "STATE_DIR", Path(tempfile.mkdtemp())):
            AP.main()
        return [c for c in calls if "publish" in c]

    def test_unrelated_same_actor_status_still_publishes(self):
        self.assertEqual(len(self.run_main("unrelated success")), 1)

    def test_published_status_with_holder_is_reverified_not_skipped(self):
        self.assertEqual(len(self.run_main(GOOD_DESC)), 1)


class SameRepo(unittest.TestCase):
    def test_exact_owner_repo_matches_in_every_url_form(self):
        for url in ("https://github.com/CleanExpo/Unite-Group.git", "https://github.com/cleanexpo/unite-group",
                    "git@github.com:CleanExpo/Unite-Group.git", "https://x:tok@github.com/CleanExpo/Unite-Group/"):
            self.assertTrue(AP.same_repo(url, "CleanExpo/Unite-Group"), url)

    def test_fork_or_lookalike_does_not_match(self):
        for url in ("https://github.com/CleanExpo/Unite-Group-fork.git", "https://github.com/Evil/Unite-Group.git",
                    "https://github.com/CleanExpo/Unite-Group-Nexus", "", "/tmp/CleanExpo/Unite-Group"):
            self.assertFalse(AP.same_repo(url, "CleanExpo/Unite-Group"), url)


class Worktrees(unittest.TestCase):
    def holders(self, origin):
        def fake_git(wt, *args):
            if args[:2] == ("rev-parse", "--git-dir"):
                return ".git"
            if args[:2] == ("worktree", "list"):
                return "worktree /wt/one"
            if args[:2] == ("config", "--get"):
                return origin
            if args[:2] == ("rev-parse", "--git-path"):
                return "/wt/one/.git/pr-release-gate.json"
            if args == ("rev-parse", "HEAD"):
                return "c" * 40
            return ""
        with mock.patch.object(AP, "ROOT_GLOBS", ["/root"]), mock.patch.object(AP.glob, "glob", return_value=["/root"]), \
                mock.patch.object(AP.os.path, "isdir", return_value=True), \
                mock.patch.object(AP.os.path, "isfile", return_value=True), mock.patch.object(AP, "git", fake_git):
            return AP.worktrees()

    def test_exact_origin_is_a_holder(self):
        self.assertEqual(self.holders("https://github.com/CleanExpo/Unite-Group.git"), {"c" * 40: ["/wt/one"]})

    def test_fork_origin_is_not_a_holder(self):
        self.assertEqual(self.holders("https://github.com/CleanExpo/Unite-Group-fork.git"), {})


class Pagination(unittest.TestCase):
    def page(self, resolved, more, cursor=None):
        return {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": more, "endCursor": cursor},
            "nodes": [{"isResolved": r} for r in resolved]}}}}}

    def test_unresolved_thread_on_a_later_page_is_counted(self):
        pages = [self.page([True] * 100, True, "c1"), self.page([False], False)]
        with mock.patch.object(AP, "gh_json", side_effect=pages):
            self.assertEqual(AP.unresolved_threads("o/r", 1), 1)

    def test_graphql_errors_with_partial_data_raise(self):
        partial = {**self.page([], False), "errors": [{"message": "rate limit"}]}
        with mock.patch.object(AP, "gh_json", return_value=partial):
            with self.assertRaises(RuntimeError):
                AP.unresolved_threads("o/r", 1)

    def test_null_has_next_page_raises(self):
        bad = self.page([], False)
        bad["data"]["repository"]["pullRequest"]["reviewThreads"]["pageInfo"]["hasNextPage"] = None
        with mock.patch.object(AP, "gh_json", return_value=bad):
            with self.assertRaises(RuntimeError):
                AP.unresolved_threads("o/r", 1)

    def test_next_page_without_cursor_raises(self):
        with mock.patch.object(AP, "gh_json", return_value=self.page([True], True, None)):
            with self.assertRaises(RuntimeError):
                AP.unresolved_threads("o/r", 1)

    def test_non_boolean_is_resolved_raises(self):
        bad = self.page([True], False)
        bad["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"][0]["isResolved"] = "false"
        with mock.patch.object(AP, "gh_json", return_value=bad):
            with self.assertRaises(RuntimeError):
                AP.unresolved_threads("o/r", 1)

    def test_malformed_response_raises(self):
        with mock.patch.object(AP, "gh_json", return_value={"data": None}):
            with self.assertRaises(RuntimeError):
                AP.unresolved_threads("o/r", 1)

    def test_pr_list_at_the_limit_raises(self):
        with mock.patch.object(AP, "gh_json", return_value=[{}] * AP.PR_LIMIT):
            with self.assertRaises(RuntimeError):
                AP.open_prs("o/r", "number")


class Installer(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        patcher = mock.patch.dict(os.environ, {"HOME": self.home.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.home.cleanup)
        self.inst = load("install_receipt_autopublish", "install/install-receipt-autopublish.py")
        self.inst.PLIST.parent.mkdir(parents=True)

    def run_main(self, rc=0):
        calls = []

        def fake(*args):
            calls.append(args)
            return mock.Mock(returncode=rc if args[0] == "bootstrap" else 0, stderr="")
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(self.inst, "launchctl", fake), \
                mock.patch.object(sys, "argv", ["x"]):
            return self.inst.main(), calls

    def test_foreign_plist_is_left_untouched(self):
        foreign = plistlib.dumps({"Label": self.inst.LABEL, "ProgramArguments": ["/bin/true"]})
        self.inst.PLIST.write_bytes(foreign)
        rc, calls = self.run_main()
        self.assertEqual(rc, 1)
        self.assertEqual(self.inst.PLIST.read_bytes(), foreign)
        self.assertEqual(calls, [])

    def test_failed_bootstrap_restores_our_previous_plist(self):
        self.run_main()
        before = self.inst.PLIST.read_bytes()
        self.assertTrue(self.inst.is_ours(self.inst.PLIST))
        self.inst.SCRIPT = Path("/elsewhere/scripts/receipt_autopublish.py")
        rc, _ = self.run_main(rc=5)
        self.assertEqual(rc, 1)
        self.assertEqual(self.inst.PLIST.read_bytes(), before)

    def test_uninstall_without_our_plist_stops_nothing(self):
        calls = []
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(sys, "argv", ["x", "--uninstall"]), \
                mock.patch.object(self.inst, "launchctl", lambda *a: calls.append(a)):
            self.assertEqual(self.inst.main(), 0)
        self.assertEqual(calls, [])

    def uninstall(self, loaded: bool):
        self.run_main()
        calls = []

        def fake(*args):
            calls.append(args)
            if args[0] == "bootout":
                return mock.Mock(returncode=5, stderr="")
            return mock.Mock(returncode=0 if loaded else 113, stderr="")  # print: 0 = still loaded
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(sys, "argv", ["x", "--uninstall"]), \
                mock.patch.object(self.inst, "launchctl", fake):
            return self.inst.main()

    def test_uninstall_keeps_the_plist_when_bootout_fails_and_job_is_still_loaded(self):
        self.assertEqual(self.uninstall(loaded=True), 1)
        self.assertTrue(self.inst.PLIST.exists())

    def test_uninstall_removes_the_plist_when_bootout_fails_because_nothing_was_loaded(self):
        self.assertEqual(self.uninstall(loaded=False), 0)
        self.assertFalse(self.inst.PLIST.exists())

    def test_first_install_does_not_bootout_a_foreign_loaded_job(self):
        _, calls = self.run_main()
        self.assertNotIn("bootout", [c[0] for c in calls])

    def test_dangling_symlink_at_the_plist_path_is_preserved(self):
        self.inst.PLIST.symlink_to(Path(self.home.name) / "nowhere")
        rc, calls = self.run_main()
        self.assertEqual(rc, 1)
        self.assertTrue(self.inst.PLIST.is_symlink())
        self.assertEqual(calls, [])

    def test_lookalike_plist_without_our_marker_is_refused(self):
        lookalike = plistlib.dumps({"Label": self.inst.LABEL,
                                    "ProgramArguments": ["/usr/bin/python3", "/elsewhere/skills/pr-release-gate/scripts/receipt_autopublish.py"]})
        self.inst.PLIST.write_bytes(lookalike)
        rc, calls = self.run_main()
        self.assertEqual(rc, 1)
        self.assertEqual(self.inst.PLIST.read_bytes(), lookalike)
        self.assertEqual(calls, [])

    def test_replace_failure_reloads_the_previous_job(self):
        self.run_main()
        before = self.inst.PLIST.read_bytes()
        calls = []

        def fake(*args):
            calls.append(args)
            return mock.Mock(returncode=0, stderr="")
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(self.inst, "launchctl", fake), \
                mock.patch.object(sys, "argv", ["x"]), mock.patch.object(self.inst.os, "replace", side_effect=OSError("boom")):
            rc = self.inst.main()
        self.assertEqual(rc, 1)
        self.assertEqual(self.inst.PLIST.read_bytes(), before)
        self.assertEqual([c[0] for c in calls], ["bootout", "bootstrap"])

    def test_failed_first_install_leaves_no_plist(self):
        rc, _ = self.run_main(rc=5)
        self.assertEqual(rc, 1)
        self.assertFalse(self.inst.PLIST.exists())


class MainNamesChecksThatNeverRan(unittest.TestCase):
    """A required check absent from the PR's rollup (a hand-started run does not count) is a named stall."""

    def run_main(self, required):
        pr = {"number": 9, "headRefOid": "c" * 40, "headRefName": "y", "isDraft": False,
              "statusCheckRollup": [OK]}

        def gh(*args):
            return {"contexts": required} if "required_status_checks" in args[1] else {"id": 1}
        stalls = []
        with mock.patch.object(AP, "gh_json", side_effect=gh), \
                mock.patch.object(AP, "open_prs", return_value=[pr]), \
                mock.patch.object(AP, "worktrees", return_value={"c" * 40: ["/wt"]}), \
                mock.patch.object(AP, "run") as run, mock.patch.object(AP, "THREAD_REPOS", []), \
                mock.patch.object(AP, "repos", return_value=[(AP.REPO, AP.ROOT_GLOBS)]), \
                mock.patch.object(AP, "write_stalls", side_effect=stalls.append), \
                mock.patch.object(AP, "STATE_DIR", Path(tempfile.mkdtemp())):
            AP.main()
        return stalls, run

    def test_missing_required_check_is_a_stall_and_never_publishes(self):
        stalls, run = self.run_main(["ci", "web-tests"])
        self.assertEqual(len(stalls[0]), 1)
        self.assertEqual(stalls[0][0][0]["missing"], ["web-tests"])
        run.assert_not_called()

    def test_all_required_present_is_not_a_missing_stall(self):
        stalls, _ = self.run_main(["ci"])
        self.assertFalse(any(pr.get("missing") for pr, _ in stalls[0]))


class MultiRepo(unittest.TestCase):
    """skills-library PRs are published too: #131 sat green with no receipt on 26/10/2026 because only
    Unite-Group was scanned. One repo failing must not stop the other, and must not exit 0."""

    SHA = "d" * 40

    def test_default_list_is_unite_group_then_skills_library(self):
        env = {k: v for k, v in os.environ.items() if k != "RECEIPT_AUTOPUBLISH_REPO"}
        with mock.patch.dict(os.environ, env, clear=True):
            listed = AP.repos()
        self.assertEqual([r for r, _ in listed], ["CleanExpo/Unite-Group", "CleanExpo/skills-library"])
        self.assertEqual(dict(listed)["CleanExpo/skills-library"], [str(Path.home() / ".claude")])

    def test_an_explicit_repo_scans_only_that_repo(self):
        with mock.patch.dict(os.environ, {"RECEIPT_AUTOPUBLISH_REPO": "CleanExpo/Unite-Group"}):
            self.assertEqual([r for r, _ in AP.repos()], [AP.REPO])

    def run_main(self, fail_unite_group=False, holder=True):
        pr = {"number": 135, "headRefOid": self.SHA, "headRefName": "z", "isDraft": False, "statusCheckRollup": [OK]}
        urls, calls = [], []

        def gh(*args):
            urls.append(args[1] if len(args) > 1 else "")
            if "statuses" in args[1]:
                return []
            if "required_status_checks" in args[1]:
                return {"contexts": ["ci", AP.CONTEXT]}
            return {"id": 1}

        def prs(repo, fields):
            if repo == "CleanExpo/Unite-Group":
                if fail_unite_group:
                    raise RuntimeError("unite-group listing failed")
                return []
            return [pr]

        def wts(repo=None, globs=None):
            return {self.SHA: ["/sk-wt"]} if holder and repo == "CleanExpo/skills-library" else {}

        def fake_run(cmd, cwd=None, timeout=120):
            calls.append(cmd)
            return mock.Mock(returncode=0, stdout="PR_RELEASE_GATE_PUBLISHED", stderr="")
        with mock.patch.object(AP, "repos", return_value=[("CleanExpo/Unite-Group", ["/ug"]),
                                                          ("CleanExpo/skills-library", ["/sk"])]), \
                mock.patch.object(AP, "gh_json", side_effect=gh), mock.patch.object(AP, "open_prs", side_effect=prs), \
                mock.patch.object(AP, "worktrees", side_effect=wts), mock.patch.object(AP, "run", fake_run), \
                mock.patch.object(AP, "THREAD_REPOS", []), mock.patch.object(AP, "write_stalls"), \
                mock.patch.object(AP, "STATE_DIR", Path(tempfile.mkdtemp())):
            rc = AP.main()
        return rc, urls, [c for c in calls if "publish" in c]

    def test_a_skills_library_pr_is_published_from_its_worktree(self):
        rc, urls, pubs = self.run_main()
        self.assertEqual(rc, 0)
        self.assertEqual(len(pubs), 1)
        self.assertIn("/sk-wt", pubs[0])
        self.assertIn("repos/CleanExpo/skills-library/branches/main/protection/required_status_checks", urls)

    def test_one_repo_failing_still_publishes_the_other_and_exits_1(self):
        rc, _, pubs = self.run_main(fail_unite_group=True)
        self.assertEqual(rc, 1)
        self.assertEqual(len(pubs), 1)

    def test_the_receipt_lookup_asks_the_prs_own_repo(self):
        _, urls, pubs = self.run_main(holder=False)
        self.assertEqual(pubs, [])
        self.assertIn(f"repos/CleanExpo/skills-library/commits/{self.SHA}/statuses?per_page=100", urls)


if __name__ == "__main__":
    unittest.main()
