"""receipt_autopublish.py and its launchd installer fail closed.

Each case plants the bad input the 25/10/2026 review named: missing or running check data
read as green, a foreign same-name status read as the receipt, truncated pagination, and an
installer that overwrites a launch agent it does not own.
"""
import importlib.util
import os
import plistlib
import shutil
import subprocess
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
            if args[0] == "api" and "required_status_checks" in args[1]:
                return {"contexts": []}  # GitHub's answer always carries the list; without it is a failed read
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
                mock.patch.object(AP, "is_dir", return_value=True), \
                mock.patch.object(AP, "is_file", return_value=True), mock.patch.object(AP, "git", fake_git):
            return AP.worktrees(unread=[])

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
                mock.patch.object(AP, "write_stalls", side_effect=lambda s, *_: stalls.append(s)), \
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
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(AP, "DISCOVERY_ROOTS", []):
            listed = AP.repos()
        self.assertEqual([r for r, _ in listed], ["CleanExpo/Unite-Group", "CleanExpo/skills-library"])
        self.assertEqual(dict(listed)["CleanExpo/skills-library"], [str(Path.home() / ".claude")])

    def test_an_explicit_repo_scans_only_that_repo(self):
        with mock.patch.dict(os.environ, {"RECEIPT_AUTOPUBLISH_REPO": "CleanExpo/Unite-Group"}):
            with mock.patch.object(AP, "discover_repos", side_effect=AssertionError("override must not discover")):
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

        def wts(repo=None, globs=None, unread=None):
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


def sh(*cmd, cwd):
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


