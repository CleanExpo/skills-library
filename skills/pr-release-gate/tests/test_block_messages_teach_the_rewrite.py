"""A refusal of a harmless spelling must say what to type instead (founder-approved 06/12/2026).

14 days of transcripts: 659 refusals for `$(...)` near git/gh and 200 for multi-line git
commands. The agents were told no, never how. These three messages now carry one sentence with
the accepted rewrite. Decisions are untouched: the same commands are still refused.
"""
from __future__ import annotations

import importlib.util
import io
import json
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pr_release_gate_hint", ROOT / "scripts" / "pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(gate)

HINT = "one git command per call, on one line, with the literal value"

MULTILINE = "git push origin feature/x\ngit status"
SUBSTITUTION_NEAR_GIT = 'git log --format=%H -n 1 "$(date)"'
HIDDEN_RELEASE = "echo $(git push origin feature/x)"


def refusal(command: str) -> tuple[int, str]:
    payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                          "tool_input": {"command": command}})
    with mock.patch("sys.stdin", io.StringIO(payload)), mock.patch("sys.stderr", new=io.StringIO()) as err:
        code = gate._hook()
    return code, err.getvalue()


class BlockMessagesTeach(unittest.TestCase):
    def check(self, command: str, fragment: str):
        code, text = refusal(command)
        self.assertEqual(code, 2, text)
        self.assertIn(fragment, text)
        self.assertIn(HINT, text.lower())

    def test_multiline_message_has_the_rewrite(self):
        self.check(MULTILINE, "multiline Git/PR commands are forbidden")

    def test_substitution_near_git_message_has_the_rewrite(self):
        self.check(SUBSTITUTION_NEAR_GIT, "shell substitution around Git/PR commands is forbidden")

    def test_hidden_release_message_has_the_rewrite(self):
        self.check(HIDDEN_RELEASE, "a shell substitution hides a release")


if __name__ == "__main__":
    unittest.main()
