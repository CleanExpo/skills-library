#!/usr/bin/env python3
"""What `base_sha` binds to, proven in a real throwaway repository.

The receipt requires `receipt["base_sha"] == base` at verify time. When `base` was
`git rev-parse origin/main`, that made EVERY merge to main invalidate EVERY
outstanding receipt on EVERY branch on EVERY machine. Observed 2026-08-31: a
five-commit branch of estate-sync security fixes could not be pushed because an
unrelated PR had merged minutes earlier.

These tests assert the two halves that make the fix correct rather than merely
convenient: an unrelated merge to main must NOT move the binding, and a rebase MUST.
A fix with only the first half would be a hole -- it would let a receipt outlive the
diff it attests to.

    python3 test_receipt_base_binding.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_release_gate as gate  # noqa: E402


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, name, body="x"):
    (Path(repo) / name).write_text(body)
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@e.com", "-c", "user.name=t", "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


class BaseBinding(unittest.TestCase):
    def setUp(self):
        """A real origin and a real clone. Mocking git here would test the mock."""
        self.tmp = tempfile.mkdtemp(prefix="receipt-base-")
        self.origin = Path(self.tmp) / "origin"
        self.origin.mkdir()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)],
                       check=True)

        seed = Path(self.tmp) / "seed"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(seed)], check=True)
        commit(seed, "README.md", "seed")
        git(seed, "push", "-q", "origin", "main")

        self.repo = Path(self.tmp) / "work"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.repo)], check=True)
        self.seed = seed
        self.fork_point = git(self.repo, "rev-parse", "HEAD")

        # A feature branch with work on it.
        git(self.repo, "checkout", "-q", "-b", "feature")
        commit(self.repo, "feature-a.txt")
        commit(self.repo, "feature-b.txt")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def base(self):
        return gate.repo_state(self.repo)[2]

    def advance_main(self, name="unrelated.txt"):
        """Someone else merges to main — the event that used to break everything."""
        git(self.seed, "checkout", "-q", "main")
        commit(self.seed, name)
        git(self.seed, "push", "-q", "origin", "main")
        git(self.repo, "fetch", "-q", "origin", "main")

    # ---- the half that fixes the reported failure ----

    def test_an_unrelated_merge_to_main_does_not_move_the_binding(self):
        before = self.base()
        self.advance_main()
        self.assertEqual(
            self.base(), before,
            "someone else's merge moved base_sha — every outstanding receipt in the "
            "estate would be invalidated by it, which is the reported failure")

    def test_the_binding_is_the_fork_point(self):
        self.assertEqual(self.base(), self.fork_point,
                         "base must be where this branch diverged, not main's tip")

    def test_it_survives_several_merges(self):
        before = self.base()
        for i in range(3):
            self.advance_main(f"unrelated-{i}.txt")
        self.assertEqual(self.base(), before)

    def test_the_binding_is_no_longer_mains_tip_once_main_moves(self):
        # Negative control: proves the old behaviour is actually gone rather than
        # coincidentally equal because main happened not to have advanced.
        self.advance_main()
        tip = git(self.repo, "rev-parse", "origin/main")
        self.assertNotEqual(self.base(), tip,
                            "base is still tracking origin/main's tip")

    # ---- the half that keeps it honest ----

    def test_a_rebase_DOES_move_the_binding(self):
        """Without this the fix would be a hole.

        A rebase changes which commits the diff is measured from, so a receipt issued
        before it no longer attests to the diff being pushed. The merge base must
        move, or a stale receipt would survive a genuine change of base.
        """
        before = self.base()
        self.advance_main()
        git(self.repo, "-c", "user.email=t@e.com", "-c", "user.name=t",
            "rebase", "-q", "origin/main")
        self.assertNotEqual(
            self.base(), before,
            "a rebase must invalidate the receipt: the reviewed diff changed")
        self.assertEqual(self.base(), git(self.repo, "rev-parse", "origin/main"),
                         "after rebasing onto main, the fork point IS main's tip")

    def test_a_new_commit_still_invalidates_via_head(self):
        # head_sha is the other half of the equality check and must keep working.
        _, head_before, _ = gate.repo_state(self.repo)
        commit(self.repo, "feature-c.txt")
        _, head_after, _ = gate.repo_state(self.repo)
        self.assertNotEqual(head_before, head_after)

    # ---- the reviewed diff must be unchanged by all of this ----

    def test_the_reviewed_diff_is_identical_to_the_old_behaviour(self):
        """The whole argument for the change rests on this.

        Every consumer already called `git merge-base base head` before diffing, so
        the tip bought no review coverage. If that is true, the file list computed
        from the merge base must equal the one computed from the tip.
        """
        self.advance_main()
        head = git(self.repo, "rev-parse", "HEAD")
        tip = git(self.repo, "rev-parse", "origin/main")

        from_tip = set(gate.changed_files(self.repo, tip, head))
        from_mb = set(gate.changed_files(self.repo, self.base(), head))
        self.assertEqual(from_tip, from_mb,
                         "the reviewed file set changed — the tip was buying coverage "
                         "after all, and this change would weaken the gate")
        self.assertEqual(from_mb, {"feature-a.txt", "feature-b.txt"},
                         "the diff must be this branch's own work, nothing else")

    def test_content_delta_is_seen_when_main_made_the_same_change(self):
        """More correct than before, not merely more stable.

        has_content_delta compared tree_entry(base, path) against head. With the TIP
        as base, a file that main and this branch changed IDENTICALLY compared equal,
        so the branch read as having no effective content delta and the gate refused
        it. Against the merge base it correctly reads as changed.
        """
        commit(self.repo, "shared.txt", "same-content")
        git(self.seed, "checkout", "-q", "main")
        commit(self.seed, "shared.txt", "same-content")
        git(self.seed, "push", "-q", "origin", "main")
        git(self.repo, "fetch", "-q", "origin", "main")

        head = git(self.repo, "rev-parse", "HEAD")
        self.assertTrue(
            gate.has_content_delta(self.repo, self.base(), head),
            "the branch has real work; the gate must not report an empty delta")

    def test_falls_back_to_the_tip_when_there_is_no_common_ancestor(self):
        # An orphan branch has no merge base. Failing closed would block a push for a
        # topology the gate has no opinion about.
        git(self.repo, "checkout", "-q", "--orphan", "orphan")
        commit(self.repo, "orphan.txt")
        base = self.base()
        self.assertEqual(base, git(self.repo, "rev-parse", "origin/main"),
                         "expected the documented fallback to origin/main")


if __name__ == "__main__":
    unittest.main(verbosity=2)
