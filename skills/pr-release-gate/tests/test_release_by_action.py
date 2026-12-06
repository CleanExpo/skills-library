"""The release hook knows a release by what the call does, not by the tool's name (UNI-3634).

29/11/2026: the hook was registered for Bash and PowerShell only. A push through any other shell,
and the GitHub service's own merge, push and file actions, reached no check at all.
No test here runs a command: each one hands the hook a payload and reads its answer.
"""
from __future__ import annotations

import ast
import importlib.util
import itertools
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts" / "pr_release_gate.py"
GH = "mcp__github__"
AT = {"owner": "o", "repo": "r"}
OTHER_SHELLS = ["mcp__terminal__run_in_terminal", "mcp__Desktop_Commander__start_process",
                "mcp__48c3672a-168d-4a88-8346-7787d72b6a5a__start_process", "mcp__new__shell_exec"]
PUSH = "git" + " push origin HEAD"
PR = "gh" + " pr "


def load_gate():
    spec = importlib.util.spec_from_file_location("release_gate_by_action", GATE)
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    return gate


class Hook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)

    def run_hook(self, tool, tool_input):
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                   "cwd": self.tmp.name}
        return subprocess.run([sys.executable, str(GATE), "hook"], input=json.dumps(payload),
                              text=True, capture_output=True, timeout=60, cwd=self.tmp.name)

    def check(self, cases, want, says=""):
        for tool, tool_input in cases:
            with self.subTest(tool=tool, tool_input=tool_input):
                got = self.run_hook(tool, tool_input)
                self.assertEqual(got.returncode, want, f"{tool}: {got.stderr}")
                self.assertIn(says, got.stderr)


