"""One rule decides whether a settings.json hook entry is installed (grill 18, 08/11/2026).

Review rounds 4, 5, 7 and 8 each found an installer that took a hook entry for the installed gate
when it was not one: a lookalike file name, an echo naming the file, then the exact command with
"async": true (an async hook cannot block) or "type": "prompt". Round 7 fixed one installer and
round 8 found the same rule copied in the other. So the rule lives once, in hooks/lib/hook_entry.py,
and this file runs the same cases against every installer that uses it.

The search test finds hook installers by reading the repo, not from a fixed list. An installer
that registers a PreToolUse hook must call the shared rule, or be named in NOT_YET with a reason.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parent
REPO = LIB.parents[1]

# Installers outside the grill 18 change. They keep their own rule until they are moved over;
# each name must still exist, so this list cannot go stale without a test failing.
NOT_YET = {
    "hooks/phone/install/install-phone-gate.py": "phone gate installer, outside grill 18",
    "skills/standards-guard/install/install-standards-egress-gate.py":
        "standards egress installer, outside grill 18",
}
# plugins/ holds other repositories (marketplace clones, plugin caches); their installers are
# not this library's and are reviewed where they live.
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".tmp-enforce", "plugins"}


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def lookalikes(command: str) -> dict[str, dict]:
    """Hook entries that carry the installer's command but are not the entry it writes."""
    return {
        "async": {"type": "command", "command": command, "async": True},
        "prompt type": {"type": "prompt", "command": command},
        "unknown extra key": {"type": "command", "command": command, "asyncRewake": True},
        "command in a list": {"type": "command", "command": [command]},
    }


class Installer:
    """One installer, driven against a settings.json in a temporary folder."""

    def __init__(self, label, module, settings, matchers, command, run):
        self.label, self.module, self.settings = label, module, settings
        self.matchers, self.command, self._run = matchers, command, run

    def install(self, data: dict) -> dict:
        self.settings.write_text(json.dumps(data), encoding="utf-8")
        self._run()
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def exact_matchers(self, data: dict) -> list[str]:
        written = {"type": "command", "command": self.command}
        return sorted(item.get("matcher") for item in data["hooks"]["PreToolUse"]
                      if written in item.get("hooks", []))


def release_installer(tmp: Path) -> Installer:
    m = load("install_pr_release_gate_entry",
             REPO / "skills" / "pr-release-gate" / "scripts" / "install_pr_release_gate.py")
    m.SETTINGS = tmp / "settings.json"
    m.GATE = Path("/opt/pr-release-gate-test/pr_release_gate.py")
    return Installer("pr-release-gate", m, m.SETTINGS, m.SHELL_MATCHERS, m.hook_command(),
                     m.install_claude_hook)


def supabase_installer(tmp: Path) -> Installer:
    m = load("install_supabase_write_gate_entry",
             REPO / "skills" / "supabase-write-gate" / "scripts" / "install_supabase_write_gate.py")
    m.SETTINGS = tmp / "settings.json"
    m.HOOK = tmp / "supabase_write_gate.py"
    m.HOOK.write_text("# stand-in\n", encoding="utf-8")

    def run():
        assert m.main() == 0

    return Installer("supabase-write-gate", m, m.SETTINGS, m.MATCHERS, m.hook_command(), run)


