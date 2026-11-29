"""One rule decides whether a settings.json hook entry is installed (grill 18, 08/11/2026).

Review rounds 4, 5, 7 and 8 each found an installer that took a hook entry for the installed gate
when it was not one: a lookalike file name, an echo naming the file, then the exact command with
"async": true (an async hook cannot block) or "type": "prompt". Round 7 fixed one installer and
round 8 found the same rule copied in the other. So the rule lives once, in hooks/lib/hook_entry.py,
and this file runs the same cases against every installer that uses it.

UNI-3522 is the other half: an installer that did not recognise its own gate added a second entry,
and two release gates ran at once. Both halves are held here, against the same cases.

The search test finds hook installers by reading the repo, not from a fixed list. An installer
that registers a PreToolUse hook must call the shared rule, or be named in NOT_YET with a reason.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
import venv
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
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".tmp-enforce"}


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def second_interpreter(tmp: Path) -> str:
    """Another path to a Python that really runs, as a second python3 on the machine would be."""
    tmp = tmp.resolve()
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(tmp / "other")
    return str(tmp / "other" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))


def tail_of(command: str) -> str:
    """The installer's command from the script on, quotes included."""
    return command[command.rindex(' "') + 1:]


def lookalikes(command: str) -> dict[str, dict]:
    """Hook entries that carry the installer's command but do not guard as its entry does."""
    base = {"type": "command", "command": command}
    return {
        "async": {**base, "async": True},
        "prompt type": {**base, "type": "prompt"},
        "unknown extra key": {**base, "asyncRewake": True},
        "command in a list": {**base, "command": [command]},
        "once": {**base, "once": True},
        "condition": {**base, "if": "Bash(ls *)"},
        "exec form": {**base, "args": []},
        "powershell shell": {**base, "shell": "powershell"},
        "goes ahead on failure": {**base, "onFailure": "continue"},
        "shorter than the default timeout": {**base, "timeout": 599},
        "timeout is text": {**base, "timeout": "3600"},
        "timeout is a boolean": {**base, "timeout": True},
        "timeout is infinite": {**base, "timeout": float("inf")},
        "status message is not text": {**base, "statusMessage": 1},
    }


def broken_commands(command: str) -> dict[str, str]:
    """Commands that name the gate but would not run it, or would not run it the same way."""
    tail, python = tail_of(command), sys.executable
    not_python = "C:/Windows/System32/where.exe" if os.name == "nt" else "/bin/sh"
    return {
        "echo": f"echo {tail}",
        "interpreter that is not there": f'"/no/such/python3" {tail}',
        "program that is not Python": f'"{not_python}" {tail}',
        "interpreter found by PATH": f"python3 {tail}",
        "failure swallowed": f'"{python}" {tail} || true',
        "never reached": f'true || "{python}" {tail}',
        "put in the background": f'"{python}" {tail} &',
        "extra argument": f'"{python}" {tail} --dry-run',
        "interpreter given code instead": f'"{python}" -c pass {tail}',
        "wrapper with a time limit": f'timeout 1 "{python}" {tail}',
        "other script, same file name": f'"{python}" ' + tail.replace('"', '"/elsewhere', 1),
        "unbalanced quote": f'"{python}" {tail}"',
        "split over two lines": f'"{python}"\n{tail}',
        "our own command, split over two lines": command[:-len(tail)].rstrip() + "\n" + tail,
        "split by a carriage return": f'"{python}" \r{tail}',
        "substitution in the interpreter": f'"$(echo {python})" {tail}',
    }


class Installer:
    """One installer, driven against a settings.json in a temporary folder."""

    def __init__(self, label, module, settings, matchers, command, run):
        self.label, self.module, self.settings = label, module, settings
        self.matchers, self.command, self.run = matchers, command, run

    def install(self, data: dict) -> dict:
        self.settings.write_text(json.dumps(data), encoding="utf-8")
        self.run()
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def exact_matchers(self, data: dict) -> list[str]:
        written = {"type": "command", "command": self.command}
        return sorted(item.get("matcher") for item in data["hooks"]["PreToolUse"]
                      if written in item.get("hooks", []))

    def entries(self, data: dict) -> dict[str, list]:
        """Every hook that names this gate, under each matcher the installer owns."""
        return {m: [h for i in data["hooks"]["PreToolUse"] if i["matcher"] == m
                    for h in i["hooks"] if self.label + ".py" in json.dumps(h)]
                for m in self.matchers}

    def start(self, *hooks: dict) -> dict:
        """Settings that hold these hooks, each as its own item, under every matcher."""
        return {"hooks": {"PreToolUse": [{"matcher": m, "hooks": [dict(h)]}
                                         for h in hooks for m in self.matchers]}}


