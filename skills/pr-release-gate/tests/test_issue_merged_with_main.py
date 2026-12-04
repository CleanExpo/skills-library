"""`issue` tests the branch merged with current main, as GitHub's pull_request run does.

Ledger kind 2, 24/11/2026 07:08Z: skills-library #289 passed `issue` locally (review, tests
and the CI mirror, all on the branch alone) and failed GitHub's required `checks`. GitHub
runs a pull_request workflow on the branch MERGED with main, and main had gained a test
(#260) after the branch's base that the branch broke. Nothing local ever built that merge.

The fixture is that history in small: a bare origin whose main gains, AFTER the work
clone last fetched, a test the branch breaks. The work clone's own `origin/main` is stale,
so a gate that does not fetch, or does not test the merge, passes it.

What these tests hold:

1. The merge of HEAD with freshly fetched main is verified by the CI mirror in a temporary
   worktree; a merged tree that fails refuses the receipt, though the branch alone passes.
2. A branch that conflicts with main is refused in the cheap checks, before any --test
   command runs, with a plain message naming the file.
3. When the merge changes nothing (main already in the branch), no second mirror runs.
4. A clean merge that passes issues the receipt and records the merge it tested.
5. The temporary worktree is gone afterwards, on failure as on success, and no ref other
   than refs/remotes/origin/main changed (no local merge, no new branch, HEAD unmoved).
6. A failed fetch refuses; it is never read as "no newer main".
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import importlib.util  # noqa: E402

from test_pr_release_gate import git, isolate_mirror_home, passing_checklist  # noqa: E402

# Its own instance: test_pr_release_gate's copy has fetch_origin_main stubbed for fixtures
# without a remote, and these tests are the ones that exercise the real fetch.
_spec = importlib.util.spec_from_file_location(
    "pr_release_gate_merged_under_test", ROOT / "scripts" / "pr_release_gate.py")
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)
# `issue` asks GitHub whether main's own CI is red (ensure_base_not_red), and these fixtures have
# no GitHub; its tests are in test_base_ci_red.py. Here main reads as green.
gate.ensure_base_not_red = lambda root, main_sha, override=None: {
    "main_sha": main_sha, "repo": "example/widget", "verdict": "GREEN", "runs": [], "failed": []}

os.environ.setdefault("PR_RELEASE_GATE_MIN_FREE_GB", "0")

# The pull_request check runs every tests/*.sh; any failing script fails the job.
WORKFLOW = (
    "name: Fixture\n"
    "on:\n  pull_request:\n"
    "jobs:\n"
    "  checks:\n"
    "    runs-on: ubuntu-latest\n"
    "    steps:\n"
    "      - name: Run every test\n"
    "        run: for t in tests/*.sh; do sh \"$t\" || exit 1; done\n"
)


def commit_all(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


class IssueMergedWithMainTests(unittest.TestCase):
    def setUp(self):
        isolate_mirror_home(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name).resolve()
        self.origin = tmp / "origin.git"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))

        # The publisher of main: everything main gains reaches the origin through here.
        self.upstream = tmp / "upstream"
        git(tmp, "clone", "-q", str(self.origin), str(self.upstream))
        self._identity(self.upstream)
        git(self.upstream, "switch", "-qc", "main")
        (self.upstream / ".github" / "workflows").mkdir(parents=True)
        (self.upstream / ".github" / "workflows" / "fixture.yml").write_text(WORKFLOW)
        (self.upstream / "tests").mkdir()
        (self.upstream / "tests" / "base.sh").write_text("true\n")
        (self.upstream / "value.txt").write_text("1\n")
        (self.upstream / "notes.txt").write_text("notes\n")
        commit_all(self.upstream, "base")
        git(self.upstream, "push", "-q", "origin", "main")

        # The branch being released, cloned before main moves on.
        self.repo = tmp / "work"
        git(tmp, "clone", "-q", str(self.origin), str(self.repo))
        self._identity(self.repo)
        git(self.repo, "switch", "-qc", "feature")
        (self.repo / "value.txt").write_text("2\n")
        self.head = commit_all(self.repo, "feature: value 2")
        self.base = git(self.repo, "rev-parse", "origin/main")

        self.state = tmp / "state"
        self.state.mkdir()
        self.marker = tmp / "tests-ran"
        review = {
            "schema": gate.REVIEW_SCHEMA, "implementation_agent": "claude",
            "reviewer_agent": "codex", "reviewer_session_id": "independent",
            "base_sha": self.base, "head_sha": self.head,
            "verdict": "PASS", "blocking_findings": [],
            "checklist": passing_checklist("value.txt"),
            "coverage": {"reviewed": ["value.txt"], "not_reviewed": []},
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
        }
        self.review = tmp / "reviewer-report.json"
        self.review.write_text(json.dumps(review))

        saved = (gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused, os.getcwd())
        gate.STATE_DIR = self.state
        gate.KEY_PATH = self.state / "attestation.key"
        gate.KEY_PATH.write_bytes(b"test-key")
        # The branch's PR history is read through `gh`; this fixture has no GitHub remote.
        gate.ensure_branch_not_reused = lambda root, *_: None
        os.chdir(self.repo)

        def restore():
            gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused, cwd = saved
            os.chdir(cwd)
        self.addCleanup(restore)
        self.refs_before = self._refs()

    @staticmethod
    def _identity(repo: Path) -> None:
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "Test")

    def _refs(self) -> dict[str, str]:
        """Every real ref. A symbolic one (origin/HEAD -> origin/main) follows its target."""
        out = git(self.repo, "for-each-ref", "--format=%(refname) %(objectname) %(symref)")
        return {name: sha for name, sha, *symref in (line.split(" ") for line in out.splitlines())
                if not "".join(symref)}

    def _advance_main(self, path: str, text: str) -> str:
        """main gains a commit on the ORIGIN only; the work clone has not fetched it."""
        target = self.upstream / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        sha = commit_all(self.upstream, f"main: {path}")
        git(self.upstream, "push", "-q", "origin", "main")
        return sha

    def _issue(self) -> tuple[int | None, str]:
        args = argparse.Namespace(primary_agent="claude", review_report=str(self.review),
                                  test=[f"touch {shlex.quote(str(self.marker))}"], heavy_lock=None,
                                  expect_branch=None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                return gate.issue(args), out.getvalue()
            except ValueError as exc:
                return None, out.getvalue() + f"\nREFUSED: {exc}"

    def _assert_no_leftovers(self, main: str) -> None:
        listed = git(self.repo, "worktree", "list", "--porcelain")
        self.assertEqual(listed.count("worktree "), 1, f"a temporary worktree was left:\n{listed}")
        after = self._refs()
        expected = dict(self.refs_before, **{"refs/remotes/origin/main": main})
        self.assertEqual(after, expected, "a ref other than origin/main changed")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.head)
        self.assertEqual(git(self.repo, "symbolic-ref", "--short", "HEAD"), "feature")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_branch_that_breaks_a_test_main_added_is_refused(self):
        """The #289 shape: main adds a test after the branch's base; the branch breaks it."""
        main = self._advance_main("tests/value_is_one.sh", 'test "$(cat value.txt)" = 1\n')
        self.assertNotEqual(git(self.repo, "rev-parse", "origin/main"), main,
                            "fixture: the work clone must not have seen main's new test yet")
        rc, out = self._issue()
        self.assertIsNone(rc, out)
        self.assertIn("merged with current main", out)
        self.assertIn(main[:12], out)
        self.assertTrue(self.marker.exists(), "the branch's own --test commands should have run")
        self.assertFalse(gate.receipt_path(self.repo).exists(), "a receipt was issued")
        self._assert_no_leftovers(main)

    def test_conflict_with_main_is_refused_before_any_test_runs(self):
        main = self._advance_main("value.txt", "3\n")
        rc, out = self._issue()
        self.assertIsNone(rc, out)
        self.assertIn("conflicts with current main", out)
        self.assertIn("value.txt", out)
        self.assertFalse(self.marker.exists(), "a --test command ran before the conflict refusal")
        self.assertFalse(gate.receipt_path(self.repo).exists())
        self._assert_no_leftovers(main)

    def test_merge_identical_to_head_runs_no_second_mirror(self):
        rc, out = self._issue()
        self.assertEqual(rc, 0, out)
        receipt = json.loads(gate.receipt_path(self.repo).read_text())
        merged = receipt["merged_with_main"]
        self.assertEqual(merged["main_sha"], self.base)
        self.assertEqual(merged["verdict"], "SAME-TREE")
        # One run leaves its working report and the copy the receipt binds (RA-8698); a
        # second mirror would add a "-merged-" pair.
        reports = sorted(p.name for p in (self.state / "ci-mirror").glob("*.json"))
        bound = Path(receipt["ci_mirror"]["report_path"]).name
        self.assertEqual(reports, sorted([bound, f"{self.head}.latest.json"]),
                         "a second mirror ran on an identical tree")
        self._assert_no_leftovers(self.base)

    def test_clean_merge_that_passes_issues_the_receipt(self):
        main = self._advance_main("tests/notes_exist.sh", "test -f notes.txt\n")
        rc, out = self._issue()
        self.assertEqual(rc, 0, out)
        merged = json.loads(gate.receipt_path(self.repo).read_text())["merged_with_main"]
        self.assertEqual(merged["main_sha"], main)
        self.assertEqual(merged["verdict"], "PASS")
        report = json.loads(Path(merged["report_path"]).read_text())
        self.assertEqual(report["verdict"], "PASS")
        ran = [r["step"] for r in report["results"] if r["status"] == "PASS"]
        self.assertIn("Run every test", ran)
        self.assertEqual(gate.verify_receipt(self.repo, rerun_tests=False), 0)
        self._assert_no_leftovers(main)

    def test_worktree_is_removed_when_the_merged_run_crashes(self):
        main = self._advance_main("tests/notes_exist.sh", "test -f notes.txt\n")
        real = gate.run_ci_mirror
        seen: list[Path] = []

        def crash_on_merge(root, head, *args, **kwargs):
            if "--pull-request-only" in kwargs.get("mirror_args", ()):
                seen.append(Path(root))
                raise RuntimeError("mirror died")
            return real(root, head, *args, **kwargs)
        gate.run_ci_mirror = crash_on_merge
        self.addCleanup(setattr, gate, "run_ci_mirror", real)
        with self.assertRaises(RuntimeError):
            self._issue()
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0].exists(), "the temporary worktree survived a crash")
        self._assert_no_leftovers(main)

    def test_failed_fetch_refuses(self):
        git(self.repo, "remote", "set-url", "origin", str(self.origin) + "-missing")
        rc, out = self._issue()
        self.assertIsNone(rc, out)
        self.assertIn("could not fetch", out)
        self.assertFalse(self.marker.exists())


if __name__ == "__main__":
    unittest.main()
