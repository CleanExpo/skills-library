"""The release-gate hook is registered for every shell tool, once each (grill 18, 07/11/2026).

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

    def tearDown(self):
        self.tmp.cleanup()

    def gate_matchers(self) -> list[str]:
        pre = json.loads(self.installer.SETTINGS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        return [item["matcher"] for item in pre
                if any("pr_release_gate.py" in h.get("command", "") for h in item.get("hooks", []))]

    def test_fresh_install_registers_bash_and_powershell(self):
        self.installer.install_claude_hook()
        self.assertEqual(sorted(self.gate_matchers()), ["Bash", "PowerShell"])

    def test_reinstall_adds_powershell_once_and_never_twins_bash(self):
        self.installer.SETTINGS.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command",
                                           "command": self.installer.hook_command()}]}]}}),
            encoding="utf-8")
        self.installer.install_claude_hook()
        self.installer.install_claude_hook()
        self.assertEqual(sorted(self.gate_matchers()), ["Bash", "PowerShell"])


if __name__ == "__main__":
    unittest.main()