class EveryInstallerCountsOnlyItsOwnEntry(unittest.TestCase):
    def installers(self):
        for make in (release_installer, supabase_installer):
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            yield make(Path(tmp.name))

    def test_lookalike_entries_do_not_count_as_installed(self):
        for inst in self.installers():
            for label, shape in lookalikes(inst.command).items():
                with self.subTest(installer=inst.label, shape=label):
                    data = {"hooks": {"PreToolUse": [{"matcher": m, "hooks": [shape]}
                                                     for m in inst.matchers]}}
                    got = inst.install(data)
                    self.assertEqual(inst.exact_matchers(got), sorted(inst.matchers))

    def test_the_exact_entry_counts_and_gets_no_twin(self):
        for inst in self.installers():
            with self.subTest(installer=inst.label):
                data = {"hooks": {"PreToolUse": [
                    {"matcher": m, "hooks": [{"type": "command", "command": inst.command}]}
                    for m in inst.matchers]}}
                self.assertEqual(inst.install(json.loads(json.dumps(data))), data)

    def test_a_second_run_changes_nothing(self):
        for inst in self.installers():
            with self.subTest(installer=inst.label):
                once = inst.install({})
                self.assertEqual(inst.exact_matchers(once), sorted(inst.matchers))
                self.assertEqual(inst.install(once), once)

    def test_the_entry_under_another_matcher_does_not_count(self):
        for inst in self.installers():
            with self.subTest(installer=inst.label):
                data = {"hooks": {"PreToolUse": [
                    {"matcher": "Read", "hooks": [{"type": "command", "command": inst.command}]}]}}
                got = [m for m in inst.exact_matchers(inst.install(data)) if m != "Read"]
                self.assertEqual(got, sorted(inst.matchers))


class EveryHookInstallerUsesTheSharedRule(unittest.TestCase):
    @staticmethod
    def hook_installers() -> list[str]:
        found = []
        for path in REPO.rglob("install*.py"):
            rel = path.relative_to(REPO)
            if SKIP_DIRS & set(rel.parts) or "tests" in rel.parts:
                continue
            if "PreToolUse" in path.read_text(encoding="utf-8", errors="replace"):
                found.append(rel.as_posix())
        return sorted(found)

    def test_the_search_finds_the_two_installers_this_change_moved(self):
        found = self.hook_installers()
        for rel in ("skills/pr-release-gate/scripts/install_pr_release_gate.py",
                    "skills/supabase-write-gate/scripts/install_supabase_write_gate.py"):
            self.assertIn(rel, found)

    def test_every_hook_installer_calls_hook_entry(self):
        for rel in self.hook_installers():
            if rel in NOT_YET:
                continue
            with self.subTest(rel):
                text = (REPO / rel).read_text(encoding="utf-8")
                self.assertIn("from hook_entry import", text)

    def test_not_yet_names_only_installers_that_exist_and_still_need_moving(self):
        found = self.hook_installers()
        for rel in NOT_YET:
            with self.subTest(rel):
                self.assertIn(rel, found)
                self.assertNotIn("from hook_entry import",
                                 (REPO / rel).read_text(encoding="utf-8"))


class TheRuleItself(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(LIB))
        self.addCleanup(sys.path.remove, str(LIB))
        import hook_entry
        self.rule = hook_entry

    def test_installed_needs_the_exact_shape_under_the_exact_matcher(self):
        same = lambda c: c == "gate"  # noqa: E731
        good = {"matcher": "Bash", "hooks": [{"type": "command", "command": "gate"}]}
        self.assertTrue(self.rule.installed([good], "Bash", same))
        self.assertFalse(self.rule.installed([good], "PowerShell", same))
        for label, shape in lookalikes("gate").items():
            with self.subTest(label):
                self.assertFalse(self.rule.installed([{"matcher": "Bash", "hooks": [shape]}],
                                                     "Bash", same))
        for label, item in {"extra item key": {**good, "if": "x"},
                            "hooks not a list": {"matcher": "Bash", "hooks": "gate"},
                            "item not a dict": ["Bash"]}.items():
            with self.subTest(label):
                self.assertFalse(self.rule.installed([item], "Bash", same))

    def test_ensure_adds_only_missing_matchers(self):
        pre = [{"matcher": "Bash", "hooks": [{"type": "command", "command": "gate"}]}]
        self.assertEqual(self.rule.ensure(pre, ("Bash", "PowerShell"), "gate"), ["PowerShell"])
        self.assertEqual(self.rule.ensure(pre, ("Bash", "PowerShell"), "gate"), [])
        self.assertEqual([i["matcher"] for i in pre], ["Bash", "PowerShell"])


if __name__ == "__main__":
    unittest.main()
