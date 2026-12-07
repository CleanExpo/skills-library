"""The one golden-normalising helper, and the two gates' test support loading side by side.

Two reviews of the block-event tests found the same two kinds: a golden that held one machine's
temp-folder spelling (`<TMP>\\repox` against `<TMP>/repox` on macOS), and two test-support modules
with the same name that shadowed each other when both gates' tests ran in one process.
"""
from __future__ import annotations

import ast
import importlib
import json
import re
import shlex
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILLS = HERE.parents[1]
sys.path.insert(0, str(HERE.parent / "scripts"))
import block_event_golden as golden  # noqa: E402


class Neutral(unittest.TestCase):
    def test_every_spelling_of_the_temp_root_and_separator_becomes_one_text(self):
        windows = r"names two folders: C:\\Users\\a\\Temp\\tmpab12\\repox and C:\\Users\\a\\Temp\\tmpab12\\repoy"
        mac = "names two folders: /private/var/f/tmpab12/repox and /private/var/f/tmpab12/repoy"
        a = golden.neutral(windows, (r"C:\\Users\\a\\Temp\\tmpab12",))
        b = golden.neutral(mac, ("/private/var/f/tmpab12",))
        self.assertEqual(a, b)
        self.assertEqual(a, "names two folders: <TMP>/repox and <TMP>/repoy")

    def test_text_that_is_not_a_temp_path_is_untouched(self):
        text = "a\\\\b is not a path here; C:\\\\x either; <T> stays"
        self.assertEqual(golden.neutral(text, ("/nowhere",)), text)

    def test_a_different_message_is_still_different(self):
        self.assertNotEqual(golden.neutral("BLOCKED: one <TMP>\\\\a"), golden.neutral("BLOCKED: two <TMP>/a"))

    def test_the_realpath_of_a_root_is_also_recognised(self):
        with golden.tempdir() as root:
            real = str(Path(root).resolve())
            self.assertEqual(golden.neutral(f"in {real}/x", (root,)), "in <TMP>/x")

    def test_load_golden_neutralises_stored_text(self):
        with golden.tempdir() as tmp:
            path = Path(tmp) / "g.json"
            path.write_text(json.dumps({"c": {"code": 2, "stderr": "x <TMP>\\\\repox"}}), encoding="utf-8")
            self.assertEqual(golden.load_golden(path)["c"]["stderr"], "x <TMP>/repox")


class SupportModules(unittest.TestCase):
    def test_both_gates_support_modules_load_together_without_shadowing(self):
        for gate, name in (("pr-release-gate", "pr_gate_block_event_cases"),
                           ("supabase-write-gate", "supabase_gate_block_event_cases")):
            sys.path.insert(0, str(SKILLS / gate / "tests"))
        pr = importlib.import_module("pr_gate_block_event_cases")
        sb = importlib.import_module("supabase_gate_block_event_cases")
        self.assertNotEqual(pr.__file__, sb.__file__)
        self.assertTrue({"two-folders", "wsl-bad-flag"} <= {c[0] for c in pr.CASES})
        self.assertTrue({"untokenisable", "pg-restore"} <= {c[0] for c in sb.CASES})
        self.assertTrue(hasattr(sb, "HOST") and not hasattr(pr, "HOST"))


# -- K3: a command built from an unquoted path (UNI-3814, found twice on the Mac Mini) -------------
REPO = SKILLS.parent
TEMP_MAKERS = {"TemporaryDirectory", "mkdtemp", "mkstemp", "NamedTemporaryFile", "TemporaryFile"}
COMMAND_START = re.compile(r"^\s*(bash|sh|zsh|python3?|py|git|psql|pg_\w+|node|cat|powershell|pwsh|cmd)\s")


def block_event_test_files() -> list[Path]:
    """Every test or cases file that exercises block events, found by search, not by a fixed list."""
    found = []
    for path in sorted(REPO.rglob("*.py")):
        if not (path.name.startswith("test_") or path.name.endswith("_cases.py")):
            continue
        if any(part in {".git", "node_modules", "__pycache__"} for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "block_event" in path.name or "block_event_golden" in text:
            found.append(path)
    return found


def k3_violations(source: str) -> list[str]:
    """Temp folders not made by golden.tempdir(), and command lines typed as f-strings."""
    out = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            if name in TEMP_MAKERS:
                out.append(f"line {node.lineno}: {name}() (use golden.tempdir())")
        if isinstance(node, ast.JoinedStr) and any(isinstance(v, ast.FormattedValue) for v in node.values):
            head = node.values[0]
            if isinstance(head, ast.Constant) and isinstance(head.value, str) and COMMAND_START.match(head.value):
                out.append(f"line {node.lineno}: command typed as an f-string (use golden.command())")
    return out


class QuotedPathsEverywhere(unittest.TestCase):
    def test_the_helper_makes_a_spaced_folder_and_a_command_that_survives_it(self):
        with golden.tempdir() as root:
            self.assertIn(" ", Path(root).name)
            line = golden.command("bash", Path(root, "w.sh").as_posix())
            self.assertEqual(shlex.split(line), ["bash", Path(root, "w.sh").as_posix()])

    def test_the_check_finds_both_shapes_and_passes_the_right_ones(self):
        bad = ("import tempfile\nt = tempfile.TemporaryDirectory()\nd = tempfile.mkdtemp()\n"
               "c = f\"bash {t.name}/w.sh\"\ng = f'git -C {d} push'\n")
        good = ("t = golden.tempdir()\nc = golden.command('bash', t.name)\n"
                "msg = f'case {c} failed'\n")
        self.assertEqual(len(k3_violations(bad)), 4, k3_violations(bad))
        self.assertEqual(k3_violations(good), [])

    def test_no_block_event_test_makes_its_own_folder_or_types_a_command(self):
        files = block_event_test_files()
        names = {p.name for p in files}
        # floor: the files of UNI-3814 must be in what the search found
        self.assertTrue({"test_hook_block_events.py", "test_block_log_summary.py", "test_block_event_golden.py",
                         "pr_gate_block_event_cases.py", "supabase_gate_block_event_cases.py"} <= names, names)
        self.assertGreaterEqual(sum(p.name == "test_block_events.py" for p in files), 2)
        problems = {str(p.relative_to(REPO)): k3_violations(p.read_text(encoding="utf-8")) for p in files}
        self.assertEqual({k: v for k, v in problems.items() if v}, {})


if __name__ == "__main__":
    unittest.main()
