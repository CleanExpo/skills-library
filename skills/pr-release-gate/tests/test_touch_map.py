"""touch_map.py: the self-test passes on the real scanner and FAILS on planted mutants.

A self-test that cannot fail is not a control. Each mutant below reintroduces one way a
touch map goes wrong (reading the working tree, taking untracked files, dropping the word
boundary, losing the write guess, skipping a file kind, dropping an entry in silence) and
the self-test must catch every one.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "touch_map.py"


def load():
    spec = importlib.util.spec_from_file_location("touch_map_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def quiet(fn, *args):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn(*args)


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


class SelfTest(unittest.TestCase):
    def test_real_scanner_passes(self):
        self.assertEqual(quiet(load().self_test), 0)

    def test_reading_the_working_tree_fails(self):
        """The design the round-3 and round-4 P1s came from: open files on disk."""
        tm = load()
        real = tm.load_tracked

        def from_disk(repo):
            files, skipped = [], []
            for mode, _oid, path in tm.tracked_entries(repo):
                if mode not in tm.REGULAR_MODES:
                    skipped.append((path, tm.MODE_REASON.get(mode, mode)))
                    continue
                data = (repo / path).read_bytes()
                if len(data) > tm.MAX_BYTES:
                    skipped.append((path, f"over {tm.MAX_BYTES} bytes"))
                elif b"\0" in data[:8192]:
                    skipped.append((path, "binary"))
                else:
                    files.append((path, data))
            return files, skipped

        tm.load_tracked = from_disk
        self.assertNotEqual(quiet(tm.self_test), 0)
        tm.load_tracked = real

    def test_taking_untracked_files_fails(self):
        tm = load()
        real = tm.load_tracked

        def plus_untracked(repo):
            files, skipped = real(repo)
            return files + [(p.relative_to(repo).as_posix(), p.read_bytes())
                            for p in (repo / "scratch").rglob("*")], skipped

        tm.load_tracked = plus_untracked
        self.assertNotEqual(quiet(tm.self_test), 0)

    def test_missing_word_boundary_fails(self):
        tm = load()
        real = tm.re.compile
        tm.re.compile = lambda pat, flags=0: real(
            pat.replace(r"(?<![\w$])", "").replace(r"(?![\w$])", ""), flags)
        try:
            self.assertNotEqual(quiet(tm.self_test), 0)
        finally:
            tm.re.compile = real

    def test_lost_write_guess_fails(self):
        tm = load()
        tm.WRITE = tm.re.compile(r"(?!)")
        self.assertNotEqual(quiet(tm.self_test), 0)

    def test_skipping_prompts_fails(self):
        tm = load()
        real = tm.tracked_entries
        tm.tracked_entries = lambda repo: [e for e in real(repo) if not e[2].endswith(".md")]
        self.assertNotEqual(quiet(tm.self_test), 0)

    def test_silent_skip_fails(self):
        tm = load()
        real = tm.scan
        tm.scan = lambda repo, symbols, ignore_case: (real(repo, symbols, ignore_case)[0], [])
        self.assertNotEqual(quiet(tm.self_test), 0)

    def test_dropping_symlinks_silently_fails(self):
        tm = load()
        real = tm.tracked_entries
        tm.tracked_entries = lambda repo: [e for e in real(repo) if e[0] != "120000"]
        self.assertNotEqual(quiet(tm.self_test), 0)

    def test_dropping_submodules_silently_fails(self):
        tm = load()
        real = tm.tracked_entries
        tm.tracked_entries = lambda repo: [e for e in real(repo) if e[0] != "160000"]
        self.assertNotEqual(quiet(tm.self_test), 0)


class Cli(unittest.TestCase):
    def run_map(self, repo, *symbols):
        return subprocess.run(["python3", str(SCRIPT), "--repo", str(repo), *symbols],
                              capture_output=True, text=True)

    def test_empty_map_exits_2_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q")
            Path(tmp, "a.py").write_text("x = 1\n")
            git(tmp, "add", "a.py")
            run = self.run_map(tmp, "nothingHere")
        self.assertEqual(run.returncode, 2)
        self.assertIn("not evidence", run.stderr)

    def test_out_file_is_an_inventory_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q")
            Path(tmp, "a.py").write_text("rows = db.widget.find_all()\n")
            git(tmp, "add", "a.py")
            out = Path(tmp, "map.md")
            run = subprocess.run(
                ["python3", str(SCRIPT), "--repo", tmp, "--out", str(out), "widget"],
                capture_output=True, text=True)
            table = out.read_text()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(table.startswith("FAILURE-PATH INVENTORY\n"))
        for label in ("- Exits:", "- Races:", "- Readers and writers:", "| Decision |"):
            self.assertIn(label, table)
        self.assertIn("`a.py` | 1 | `widget` | read?", table)

    def test_tracked_symlink_to_outside_file_is_not_read(self):
        """Codex P1, round 3: a tracked symlink printed an outside file's content."""
        with tempfile.TemporaryDirectory() as tmp:
            repo, outside = Path(tmp, "repo"), Path(tmp, "outside.txt")
            repo.mkdir()
            outside.write_text("PRIVATE_SAMPLE_MARKER = example\n")
            git(repo, "init", "-q")
            Path(repo, "a.py").write_text("x = 1\n")
            (repo / "tracked-link.txt").symlink_to(outside)
            git(repo, "add", "a.py", "tracked-link.txt")
            run = self.run_map(repo, "PRIVATE_SAMPLE_MARKER")
        self.assertEqual(run.returncode, 2, run.stdout)
        self.assertNotIn("example", run.stdout)
        self.assertIn("symlink, not followed; check by hand): `tracked-link.txt`", run.stdout)

    def test_file_under_symlinked_folder_reads_staged_content_only(self):
        """Codex P1, round 4: a tracked file whose folder became a symlink to outside."""
        with tempfile.TemporaryDirectory() as tmp:
            repo, outside = Path(tmp, "repo"), Path(tmp, "outside")
            (repo / "lib").mkdir(parents=True)
            outside.mkdir()
            (repo / "lib" / "reader.ts").write_text("makeSafeAction.count() // STAGED\n")
            (outside / "reader.ts").write_text("makeSafeAction.count() // OUTSIDE_MARKER\n")
            git(repo, "init", "-q")
            git(repo, "add", "lib/reader.ts")
            shutil.rmtree(repo / "lib")
            (repo / "lib").symlink_to(outside, target_is_directory=True)
            run = self.run_map(repo, "makeSafeAction")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertNotIn("OUTSIDE_MARKER", run.stdout)
        self.assertIn("STAGED", run.stdout)


