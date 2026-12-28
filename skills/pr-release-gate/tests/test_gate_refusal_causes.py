"""RA-7257: real Git histories and worktrees behind the recorder and push hook."""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_affected_tests as repos  # noqa: E402
import test_update_branch as shared  # noqa: E402

gate, git = shared.gate, shared.git
setUpModule, tearDownModule = shared.setUpModule, shared.tearDownModule


class RefusalCauses(repos.Fixture):
    def setUp(self):
        super().setUp()
        git(self.repo, "config", "status.showUntrackedFiles", "normal")  # not the machine's setting
        self.base = git(self.repo, "commit-tree", git(self.repo, "write-tree"), "-m", "base")
        git(self.repo, "update-ref", "refs/heads/main", self.base)
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)

    def feature(self, empty=False):
        if not empty:
            self.write("app.py", "value = 1\n")
            git(self.repo, "add", "app.py")
        head = git(self.repo, "commit-tree", git(self.repo, "write-tree"), "-p", self.base,
                   "-m", "feature")
        git(self.repo, "update-ref", "refs/heads/feature", head)
        git(self.repo, "symbolic-ref", "HEAD", "refs/heads/feature")
        return head

    def issue_refusal(self, repo):
        result = subprocess.run(
            [sys.executable, str(shared.GATE), "issue", "--primary-agent", "claude",
             "--review-report", "unused.json"], cwd=repo, text=True, capture_output=True,
            env={**os.environ, "PR_RELEASE_GATE_MIN_FREE_GB": "0"}, timeout=30)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("merge-base could not be computed", result.stderr)
        self.assertIn(f"git merge-base {git(repo, 'rev-parse', 'origin/main')} "
                      f"{git(repo, 'rev-parse', 'HEAD')}", result.stderr)
        return result.stderr

    def test_shallow_clone(self):
        self.feature()
        clone = self.tmp / "shallow"
        git(self.tmp, "clone", "--depth", "1", "--no-single-branch", self.repo.as_uri(), str(clone))
        self.assertEqual(git(clone, "rev-parse", "--is-shallow-repository"), "true")
        message = self.issue_refusal(clone)
        self.assertIn("shallow clone", message)
        self.assertIn("fetch-depth: 0", message)
        self.assertIn("git fetch --unshallow", message)
        self.assertIn("stderr: <empty>", message)

    def test_unrelated_history(self):
        self.feature()
        orphan = git(self.repo, "commit-tree", "HEAD^{tree}", "-m", "orphan")
        git(self.repo, "update-ref", "refs/remotes/origin/main", orphan)
        message = self.issue_refusal(self.repo)
        self.assertIn("unrelated", message)
        self.assertIn("check origin/main", message)

    def test_git_error_keeps_command_and_stderr(self):
        args = ("rev-parse", "--verify", "missing-ref")
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            git(self.repo, *args)
        stderr = failed.exception.stderr.strip()
        self.assertTrue(stderr)
        with self.assertRaises(RuntimeError) as caught:
            gate.run_git(*args, cwd=self.repo)
        self.assertIn("git rev-parse --verify missing-ref", str(caught.exception))
        self.assertIn(f"stderr: {stderr}", str(caught.exception))

    def push_refusal(self, *, empty, dirty):
        head = self.feature(empty)
        if dirty:
            self.write("local notes.txt", "pending\n")
        self.assertEqual(bool(git(self.repo, "diff", "--name-only", self.base, head)), not empty)
        self.assertEqual(bool(git(self.repo, "status", "--porcelain")), dirty)
        self.addCleanup(os.chdir, os.getcwd())
        key = self.tmp / "fixture.key"
        key.write_bytes(b"test-key")
        payload = gate.hook_payload("git push origin HEAD", str(self.repo))
        err = io.StringIO()
        fixture = SimpleNamespace(work=self.repo, state=self.tmp)
        # The shared review names app.py. Only the empty diff has no such path.
        review = mock.patch.object(gate, "load_review") if empty else contextlib.nullcontext()
        with (mock.patch.object(gate, "KEY_PATH", key), review,
              mock.patch.dict(os.environ, HOOK_BLOCK_LOG_DIR=str(self.tmp)),
              mock.patch.object(sys, "stdin", io.StringIO(payload)), contextlib.redirect_stderr(err)):
            shared.Fixture.receipt_for(fixture, head, self.base)
            self.assertEqual(gate.hook(), 2, err.getvalue())
        message = err.getvalue()
        if dirty:
            self.assertIn("local notes.txt", message)
            self.assertIn("dirty worktree", message)
            self.assertIn("commit or move", message)
        else:
            self.assertNotIn("dirty worktree", message)
        if empty:
            self.assertIn("empty effective content delta", message)
            self.assertIn(self.base, message)
            self.assertIn(head, message)
            self.assertIn("commit a change", message)
        else:
            self.assertNotIn("empty effective content delta", message)

    def test_dirty_with_real_delta(self):
        self.push_refusal(empty=False, dirty=True)

    def test_clean_with_empty_delta(self):
        self.push_refusal(empty=True, dirty=False)

    def test_dirty_with_empty_delta(self):
        self.push_refusal(empty=True, dirty=True)

    def test_single_branch_clone_without_origin_main(self):
        self.feature()
        clone = self.tmp / "single"
        git(self.tmp, "clone", "--depth", "1", self.repo.as_uri(), str(clone))
        with self.assertRaises(RuntimeError) as caught:
            gate.repo_state(clone)
        self.assertIn("origin/main is missing", str(caught.exception))
        self.assertIn("git fetch origin +refs/heads/main:refs/remotes/origin/main",
                      str(caught.exception))

    def test_every_history_reader_names_the_shallow_cause(self):
        head = self.feature()
        Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-path", "shallow")
             ).write_text(head + "\n", encoding="utf-8")
        for reader in (gate.changed_files, gate.check_engineering_requirements,
                       gate.has_content_delta):
            with self.subTest(reader.__name__), self.assertRaises(RuntimeError) as caught:
                reader(self.repo, self.base, head)
            self.assertIn("git fetch --unshallow", str(caught.exception))

    def dirty_message(self, head):
        with self.assertRaises(ValueError) as caught:
            gate.check_candidate(self.repo, self.base, head)
        return str(caught.exception)

    def test_status_columns_are_kept(self):
        head = self.feature()
        self.write("app.py", "value = 2\n")
        self.assertIn("\n M app.py", self.dirty_message(head))
        git(self.repo, "add", "app.py")
        self.assertIn("\nM  app.py", self.dirty_message(head))

    def test_files_the_gate_ignores_are_not_listed(self):
        head = self.feature()
        self.write("app.py", "value = 2\n")
        self.write("sub/hidden.txt", "local\n")
        self.assertIn("sub/hidden.txt", self.dirty_message(head))
        git(self.repo, "config", "status.showUntrackedFiles", "no")
        message = self.dirty_message(head)
        self.assertIn("app.py", message)
        self.assertNotIn("hidden.txt", message)

    def test_a_long_list_is_cut_and_says_how_many_are_left(self):
        head = self.feature()
        for n in range(gate.DIRTY_SHOWN):
            self.write(f"deps/f{n:02}.txt", "x\n")
        self.assertNotIn("more", self.dirty_message(head))
        self.write("deps/g1.txt", "x\n")
        self.write("deps/g2.txt", "x\n")
        message = self.dirty_message(head)
        self.assertIn("... and 2 more", message)
        self.assertNotIn("g1.txt", message)

    def test_a_dirty_tree_is_still_named_when_the_content_cannot_be_read(self):
        head = self.feature()
        self.write("notes.txt", "x\n")
        for error in (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), RuntimeError("no merge base")):
            with self.subTest(error), mock.patch.object(gate, "changed_files", side_effect=error):
                message = self.dirty_message(head)
                self.assertIn("notes.txt", message)
                self.assertIn(str(error), message)

    def test_a_failed_second_status_read_keeps_the_first_list(self):
        self.feature()
        self.write("deps/a.txt", "x\n")
        real = subprocess.run

        def run(command, **kwargs):
            if "--untracked-files=all" in command:
                return subprocess.CompletedProcess(command, 128, "", "fatal: no")
            return real(command, **kwargs)
        with mock.patch.object(gate.subprocess, "run", run):
            self.assertEqual(gate.dirty_paths(self.repo), "?? deps/")

    def test_a_failed_diff_names_the_exact_command(self):
        head = self.feature()
        with self.assertRaises(RuntimeError) as caught, \
                mock.patch.object(gate, "merge_base_of", return_value="0" * 40):
            gate.changed_files(self.repo, self.base, head)
        self.assertIn(f"git diff --ignore-submodules=none --name-only -z {'0' * 40} {head} failed (exit 128), "
                      "stderr: fatal", str(caught.exception))

    def test_a_non_ascii_filename_is_a_real_change(self):
        self.write("caf\u00e9.txt", "menu\n")
        git(self.repo, "add", "caf\u00e9.txt")
        head = self.feature(empty=True)
        gate.check_candidate(self.repo, self.base, head)

    def test_a_spec_in_a_non_ascii_folder_is_still_checked(self):
        self.write("caf\u00e9/spec.md", "# plan\n")
        git(self.repo, "add", "caf\u00e9/spec.md")
        head = self.feature(empty=True)
        with self.assertRaises(ValueError) as caught:
            gate.check_engineering_requirements(self.repo, self.base, head)
        self.assertIn("caf\u00e9/spec.md", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
