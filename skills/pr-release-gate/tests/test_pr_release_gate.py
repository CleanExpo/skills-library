from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = load("pr_release_gate", ROOT / "scripts" / "pr_release_gate.py")


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True)
    return result.stdout.strip()


class GateTests(unittest.TestCase):
    def test_hook_protocol_drift_fails_closed(self):
        for payload in ("not-json", "{}", '{"tool_input": {}}'):
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=payload, text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 2, payload)
            self.assertIn("BLOCKED", result.stderr, payload)

    def test_release_matcher_catches_flag_reordering(self):
        commands = (
            "git push origin feature",
            "git -C /repo push --no-verify origin feature",
            "gh --repo CleanExpo/X pr create",
            "gh pr --repo CleanExpo/X ready 12",
            "cd /repo && gh pr merge 12",
        )
        for command in commands:
            self.assertTrue(gate.is_release_command(command), command)
        self.assertFalse(gate.is_release_command("git status --short"))

    def test_shell_indirection_fails_closed(self):
        cases = (
            'op=push; git "$op" --no-verify origin feature',
            'op=create; gh pr "$op"',
            'op=create; gh pr "$op" --title status',
            'op=ready; gh pr "$op" 12 --comment review',
            'op=merge; gh pr "$op" 12 --subject edit',
            'gh pr view "$(gh pr create --draft)"',
            'gh pr checks "$(gh pr ready 12)"',
            'gh pr status "$(gh pr merge 12)"',
            'gh pr view "`gh pr create --draft`"',
            "gh pr view 12\ngh pr create --draft",
            "gh pr checks 12\r\ngh pr ready 12",
            "gh pr status\ngh pr merge 12",
        )
        for command in cases:
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 2, command)
        for command in ("gh pr view 12", "gh pr checks 12", "gh pr close 12"):
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, command)
        for command in (
            "gh pr view 12 && gh pr create --draft",
            "gh pr checks 12; gh pr ready 12",
            "gh pr status | gh pr merge 12",
        ):
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 2, command)
        quoted_view = subprocess.run(
            ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
            input=json.dumps({"tool_name": "Bash", "tool_input": {
                "command": "gh pr view 12 --json 'number|title'",
            }}), text=True, capture_output=True, check=False,
        )
        self.assertEqual(quoted_view.returncode, 0)
        self.assertEqual(
            gate.literal_gh_pr_actions("gh pr create --title 'alpha; beta'"),
            ["create"],
        )
        for command in ("git fetch --force", "git branch -f replacement"):
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, command)

    def test_release_target_cannot_borrow_another_repo_receipt(self):
        self.assertEqual(
            gate.release_targets("git -C /target/repo push origin feature", "/wrong/repo"),
            ["/target/repo"],
        )
        self.assertEqual(
            gate.release_targets("cd /target/repo && git push", "/wrong/repo"),
            [],
        )
        self.assertTrue(gate.GH_EXPLICIT_REPO.search("gh --repo CleanExpo/X pr create"))
        self.assertEqual(
            gate.release_targets(
                "cd /target-b && gh pr create; cd /receipt-a && gh pr view 12",
                "/default",
            ),
            [],
        )
        self.assertEqual(
            gate.release_targets("cd subdir && gh pr create", "/target-repo"),
            [],
        )
        self.assertEqual(
            gate.release_targets("cd subdir && cd nested && gh pr ready 12", "/target-repo"),
            [],
        )
        self.assertEqual(
            gate.release_targets("git -C subdir push origin feature", "/target-repo"),
            ["/target-repo/subdir"],
        )
        for command in (
            "false && cd /receipt-b; gh pr create --draft",
            "true || cd /receipt-b; gh pr ready 12",
            "(cd /target-b && gh pr create --draft)",
            "pushd /target-b && gh pr create --draft",
        ):
            self.assertEqual(gate.release_targets(command, "/runtime-a"), [], command)
        for command in (
            "gh -RCleanExpo/X pr create --draft",
            "gh --repo=CleanExpo/X pr ready 12",
            "GH_REPO=CleanExpo/X gh pr create",
            "GH_REPO='CleanExpo/X' gh pr ready 12",
            "env GH_REPO=CleanExpo/X gh pr merge 12",
        ):
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=payload, text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 2, command)
            self.assertIn("target repo", result.stderr, command)
        inherited = subprocess.run(
            ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "gh pr create"}}),
            text=True, capture_output=True, check=False,
            env=dict(os.environ, GH_REPO="CleanExpo/X"),
        )
        self.assertEqual(inherited.returncode, 2)
        for command in (
            "GIT_DIR=/target/.git git push origin feature",
            "env GIT_WORK_TREE=/target git push origin feature",
            "git --git-dir=/target/.git push origin feature",
        ):
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 2, command)
            self.assertIn("target-directory", result.stderr, command)

    def test_effective_delta_rejects_squash_equivalent_stale_branch(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "config", "user.name", "Test")
            (repo / "candidate.txt").write_text("old\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "base")
            git(repo, "branch", "feature")
            git(repo, "switch", "-q", "feature")
            (repo / "candidate.txt").write_text("landed\n")
            git(repo, "commit", "-qam", "feature change")
            feature = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-q", "main")
            (repo / "candidate.txt").write_text("landed\n")
            (repo / "later.txt").write_text("main moved\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "squash equivalent plus later work")
            main = git(repo, "rev-parse", "HEAD")
            self.assertFalse(gate.has_content_delta(repo, main, feature))

    def test_unsigned_forged_receipt_is_rejected(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "config", "user.name", "Test")
            (repo / "base.txt").write_text("base\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "base")
            git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
            git(repo, "switch", "-qc", "feature")
            (repo / "change.txt").write_text("change\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "change")
            head = git(repo, "rev-parse", "HEAD")
            base = git(repo, "rev-parse", "origin/main")
            review = repo / "review.json"
            review.write_text(json.dumps({
                "schema": 1, "implementation_agent": "codex",
                "reviewer_agent": "invented-reviewer", "reviewer_session_id": "fake",
                "base_sha": base, "head_sha": head, "verdict": "PASS",
                "blocking_findings": [],
                "reviewed_dimensions": list(gate.REQUIRED_DIMENSIONS),
                "reviewed_at": datetime.now(timezone.utc).isoformat(),
            }))
            forged = {
                "schema": 1, "root": str(repo), "head_sha": head, "base_sha": base,
                "primary_agent": "codex", "reviewer_agent": "invented-reviewer",
                "reviewer_session_id": "fake", "review_report_path": str(review),
                "review_report_sha256": "fake", "tests": [{"command": "false", "exit_code": 0}],
                "issued_at": datetime.now(timezone.utc).isoformat(),
            }
            gate.receipt_path(repo).write_text(json.dumps(forged))
            old_key = gate.KEY_PATH
            gate.KEY_PATH = repo / "key"
            gate.KEY_PATH.write_bytes(b"test-key")
            try:
                with self.assertRaisesRegex(ValueError, "signature"):
                    gate.verify_receipt(repo, rerun_tests=False)
            finally:
                gate.KEY_PATH = old_key

    def test_installer_preserves_prior_hook(self):
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw)
            gate_path = home / ".claude/skills/pr-release-gate/scripts/pr_release_gate.py"
            gate_path.parent.mkdir(parents=True)
            marker = home / "gate-ran"
            gate_path.write_text(
                "from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('yes')\n"
            )
            settings = home / ".claude/settings.json"
            settings.write_text('{"hooks": {}}\n')
            prior_hooks = home / "custom-hooks"
            prior_hooks.mkdir(parents=True)
            old_hook = prior_hooks / "pre-push"
            old_hook.write_text("#!/bin/sh\ncat >/dev/null\n")
            old_hook.chmod(0o755)
            hook_tmp = home / "tmp"
            hook_tmp.mkdir()
            env = dict(os.environ, HOME=str(home), TMPDIR=str(hook_tmp))
            subprocess.run(
                ["git", "config", "--global", "core.hooksPath", str(prior_hooks)],
                env=env, check=True,
            )
            subprocess.run(
                ["python3", str(ROOT / "scripts/install_pr_release_gate.py")],
                env=env, check=True, text=True, capture_output=True,
            )
            preserved = prior_hooks / "pre-push.before-pr-release-gate"
            self.assertEqual(preserved.read_text(), "#!/bin/sh\ncat >/dev/null\n")
            installed = prior_hooks / "pre-push"
            self.assertIn(str(preserved), installed.read_text())
            self.assertIn('cat > "$payload"', installed.read_text())
            self.assertIn('< "$payload"', installed.read_text())
            repo = home / "repo"
            repo.mkdir()
            git(repo, "init", "-q")
            push_line = "refs/heads/feature " + "1" * 40 + " refs/heads/feature " + "0" * 40 + "\n"
            subprocess.run(
                [str(installed), "origin", "unused"], cwd=repo, env=env,
                input=push_line, text=True, check=True,
            )
            self.assertEqual(marker.read_text(), "yes")
            self.assertEqual(
                subprocess.run(
                    ["git", "config", "--global", "--get", "core.hooksPath"],
                    env=env, text=True, capture_output=True, check=True,
                ).stdout.strip(),
                str(prior_hooks),
            )
            self.assertFalse(list(hook_tmp.glob("pr-release-gate.*")))

    def test_installer_rejects_relative_global_hooks_path(self):
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw)
            gate_path = home / ".claude/skills/pr-release-gate/scripts/pr_release_gate.py"
            gate_path.parent.mkdir(parents=True)
            gate_path.write_text("print('gate')\n")
            settings = home / ".claude/settings.json"
            settings.write_text('{"hooks": {}}\n')
            env = dict(os.environ, HOME=str(home))
            subprocess.run(
                ["git", "config", "--global", "core.hooksPath", ".githooks"],
                env=env, check=True,
            )
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/install_pr_release_gate.py")],
                env=env, text=True, capture_output=True, check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("relative global core.hooksPath", result.stderr)


REPO = "/tmp/some-repo"


class ReceiptVerificationEnvTests(unittest.TestCase):
    """The receipt's tests are re-run from inside the push hook, where git has already
    exported GIT_DIR. Inheriting it pointed every `git` call in those suites at the
    pushing repository instead of their own fixtures, so two suites that had just passed
    came back red and the gate blocked a release that was green.
    """

    def test_git_redirect_vars_are_stripped(self):
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_QUARANTINE_PATH"):
            self.assertIn(name, gate.GIT_REDIRECT_VARS, name)
        polluted = dict(os.environ, GIT_DIR="/somewhere/.git", GIT_WORK_TREE="/somewhere")
        original = os.environ.copy()
        os.environ.update({"GIT_DIR": "/somewhere/.git", "GIT_WORK_TREE": "/somewhere"})
        try:
            cleaned = gate.clean_test_env()
        finally:
            os.environ.clear()
            os.environ.update(original)
        self.assertNotIn("GIT_DIR", cleaned)
        self.assertNotIn("GIT_WORK_TREE", cleaned)
        self.assertEqual(cleaned.get("PATH"), polluted.get("PATH"),
                         "stripping went too far and removed the ambient PATH")

    def test_a_receipt_test_runs_without_an_inherited_git_dir(self):
        """End to end: the command a receipt re-runs must not see GIT_DIR.

        Asserted on the command's own view of the environment, not on the helper, so a
        future change that stops passing `env=` is caught.
        """
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe.sh"
            probe.write_text('#!/bin/sh\ntest -z "$GIT_DIR" || exit 3\n')
            probe.chmod(0o755)
            original = os.environ.copy()
            os.environ["GIT_DIR"] = "/somewhere/.git"
            try:
                gate.run_tests(Path(tmp), [{"command": str(probe), "exit_code": 0}])
            finally:
                os.environ.clear()
                os.environ.update(original)


class ExemptionMarkerTests(unittest.TestCase):
    """#30/#31 — who may skip the receipt chain, and how the gate knows.

    #30: the gate exempted `skills-library`, the repository that ships it, and returned
    0 in silence. What replaced that was a classifier over git remotes, and seven review
    rounds took it apart without converging — blocker counts 2, 2, (refused), 3, 3, 1, 3
    — each finding a URL or remote form the previous rule had not considered.

    So the repository declares itself, and the declaration must be committed. These
    tests pin the two halves that matter: a declaration nobody committed does not count,
    and a declaration does not travel to some other repository named in the command.
    """

    def _repo(self, parent: Path, name: str, marker: str | None = None) -> Path:
        """A git repo with one commit; `marker` is 'committed', 'untracked' or None."""
        repo = parent / name
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
        (repo / "README").write_text("x\n")
        subprocess.run(["git", "add", "README"], cwd=repo, check=True)
        if marker == "committed":
            (repo / gate.EXEMPT_MARKER).write_text("notes vault: no release flow\n")
            subprocess.run(["git", "add", gate.EXEMPT_MARKER], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
        if marker == "untracked":
            (repo / gate.EXEMPT_MARKER).write_text("not committed\n")
        return repo

    def test_this_repository_is_not_exempt(self):
        """The repo that ships the gate carries no marker, so it is subject to it."""
        self.assertFalse(gate.declares_exemption(ROOT.parents[1]),
                         "the repository that ships the release gate declares itself exempt")

    def test_a_repository_without_a_marker_is_not_exempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(gate.vault_exemption(self._repo(Path(tmp), "plain")))

    def test_an_uncommitted_marker_does_not_exempt(self):
        """Presence at HEAD, not on disk.

        A marker that is merely present could be created to slip one push through and
        removed after, leaving nothing in any diff. Committing it puts the declaration
        in the history where it can be read.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp), "sneaky", marker="untracked")
            self.assertTrue((repo / gate.EXEMPT_MARKER).exists(), "fixture is wrong")
            self.assertFalse(gate.vault_exemption(repo),
                             "an uncommitted marker exempted the repository")

    def test_a_staged_but_uncommitted_marker_does_not_exempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp), "staged", marker="untracked")
            subprocess.run(["git", "add", gate.EXEMPT_MARKER], cwd=repo, check=True)
            self.assertFalse(gate.vault_exemption(repo),
                             "a staged marker exempted the repository before it was committed")

    def test_a_committed_marker_exempts_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp), "vault", marker="committed")
            captured = io.StringIO()
            with contextlib.redirect_stderr(captured):
                self.assertTrue(gate.vault_exemption(repo))
            self.assertIn("EXEMPT", captured.getvalue(),
                          "an exemption that returns 0 silently is unreviewable")

    def test_a_committed_directory_is_not_a_declaration(self):
        """P1 (review 2026-08-09) — `cat-file -e` resolves trees as happily as blobs.

        A committed DIRECTORY named `.pr-release-gate-exempt`, with anything inside it,
        resolved and exempted the repository. A declaration is a file, so the object
        type is checked rather than its mere existence.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp), "dir-marker")
            (repo / gate.EXEMPT_MARKER).mkdir()
            (repo / gate.EXEMPT_MARKER / "keep").write_text("x\n")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "dir"], cwd=repo, check=True)
            self.assertFalse(gate.declares_exemption(repo),
                             "a committed directory was accepted as a declaration")

    def test_a_committed_symlink_is_not_a_declaration(self):
        """P1 (review 2026-08-09) — a symlink is mode 120000 but object type `blob`.

        Checking the type alone accepted one, so a link committed under the marker name
        — pointing anywhere at all — counted as a declaration. The tree ENTRY mode is
        what distinguishes a file from a link.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp), "link-marker")
            (repo / "elsewhere").write_text("not a declaration\n")
            (repo / gate.EXEMPT_MARKER).symlink_to("elsewhere")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "link"], cwd=repo, check=True)
            mode = subprocess.run(["git", "ls-tree", "HEAD", "--", gate.EXEMPT_MARKER],
                                  cwd=repo, capture_output=True, text=True).stdout.split()
            self.assertEqual(mode[0], "120000", "fixture did not commit a symlink")
            self.assertFalse(gate.declares_exemption(repo),
                             "a committed symlink was accepted as a declaration")

    def test_a_replace_ref_cannot_forge_a_declaration(self):
        """P1 (review 2026-08-09) — the lookup honoured `refs/replace`.

        A replacement ref can substitute one commit for another during traversal, so a
        repository whose real HEAD carries no marker could present a replaced HEAD that
        does. The declaration must be in the actual commit.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp), "replaced")
            real_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo,
                                       capture_output=True, text=True).stdout.strip()
            (repo / gate.EXEMPT_MARKER).write_text("declared\n")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "declared"], cwd=repo, check=True)
            declared = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo,
                                      capture_output=True, text=True).stdout.strip()
            subprocess.run(["git", "reset", "-q", "--hard", real_head], cwd=repo, check=True)
            subprocess.run(["git", "replace", real_head, declared], cwd=repo, check=True)
            self.assertFalse(gate.declares_exemption(repo),
                             "a refs/replace substitution forged a declaration")

    def test_a_bare_repository_can_declare_itself(self):
        """P1 (review 2026-08-09) — `--show-toplevel` fails without a worktree.

        A bare repository carrying a committed marker was refused before the exemption
        was ever evaluated, blocking a declared repository on a lookup it is exempt
        from needing.
        """
        with tempfile.TemporaryDirectory() as tmp:
            source = self._repo(Path(tmp), "src", marker="committed")
            bare = Path(tmp) / "bare.git"
            subprocess.run(["git", "clone", "-q", "--bare", str(source), str(bare)],
                           check=True)
            self.assertTrue(gate.declares_exemption(bare),
                            "a bare repository's committed marker was not seen")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(gate.verify_receipt(bare), 0,
                                 "a declared bare repository was refused")

    def test_a_declared_repository_is_exempt_for_its_pushes(self):
        """SCOPE, pinned deliberately rather than left to be rediscovered.

        A previous revision also refused the exemption when the command contained a
        URL-shaped token. Review found that grammar wrong in both directions — it missed
        local paths and `file://`, and misread an ordinary dotted refspec such as
        `release.candidate:refs/heads/x` as a repository — and, decisively, refusing it
        in the hook fell through to `verify_receipt`, which asked again without the
        command and returned 0, so the check decided nothing.

        Declaring a repository is a committed, reviewable act, and it is trusted for its
        own pushes. The repositories that matter here declare nothing and are gated
        unconditionally, which `test_this_repository_is_not_exempt` pins.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp), "vault", marker="committed")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertTrue(gate.vault_exemption(repo))

    def test_the_exemption_has_exactly_one_decision_point(self):
        """The hook must not decide the exemption separately from `verify_receipt`.

        It used to, and the two disagreed: the hook refused, then fell through to
        `verify_receipt`, which allowed. Two places deciding one thing is how #30
        acquired its duplicate in the first place.
        """
        source = (ROOT / "scripts" / "pr_release_gate.py").read_text()
        calls = [line for line in source.splitlines()
                 if "vault_exemption(" in line and not line.lstrip().startswith("#")
                 and "def vault_exemption" not in line]
        self.assertEqual(len(calls), 1,
                         f"vault_exemption is consulted in {len(calls)} places: {calls}")
        self.assertIn("verify_receipt", source[:source.index(calls[0])].rsplit("def ", 1)[-1],
                      "the single call site is not inside verify_receipt")

    def test_push_hook_does_not_exempt_a_repository_without_a_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp), "plain")
            payload = json.dumps({"tool_input": {"command": f'git -C "{repo}" push origin main'}})
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=payload, text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertNotIn("EXEMPT", result.stderr)

    def test_push_hook_exempts_a_declared_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp), "vault", marker="committed")
            payload = json.dumps({"tool_input": {"command": f'git -C "{repo}" push origin main'}})
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=payload, text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("EXEMPT", result.stderr)


class CommandClassificationTests(unittest.TestCase):
    """Regression cover for 06/08/2026: a trailing `2>&1` split one command into two segments,
    so every real push was rejected as a compound command; and the word "push" inside a quoted
    commit message routed ordinary commits into the release path and blocked them too."""

    def test_redirections_do_not_split_a_single_command(self):
        for command in (
            "git push 2>&1",
            "git push origin feature 2>&1",
            "git push --set-upstream origin feature 2>&1",
            "git push > /tmp/out.log 2>&1",
            "git push &> /tmp/out.log",
            "git push 2>&-",
            f"git -C {REPO} push 2>&1",
        ):
            with self.subTest(command=command):
                self.assertEqual(len(gate.shell_segments(command)), 1)
                self.assertEqual(len(gate.release_targets(command, REPO)), 1)

    def test_chained_commands_still_yield_no_target(self):
        for command in (
            "cd /tmp && git push",
            "git push && gh pr merge 1",
            'git commit -m "x" && git push origin main',
            "git push | tee log",
            "git push; gh pr create",
        ):
            with self.subTest(command=command):
                self.assertEqual(gate.release_targets(command, REPO), [])

    def test_quoted_push_in_a_commit_message_is_not_a_push(self):
        for command in (
            'git commit -m "never auto-push a non-sync commit"',
            'git -C /tmp commit -m "only sync commits may be auto-pushed" 2>&1',
            'git commit -m "guard the git push line in the script"',
        ):
            with self.subTest(command=command):
                self.assertFalse(gate.is_push_invocation(command))
        # The regex prefilter really does match these, so the token check is what saves them.
        self.assertTrue(gate.GIT_PUSH.search('git commit -m "never auto-push a commit"'))
        self.assertTrue(gate.GIT_PUSH.search('git commit -m "guard the git push line"'))

    def test_real_pushes_are_still_detected(self):
        for command in (
            "git push",
            "git push origin feature 2>&1",
            f"git -C {REPO} push",
            'git commit -m "x" && git push origin main',
        ):
            with self.subTest(command=command):
                self.assertTrue(gate.is_push_invocation(command))

    def test_unlexable_command_fails_closed_as_a_push(self):
        command = 'git push "unterminated'
        self.assertEqual(gate.shell_segments(command), [])
        self.assertTrue(gate.is_push_invocation(command))
        self.assertEqual(gate.release_targets(command, REPO), [])


if __name__ == "__main__":
    unittest.main()
