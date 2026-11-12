"""touch_map.py: the self-test passes on the real scanner and FAILS on planted mutants.

A self-test that cannot fail is not a control. Each mutant below reintroduces one way a
touch map goes wrong (walking the disk instead of git, dropping the word boundary, losing
the write guess, skipping a file kind) and the self-test must catch every one.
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
        tm.tracked_files = lambda repo: [
            str(p.relative_to(repo)) for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts]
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
        real = tm.tracked_files
        tm.tracked_files = lambda repo: [p for p in real(repo) if not p.endswith(".md")]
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

    def test_out_file_has_decision_column(self):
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
        self.assertIn("| Decision |", table)
        self.assertIn("`a.py` | 1 | `widget` | read?", table)


REPO = Path(__file__).resolve().parents[3]


class Wiring(unittest.TestCase):
    """The rule is wired where work is planned, built and reviewed, and exists only once."""

    def read(self, rel):
        return (REPO / rel).read_text()

    def test_each_stage_requires_the_touch_map(self):
        for rel in ("skills/propose-fix/SKILL.md", "skills/adversarial-review/SKILL.md",
                    "skills/spm/SKILL.md", "skills/pr-release-gate/references/reviewer-brief.md",
                    "AGENTS.md", "CLAUDE.md"):
            text = " ".join(self.read(rel).lower().split())
            self.assertTrue("touch map" in text, f"{rel} does not mention the touch map")

    def test_tier2_brief_asks_for_the_defect_class(self):
        for rel in ("CLAUDE.md", "AGENTS.md"):
            self.assertIn("Tier 2 change. Review the touch map and the whole defect class first.",
                          self.read(rel), rel)

    def test_one_rule_not_two(self):
        text = self.read("CLAUDE.md")
        self.assertEqual(text.count("a repeated finding means fix the design"), 1)
        self.assertNotIn("REPEAT-FINDING STOP", text)
        self.assertEqual(text.count("<!-- HARD RULE: MAP-FIRST"), 1)

    def test_routed_in_the_index(self):
        self.assertIn("`map-first`", self.read("skills/index.md"))


if __name__ == "__main__":
    unittest.main()