def release_installer(tmp: Path) -> Installer:
    m = load("install_pr_release_gate_entry",
             REPO / "skills" / "pr-release-gate" / "scripts" / "install_pr_release_gate.py")
    m.SETTINGS = tmp / "settings.json"
    m.GATE = Path("/opt/pr-release-gate-test/pr_release_gate.py")
    return Installer("pr_release_gate", m, m.SETTINGS, m.SHELL_MATCHERS, m.hook_command(),
                     m.install_claude_hook)


def supabase_installer(tmp: Path) -> Installer:
    m = load("install_supabase_write_gate_entry",
             REPO / "skills" / "supabase-write-gate" / "scripts" / "install_supabase_write_gate.py")
    m.SETTINGS = tmp / "settings.json"
    m.HOOK = tmp / "supabase_write_gate.py"
    m.HOOK.write_text("# stand-in\n", encoding="utf-8")

    def run():
        assert m.main() == 0

    return Installer("supabase_write_gate", m, m.SETTINGS, m.MATCHERS, m.hook_command(), run)


class EveryInstaller(unittest.TestCase):
    def installers(self):
        for make in (release_installer, supabase_installer):
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            yield make(Path(tmp.name))


class EveryInstallerCountsOnlyItsOwnEntry(EveryInstaller):
    def test_lookalike_entries_do_not_count_as_installed(self):
        for inst in self.installers():
            for label, shape in lookalikes(inst.command).items():
                with self.subTest(installer=inst.label, shape=label):
                    got = inst.install(inst.start(shape))
                    self.assertEqual(inst.exact_matchers(got), sorted(inst.matchers))

    def test_the_exact_entry_counts_and_gets_no_twin(self):
        for inst in self.installers():
            with self.subTest(installer=inst.label):
                data = inst.start({"type": "command", "command": inst.command})
                self.assertEqual(inst.install(data), data)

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

    def test_a_command_that_would_not_run_the_gate_does_not_count_and_is_left_alone(self):
        for inst in self.installers():
            for label, command in broken_commands(inst.command).items():
                with self.subTest(installer=inst.label, command=label):
                    data = inst.start({"type": "command", "command": command})
                    got = inst.install(data)
                    self.assertEqual(inst.exact_matchers(got), sorted(inst.matchers))
                    self.assertEqual(got["hooks"]["PreToolUse"][:len(inst.matchers)],
                                     data["hooks"]["PreToolUse"])


