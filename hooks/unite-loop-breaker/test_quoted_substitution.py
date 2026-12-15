"""The loop-breaker denies shell substitution around git/gh, but not text a shell never runs (UNI-3584).

`git commit -m 'fix the `x` helper'` was denied with "Shell substitution around a git/gh command is
rejected by the estate release gate". The estate gate does not reject it: pr_release_gate removes
single-quoted text before it looks for a substitution, because bash runs nothing inside single
quotes. The loop-breaker's check was broader than the gate it predicts, so it refused a routine
commit that the gate lets through.

The fix empties only the message of a `git commit` or `git tag` (-m, -am, --message, --message=),
the same text the storage guard treats as a message, and only when the command holds no double quote
and no backslash and its single quotes balance. A single-quoted span anywhere else is code a child
shell runs (`sh -c '...'`, an alias value) and stays in the text, as in the estate gate. Any other
shape is judged on the whole text as before. The DENY rows are the controls: each must stay denied,
by the substitution reason and not by some other rule.

Every case runs guard.py as a process with HOME, USERPROFILE and CLAUDE_PLUGIN_DATA in a temporary
folder, so no real ledger is read or written. UNITE_GUARD_PY selects another guard.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
from hook_entry import home_env  # noqa: E402

GUARD = Path(os.environ.get("UNITE_GUARD_PY") or HERE / "plugin" / "scripts" / "guard.py")
REASON = "Shell substitution around a git/gh command"
BT = chr(96)   # a backtick, kept out of this file's own command lines

PERMIT = [
    "git commit -m 'fix the " + BT + "x" + BT + " helper'",
    "git commit -m 'use $(cmd) in the docs'",
    "git status",
    "git commit -am 'fix $(x) and " + BT + "y" + BT + "'",
    "git commit --message 'use " + BT + "a" + BT + " here'",
    "git tag -a v1 -m 'release " + BT + "x" + BT + "'",
    "git -C /work/repo commit -m 'a $(b)'",
    "git commit -m 'a $(b)' && git status",
]
DENY = [
    # a substitution glued to the message word (round 3 sweep): the shell runs it, so it is judged whole
    "git commit -m 'x'$(id)",
    "git commit -m $(id)",
    "git commit -m x$(id)",
    "git commit -m ''$(id)",
    "git commit -am 'x'$(id)",
    "git tag -m 'a'$(id) v1",
    "git commit -m 'a'$(id) -m 'b'",
    "git commit -m 'x'" + BT + "id" + BT,
    "git commit -m " + BT + "id" + BT,
    'git commit -m "$(date)"',
    'git commit -m "' + BT + "date" + BT + '"',
    "git log $(git rev-parse HEAD)",
    "gh pr view " + BT + "echo 1" + BT,
    "git commit -m 'x $(date)",                       # unbalanced single quote: judged whole
    "git commit -m 'x' \"$(date)\"",                  # a double quote: judged whole
    "git commit -m \"it's $(date)\"",                 # a single quote inside double quotes
    "git commit -m \"a 'b $(date) c' d\"",            # single quotes inside double quotes run it
    "git commit -m 'ok' && git push $(echo origin)",  # real substitution beside quoted text
    "git commit -m 'ok' && git push " + BT + "echo origin" + BT,
    "git commit -m \\'a\\' $(date)",                  # a backslash: judged whole
    "sh -c 'echo x; git log $(git rev-parse HEAD)'",   # a child shell runs the quoted script
    "bash -c 'echo; git status " + BT + "date" + BT + "'",
    "echo ok; sh -c 'echo x; git status $(date)'",
    "git -c alias.x='!git log $(date)' commit -m 'ok'",  # an alias value is code, not a message
    "git commit -m 'ok' $(date)",                       # unquoted substitution beside a message
    "git log -m 'a $(b)'",                              # -m outside commit and tag is not a message
    "git commit --message='use $(a) here'",             # a form the estate gate refuses whole
    "git commit -m 'a $(b)' -m 'plain'",               # two messages: judged whole, as the gate does
    "git commit -m 'a $(b)' -m 'c " + BT + "d" + BT + "'",  # two messages: judged whole, as the gate does
]
# The estate gate refuses these too: the loop-breaker predicts it and must not be the narrower of the two.
GATE_REFUSES = [
    "sh -c 'echo x; git log $(git rev-parse HEAD)'",
    "bash -c 'echo; git status " + BT + "date" + BT + "'",
    "echo ok; sh -c 'echo x; git status $(date)'",
    "git commit --message='use $(a) here'",
    "git commit -m 'a $(b)' -m 'c " + BT + "d" + BT + "'",
    "git commit -m 'a $(b)' -m 'plain'",
]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.folder = self.home / ".claude" / "plugins" / "data" / "unite-loop-breaker-unite-group"
        self.folder.mkdir(parents=True)

    def pre_bash(self, command):
        env = dict(os.environ, CLAUDE_PLUGIN_DATA=str(self.folder), **home_env(self.home))
        done = subprocess.run(
            [sys.executable, "-B", str(GUARD), "pre-bash"], env=env, capture_output=True, text=True,
            encoding="utf-8", timeout=60,
            input=json.dumps({"session_id": "s", "cwd": "/work/repo", "tool_name": "Bash",
                              "tool_input": {"command": command}}))
        # a crashed hook prints nothing, which would read as "not denied": it must fail the case
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_text_a_shell_never_runs_is_not_denied(self):
        for command in PERMIT:
            with self.subTest(command=command):
                self.assertNotIn('"deny"', self.pre_bash(command))

    def test_every_permitted_command_is_one_the_estate_gate_also_lets_through(self):
        """The loop-breaker predicts the estate gate; it must never be the wider of the two."""
        sys.path.insert(0, str(HERE.parents[1] / "skills" / "pr-release-gate" / "scripts"))
        import pr_release_gate
        for command in PERMIT:
            with self.subTest(command=command):
                self.assertFalse(pr_release_gate.substitution_near_git(command))

    def test_every_command_the_estate_gate_refuses_is_denied_here_too(self):
        sys.path.insert(0, str(HERE.parents[1] / "skills" / "pr-release-gate" / "scripts"))
        import pr_release_gate
        for command in GATE_REFUSES:
            with self.subTest(command=command):
                self.assertTrue(pr_release_gate.substitution_near_git(command))
                self.assertIn('"deny"', self.pre_bash(command))

    def test_a_substitution_that_runs_is_still_denied_for_the_substitution(self):
        for command in DENY:
            with self.subTest(command=command):
                out = self.pre_bash(command)
                self.assertIn('"deny"', out)
                self.assertIn(REASON, out)


if __name__ == "__main__":
    unittest.main()
