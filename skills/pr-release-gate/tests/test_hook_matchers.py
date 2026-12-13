"""The release-gate hook is registered once, for every tool that can act (grill 18, UNI-3634).

settings.json is gitignored, so install_claude_hook() is how a machine gets the hook. It
registered the Bash matcher only, and a command refused under Bash then ran through the
PowerShell tool with no hook at all. Runs on every platform (no POSIX-only quoting).
"""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_installer():
    spec = importlib.util.spec_from_file_location(
        "install_pr_release_gate_matchers", ROOT / "scripts" / "install_pr_release_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HookMatchers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.installer = load_installer()
        self.installer.SETTINGS = Path(self.tmp.name) / "settings.json"
        self.installer.PROBE = lambda command: True     # a gate that serves every tool

    def tearDown(self):
        self.tmp.cleanup()

    def gate_matchers(self) -> list[str]:
        pre = json.loads(self.installer.SETTINGS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        return [item["matcher"] for item in pre
                if any("pr_release_gate.py" in h.get("command", "") for h in item.get("hooks", []))]

    def test_fresh_install_registers_the_one_matcher(self):
        self.installer.install_claude_hook()
        self.assertEqual(sorted(self.gate_matchers()), [self.installer.MATCHER])

    def test_reinstall_replaces_the_old_matchers_and_never_twins(self):
        self.installer.SETTINGS.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command",
                                           "command": self.installer.hook_command()}]}]}}),
            encoding="utf-8")
        self.installer.install_claude_hook()
        self.installer.install_claude_hook()
        self.assertEqual(sorted(self.gate_matchers()), [self.installer.MATCHER])


# Stand-in gates, run for real by the installer's probe. OLD_GATE acts like the gate installed on
# PHILL_DESKTOP on 04/12/2026: it refuses any call without a shell command.
OLD_GATE = """import json, sys
payload = json.load(sys.stdin)
if not (payload.get("tool_input") or {}).get("command"):
    sys.stderr.write("PR release gate BLOCKED: missing hook command\\n")
    sys.exit(2)
"""
NEW_GATE = "import json, sys\njson.load(sys.stdin)\n"
# A hook may refuse with exit 0 and a JSON decision on stdout (review of UNI-3774, P1).
JSON_DENY_GATE = """import json, sys
json.load(sys.stdin)
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
      "permissionDecision": "deny", "permissionDecisionReason": "no command"}}))
"""
# Cannot answer: a crash (exit 1) and output that is not a hook answer.
CRASHING_GATE = "raise RuntimeError('broken install')\n"
NOISY_GATE = "import json, sys\njson.load(sys.stdin)\nprint('debug: hello')\n"
JSON_ALLOW_GATE = """import json, sys
json.load(sys.stdin)
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
      "permissionDecision": "allow"}}))
"""


class MatcherFitsTheInstalledGate(unittest.TestCase):
    """The every-tool matcher is registered only in front of a gate that passes a call with no
    shell command. On 04/12/2026 it was registered in front of an OLD_GATE and every MCP tool,
    Agent and SendMessage call was refused."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.installer = load_installer()
        self.installer.SETTINGS = Path(self.tmp.name) / "settings.json"
        self.installer.GATE = Path(self.tmp.name) / "pr_release_gate.py"

    def tearDown(self):
        self.tmp.cleanup()

    def matchers(self) -> list[str]:
        pre = json.loads(self.installer.SETTINGS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        return sorted(item["matcher"] for item in pre
                      if any("pr_release_gate.py" in h.get("command", "")
                             for h in item.get("hooks", [])))

    def install(self, gate: str, settings: dict | None = None) -> list[str]:
        self.installer.GATE.write_text(gate, encoding="utf-8")
        if settings is not None:
            self.installer.SETTINGS.write_text(json.dumps(settings), encoding="utf-8")
        self.installer.install_claude_hook()
        return self.matchers()

    def test_old_gate_gets_the_shells_only(self):
        self.assertEqual(self.install(OLD_GATE), ["Bash|PowerShell"])

    def test_old_gate_loses_a_wide_entry_left_by_an_earlier_run(self):
        wide = {"hooks": {"PreToolUse": [{"matcher": self.installer.MATCHER, "hooks": [
            {"type": "command", "command": self.installer.hook_command()}]}]}}
        self.assertEqual(self.install(OLD_GATE, wide), ["Bash|PowerShell"])

    def test_gate_that_serves_every_tool_gets_the_wide_matcher(self):
        self.assertEqual(self.install(NEW_GATE), [self.installer.MATCHER])

    def test_updating_the_gate_moves_the_shell_entry_to_the_wide_matcher(self):
        # Review of UNI-3774, P1: narrow then wide left Bash|PowerShell AND the wide matcher, so
        # the gate ran twice on every shell call (UNI-3522).
        self.assertEqual(self.install(OLD_GATE), ["Bash|PowerShell"])
        self.assertEqual(self.install(NEW_GATE), [self.installer.MATCHER])

    def test_a_json_deny_with_exit_zero_is_a_refusal(self):
        self.assertEqual(self.install(JSON_DENY_GATE), ["Bash|PowerShell"])

    def test_a_json_allow_is_a_pass(self):
        self.assertEqual(self.install(JSON_ALLOW_GATE), [self.installer.MATCHER])

    def test_a_gate_that_cannot_answer_changes_nothing(self):
        # Review of UNI-3774 round 2, P1: a probe that timed out was taken for a refusal, and a
        # working every-tool gate was moved back to the shells, leaving MCP merges unguarded.
        self.assertEqual(self.install(NEW_GATE), [self.installer.MATCHER])
        before = self.installer.SETTINGS.read_bytes()
        for broken in (CRASHING_GATE, NOISY_GATE):
            with self.subTest(broken=broken[:30]):
                with self.assertRaises(SystemExit):
                    self.install(broken)
                self.assertEqual(self.installer.SETTINGS.read_bytes(), before)

    def test_missing_gate_changes_nothing(self):
        self.installer.SETTINGS.write_text('{"hooks": {}}', encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.installer.install_claude_hook()
        self.assertEqual(self.installer.SETTINGS.read_text(encoding="utf-8"), '{"hooks": {}}')


class InstallerHomeIsHome(unittest.TestCase):
    """A test that moves the home must never reach the real settings.json. Path.home() ignores HOME
    on Windows, and on 04/12/2026 test_pr_release_gate.py wrote the real file four times. The rule
    is hook_entry.home(); hooks/lib/test_installer_home.py holds the Windows half (UNI-3643)."""

    def test_settings_follow_home_on_every_os(self):
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as raw, \
                mock.patch.dict(os.environ, {"HOME": raw, "USERPROFILE": raw}):
            installer = load_installer()
        self.assertEqual(installer.SETTINGS, Path(raw) / ".claude" / "settings.json")


if __name__ == "__main__":
    unittest.main()
