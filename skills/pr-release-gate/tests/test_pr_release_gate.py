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

    def test_release_target_cannot_borrow_another_repo_receipt(self):
        self.assertEqual(
            gate.release_cwd("git -C /target/repo push origin feature", "/wrong/repo"),
            "/target/repo",
        )
        self.assertEqual(
            gate.release_cwd("cd /target/repo && git push", "/wrong/repo"),
            "/target/repo",
        )
        self.assertTrue(gate.GH_EXPLICIT_REPO.search("gh --repo CleanExpo/X pr create"))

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
            gate_path.write_text("print('gate')\n")
            settings = home / ".claude/settings.json"
            settings.write_text('{"hooks": {}}\n')
            hooks = home / ".config/git/hooks"
            hooks.mkdir(parents=True)
            old_hook = hooks / "pre-push"
            old_hook.write_text("#!/bin/sh\necho prior\n")
            old_hook.chmod(0o755)
            env = dict(os.environ, HOME=str(home))
            subprocess.run(
                ["python3", str(ROOT / "scripts/install_pr_release_gate.py")],
                env=env, check=True, text=True, capture_output=True,
            )
            preserved = hooks / "pre-push.before-pr-release-gate"
            self.assertEqual(preserved.read_text(), "#!/bin/sh\necho prior\n")
            self.assertIn(str(preserved), old_hook.read_text())


if __name__ == "__main__":
    unittest.main()