class OneSoundEntryPerMatcher(EveryInstaller):
    """UNI-3522: one entry per matcher, whoever wrote it. Matching hooks run in parallel, so two
    entries for the release gate ran two test runs at once, they collided, and a good push failed."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.other = second_interpreter(Path(tmp.name))

    def under_other(self, inst, **extra) -> dict:
        return {"type": "command", "command": f'"{self.other}" {tail_of(inst.command)}', **extra}

    def test_two_interpreters_leave_one_entry(self):
        for inst in self.installers():
            with self.subTest(inst.label):
                first = self.under_other(inst)
                got = inst.install(inst.start(first))
                self.assertEqual(inst.entries(got), {m: [first] for m in inst.matchers})

    def test_timeout_and_block_entry_is_kept_not_twinned(self):
        for inst in self.installers():
            with self.subTest(inst.label):
                mine = {"type": "command", "command": inst.command, "timeout": 3600,
                        "onFailure": "block", "statusMessage": "checking"}
                got = inst.install(inst.start(mine))
                self.assertEqual(inst.entries(got), {m: [mine] for m in inst.matchers})

    @unittest.skipUnless(os.name == "nt", "a backslash is an ordinary character in a POSIX path")
    def test_the_other_slash_in_the_script_path_is_the_same_script(self):
        for inst in self.installers():
            with self.subTest(inst.label):
                mine = {"type": "command", "command": inst.command.replace("\\", "/")}
                got = inst.install(inst.start(mine))
                self.assertEqual(inst.entries(got), {m: [mine] for m in inst.matchers})

    def test_a_twin_already_there_is_removed(self):
        for inst in self.installers():
            strong = self.under_other(inst, timeout=3600, onFailure="block")
            weak = {"type": "command", "command": inst.command}
            for order in ((strong, weak), (weak, strong)):
                with self.subTest(inst.label, first=order[0]):
                    got = inst.install(inst.start(*order))
                    self.assertEqual(inst.entries(got), {m: [strong] for m in inst.matchers})
                    # No settings item is left behind with nothing in it.
                    self.assertNotIn([], [i["hooks"] for i in got["hooks"]["PreToolUse"]])
                    self.assertEqual(inst.install(got), got)

    def test_the_survivor_is_as_strong_as_every_entry_removed(self):
        for inst in self.installers():
            with self.subTest(inst.label):
                waits = {"type": "command", "command": inst.command, "timeout": 3600}
                got = inst.install(inst.start(waits, self.under_other(inst, onFailure="block")))
                want = self.under_other(inst, onFailure="block", timeout=3600)
                self.assertEqual(inst.entries(got), {m: [want] for m in inst.matchers})

    def test_a_lookalike_never_takes_a_sound_entry_with_it(self):
        for inst in self.installers():
            for label, shape in lookalikes(inst.command).items():
                for order in (0, 1):
                    with self.subTest(installer=inst.label, shape=label, order=order):
                        good = {"type": "command", "command": inst.command}
                        data = inst.start(*((shape, good) if order else (good, shape)))
                        self.assertEqual(json.dumps(inst.install(data)), json.dumps(data))

    def test_everything_else_in_the_file_is_untouched(self):
        for inst in self.installers():
            with self.subTest(inst.label):
                twin, other = self.under_other(inst), {"type": "command", "command": "echo other"}
                data = inst.start({"type": "command", "command": inst.command})
                data["model"] = "kept"
                data["hooks"]["PreToolUse"] += [
                    {"matcher": inst.matchers[0], "hooks": [other, twin]},
                    {"matcher": "Read", "hooks": [twin]},
                    {"matcher": inst.matchers[0], "hooks": [twin], "note": "not the shape we write"},
                    {"matcher": inst.matchers[0], "hooks": []},
                    "not an item"]
                want = json.loads(json.dumps(data))
                want["hooks"]["PreToolUse"][len(inst.matchers)]["hooks"] = [other]
                self.assertEqual(inst.install(data), want)

    def test_a_change_is_backed_up_and_no_change_writes_nothing(self):
        for inst in self.installers():
            with self.subTest(inst.label):
                before = '{"hooks": {"PreToolUse": []}}'
                inst.settings.write_text(before, encoding="utf-8")
                inst.run()
                backups = list(inst.settings.parent.glob("settings.json.bak*"))
                self.assertEqual([b.read_text(encoding="utf-8") for b in backups], [before])
                compact = json.dumps(json.loads(inst.settings.read_text(encoding="utf-8")))
                inst.settings.write_text(compact, encoding="utf-8")
                inst.run()
                self.assertEqual(inst.settings.read_text(encoding="utf-8"), compact)
                self.assertEqual(list(inst.settings.parent.glob("settings.json.bak*")), backups)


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
        self.command = f'"{sys.executable}" "/opt/gate.py" hook'
        self.good = {"matcher": "Bash", "hooks": [{"type": "command", "command": self.command}]}

    def test_only_the_exact_matcher_and_item_shape_count(self):
        self.assertEqual(self.rule.ensure([self.good], ("Bash",), self.command).added, [])
        for label, item in {"other matcher": {**self.good, "matcher": "PowerShell"},
                            "extra item key": {**self.good, "if": "x"},
                            "hooks not a list": {"matcher": "Bash", "hooks": self.command},
                            "item not a dict": ["Bash"]}.items():
            with self.subTest(label):
                self.assertEqual(self.rule.ensure([item], ("Bash",), self.command).added, ["Bash"])

    def test_ensure_adds_only_missing_matchers(self):
        pre = [self.good]
        self.assertEqual(self.rule.ensure(pre, ("Bash", "PowerShell"), self.command).added,
                         ["PowerShell"])
        self.assertEqual(self.rule.ensure(pre, ("Bash", "PowerShell"), self.command).added, [])
        self.assertEqual([i["matcher"] for i in pre], ["Bash", "PowerShell"])

    def test_an_entry_it_cannot_place_is_reported_not_hidden(self):
        hook = self.good["hooks"][0]
        pre = [{"matcher": "*", "hooks": [hook]},
               {"matcher": "Bash", "hooks": [{**hook, "async": True}]}]
        self.assertEqual(self.rule.ensure(pre, ("Bash",), self.command).unplaced, ["*", "Bash"])
        self.assertEqual(self.rule.ensure([], ("Bash",), self.command).unplaced, [])


if __name__ == "__main__":
    unittest.main()
