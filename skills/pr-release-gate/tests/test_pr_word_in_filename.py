"""The word `pr` inside a file name is not the `gh pr` command (RA-7894).

17/11/2026: the hook refused `gh workflow run pr-checks.yml --ref <branch>` with "gh pr
action must be a literal recognised subcommand". Its loose prefilter matched `\\bpr\\b`, and
a hyphen or dot is a word boundary, so the `pr` in `pr-checks.yml` read as `gh pr`.
RestoreAssist's required Unit Tests and Quality Checks live in pr-checks.yml, and starting
that workflow by hand is the only way to get them green before a PR exists, so the gate
blocked the very step it requires before `gh pr create`.

The refusals that matter stay: a real `gh pr` with an unknown action, however quoted, is
still refused, and so is `gh pr create` written over several lines.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts" / "pr_release_gate.py"
REFUSAL = "gh pr action must be a literal recognised subcommand"


def load():
    spec = importlib.util.spec_from_file_location("pr_release_gate_pr_word", GATE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = load()


def hook(command: str, cwd: str = "/tmp") -> subprocess.CompletedProcess:
    payload = json.dumps({"tool_input": {"command": command}, "cwd": cwd})
    return subprocess.run([sys.executable, str(GATE), "hook"], input=payload,
                          capture_output=True, text=True, timeout=60)


ALLOWED = [
    "gh workflow run pr-checks.yml --ref fix/ra-8356-sales-email-register",
    "gh workflow run pr-checks.yml -R CleanExpo/RestoreAssist --ref fix/x",
    "gh run list --workflow pr-checks.yml --branch fix/x",
    "gh workflow view pr.yml",
    "gh run list --workflow .github/workflows/pr-checks.yml",
    "gh run download 1 -D ./pr/out",
    "gh run view 1 --log > /tmp/pr-notes.txt",
    "gh workflow run ci.yml -f note=pr-release-gate",
]

STILL_REFUSED = [
    "gh pr frobnicate 3",
    "gh 'pr' frobnicate 3",
    'gh "pr" frobnicate 3',
    "gh -R o/r pr frobnicate 3",
    "gh {pr,} frobnicate 3",
    "gh 'p'r frobnicate 3",
    "gh p\\r frobnicate 3",
    "gh p''r merge 5",
]


# A gh alias or extension may be named `pr-release`, `pr.release` or `pr/release` and expand
# to `pr create` (review of b647ad3e: `gh alias set pr-release "pr create"` then
# `gh pr-release --draft` passed the hook). The word gh dispatches on is the first word after
# `gh` and its global flags; there, `pr` plus punctuation is refused as before.
LOOKALIKE_REFUSED = [
    "gh pr-release --draft",
    "gh pr.release --draft",
    "gh pr/release --draft",
    "gh -R o/r pr-release --draft",
    "gh --repo o/r pr.release",
    "gh 'pr'-release --draft",
    "gh p\\r-release --draft",
    "env gh pr-release --draft",
    "/opt/homebrew/bin/gh pr-release --draft",
    "true && gh pr-release --draft",
]


class PrWordInFilename(unittest.TestCase):
    def test_gh_command_word_starting_with_pr_and_punctuation_is_refused(self):
        for command in LOOKALIKE_REFUSED:
            with self.subTest(command=command):
                result = hook(command)
                self.assertEqual(result.returncode, 2, command)
                self.assertIn(REFUSAL, result.stderr)

    def test_gh_commands_that_merely_start_with_pr_letters_are_not_refused(self):
        for command in ("gh project list", "gh preview prompter"):
            with self.subTest(command=command):
                self.assertNotIn(REFUSAL, hook(command).stderr)

    def test_workflow_file_named_pr_is_not_gh_pr(self):
        for command in ALLOWED:
            with self.subTest(command=command):
                result = hook(command)
                self.assertNotIn(REFUSAL, result.stderr)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_gh_pr_with_unknown_action_still_refused(self):
        for command in STILL_REFUSED:
            with self.subTest(command=command):
                result = hook(command)
                self.assertEqual(result.returncode, 2, command)

    def test_multiline_gh_pr_create_still_refused(self):
        result = hook("gh pr create \\\n  --draft")
        self.assertEqual(result.returncode, 2)

    def test_multiline_workflow_dispatch_is_not_release_intent(self):
        self.assertIsNone(gate.RELEASE_INTENT.search("gh workflow run pr-checks.yml \\\n --ref x"))

    def test_release_classifier_ignores_pr_file_names(self):
        self.assertFalse(gate.is_release_command("gh workflow run pr-checks.yml -f stage=create"))
        self.assertTrue(gate.is_release_command("gh pr create --draft"))
        self.assertTrue(gate.is_release_command("gh -R o/r pr merge 3"))


if __name__ == "__main__":
    unittest.main()
