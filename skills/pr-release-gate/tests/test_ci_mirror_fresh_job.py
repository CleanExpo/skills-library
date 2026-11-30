"""Each mirrored job starts without the gitignored files an earlier job wrote (02/10/2026).

GitHub gives every job a fresh checkout. On RestoreAssist the mirror ran `quality`
(`next build` writes the gitignored next-env.d.ts) and then `unit-tests` in the same
folder, so a test that checks for unexpected files failed on one GitHub never has.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401


def _repo(d: str) -> Path:
    root = Path(d)
    subprocess.run(["git", "init", "-q", d], check=True)
    (root / ".gitignore").write_text("next-env.d.ts\n.next/\nnode_modules/\n")
    (root / "tracked.ts").write_text("x")
    subprocess.run(["git", "-C", d, "add", "."], check=True)
    subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "init"], check=True)
    return root


class FreshJobTests(unittest.TestCase):
    def test_removes_only_ignored_paths_written_after_the_mirror_started(self):
        with tempfile.TemporaryDirectory() as d:
            root = _repo(d)
            (root / "node_modules" / "pkg").mkdir(parents=True)
            (root / "node_modules" / "pkg" / "a.js").write_text("1")
            (root / "untracked.txt").write_text("mine")
            before = mirror._ignored(root)

            (root / "next-env.d.ts").write_text("generated")
            (root / ".next" / "cache").mkdir(parents=True)
            (root / ".next" / "cache" / "b").write_text("2")
            mirror._clean_ignored_since(root, before)

            self.assertFalse((root / "next-env.d.ts").exists())
            self.assertFalse((root / ".next").exists())
            self.assertTrue((root / "node_modules" / "pkg" / "a.js").exists())
            self.assertTrue((root / "tracked.ts").exists())
            self.assertTrue((root / "untracked.txt").exists())
            self.assertTrue((root / ".gitignore").exists())

    def test_a_new_ignored_symlink_is_removed_without_touching_its_target(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as outside:
            root = _repo(d)
            (root / "src").mkdir()
            (root / "src" / "kept.ts").write_text("y")
            (root / ".gitignore").write_text("next-env.d.ts\n.next/\nnode_modules/\nlink*\n")
            before = mirror._ignored(root)

            (root / "link-in").symlink_to(root / "src", target_is_directory=True)
            (root / "link-out").symlink_to(outside, target_is_directory=True)
            (Path(outside) / "theirs").write_text("z")
            mirror._clean_ignored_since(root, before)

            self.assertFalse((root / "link-in").is_symlink())
            self.assertFalse((root / "link-out").is_symlink())
            self.assertTrue((root / "src" / "kept.ts").exists())
            self.assertTrue((Path(outside) / "theirs").exists())


if __name__ == "__main__":
    unittest.main()
