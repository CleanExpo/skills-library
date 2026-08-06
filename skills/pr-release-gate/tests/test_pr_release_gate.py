from __future__ import annotations

import importlib.util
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