class ServiceReleasesAreRefused(Hook):
    def test_every_release_action(self):
        actions = [
            ("create_pull_request", {"title": "t", "head": "h", "base": "main", "draft": True}),
            ("merge_pull_request", {"pullNumber": 1}),
            ("update_pull_request_branch", {"pullNumber": 1}),
            ("update_pull_request", {"pullNumber": 1, "draft": False}),
            ("update_pull_request", {"pullNumber": 1, "draft": "false"}),
            ("push_files", {"branch": "b", "files": [], "message": "m"}),
            ("create_or_update_file", {"path": "p", "content": "c", "branch": "b"}),
            ("delete_file", {"path": "p", "branch": "b"}),
            ("enable_pull_request_auto_merge", {"pullNumber": 1}),
        ]
        self.check([(server + a, {**AT, **more}) for a, more in actions
                    for server in (GH, "mcp__11111111-2222-3333-4444-555555555555__")], 2,
                   says="carries no release receipt")

    def test_an_action_nobody_has_predicted(self):
        self.check([("mcp__new__" + a, dict(AT)) for a in
                    ("merge_pr_now", "mergePullRequest", "create-commit", "update_ref",
                     "create_release", "commit_files_to_branch", "create_tag",
                     "search_and_replace_in_files", "get_or_create_pull_request",
                     "merge_pull_request_after_review", "markPullRequestReadyForReview",
                     "mark_ready_for_review", "push_files_with_comment", "commit_files_for_review",
                     "create_pull_request_with_comment", "get_and_merge_pull_request",
                     "fetch_or_merge_pr", "create_merge_request", "enable_or_disable_auto_merge",
                     "reopen_and_merge_prs", "list_then_push_files", "merge_pull_request_read",
                     "view_merge_pull_request")],
                   2, says="carries no release receipt")

    def test_every_way_a_service_names_a_repository(self):
        ways = [{"owner": "o", "repo": "r"}, {"repo": "o/r"}, {"repository": "o/r"},
                {"workspace": "w", "repoSlug": "r"}, {"repositoryId": "1"},
                {"project_id": "42", "ref": "main"}, {"projectId": 42, "tagName": "v1"},
                {"project_id": "42", "branch": "b", "commit_message": "m"}]
        self.check([("mcp__new__" + a, way) for way in ways for a in
                    ("create_release", "publish_release", "create_tag", "create_or_update_file",
                     "create_commit", "update_ref")], 2, says="carries no release receipt")
        self.check([("mcp__gitlab__" + a, {"project_id": "42"}) for a in
                    ("create_release", "publish_release", "create_tag")], 2)

    def test_a_merge_that_names_no_repository(self):
        self.check([("mcp__2f101dc2__merge_diff", {"urlOrId": "x"}),
                    ("mcp__new__mark_pull_request_ready", {"url": "x"}),
                    ("mcp__new__merge_pull_request", {"url": "x"}),
                    ("mcp__gitlab__merge_merge_request", {"project_id": "1"}),
                    ("mcp__ccd_pr__set_auto_merge", {"enabled": True}),
                    ("mcp__ccd_pr__set_auto_merge", {}),
                    ("mcp__ccd_pr__set_auto_merge", {"enabled": False, "Enabled": True}),
                    ("mcp__gitlab__create_merge_request", {"project_id": "1", "title": "t"}),
                    ("mcp__bitbucket__create_pull_request", {"workspace": "w", "repo_slug": "r"}),
                    ("mcp__new__update_pull_request_branch", {"url": "x"}),
                    ("mcp__git__git_push", {"path": "/x", "remote": "origin"}),
                    ("mcp__92285e39__fork-push", {"projectId": "p", "fork": "f"}),
                    ("mcp__git__push_branch", {"repo_path": "/x"})],
                   2, says="carries no release receipt")

    def test_an_edit_that_readies_or_merges_by_its_input(self):
        self.check([("mcp__2f101dc2__update_diff", {"urlOrId": "x", "statusAction": "markReadyForReview"}),
                    (GH + "update_pull_request", {**AT, "pullNumber": 1, "status": "ready_for_review"}),
                    (GH + "update_pull_request", {**AT, "draft": True, "Draft": False}),
                    (GH + "createOrUpdateFile", {"Owner": "o", "Repo": "r", "path": "p"})],
                   2, says="carries no release receipt")
        self.check([("mcp__2f101dc2__update_diff", {"urlOrId": "x", "statusAction": "convertToDraft"}),
                    ("mcp__2f101dc2__update_diff", {"urlOrId": "x", "title": "Ready"}),
                    (GH + "update_pull_request", {**AT, "body": "ready to merge"})], 0)

    def test_two_commands_in_one_call(self):
        self.check([(t, {a: "echo safe", b: PUSH}) for t in ("mcp__terminal__run", "Bash", "Monitor")
                    for a, b in (("command", "cmd"), ("cmd", "command"), ("command", "Command"))], 2)

    def test_a_command_whose_words_are_in_another_input(self):
        self.check([("mcp__x__run", {"command": "git", "args": ["push", "origin", "HEAD"]}),
                    ("mcp__x__run", {"command": "gh", "args": ["pr", "merge", "1"]}),
                    ("mcp__x__run", {"cmd": "git", "arguments": "push origin HEAD"})], 2)
        self.check([("mcp__x__run", {"command": "git", "args": ["status"]})], 0)


