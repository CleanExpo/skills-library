"""touch_map.py: the self-test passes on the real scanner and FAILS on planted mutants.

A self-test that cannot fail is not a control. Each mutant below reintroduces one way a
touch map goes wrong (walking the disk instead of git, dropping the word boundary, losing
the write guess, skipping a file kind, skipping a large file in silence) and the self-test
must catch every one.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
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


class SelfTest(unittest.TestCase):
    def test_real_scanner_passes(self):
        self.assertEqual(quiet(load().self_test), 0)

    def test_disk_walk_instead_of_git_fails(self):
        tm = load()
        tm.tracked_entries = lambda repo: [
            ("100644", str(p.relative_to(repo))) for p in repo.rglob("*")
            if p.is_file() and ".git" not in p.parts]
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
        tm.tracked_entries = lambda repo: [e for e in real(repo) if not e[1].endswith(".md")]
        self.assertNotEqual(quiet(tm.self_test), 0)

    def test_following_symlinks_fails(self):
        tm = load()

        def follows(repo, mode, rel):
            path = repo / rel
            if not path.is_file():
                return None, "missing"
            data = path.read_bytes()
            return (None, "binary") if b"\0" in data[:8192] else (data, "")

        tm.read_tracked = follows
        self.assertNotEqual(quiet(tm.self_test), 0)

    def test_dropping_symlinks_silently_fails(self):
        tm = load()
        real = tm.tracked_entries
        tm.tracked_entries = lambda repo: [e for e in real(repo) if e[0] != "120000"]
        self.assertNotEqual(quiet(tm.self_test), 0)

    def test_silent_skip_of_large_file_fails(self):
        tm = load()
        real = tm.scan
        tm.scan = lambda repo, symbols, ignore_case: (real(repo, symbols, ignore_case)[0], [])
        self.assertNotEqual(quiet(tm.self_test), 0)


class Cli(unittest.TestCase):
    def test_empty_map_exits_2_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
            Path(tmp, "a.py").write_text("x = 1\n")
            subprocess.run(["git", "-C", tmp, "add", "a.py"], check=True)
            run = subprocess.run(
                ["python3", str(SCRIPT), "--repo", tmp, "nothingHere"],
                capture_output=True, text=True, env={**os.environ})
        self.assertEqual(run.returncode, 2)
        self.assertIn("not evidence", run.stderr)

    def test_out_file_is_an_inventory_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
            Path(tmp, "a.py").write_text("rows = db.widget.find_all()\n")
            subprocess.run(["git", "-C", tmp, "add", "a.py"], check=True)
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
        """Codex P1 on 183c36f4: a tracked symlink printed an outside file's content."""
        with tempfile.TemporaryDirectory() as tmp:
            repo, outside = Path(tmp, "repo"), Path(tmp, "outside.txt")
            repo.mkdir()
            outside.write_text("PRIVATE_SAMPLE_MARKER = example\n")
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            Path(repo, "a.py").write_text("x = 1\n")
            os.symlink(outside, repo / "tracked-link.txt")
            subprocess.run(["git", "-C", str(repo), "add", "a.py", "tracked-link.txt"], check=True)
            run = subprocess.run(
                ["python3", str(SCRIPT), "--repo", str(repo), "PRIVATE_SAMPLE_MARKER"],
                capture_output=True, text=True)
        self.assertEqual(run.returncode, 2, run.stdout)
        self.assertNotIn("example", run.stdout)
        self.assertIn("symlink, not followed; check by hand): `tracked-link.txt`", run.stdout)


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
