"""No agent runs `gh pr merge` or `gh pr ready` (founder ruling 24/11/2026, R2).

Before this ruling the hook sent `gh pr merge` through `verify_receipt` and returned its
status, and allowed `gh pr ready` once GitHub's checks were green. So an agent holding a
valid receipt could merge or un-draft a PR itself. Now only the tier2-auto-merge workflow
enables auto-merge, and only Phill marks a PR ready or merges it.

These tests stub the receipt as VALID and the checks as GREEN, so the only thing that can
refuse is the new rule. On the old code every command below was allowed (exit 0).
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = load("pr_release_gate_agent_merge", ROOT / "scripts" / "pr_release_gate.py")


class AgentMergeAndReadyRefused(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.TemporaryDirectory()
        self.addCleanup(self.repo.cleanup)
        subprocess.run(["git", "init", "-q", self.repo.name], check=True)
        subprocess.run(["git", "-C", self.repo.name, "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "--allow-empty", "-m", "seed"], check=True)
        # Everything the release path asks is answered "yes": receipt valid, receipt
        # published, every GitHub check green, one clean target repository.
        for name, value in (("verify_receipt", 0), ("publish_if_required", 0)):
            patcher = mock.patch.object(gate, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("remote_checks_problems", "head_github_problems"):
            patcher = mock.patch.object(gate, name, return_value=[])
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(gate, "release_targets", return_value=[self.repo.name])
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(gate, "_release_is_plain", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        cwd = Path.cwd()
        self.addCleanup(lambda: __import__("os").chdir(cwd))

    def run_hook(self, command: str) -> tuple[int, str]:
        payload = json.dumps({"tool_name": "Bash",
                              "tool_input": {"command": command, "cwd": self.repo.name}})
        err = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(payload)), contextlib.redirect_stderr(err):
            rc = gate._hook()
        return rc, err.getvalue()

    def test_merge_and_ready_are_refused_with_a_valid_receipt(self):
        for command in ("gh pr merge 12", "gh pr merge 12 --squash",
                        "gh pr merge --auto --squash 12", "gh pr merge 12 --admin",
                        "gh pr ready 12", "gh pr ready"):
            rc, err = self.run_hook(command)
            self.assertEqual(rc, 2, f"{command!r} was allowed")
            self.assertIn("tier2-auto-merge", err, command)

    def test_ready_undo_stays_allowed(self):
        for command in ("gh pr ready 54 --undo", "gh pr ready --undo 54", "gh pr ready --undo"):
            rc, err = self.run_hook(command)
            self.assertEqual(rc, 0, f"{command}: {err}")

    def test_an_undo_that_is_not_only_undo_is_refused(self):
        """Codex P1, round 2 (UNI-3547): gh's last boolean wins, so `--undo --undo=false`
        marks the PR ready; it was waived because `--undo` appeared among the tokens."""
        for command in ("gh pr ready 54 --undo --undo=false", "gh pr ready 54 --undo=false",
                        "gh pr ready 54 --undo --undo", "gh pr ready 54 55 --undo",
                        "gh pr ready 54 --undo -R CleanExpo/x", "gh pr ready 54 --undo=true"):
            rc, err = self.run_hook(command)
            self.assertEqual(rc, 2, f"{command!r} was allowed")

    def test_the_same_actions_through_gh_api_are_refused(self):
        for command in ("gh api -X PUT repos/CleanExpo/x/pulls/12/merge",
                        "gh api graphql -f query='mutation{mergePullRequest(input:{pullRequestId:\"P\"}){clientMutationId}}'",
                        "gh api graphql -f query='mutation{enablePullRequestAutoMerge(input:{pullRequestId:\"P\"}){clientMutationId}}'",
                        "gh api graphql -f query='mutation{enqueuePullRequest(input:{pullRequestId:\"P\"}){clientMutationId}}'",
                        "gh api graphql -f query='mutation{markPullRequestReadyForReview(input:{pullRequestId:\"P\"}){clientMutationId}}'"):
            rc, err = self.run_hook(command)
            self.assertEqual(rc, 2, f"{command!r} was allowed")
        # A read is not refused.
        rc, err = self.run_hook("gh api repos/CleanExpo/x/pulls/12")
        self.assertEqual(rc, 0, err)

    def test_create_still_goes_through_the_receipt(self):
        """Positive control: the stubs above really do let a receipted release through,
        so the refusals are the new rule and not a broken fixture."""
        rc, err = self.run_hook("gh pr create --draft --title t --body b")
        self.assertEqual(rc, 0, err)


if __name__ == "__main__":
    unittest.main()
