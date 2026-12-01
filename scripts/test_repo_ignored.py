"""repo_ignored.ignored_under: the one rule two estate checks call. Run: python3 scripts/test_repo_ignored.py"""
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("repo_ignored", ROOT / "scripts" / "repo_ignored.py")
ri = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ri)


class IgnoredUnder(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ignored-"))
        (self.root / "hooks" / "Stop").mkdir(parents=True)
        (self.root / "hooks" / "Stop" / "retired.py").write_text("x", encoding="utf-8")
        (self.root / "hooks" / "Stop" / "fresh.py").write_text("x", encoding="utf-8")

    def git_init(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)
        (self.root / ".gitignore").write_text("hooks/Stop/retired.py\n", encoding="utf-8")

    def test_only_ignored_untracked_paths_are_reported(self):
        self.git_init()
        self.assertEqual(ri.ignored_under(self.root, "hooks"), {"hooks/Stop/retired.py"})

    def test_a_tracked_file_is_never_reported_even_if_a_pattern_matches_it(self):
        self.git_init()
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git + ["add", "-f", "hooks/Stop/retired.py"], check=True, capture_output=True)
        subprocess.run(git + ["commit", "-q", "-m", "track it"], check=True, capture_output=True)
        self.assertEqual(ri.ignored_under(self.root, "hooks"), set())

    def test_outside_a_git_checkout_nothing_is_ignored(self):
        self.assertEqual(ri.ignored_under(self.root, "hooks"), set())

    def test_a_subdir_bounds_the_answer(self):
        self.git_init()
        (self.root / "skills").mkdir()
        (self.root / "skills" / "x.bak").write_text("x", encoding="utf-8")
        (self.root / ".gitignore").write_text("hooks/Stop/retired.py\n*.bak\n", encoding="utf-8")
        self.assertEqual(ri.ignored_under(self.root, "skills"), {"skills/x.bak"})


if __name__ == "__main__":
    unittest.main()
