"""Python cache files must be ignored in every folder, not only the ones named.

The .gitignore here denies everything, then re-allows folders with negations such as
`!bin/**` and `!tests/**`. Cache ignores used to be written per folder, so every newly
re-allowed folder needed its own cache rule, and bin/ and tests/ never got one: running
the test suite left untracked __pycache__ folders behind. The fix is one rule at the end
of the file, after every negation, because git applies the last matching rule.

The folder list is read from the .gitignore's own negations, so a folder re-allowed in
future is covered without editing this test. Uses `git check-ignore --no-index`, so the
paths need not exist and nothing is written into the repo.
"""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GITIGNORE = ROOT / ".gitignore"


def reallowed_folders() -> list[str]:
    """Top-level folders the .gitignore re-allows with a `!name/` line."""
    names = []
    for line in GITIGNORE.read_text(encoding="utf-8").splitlines():
        m = re.fullmatch(r"!([^*/!#\s][^*/]*)/(\*\*)?", line.strip())
        if m and m.group(1) not in names:
            names.append(m.group(1))
    return names


def is_ignored(path: str) -> bool:
    r = subprocess.run(["git", "check-ignore", "--no-index", "-q", path],
                       cwd=str(ROOT), capture_output=True, text=True)
    if r.returncode not in (0, 1):
        raise RuntimeError(f"git check-ignore failed on {path}: {r.stderr.strip()}")
    return r.returncode == 0


class PycacheIgnoredEverywhere(unittest.TestCase):
    def test_folder_discovery_finds_the_known_negations(self):
        # Positive control for the discovery itself: an empty list would make
        # every loop below pass vacuously.
        folders = reallowed_folders()
        for name in ("bin", "tests", "scripts", "hooks", "skills", "rules", "agents"):
            self.assertIn(name, folders)

    def test_cache_paths_are_ignored_in_every_reallowed_folder(self):
        for folder in reallowed_folders():
            for path in (f"{folder}/__pycache__/x.cpython-311.pyc",
                         f"{folder}/deep/nested/__pycache__/x.cpython-311.pyc",
                         f"{folder}/stray.pyc"):
                with self.subTest(path=path):
                    self.assertTrue(is_ignored(path), f"{path} is not ignored")

    def test_cache_paths_are_ignored_at_the_root(self):
        for path in ("__pycache__/x.pyc", "stray.pyc"):
            with self.subTest(path=path):
                self.assertTrue(is_ignored(path))

    def test_source_files_stay_visible(self):
        # Negative control: the check can return "not ignored", so the passes
        # above are measurements, not a check that always says yes.
        for path in ("bin/find-cred", "tests/test_gitignore_pycache.py",
                     "scripts/run-estate-checks.py"):
            with self.subTest(path=path):
                self.assertFalse(is_ignored(path), f"{path} became ignored")

    def test_cache_rules_are_the_last_rules(self):
        # Git applies the last matching rule; a negation added below these lines
        # would re-allow cache files in its folder again.
        rules = [l.strip() for l in GITIGNORE.read_text(encoding="utf-8").splitlines()
                 if l.strip() and not l.lstrip().startswith("#")]
        self.assertEqual(rules[-2:], ["**/__pycache__/", "**/*.pyc"])


if __name__ == "__main__":
    unittest.main()