class TheWholeInventoryOfAnotherConnector(Hook):
    """Every action of Codex's GitHub connector on 30/11/2026, by its own names and input names. It
    puts the service in front of the action and calls the repository repository_full_name."""

    FULL = {"repository_full_name": "o/r", "pr_number": 1}
    SHORT = {"repo_full_name": "o/r", "pr_number": 1}
    RELEASES = """create_pull_request enable_auto_merge mark_pull_request_ready_for_review
        merge_pull_request create_blob create_commit create_file create_tree delete_file update_file
        update_ref""".split()
    OPEN = """add_comment_to_issue add_issue_assignees add_issue_labels add_reaction_to_issue_comment
        add_reaction_to_pr add_reaction_to_pr_review_comment add_review_to_pr compare_commits
        convert_pull_request_to_draft create_branch create_issue dismiss_pull_request_review
        download_user_content download_workflow_artifact fetch fetch_blob fetch_commit
        fetch_commit_workflow_runs fetch_file fetch_issue fetch_issue_comments fetch_pr
        fetch_pr_comments fetch_pr_file_patch fetch_pr_patch fetch_workflow_job_logs
        fetch_workflow_job_steps fetch_workflow_run_artifacts fetch_workflow_run_jobs
        get_commit_combined_status get_issue_comment_reactions get_pr_diff get_pr_info
        get_pr_mergeability get_pr_reactions get_pr_review_comment_reactions get_pr_statuses
        get_profile get_repo get_repo_collaborator_permission get_user_login
        get_users_recent_prs_in_repo label_pr list_installations list_installed_accounts
        list_pr_changed_filenames list_pull_request_review_threads list_pull_request_reviews
        list_recent_issues list_repositories list_repositories_by_affiliation
        list_repositories_by_installation list_user_org_memberships list_user_orgs
        lock_issue_conversation remove_issue_assignees remove_issue_label
        remove_pull_request_reviewers remove_reaction_from_issue_comment remove_reaction_from_pr
        remove_reaction_from_pr_review_comment reply_to_review_comment
        request_pull_request_reviewers rerun_failed_workflow_run_jobs rerun_workflow_job
        resolve_review_thread search search_branches search_commits search_issues search_prs
        search_repositories unlock_issue_conversation unresolve_review_thread update_issue
        update_issue_comment update_pull_request update_review_comment""".split()

    def test_every_action(self):
        gate = load_gate()
        for prefix in ("mcp__codex_apps__github_", "mcp__codex_apps__github.", "mcp__gitlab__"):
            for given in (self.FULL, self.SHORT):
                for names, want in ((self.RELEASES, True), (self.OPEN, False)):
                    wrong = [name for name in names if gate.service_releases(gate._tool_call().Call(
                        {"tool_name": prefix + name, "tool_input": given})) is not want]
                    self.assertEqual(wrong, [], f"{prefix} {given} want {want}")

    def test_through_the_hook(self):
        self.check([("mcp__codex_apps__github_" + a, self.FULL) for a in
                    ("update_ref", "create_file", "merge_pull_request")], 2, says="carries no release receipt")
        self.check([("mcp__codex_apps__github_fetch_file", {"owner": "o", "repo": "r", "path": "p"}),
                    ("mcp__codex_apps__github_list_pull_request_reviews", self.FULL),
                    ("mcp__codex_apps__github_add_review_to_pr", self.SHORT)], 0)