class Discovery(unittest.TestCase):
    """Repos nobody listed are found from the checkouts on this machine (RestoreAssist #2543 sat green
    with no auto-publish because only Unite-Group and skills-library were listed). CCW-CRM is hands-off."""

    SHA_HEAD = "e" * 40

    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("RECEIPT_AUTOPUBLISH")}
        for patcher in (mock.patch.dict(os.environ, env, clear=True),
                        mock.patch.object(AP, "ROOT_GLOBS", []), mock.patch.object(AP, "EXTRA_REPOS", {}),
                        mock.patch.object(AP, "DISCOVERY_ROOTS", [str(self.base / "*")]),
                        mock.patch.object(AP, "THREAD_REPOS", []), mock.patch.object(AP, "write_stalls"),
                        mock.patch.object(AP, "STATE_DIR", self.base / "state")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def checkout(self, name, origin, receipt):
        """A real git checkout with a linked worktree; the receipt (if any) is in the linked worktree."""
        root = self.base / name
        root.mkdir()
        sh("git", "init", "-q", cwd=root)
        sh("git", "remote", "add", "origin", origin, cwd=root)
        sh("git", "commit", "-q", "--allow-empty", "-m", "x", cwd=root)
        linked = self.base.parent / f"{self.base.name}-{name}-wt"
        self.addCleanup(shutil.rmtree, linked, True)
        sh("git", "worktree", "add", "-q", "-b", "feat", str(linked), cwd=root)
        if receipt:
            gitpath = subprocess.run(["git", "rev-parse", "--git-path", "pr-release-gate.json"], cwd=linked,
                                     capture_output=True, text=True, check=True).stdout.strip()
            Path(gitpath if os.path.isabs(gitpath) else linked / gitpath).write_text("{}")
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=linked, capture_output=True, text=True,
                              check=True).stdout.strip()
        return linked, head

    def run_main(self, required=("ci", AP.CONTEXT), protection_error=None):
        """Run main() with gh and the publisher mocked; return (gh args, publish commands, repos asked about)."""
        gh_calls, run_calls = [], []
        asked = set()

        def gh(*args):
            gh_calls.append(args)
            if args[0] == "api" and args[1] == "user":
                return {"id": 1}
            if "required_status_checks" in args[1]:
                return {"contexts": ["ci", AP.CONTEXT]}  # listed repos only: classic protection
            if "statuses" in args[1]:
                return []
            return {"id": 1}

        def prs(repo, fields):
            asked.add(repo)
            return [{"number": 2543, "headRefOid": self.head, "headRefName": "x", "isDraft": False,
                     "statusCheckRollup": [OK]}]

        real_run = AP.run

        def fake_run(cmd, cwd=None, timeout=120):
            if "publish" not in cmd:
                return real_run(cmd, cwd=cwd, timeout=timeout)  # discovery reads real git
            run_calls.append(cmd)
            return mock.Mock(returncode=0, stdout="PR_RELEASE_GATE_PUBLISHED", stderr="")
        def policy(root, repo):  # the gate's own policy reader, called for discovered repos
            if protection_error:
                raise ValueError(protection_error)
            return [(c, None) for c in required], "fp"
        with mock.patch.object(AP, "gh_json", side_effect=gh), mock.patch.object(AP, "open_prs", side_effect=prs), \
                mock.patch.object(AP, "run", fake_run), mock.patch.object(AP.gate(), "publication_policy", policy):
            rc = AP.main()
        asked.discard(AP.REPO)  # the listed repo is always asked; only the discovered ones are under test
        return rc, gh_calls, [c for c in run_calls if "publish" in c], asked

    def failing_git(self, folder, *ask):
        """git exits 128 for this one question about this one folder."""
        real = AP.run

        def answer(cmd, cwd=None, timeout=120):
            if cmd[:3] == ["git", "-C", str(folder)] and tuple(cmd[3:3 + len(ask)]) == ask:
                return subprocess.CompletedProcess(cmd, 128, "", "fatal: failed to read .git/worktrees/x/commondir")
            return real(cmd, cwd=cwd, timeout=timeout)
        patcher = mock.patch.object(AP, "run", answer)
        patcher.start()
        self.addCleanup(patcher.stop)

    def refused(self, folder, mode=0):
        """Take the permissions of `folder` away until the case ends."""
        os.chmod(folder, mode)
        self.addCleanup(os.chmod, folder, 0o755)

    def locked(self, name="locked"):
        folder = self.base.parent / f"{self.base.name}-{name}"
        folder.mkdir()
        self.addCleanup(shutil.rmtree, folder, True)
        return folder

    # UNI-3748 1b review: a look that was refused is not "there is nothing there"
    def test_a_checkout_folder_that_refuses_a_look_fails_the_pass(self):
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        self.refused(self.base / "ra")
        rc, _, pubs, _ = self.run_main()
        self.assertEqual((rc, pubs), (1, []))
        self.assertIn(str(self.base / "ra"), AP.write_stalls.call_args[0][1])

    def test_a_listed_folder_that_cannot_be_looked_into_fails_the_pass(self):
        # its names can be listed, but nothing under it can be looked at
        shelf = self.locked("shelf")
        (shelf / "one").mkdir()
        self.refused(shelf, 0o444)
        with mock.patch.object(AP, "DISCOVERY_ROOTS", [str(shelf / "*")]):
            self.head = self.SHA_HEAD
            rc = self.run_main()[0]
        self.assertEqual((rc, AP.write_stalls.call_args[0][1:]), (1, ([str(shelf / "one")],)))

    def test_a_discovery_folder_that_refuses_its_listing_fails_the_pass(self):
        shelf = self.locked("shelf")
        self.refused(shelf)
        with mock.patch.object(AP, "DISCOVERY_ROOTS", [str(shelf / "*")]):
            self.head = self.SHA_HEAD
            rc = self.run_main()[0]
        self.assertEqual((rc, AP.write_stalls.call_args[0][1:]), (1, ([str(shelf / "*")],)))

    def test_a_listed_root_that_refuses_its_listing_fails_the_pass(self):
        shelf = self.locked("shelf")
        self.refused(shelf)
        with mock.patch.object(AP, "ROOT_GLOBS", [str(shelf / "*")]), mock.patch.object(AP, "DISCOVERY_ROOTS", []):
            self.head = self.SHA_HEAD
            rc = self.run_main()[0]
        self.assertEqual((rc, AP.write_stalls.call_args[0][1:]), (1, ([AP.REPO],)))

    def test_a_listed_root_that_cannot_be_looked_into_fails_the_pass(self):
        shelf = self.locked("shelf")
        (shelf / "one").mkdir()
        self.refused(shelf, 0o444)
        with mock.patch.object(AP, "ROOT_GLOBS", [str(shelf / "*")]), mock.patch.object(AP, "DISCOVERY_ROOTS", []):
            self.head = self.SHA_HEAD
            rc = self.run_main()[0]
        self.assertEqual((rc, AP.write_stalls.call_args[0][1:]), (1, ([AP.REPO],)))

    def test_a_root_named_in_full_that_refuses_a_look_fails_the_pass(self):
        shelf = self.locked("shelf")
        (shelf / "one").mkdir()
        self.refused(shelf, 0o444)
        with mock.patch.object(AP, "ROOT_GLOBS", [str(shelf / "one")]), mock.patch.object(AP, "DISCOVERY_ROOTS", []):
            self.head = self.SHA_HEAD
            rc = self.run_main()[0]
        self.assertEqual((rc, AP.write_stalls.call_args[0][1:]), (1, ([AP.REPO],)))

    def test_a_git_pointer_that_cannot_be_opened_fails_the_pass(self):
        linked, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        os.chmod(linked / ".git", 0)
        self.addCleanup(os.chmod, linked / ".git", 0o644)
        rc, _, pubs, _ = self.run_main()
        self.assertEqual((rc, pubs), (1, []))

    def test_a_listed_worktree_that_refuses_a_look_fails_the_pass(self):
        # git still lists it, and its own answer is exit 0
        linked, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        shelf = self.locked()
        sh("git", "worktree", "add", "-q", "-b", "other", str(shelf / "wt"), cwd=self.base / "ra")
        self.refused(shelf)
        rc, _, pubs, _ = self.run_main()
        self.assertEqual((rc, len(pubs)), (1, 1))

    def test_a_receipt_that_refuses_a_look_fails_the_pass(self):
        linked, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        receipt = Path(subprocess.run(["git", "rev-parse", "--git-path", "pr-release-gate.json"], cwd=linked,
                                      capture_output=True, text=True, check=True).stdout.strip())
        shelf = self.locked()
        receipt.rename(shelf / "receipt.json")
        receipt.symlink_to(shelf / "receipt.json")
        self.refused(shelf)
        rc, _, pubs, _ = self.run_main()
        self.assertEqual((rc, pubs), (1, []))

    # UNI-3748 1b review: a git read that failed is not "nothing here holds a receipt"
    def test_a_checkout_git_cannot_read_fails_the_pass(self):
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        (self.base / "ra" / ".git" / "config").write_text("[core\n")
        rc, _, pubs, _ = self.run_main()
        self.assertEqual((rc, pubs), (1, []))
        self.assertIn(str(self.base / "ra"), AP.write_stalls.call_args[0][1])

    def test_a_worktree_list_that_fails_is_not_a_repository_with_no_receipt(self):
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        self.failing_git(self.base / "ra", "worktree", "list")
        rc, _, pubs, _ = self.run_main()
        self.assertEqual((rc, pubs), (1, []))
        self.assertIn("CleanExpo/RestoreAssist", AP.write_stalls.call_args[0][1])

    def test_one_worktree_git_cannot_read_is_a_failed_pass_and_does_not_stop_the_others(self):
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        other = self.base.parent / f"{self.base.name}-other-wt"
        self.addCleanup(shutil.rmtree, other, True)
        sh("git", "worktree", "add", "-q", "-b", "other", str(other), cwd=self.base / "ra")
        self.failing_git(other, "config", "--get")
        rc, _, pubs, _ = self.run_main()
        self.assertEqual((rc, len(pubs)), (1, 1))

    def test_a_plain_folder_a_root_pattern_matches_does_not_fail_the_pass(self):
        # the control: git exits 128 there, and there is no .git at all
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        (self.base / "plain").mkdir()
        with mock.patch.object(AP, "ROOT_GLOBS", [str(self.base / "plain")]):
            rc, _, pubs, _ = self.run_main()
        self.assertEqual((rc, len(pubs)), (0, 1))

    def test_a_folder_with_no_repository_to_read_here_does_not_fail_the_pass(self):
        # the control, shapes seen on the Mini: a pointer to a repository that is not there (removed,
        # or its drive away), a worktree folder that lost its pointer, a checkout with no origin
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        away = self.base / "away"
        away.mkdir()
        (away / ".git").write_text("gitdir: %s\n" % (self.base / "no-such-drive" / "x"))
        lost, _ = self.checkout("sk", "https://github.com/CleanExpo/skills-library.git", receipt=False)
        (lost / ".git").unlink()
        alone = self.base / "no-origin"
        alone.mkdir()
        sh("git", "init", "-q", cwd=alone)
        rc, _, pubs, _ = self.run_main()
        self.assertEqual((rc, len(pubs)), (0, 1))

    def test_a_restoreassist_like_repo_with_a_receipt_is_discovered_and_published(self):
        wt, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        rc, _, pubs, asked = self.run_main()
        self.assertEqual(rc, 0)
        self.assertEqual(asked, {"CleanExpo/RestoreAssist"})
        self.assertEqual(len(pubs), 1)
        self.assertIn(str(wt), pubs[0])

    def test_extra_roots_come_from_the_environment(self):
        wt, self.head = self.checkout("elsewhere", "git@github.com:CleanExpo/RestoreAssist.git", receipt=True)
        with mock.patch.object(AP, "DISCOVERY_ROOTS", []), \
                mock.patch.dict(os.environ, {"RECEIPT_AUTOPUBLISH_ROOTS": os.pathsep.join(["/nope", str(self.base / "elsewhere")])}):
            self.assertEqual(list(AP.discover_repos()), ["CleanExpo/RestoreAssist"])

    def test_a_discovered_repo_without_a_receipt_makes_no_gh_call(self):
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=False)
        rc, gh_calls, pubs, asked = self.run_main()
        self.assertEqual(rc, 0)
        self.assertEqual(asked, set())
        self.assertEqual(pubs, [])
        self.assertEqual([c for c in gh_calls if "RestoreAssist" in " ".join(c)], [])

    def test_a_repo_whose_main_does_not_require_the_receipt_is_skipped(self):
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        rc, _, pubs, asked = self.run_main(required=["ci"])
        self.assertEqual(rc, 0)
        self.assertEqual(asked, set())
        self.assertEqual(pubs, [])

    def test_a_repo_with_no_required_checks_at_all_is_skipped_not_an_error(self):
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        rc, _, pubs, _ = self.run_main(required=[])
        self.assertEqual((rc, pubs), (0, []))

    def test_a_ruleset_only_receipt_requirement_counts_as_required(self):
        """Classic protection says 'not protected'; only a ruleset requires the receipt. The gate's own
        publication_policy reads both sources, so the repo is published, not skipped."""
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)

        def api(path, root):
            if path.endswith("/protection/required_status_checks"):
                return {"contexts": [], "checks": []}  # what the gate returns for 'Branch not protected'
            return [{"type": "required_status_checks", "parameters": {"required_status_checks": [
                {"context": AP.CONTEXT, "integration_id": None}, {"context": "ci", "integration_id": None}]}}]
        gh_mod = AP.gate()
        gh_calls, runs = [], []
        real_run = AP.run

        def fake_run(cmd, cwd=None, timeout=120):
            if "publish" not in cmd:
                return real_run(cmd, cwd=cwd, timeout=timeout)
            runs.append(cmd)
            return mock.Mock(returncode=0, stdout="PR_RELEASE_GATE_PUBLISHED", stderr="")

        def gh(*args):
            gh_calls.append(args)
            return {"id": 1} if args[1] == "user" else []
        pr = {"number": 1, "headRefOid": self.head, "headRefName": "x", "isDraft": False, "statusCheckRollup": [OK]}
        with mock.patch.object(gh_mod, "_publication_api", api), mock.patch.object(AP, "gh_json", side_effect=gh), \
                mock.patch.object(AP, "open_prs", side_effect=lambda r, f: [pr] if r == "CleanExpo/RestoreAssist" else []), \
                mock.patch.object(AP, "run", fake_run):
            AP.main()
        self.assertEqual(len(runs), 1)

    def test_a_protection_read_that_fails_otherwise_is_an_error(self):
        _, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        rc, _, pubs, _ = self.run_main(protection_error="could not read publication prerequisite: HTTP 502")
        self.assertEqual((rc, pubs), (1, []))

    def test_ccw_crm_with_a_receipt_gets_no_gh_call_and_no_publish(self):
        _, self.head = self.checkout("crm", "https://github.com/CleanExpo/CCW-CRM.git", receipt=True)
        rc, gh_calls, pubs, asked = self.run_main()
        self.assertEqual(rc, 0)
        self.assertEqual(asked, set())
        self.assertEqual(pubs, [])
        self.assertEqual([c for c in gh_calls if "ccw-crm" in " ".join(c).lower()], [])
        self.assertNotIn("CleanExpo/CCW-CRM", [r for r, _ in AP.repos()])

    def test_ccw_crm_is_excluded_in_any_url_case_and_form(self):
        for n, url in enumerate(("git@github.com:cleanexpo/ccw-crm.git", "https://x:t@github.com/CLEANEXPO/CCW-CRM/")):
            self.checkout(f"crm{n}", url, receipt=True)
        self.assertEqual(AP.discover_repos(), {})

    def test_ccw_crm_stays_excluded_when_it_is_the_override_or_the_exclude_env_is_empty(self):
        with mock.patch.dict(os.environ, {"RECEIPT_AUTOPUBLISH_REPO": "CleanExpo/CCW-CRM",
                                          "RECEIPT_AUTOPUBLISH_EXCLUDE": ""}), \
                mock.patch.object(AP, "REPO", "CleanExpo/CCW-CRM"):
            self.assertEqual(AP.repos(), [])

    def test_the_exclude_env_adds_to_the_floor_and_cannot_remove_from_it(self):
        self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        with mock.patch.dict(os.environ, {"RECEIPT_AUTOPUBLISH_EXCLUDE": "cleanexpo/restoreassist"}):
            self.assertEqual(AP.discover_repos(), {})
            self.assertTrue(AP.is_excluded("CleanExpo/CCW-CRM"))

    def test_listed_repos_keep_their_behaviour_and_are_not_rediscovered(self):
        self.checkout("sk", "https://github.com/CleanExpo/skills-library.git", receipt=False)
        with mock.patch.object(AP, "EXTRA_REPOS", {"CleanExpo/skills-library": ["/sk"]}):
            self.assertEqual([r for r, _ in AP.repos() if r != AP.REPO], ["CleanExpo/skills-library"])
            self.assertEqual(dict(AP.repos())["CleanExpo/skills-library"], ["/sk"])

    def test_ccw_crm_is_excluded_in_every_url_form_and_case(self):
        forms = ["https://github.com/CleanExpo/CCW-CRM", "https://github.com/CleanExpo/CCW-CRM.git",
                 "ssh://git@github.com/CleanExpo/CCW-CRM.git", "git@github.com:CleanExpo/CCW-CRM.git",
                 "git@github.com:cleanexpo/ccw-crm", "HTTPS://github.com/CLEANEXPO/ccw-CRM/", "cleanexpo/ccw-crm",
                 "https://tok@github.com/CleanExpo/CCW-CRM.git", "https://github.com/CleanExpo/CCW-CRM/"]
        for f in forms:
            self.assertTrue(AP.is_excluded(f), f)

    def run_thread_main(self, env):
        gh_calls = []

        def gh(*args):
            gh_calls.append(args)
            return {"id": 1} if args[:2] == ("api", "user") else []
        with mock.patch.dict(os.environ, env), mock.patch.object(AP, "gh_json", side_effect=gh), \
                mock.patch.object(AP, "THREAD_REPOS", [r for r in env["RECEIPT_AUTOPUBLISH_THREAD_REPOS"].split(",")]):
            AP.main()
        return [" ".join(c) for c in gh_calls]

    def test_ccw_crm_through_the_thread_repos_env_makes_no_gh_call_in_any_form(self):
        for form in ("https://github.com/CleanExpo/CCW-CRM", "https://github.com/CleanExpo/CCW-CRM.git",
                     "git@github.com:CleanExpo/CCW-CRM.git", "ssh://git@github.com/cleanexpo/ccw-crm", "CLEANEXPO/CCW-CRM"):
            calls = self.run_thread_main({"RECEIPT_AUTOPUBLISH_THREAD_REPOS": form})
            self.assertEqual([c for c in calls if "ccw-crm" in c.lower()], [], form)

    def test_ccw_crm_through_the_repo_override_in_any_form_makes_no_gh_call(self):
        for form in ("https://github.com/CleanExpo/CCW-CRM.git", "git@github.com:CleanExpo/CCW-CRM.git"):
            with mock.patch.dict(os.environ, {"RECEIPT_AUTOPUBLISH_REPO": form}), mock.patch.object(AP, "REPO", form):
                self.assertEqual(AP.repos(), [], form)

    def test_an_invalid_exclude_entry_is_dropped_and_the_floor_still_holds(self):
        with mock.patch.dict(os.environ, {"RECEIPT_AUTOPUBLISH_EXCLUDE": "https://evil.example/x/y, ,nonsense"}):
            self.assertEqual(AP.excluded_repos(), {"cleanexpo/ccw-crm"})

    def test_a_lookalike_host_is_not_discovered(self):
        for n, url in enumerate(("https://notgithub.com/CleanExpo/RestoreAssist.git", "https://github.com.evil.io/CleanExpo/RestoreAssist.git",
                                 "https://evil.io/github.com/CleanExpo/RestoreAssist.git")):
            self.checkout(f"fake{n}", url, receipt=True)
        self.assertEqual(AP.discover_repos(), {})
        self.assertFalse(AP.same_repo("https://notgithub.com/CleanExpo/RestoreAssist.git", "CleanExpo/RestoreAssist"))

    def test_one_broken_root_does_not_stop_another_root_or_the_listed_repos(self):
        wt, self.head = self.checkout("ra", "https://github.com/CleanExpo/RestoreAssist.git", receipt=True)
        self.checkout("bad", "https://github.com/CleanExpo/Other.git", receipt=True)
        real_git = AP.git

        def flaky(root, *args):
            if root.endswith("/bad") and args[:2] == ("config", "--get"):
                raise subprocess.TimeoutExpired("git", 30)
            return real_git(root, *args)
        with mock.patch.object(AP, "git", flaky):
            rc, gh_calls, pubs, asked = self.run_main()
        self.assertEqual(rc, 1)  # the failure is counted, not hidden
        self.assertEqual(len(pubs), 1)
        self.assertIn(str(wt), pubs[0])
        # Codex round 2 (P2): the old assertion unioned the expected repo in, so it could not fail.
        self.assertEqual({r.lower() for r in asked}, {"cleanexpo/restoreassist"})
        listed = f"repos/{AP.REPO}/branches/main/protection/required_status_checks".lower()
        self.assertTrue(any(len(c) > 1 and str(c[1]).lower() == listed for c in gh_calls),
                        "the listed repo was not scanned after the broken root")


if __name__ == "__main__":
    unittest.main()
