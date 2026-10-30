"""UNI-3103: the hook keyed on the literal first word being exactly git/gh.

A reviewer found `env bash -c "git push"`, `/usr/bin/git push`, `git -c alias.x=push x` and
others ALLOWED. Each shape below is a release (or a way to define one) that must be refused;
the MUST_ALLOW list guards the harmless commands that look similar.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "pr_release_gate.py"


def run_hook(command: str, home: str | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if k not in ("PR_RELEASE_GATE_HUMAN_OVERRIDE", "GH_REPO", "GIT_DIR", "GIT_WORK_TREE",
                        "GIT_CONFIG_GLOBAL")}
    if home is not None:
        env["HOME"] = home
    with tempfile.TemporaryDirectory() as cwd:
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": cwd,
                   "tool_input": {"command": command}}
        return subprocess.run([sys.executable, str(HOOK), "hook"], input=json.dumps(payload),
                              capture_output=True, text=True, cwd=cwd, env=env, timeout=60)


MUST_BLOCK = [
    # interpreter behind a wrapper
    'env bash -c "git push"',
    "env sh -c 'gh pr create'",
    'sudo bash -c "git push"',
    'nohup sh -c "git push"',
    'timeout 5 bash -c "git push"',
    'bash -lc "git push"',
    'env FOO=1 bash -c "git push"',
    # path to the binary, bare or quoted
    "/usr/bin/git push",
    "/opt/homebrew/bin/gh pr create",
    "/opt/homebrew/bin/gh pr merge",
    "/opt/homebrew/bin/gh pr ready",
    '"/usr/bin/git" push',
    "'/opt/homebrew/bin/gh' pr create",
    "./git push",
    "../bin/gh pr create",
    # wrappers
    "command git push",
    "sudo git push",
    "sudo -u root git push",
    "nice git push",
    "nice -n 5 git push",
    "time git push",
    "time -p git push",
    "nohup git push",
    "timeout 5 git push",
    "timeout -s KILL 5 git push",
    "timeout 5s gh pr merge",
    "xargs git push",
    "xargs -n 1 git push",
    "env FOO=1 git push",
    "env -i FOO=1 git push",
    "env -u HOME git push",
    "exec git push",
    "stdbuf -oL git push",
    "FOO=1 git push",
    "FOO=1 BAR=2 /usr/bin/git push",
    "env git push",
    "nohup sudo -n env FOO=1 /usr/bin/git push",
    "exec gh pr create",
    "command /usr/bin/git push",
    # inline git aliases
    "git -c alias.x=push x",
    "git -c alias.x='!git push' x",
    "git -c alias.x='!sh -c \"git push\"' x",
    "env git -c alias.p=push p",
    "/usr/bin/git -c alias.x=push x",
    "git --config-env=alias.x=PUSHVAR x",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0=push git x",
    "git config alias.x push",
    # gh api writes against pull requests
    "gh api -X PUT repos/o/r/pulls/1/merge",
    "gh api --method PUT repos/o/r/pulls/1/merge",
    "gh api -XPUT repos/o/r/pulls/1/merge",
    "gh api --method=PUT repos/o/r/pulls/1/merge",
    "gh api repos/o/r/pulls/1/merge",
    "gh api repos/o/r/pulls -f title=x",
    "gh api repos/o/r/pulls -F head=b",
    "gh api repos/o/r/pulls --field head=b",
    "gh api -X POST repos/o/r/pulls",
    "gh api -X PATCH repos/o/r/pulls/1",
    "gh api repos/o/r/pulls/1 -X PATCH -f draft=false",
    "/opt/homebrew/bin/gh api -X PUT repos/o/r/pulls/1/merge",
    "env gh api -X PUT repos/o/r/pulls/1/merge",
    "gh api graphql -f query='mutation { mergePullRequest(input:{pullRequestId:\"x\"}) { clientMutationId } }'",
    "gh api graphql -f query='mutation { markPullRequestReadyForReview(input:{pullRequestId:\"x\"}) { clientMutationId } }'",
    # gh aliases can hide pr create
    "gh alias set x 'pr create'",
    "gh alias import aliases.yml",
    "/opt/homebrew/bin/gh alias set x 'pr merge'",
    # a shell string is classified as the command it contains
    'bash -c "gh api -X PUT repos/o/r/pulls/1/merge"',
    'env sh -c "git -c alias.x=push x"',
    'sudo bash -c "gh api repos/o/r/pulls -f title=x"',
    # UNI-3103 review P2s: a glued -c value and a variable command word
    "git -c'alias.x=push' x",
    "git -calias.x=push x",
    "$GIT push",
    "${GIT} push",
    "GIT=git; $GIT push",
    "gh api -X PUT repos/o/r/pulls/1/update-branch",
    # Review of 50f0725d: a read flag anywhere is not proof of a read (git permutes options)
    "git config --global alias.d push --show-origin; git d",
    "git config alias.d push --name-only",
    "git config --file --get alias.h push",
    "git config --show-origin alias.d push",
    "git config --get alias.x && git config --global alias.x push",
    "git -c ALIAS.x=push x",
    "git -cAlias.x=push x",
    "git config --global ALIAS.d push",
    "gh api -X PUT 'repos/o/r/pulls/1/comments/../merge/.'",
    "gh api -X PATCH repos/o/r/pulls/1/comments/../../1 -f state=closed",
    "gh api repos/o/r/pulls/1/comments/../.. -f state=closed",
    "gh api -X PATCH 'repos/o/r/pulls/1#/pulls/1/comments' -f state=closed",
    "gh api -X PATCH 'repos/o/r/pulls/1?x=/pulls/1/comments' -f state=closed",
]

MUST_ALLOW = [
    "git status",
    "git log --oneline -3",
    "command -v git",
    "command -v gh",
    "time git log",
    "time ls",
    "gh api repos/o/r/pulls",
    "gh api repos/o/r/pulls/1",
    "gh api -X GET repos/o/r/pulls -f state=open",
    "gh api repos/o/r/commits",
    "gh pr view 1",
    "gh pr list",
    "sudo -n true",
    "env",
    "nice ls",
    "timeout 5 ls",
    "env FOO=1 ls",
    "/usr/bin/git status",
    "/opt/homebrew/bin/gh pr view 1",
    "xargs echo hi",
    "bash -c 'echo hi'",
    "bash -c 'git status'",
    "sh script.sh",
    "git -c core.pager=cat log",
    "git config user.name",
    "gh alias list",
    "git commit -m \"$(cat <<'EOF'\nfix: thing\nEOF\n)\"",
    "git add -A && git commit -m \"$(cat <<'EOF'\nwe do not push here\nEOF\n)\"",
    "git commit -m 'push later'",
    "env FOO=1 git status",
    # UNI-3103 review P2s: comments and alias READS are not releases
    "gh api -X POST repos/o/r/pulls/1/comments -f body=hi",
    "gh api repos/o/r/pulls/1/comments -f body=hi",
    "gh api -X PATCH repos/o/r/pulls/comments/5 -f body=x",
    "git config --get alias.x",
    "git config --get-regexp '^alias\\.'",
    "git config -l",
    "git config --list --global",
    "git config --show-origin --get alias.x",
    "git config --global --get-all alias.x",
    "gh api -X POST repos/o/r/pulls/1/comments/7/replies -f body=hi",
]


class WrapperShapes(unittest.TestCase):
    def test_hidden_release_shapes_are_refused(self):
        for command in MUST_BLOCK:
            with self.subTest(command=command):
                self.assertEqual(run_hook(command).returncode, 2, "ALLOWED: " + command)

    def test_harmless_lookalikes_are_allowed(self):
        for command in MUST_ALLOW:
            with self.subTest(command=command):
                result = run_hook(command)
                self.assertEqual(result.returncode, 0, command + " -> " + result.stderr)


class PersistedAliases(unittest.TestCase):
    """An alias already in ~/.gitconfig runs whatever it names; the hook must look it up."""

    def test_alias_that_pushes_is_refused_and_a_harmless_one_is_not(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, ".gitconfig").write_text(
                "[alias]\n\tshipit = push\n\tbang = !git push origin HEAD\n"
                "\tprc = !gh pr create\n\tlg = log --oneline\n")
            for command in ("git shipit", "git bang", "git prc", "env git shipit"):
                with self.subTest(command=command):
                    self.assertEqual(run_hook(command, home=home).returncode, 2, "ALLOWED: " + command)
            for command in ("git lg", "git status"):
                with self.subTest(command=command):
                    result = run_hook(command, home=home)
                    self.assertEqual(result.returncode, 0, command + " -> " + result.stderr)


if __name__ == "__main__":
    unittest.main()