REPO = Path(__file__).resolve().parents[3]


class Wiring(unittest.TestCase):
    """The rule points at the inventory where work is built and reviewed, and exists once."""

    def read(self, rel):
        return " ".join((REPO / rel).read_text().split())

    def test_each_stage_points_at_the_inventory(self):
        for rel in ("skills/propose-fix/SKILL.md", "skills/adversarial-review/SKILL.md",
                    "AGENTS.md", "CLAUDE.md"):
            self.assertIn("FAILURE-PATH INVENTORY", self.read(rel), rel)
        for rel in ("AGENTS.md", "CLAUDE.md", "skills/pr-release-gate/references/touch-map.md"):
            self.assertIn("touch_map.py", self.read(rel), rel)

    def test_tier2_brief_asks_for_the_inventory_and_defect_class(self):
        for rel in ("CLAUDE.md", "AGENTS.md"):
            self.assertIn("Tier 2 change. Check the FAILURE-PATH INVENTORY is complete and review "
                          "the whole defect class first.", self.read(rel), rel)

    def test_one_rule_not_two(self):
        text = self.read("CLAUDE.md")
        self.assertEqual(text.count("a repeated finding means fix the design"), 1)
        self.assertNotIn("REPEAT-FINDING STOP", text)
        self.assertEqual(text.count("<!-- HARD RULE: MAP-FIRST"), 1)

    def test_repeat_trigger_covers_tests_and_gates(self):
        self.assertIn("fails a review, test or gate a second time", self.read("CLAUDE.md"))

    def test_ledger_and_repeat_count_point_at_upgrade_system(self):
        self.assertIn("Skill `upgrade-system` owns the ledger", self.read("CLAUDE.md"))


if __name__ == "__main__":
    unittest.main()
