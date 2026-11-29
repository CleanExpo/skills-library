"""`issue` runs the branch's own CI mirror on a clean checkout of HEAD, never on the installed tree.

Kind G, 29/11/2026 (skills-library fix/config-audit-20261128, fifth receipt red): the receipt's
ci-mirror ran `scripts/check-skill-fork.py` in the installed checkout `~/.claude` and failed on
four arkcli-* skills. None of them was in the tree at the head or on main: `skills/arkcli-*/`
is gitignored and the folders had been installed on that machine by other tooling. GitHub's
runner gets a fresh checkout and could never see them. The mirror already removed gitignored
files a mirrored job WROTE (`_clean_ignored_since`), but a gitignored file that was on disk
before the mirror started was kept, and the merged-with-main run already used a temporary
detached worktree. The branch's own run now does the same, through the one helper both use.

The fixture is that fault in small: a workflow that runs every tests/*.sh, and a gitignored
`tests/local_only.sh` that exits 1, present only in the work clone. A mirror that reads the
installed tree fails it; a mirror on a clean checkout of HEAD never sees it.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from test_issue_merged_with_main import IssueMergedWithMainTests, commit_all, gate, git  # noqa: E402


class IssueMirrorsCleanCheckoutTests(IssueMergedWithMainTests):
    def setUp(self):
        super().setUp()
        # Committed: the ignore rule. Not committed, gitignored, on disk: the failing script.
        (self.repo / ".gitignore").write_text("tests/local_only.sh\n")
        self.head = commit_all(self.repo, "feature: ignore a local-only script")
        self.local_only = self.repo / "tests" / "local_only.sh"
        self.local_only.write_text("exit 1\n")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "", "the script must be ignored")
        review = json.loads(self.review.read_text())
        review["head_sha"] = self.head
        review["coverage"] = {"reviewed": ["value.txt", ".gitignore"], "not_reviewed": []}
        self.review.write_text(json.dumps(review))
        self.refs_before = self._refs()

    def test_gitignored_local_file_cannot_fail_the_branch_mirror(self):
        rc, out = self._issue()
        self.assertEqual(rc, 0, f"a gitignored file GitHub never has failed the mirror:\n{out}")
        report = json.loads((self.state / "ci-mirror" / f"{self.head}.latest.json").read_text())
        self.assertEqual(report["verdict"], "PASS")
        self.assertNotEqual(Path(report["root"]).resolve(), self.repo.resolve(),
                            "the branch mirror ran in the installed checkout")
        self.assertFalse(Path(report["root"]).exists(), "the temporary checkout was left behind")
        self.assertTrue(self.local_only.exists(), "the gate deleted a file from the installed tree")
        self._assert_no_leftovers(self.base)

    def test_mirror_root_is_removed_when_the_branch_run_crashes(self):
        real = gate.run_ci_mirror
        seen: list[Path] = []

        def crash(root, head, *args, **kwargs):
            seen.append(Path(root))
            raise RuntimeError("mirror died")
        gate.run_ci_mirror = crash
        self.addCleanup(setattr, gate, "run_ci_mirror", real)
        with self.assertRaises(RuntimeError):
            self._issue()
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0].resolve(), self.repo.resolve())
        self.assertFalse(seen[0].exists(), "the temporary checkout survived a crash")
        self.assertTrue(self.local_only.exists())
        self._assert_no_leftovers(self.base)


# Only the fixture is inherited: the parent's own tests are not re-run under this module's name
# (neither unittest nor pytest collects an attribute that is not callable).
for _name in [n for n in dir(IssueMergedWithMainTests) if n.startswith("test_")]:
    setattr(IssueMirrorsCleanCheckoutTests, _name, None)
del _name

if __name__ == "__main__":
    unittest.main()