class OnlyOneReader(unittest.TestCase):
    """A gate that reads the raw input brings back two kinds at once: one input hides another, and a
    spelling is missed. So neither gate may name the raw input. tool_call.Call reads it."""

    def test_no_gate_reads_the_raw_input(self):
        repo = ROOT.parents[1]
        for path in (GATE, repo / "hooks" / "PreToolUse" / "supabase_write_gate.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            # hook_payload writes the payload for a gate this gate hands a command to (inside WSL,
            # or on a registered ssh host); it reads none, and it is the only writer.
            skip = {id(node) for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
                    and f.name == "hook_payload" for node in ast.walk(f)}
            raw = [node.lineno for node in ast.walk(tree) if id(node) not in skip and (
                (isinstance(node, ast.Constant) and node.value == "tool_input")
                or (isinstance(node, ast.Attribute) and node.attr in ("given", "_given")))]
            self.assertEqual(raw, [], path.name)
            self.assertIn("Call(", path.read_text(encoding="utf-8"))


class NoWordExcusesARelease(unittest.TestCase):
    """The kind found three times: one word ("review", "read", "disable") excused a whole action.
    Every word of every excuse is added to every release action, in every position."""

    ACTIONS = ("merge_pull_request", "merge_pr", "mark_pull_request_ready", "push_files",
               "create_or_update_file", "delete_file", "update_ref", "merge_branch",
               "enable_pull_request_auto_merge", "update_pull_request_branch", "git_push")

    def test_one_more_word_in_any_position(self):
        gate = load_gate()
        words = {word for name in dir(gate) if name.startswith("SERVICE_") for word in getattr(gate, name)}
        self.assertGreater(len(words), 40)
        self.assertLessEqual({"read", "get", "review", "comment", "disable", "close", "edit"}, words)
        excused = []
        for base in self.ACTIONS:
            parts = base.split("_")
            for word, at in itertools.product(sorted(words), range(len(parts) + 1)):
                name = "_".join(parts[:at] + [word] + parts[at:])
                for given in (AT, {"project_id": "1", "branch": "b"}):
                    call = gate._tool_call().Call({"tool_name": "mcp__x__" + name, "tool_input": given})
                    if not gate.service_releases(call):
                        excused.append((name, given))
        self.assertEqual(excused, [])


class EverythingElseOnTheServiceStaysOpen(Hook):
    def test_reads(self):
        self.check([(GH + a, dict(AT)) for a in (
            "get_file_contents", "list_commits", "get_commit", "list_pull_requests",
            "pull_request_read", "search_pull_requests", "list_tags", "get_tag",
            "get_latest_release", "list_releases", "list_branches", "issue_read",
            "get_release_by_tag", "get_pull_request_files", "get_pull_request_status",
            "get_pull_request_diff", "list_pull_request_review_comments", "get_commit_status",
            "list_commit_files", "get_file_tree", "search_code", "get_ref")], 0)

    def test_writes_that_release_nothing(self):
        self.check([(GH + a, {**AT, **more}) for a, more in [
            ("issue_write", {"method": "create", "title": "t"}), ("add_issue_comment", {"body": "b"}),
            ("create_branch", {"branch": "b"}), ("fork_repository", {}),
            ("update_pull_request", {"pullNumber": 1, "title": "t"}),
            ("update_pull_request", {"pullNumber": 1, "draft": True}),
            ("pull_request_review_write", {"method": "create"}),
            ("add_comment_to_pending_review", {"body": "b"}),
            ("add_reply_to_pull_request_comment", {"body": "b"}),
            ("create_pull_request_review", {"body": "b"}), ("create_commit_comment", {"body": "b"}),
            ("update_pull_request_review_comment", {"body": "b"}),
            ("request_copilot_review", {"pullNumber": 1})]], 0)

    def test_the_same_words_on_another_service(self):
        self.check([
            ("mcp__98dc5326__create_file", {"name": "n"}), ("mcp__98dc5326__update_file", {"id": "1"}),
            ("mcp__Desktop_Commander__write_file", {"path": "p", "content": PUSH}),
            ("mcp__8777c965__merge_branch", {"branch_id": "b"}), ("mcp__pdf__merge_files", {}),
            ("mcp__2f101dc2__save_release", {"name": "n"}), ("mcp__2f101dc2__get_diff", {"id": "1"}),
            ("mcp__gitlab__get_merge_request", {"project_id": "1"}),
            ("mcp__ccd_pr__set_auto_merge", {"enabled": False}), ("mcp__ccd_pr__get_status", {}),
            (GH + "disable_pull_request_auto_merge", dict(AT)), ("mcp__x__cancel_auto_merge", {}),
            ("mcp__ccd_pr__bind_pr", {"url": "x"}), ("mcp__ccd_pr__unbind_pr", {}),
            ("mcp__2f101dc2__submit_diff_review", {"urlOrId": "x"}),
            ("mcp__2f101dc2__resolve_diff_thread", {"threadId": "x"}),
            ("mcp__gitlab__create_merge_request_note", {"project_id": "1", "body": "b"}),
            ("mcp__gitlab__list_merge_requests", {"project_id": "1"}),
            ("mcp__other__run", {"command": {"text": PUSH}}), ("mcp__other__run", {"command": 5}),
            ("mcp__rea__push_adb_file", {"path": "p"}),
            ("mcp__git__git_commit", {"repo_path": "/x", "message": "m"}),
            ("mcp__db__update_file", {"project_id": "p"}),
            ("mcp__92285e39__release-fork", {"projectId": "p", "fork": "f"}),
            ("mcp__x__apply_diff", {"path": "p"}), ("PushNotification", {"message": "m"}),
            ("Agent", {"prompt": PUSH}), ("Skill", {"skill": "x"}), ("TaskStop", {}),
            ("Monitor", {"ws": {"url": "wss://x"}}), ("Read", {"file_path": "x"})], 0)


class OtherShells(Hook):
    def test_a_release_is_sent_to_the_session_shell(self):
        commands = [PUSH, PR + "create --draft --title t --body b", PR + "merge 1", PR + "ready 1",
                    PR + "update-branch 1", "git -C /x " + "push", "cd /x && " + PUSH]
        self.check([(t, {"command": c}) for t in OTHER_SHELLS for c in commands], 2,
                   says="PR release gate BLOCKED")

    def test_why_it_is_refused(self):
        self.check([(t, {"command": PUSH}) for t in OTHER_SHELLS], 2,
                   says="cannot tell which folder")

    def test_force_and_no_verify_are_refused_there_too(self):
        self.check([(OTHER_SHELLS[0], {"command": PUSH + " --force"}),
                    (OTHER_SHELLS[0], {"command": "git" + " push --no-verify"})], 2)

    def test_the_other_key_shells_use(self):
        self.check([("mcp__new__run", {"cmd": PUSH}),
                    ("shell", {"command": ["bash", "-lc", PUSH]})], 2)

    def test_two_folders_in_one_call(self):
        self.check([(t, {"command": PUSH, a: "/x", b: "/y"}) for t in ("Bash", "shell", "Monitor")
                    for a, b in (("cwd", "workdir"), ("workdir", "cwd"), ("cwd", "workDir"),
                                 ("cwd", "Cwd"), ("cwd", "working_directory"))], 2, says="two folders")
        self.check([("Bash", {"command": "git status", "cwd": "/x", "workdir": "/x"})], 0)

    def test_monitor_is_held_to_the_receipt_rule(self):
        self.check([("Monitor", {"command": PUSH, "description": "d"}),
                    ("Monitor", {"command": PR + "merge 1", "description": "d"})], 2)

    def test_ordinary_commands_pass(self):
        commands = ["git status", "npm run dev", "git log -1", PR + "view 1", PR + "ready 1 --undo",
                    "tail -f app.log | grep --line-buffered ERROR"]
        self.check([(t, {"command": c}) for t in OTHER_SHELLS + ["Monitor"] for c in commands], 0)


class TheKnownShellsAreUnchanged(Hook):
    def test_a_shell_call_with_no_command_is_refused(self):
        self.check([("Bash", {}), ("PowerShell", {"command": " "}), ("", {})], 2)

    def test_no_input_schema_is_refused(self):
        self.check([("Bash", None), ("mcp__x__y", "text")], 2)

    def test_release_and_ordinary(self):
        self.check([("Bash", {"command": PUSH}), ("PowerShell", {"command": PR + "merge 1"})], 2)
        self.check([("Bash", {"command": "ls"}), ("PowerShell", {"command": "git status"})], 0)


class TheInstallerRegistersOneBroadMatcher(unittest.TestCase):
    def test_fresh_install(self):
        spec = importlib.util.spec_from_file_location(
            "install_release_by_action", ROOT / "scripts" / "install_pr_release_gate.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            module.SETTINGS = Path(tmp) / "settings.json"
            module.PROBE = lambda command: True     # a gate that serves every tool
            module.install_claude_hook()
            pre = json.loads(module.SETTINGS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        self.assertEqual([i["matcher"] for i in pre],
                         ["^(?!(?:Read|Edit|Write|NotebookEdit|Glob|Grep)$)"])


if __name__ == "__main__":
    unittest.main()
