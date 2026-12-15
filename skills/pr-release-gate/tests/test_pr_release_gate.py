from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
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

# These fixtures have a hand-written refs/remotes/origin/main and no origin remote to fetch.
# `issue` fetches main through one owner, fetch_origin_main; its own tests (with a real
# bare origin) are in test_issue_merged_with_main.py. Here it returns the fixture's ref.
gate.fetch_origin_main = lambda root: subprocess.run(
    ["git", "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"], cwd=root,
    check=True, capture_output=True, text=True).stdout.strip()
mutant_cases = load("mutant_cases", ROOT / "tests" / "mutant_cases.py")
PNPM_INSTALL = "pnpm install --frozen-lockfile --config.confirm-modules-purge=false"

# Every test here that issues a receipt would otherwise depend on this machine's free disk
# (RA-7876). The floor has its own tests below, which set it explicitly.
os.environ.setdefault("PR_RELEASE_GATE_MIN_FREE_GB", "0")


def passing_checklist(mutated_file: str) -> list[dict]:
    """Every item PASS; mutation-control carries the structured record RA-7876 requires."""
    items = []
    for name in sorted(gate.REVIEW_CHECKLIST):
        item = {"id": name, "verdict": "PASS", "evidence": f"discharged {name}"}
        if name == "mutation-control":
            item["mutants"] = [{**mutant_cases.GOOD, "file": mutated_file}]
        items.append(item)
    return items


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True)
    return result.stdout.strip()


def isolate_mirror_home(test: unittest.TestCase) -> Path:
    """Point HOME at an empty directory for the rest of `test`.

    ci_mirror.py keeps its one-at-a-time lock under HOME. With the real HOME, a fixture
    mirror waited for every live mirror on the machine, so a pre-push run of this suite
    sat 15 min behind a real release (16/10/2026).

    An empty HOME also has no sweep stamp, so every fixture mirror ran the hourly stale
    sweep over the machine's real temp dirs: on the Mini, listing the Storage Unit's
    shared temp dir took over 60 s and the lock test timed out (27/10/2026). Sweeping is
    the live mirror's job, never a fixture's."""
    import yaml  # an empty HOME hides user site-packages, so hand the child yaml's path
    home = tempfile.TemporaryDirectory()
    test.addCleanup(home.cleanup)
    yaml_dir = str(Path(yaml.__file__).resolve().parent.parent)
    patch = {"CI_MIRROR_STALE_HOURS": "0",
             "HOME": home.name,
             "USERPROFILE": home.name,  # Windows reads this one (UNI-3643)
             "PYTHONPATH": os.pathsep.join(p for p in (yaml_dir, os.environ.get("PYTHONPATH")) if p)}
    old = {k: os.environ.get(k) for k in patch}
    os.environ.update(patch)

    def restore():
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    test.addCleanup(restore)
    return Path(home.name)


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
            old_key, old_reused = gate.KEY_PATH, gate.ensure_branch_not_reused
            gate.KEY_PATH = repo / "key"
            gate.KEY_PATH.write_bytes(b"test-key")
            # This repo has no GitHub remote, so the push-time PR-history read (its own tests:
            # test_push_refuses_merged_branch.py) is stubbed to reach the signature check.
            gate.ensure_branch_not_reused = lambda root, *_: None
            try:
                with self.assertRaisesRegex(ValueError, "signature"):
                    gate.verify_receipt(repo, rerun_tests=False)
            finally:
                gate.KEY_PATH, gate.ensure_branch_not_reused = old_key, old_reused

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
            # The pre-push hook reaches the gate through the release-copy launcher (UNI-3944).
            launcher = home / ".claude-release/release_copy.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_text(gate_path.read_text())
            settings = home / ".claude/settings.json"
            settings.write_text('{"hooks": {}}\n')
            prior_hooks = home / "custom-hooks"
            prior_hooks.mkdir(parents=True)
            old_hook = prior_hooks / "pre-push"
            old_hook.write_text("#!/bin/sh\ncat >/dev/null\n")
            old_hook.chmod(0o755)
            hook_tmp = home / "tmp"
            hook_tmp.mkdir()
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), TMPDIR=str(hook_tmp))
            subprocess.run(
                ["git", "config", "--global", "core.hooksPath", str(prior_hooks)],
                env=env, check=True,
            )
            subprocess.run(
                ["python3", str(ROOT / "scripts/install_pr_release_gate.py")],
                env=env, check=True, text=True, capture_output=True,
            )
            # The installer runs the gate once to ask what it serves; only the push may count.
            marker.unlink(missing_ok=True)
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
            launcher = home / ".claude-release/release_copy.py"  # UNI-3944
            launcher.parent.mkdir(parents=True)
            launcher.write_text("print('launcher')\n")
            settings = home / ".claude/settings.json"
            settings.write_text('{"hooks": {}}\n')
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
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


class InstallClaudeHookTests(unittest.TestCase):
    """install_claude_hook() re-run over an existing settings.json (RA-7791)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.installer = load("install_pr_release_gate", ROOT / "scripts" / "install_pr_release_gate.py")
        # No space, so the unquoted form is a valid command. Not under `base`: the Mac
        # mini's TMPDIR is on "/Volumes/Mini Mini 2T Storage", which made it two commands.
        self.installer.GATE = Path("/opt/pr-release-gate-test/pr_release_gate.py")
        self.installer.SETTINGS = base / "settings.json"
        # These cases are about which entry counts as the gate, for a gate that serves every
        # tool. Which matcher fits which installed gate is tested in test_hook_matchers.py.
        self.installer.PROBE = lambda command: True

    def tearDown(self):
        self.tmp.cleanup()

    def pre_tool_use(self, command: str, matcher: str = "Bash") -> list:
        entry = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
        self.installer.SETTINGS.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}))
        self.installer.install_claude_hook()
        return json.loads(self.installer.SETTINGS.read_text())["hooks"]["PreToolUse"]

    def test_an_unquoted_gate_entry_counts_as_installed(self):
        # an entry from before GATE was quoted gained a twin, and the gate ran twice per call
        # (UNI-3634: it is moved to the one matcher, so it has no twin under the old one either)
        for word, want in (("hook", [self.installer.MATCHER]),
                           ("verify", ["Bash", self.installer.MATCHER])):
            pre = self.pre_tool_use(f"/usr/bin/env python3 {self.installer.GATE} {word}")
            self.assertEqual([item["matcher"] for item in pre], want, word)

    def test_a_gate_entry_under_another_matcher_does_not_count(self):
        # Cursor round 1 P1: the gate under "Read" stopped the Bash entry being added at all
        pre = self.pre_tool_use(f"/usr/bin/env python3 {self.installer.GATE} hook", matcher="Read")
        self.assertEqual([item["matcher"] for item in pre], ["Read", self.installer.MATCHER])

    def test_non_ascii_settings_survive_the_rewrite(self):
        self.pre_tool_use("echo 'a — b'")
        self.assertIn("a — b", self.installer.SETTINGS.read_text(encoding="utf-8"))


REPO = "/tmp/some-repo"


class HeadGithubProblemsTests(unittest.TestCase):
    """A PR opens only after GitHub itself ran the exact head green (25/09/2026)."""

    def fake(self, runs, jobs=None, workflows=None):
        jobs = jobs or {}
        for run in runs:  # a run is a GitHub Actions run unless the test says otherwise
            run.setdefault("app", {"slug": "github-actions"})

        def api(path, cwd):
            if "/check-runs" in path:
                return {"check_runs": runs}
            if "/actions/runs?" in path:
                return {"total_count": len(workflows or []), "workflow_runs": workflows or []}
            return jobs[int(path.rsplit("/", 1)[1])]
        return api

    @staticmethod
    def suite(run_id, suite_id, name, conclusion, status="completed"):
        return {"id": run_id, "name": name, "status": status, "conclusion": conclusion,
                "check_suite": {"id": suite_id}}

    @staticmethod
    def workflow(suite_id, created_at, workflow_id=77):
        return {"id": suite_id, "check_suite_id": suite_id, "workflow_id": workflow_id, "created_at": created_at}

    def test_no_runs_for_the_head_refuses(self):
        self.assertIn("no checks", gate.head_github_problems("a" * 40, ".", self.fake([]))[0])

    def no_checks_message(self, workflows, declared=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", "-b", "feat/x", str(root)], check=True)
            (root / ".github" / "workflows").mkdir(parents=True)
            for name, text in workflows.items():
                (root / ".github" / "workflows" / name).write_text(text)
            if declared is not None:
                (root / ".github" / "pr-release-gate-dispatch").write_text(declared)
            return gate.head_github_problems("a" * 40, str(root), self.fake([]))

    def test_no_runs_names_only_the_declared_workflows(self):
        # RA-7903: a repo whose workflows skip branch pushes never gets a run from a push.
        pr_and_dispatch = "on: [pull_request, workflow_dispatch]\n"
        problems = self.no_checks_message(
            {"fail-open.yml": pr_and_dispatch, "deploy.yml": pr_and_dispatch},
            declared="# safe to start by hand\nfail-open.yml\n\nmissing.yml\n../pr-release-gate-dispatch\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("no checks", problems[0])
        self.assertIn("gh workflow run fail-open.yml --ref feat/x", problems[0])
        # Undeclared is never named, however check-like its triggers look.
        self.assertNotIn("deploy.yml", problems[0])
        # A declared name that is not an existing workflow file, or is a path, is dropped.
        self.assertNotIn("missing.yml", problems[0])
        # `../pr-release-gate-dispatch` exists (it is the declaration itself) but is a path.
        self.assertNotIn("../", problems[0])

    def test_no_runs_undeclared_names_nothing_but_says_how(self):
        problems = self.no_checks_message({"deploy.yml": "on: [pull_request, workflow_dispatch]\n"})
        self.assertIn("gh workflow run <file> --ref feat/x", problems[0])
        self.assertIn(".github/pr-release-gate-dispatch", problems[0])
        self.assertNotIn("deploy.yml", problems[0])

    def test_no_runs_with_an_unreadable_declaration_still_refuses_plainly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", "-b", "feat/x", str(root)], check=True)
            (root / ".github").mkdir()
            (root / ".github" / "pr-release-gate-dispatch").write_bytes(b"\xff\xfe")
            problems = gate.head_github_problems("a" * 40, str(root), self.fake([]))
        self.assertIn("no checks", problems[0])
        self.assertIn("gh workflow run <file> --ref feat/x", problems[0])

    def test_no_runs_quotes_a_declared_name_so_the_hint_is_safe_to_paste(self):
        problems = self.no_checks_message({"a;touch pwned.yml": "on: workflow_dispatch\n"},
                                          declared="a;touch pwned.yml\n")
        self.assertIn("gh workflow run 'a;touch pwned.yml' --ref feat/x", problems[0])

    def test_a_red_dispatched_run_still_refuses(self):
        # The hint lowers no bar: a dispatched run is judged like any other.
        runs = [{"id": 9, "name": "Fail-Open Check", "status": "completed", "conclusion": "failure"}]
        problems = gate.head_github_problems(
            "a" * 40, ".", self.fake(runs, {9: {"steps": [{"name": "t"}], "runner_name": "gh"}}))
        self.assertEqual(problems, ["Fail-Open Check: FAILURE"])

    def test_a_job_github_never_started_refuses_and_says_why(self):
        runs = [{"id": 7, "name": "checks", "status": "completed", "conclusion": "failure"}]
        problems = gate.head_github_problems("a" * 40, ".", self.fake(runs, {7: {"steps": [], "runner_name": ""}}))
        self.assertIn("never started", problems[0])

    def test_a_job_that_ran_and_failed_refuses(self):
        runs = [{"id": 8, "name": "checks", "status": "completed", "conclusion": "failure"}]
        problems = gate.head_github_problems(
            "a" * 40, ".", self.fake(runs, {8: {"steps": [{"name": "t"}], "runner_name": "mini"}}))
        self.assertEqual(problems, ["checks: FAILURE"])

    def test_a_pending_run_refuses(self):
        runs = [{"id": 9, "name": "installer", "status": "in_progress", "conclusion": None}]
        self.assertIn("still in_progress", gate.head_github_problems("a" * 40, ".", self.fake(runs))[0])

    def test_all_green_or_skipped_is_allowed(self):
        runs = [{"id": 1, "name": "checks", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "estate-sync-windows", "status": "completed", "conclusion": "skipped"}]
        self.assertEqual(gate.head_github_problems("a" * 40, ".", self.fake(runs)), [])

    def test_a_cancelled_run_rerun_green_is_superseded(self):
        # 28/11/2026, Pi-Dev-Ops #1039: a duplicate dispatch was cancelled, then the same check
        # ran again green on the same head. GitHub shows the head green; the gate refused on
        # the cancelled one. A cancelled run with a LATER run of the same name is history.
        # The rule is pr_merge_ready.superseded: same check, same workflow, later trigger, green.
        runs = [self.suite(10, 100, "checks", "cancelled"), self.suite(11, 101, "checks", "success")]
        wf = [self.workflow(100, "2026-11-28T05:00:00Z"), self.workflow(101, "2026-11-28T05:01:00Z")]
        self.assertEqual(gate.head_github_problems("a" * 40, ".", self.fake(runs, workflows=wf)), [])

    def test_a_cancelled_run_with_no_later_run_still_refuses(self):
        runs = [self.suite(10, 100, "checks", "cancelled"), self.suite(12, 102, "other", "success")]
        wf = [self.workflow(100, "2026-11-28T05:00:00Z"), self.workflow(102, "2026-11-28T05:01:00Z")]
        problems = gate.head_github_problems("a" * 40, ".", self.fake(
            runs, {10: {"steps": [{"name": "t"}], "runner_name": "gh"}}, workflows=wf))
        self.assertEqual(problems, ["checks: CANCELLED"])

    def test_a_cancelled_run_whose_rerun_is_pending_still_refuses(self):
        runs = [self.suite(10, 100, "checks", "cancelled"),
                self.suite(11, 101, "checks", None, status="in_progress")]
        wf = [self.workflow(100, "2026-11-28T05:00:00Z"), self.workflow(101, "2026-11-28T05:01:00Z")]
        problems = gate.head_github_problems("a" * 40, ".", self.fake(
            runs, {10: {"steps": [{"name": "t"}], "runner_name": "gh"}}, workflows=wf))
        self.assertIn("checks: still in_progress", problems)

    def test_an_earlier_triggered_green_never_supersedes_a_later_cancelled_run(self):
        runs = [self.suite(11, 101, "checks", "cancelled"), self.suite(10, 100, "checks", "success")]
        wf = [self.workflow(100, "2026-11-28T05:00:00Z"), self.workflow(101, "2026-11-28T05:01:00Z")]
        problems = gate.head_github_problems("a" * 40, ".", self.fake(
            runs, {11: {"steps": [{"name": "t"}], "runner_name": "gh"}}, workflows=wf))
        self.assertEqual(problems, ["checks: CANCELLED"])

    def test_a_green_from_another_workflow_never_supersedes(self):
        runs = [self.suite(10, 100, "checks", "cancelled"), self.suite(11, 101, "checks", "success")]
        wf = [self.workflow(100, "2026-11-28T05:00:00Z"),
              self.workflow(101, "2026-11-28T05:01:00Z", workflow_id=88)]
        problems = gate.head_github_problems("a" * 40, ".", self.fake(
            runs, {10: {"steps": [{"name": "t"}], "runner_name": "gh"}}, workflows=wf))
        self.assertEqual(problems, ["checks: CANCELLED"])

    def test_an_unreadable_workflow_list_supersedes_nothing(self):
        runs = [self.suite(10, 100, "checks", "cancelled"), self.suite(11, 101, "checks", "success")]
        problems = gate.head_github_problems("a" * 40, ".", self.fake(
            runs, {10: {"steps": [{"name": "t"}], "runner_name": "gh"}}, workflows=None))
        self.assertEqual(problems, ["checks: CANCELLED"])

    def test_another_apps_green_is_not_proof_github_ran_the_head(self):
        runs = [{"id": 3, "name": "Cursor Bugbot", "status": "completed", "conclusion": "success",
                 "app": {"slug": "cursor"}}]
        self.assertIn("no GitHub Actions run",
                      gate.head_github_problems("a" * 40, ".", self.fake(runs))[0])

    def test_only_another_apps_result_still_names_the_declared_checks(self):
        # Pi-Dev-Ops: Vercel and Railway report on every push, so the head is never empty and
        # this is the refusal an agent sees. It must carry the same dispatch advice (RA-7903).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", "-b", "feat/x", str(root)], check=True)
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / ".github" / "workflows" / "fail-open.yml").write_text("on: workflow_dispatch\n")
            (root / ".github" / "pr-release-gate-dispatch").write_text("fail-open.yml\n")
            runs = [{"id": 3, "name": "Vercel", "status": "completed", "conclusion": "success",
                     "app": {"slug": "vercel"}}]
            problems = gate.head_github_problems("a" * 40, str(root), self.fake(runs))
        self.assertIn("no GitHub Actions run", problems[0])
        self.assertIn("gh workflow run fail-open.yml --ref feat/x", problems[0])

    def test_all_skipped_is_not_proof_github_ran_the_head(self):
        runs = [{"id": 4, "name": "checks", "status": "completed", "conclusion": "skipped"},
                {"id": 5, "name": "installer", "status": "completed", "conclusion": "skipped"}]
        self.assertIn("no GitHub Actions check succeeded",
                      gate.head_github_problems("a" * 40, ".", self.fake(runs))[0])

    def test_a_failure_on_a_later_page_is_seen(self):
        green = {"status": "completed", "conclusion": "success", "app": {"slug": "github-actions"}}
        pages = {1: [dict(green, id=i, name=f"c{i}") for i in range(100)],
                 2: [{"id": 500, "name": "late", "status": "completed", "conclusion": "failure",
                      "app": {"slug": "github-actions"}}]}

        def api(path, cwd):
            if "/check-runs" in path:
                page = int(path.rsplit("page=", 1)[1]) if "&page=" in path else 1
                return {"total_count": 101, "check_runs": pages.get(page, [])}
            return {"steps": [{"name": "t"}], "runner_name": "mini"}
        self.assertEqual(gate.head_github_problems("a" * 40, ".", api), ["late: FAILURE"])

    def test_an_empty_page_short_of_the_total_refuses(self):
        run = {"id": 1, "name": "checks", "status": "completed", "conclusion": "success",
               "app": {"slug": "github-actions"}}

        def api(path, cwd):
            first = "&page=1" in path
            return {"total_count": 5, "check_runs": [run] if first else []}
        self.assertIn("could not read every check", gate.head_github_problems("a" * 40, ".", api)[0])

    def test_a_page_that_never_ends_refuses_instead_of_looping(self):
        run = {"id": 1, "name": "checks", "status": "completed", "conclusion": "success",
               "app": {"slug": "github-actions"}}

        def api(path, cwd):
            return {"total_count": 10 ** 6, "check_runs": [run]}
        self.assertIn("could not read every check", gate.head_github_problems("a" * 40, ".", api)[0])

    def hook(self, command):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        return subprocess.run(["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                              input=payload, text=True, capture_output=True, cwd="/")

    def test_ready_undo_is_allowed_without_a_receipt(self):
        result = self.hook("gh pr ready 54 --undo")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_undo_waives_nothing_else(self):
        """Round 23: a chained push rode along; a commented `--undo` marked the PR ready."""
        for command in ("gh pr ready 54 --undo && git push", "git push && gh pr ready 54 --undo",
                        "gh pr ready 54 --undo || git push", "gh pr ready 54 # --undo",
                        "gh pr ready 54"):
            self.assertEqual(self.hook(command).returncode, 2, command)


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

    def test_git_config_env_is_stripped_from_receipt_tests(self):
        # GIT_CONFIG_COUNT / KEY_n / VALUE_n inject config (e.g. url.*.insteadOf) into every
        # git child, so a receipt test could pass or fail for reasons outside its fixture.
        injected = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "url.x.insteadOf",
                    "GIT_CONFIG_VALUE_0": "y", "GIT_CONFIG_PARAMETERS": "'a.b=c'"}
        original = os.environ.copy()
        os.environ.update(injected)
        try:
            cleaned = gate.clean_test_env()
        finally:
            os.environ.clear()
            os.environ.update(original)
        for name in injected:
            # assertFalse, not assertNotIn: a failing assertNotIn prints the whole environment.
            self.assertFalse(name in cleaned, name)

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
                # run_tests uses shell=True (receipts carry real shell commands), so an
                # unquoted probe path containing a space — e.g. when TMPDIR is
                # /Volumes/Storage Unit/... — is word-split by /bin/sh and fails with 127.
                # That is a harness artefact, not a gate defect; quote the path.
                gate.run_tests(
                    Path(tmp),
                    [{"command": shlex.quote(str(probe)), "exit_code": 0}],
                )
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


class BranchDeletionExemptionTests(unittest.TestCase):
    """Cover for 09/08/2026: `git push origin --delete <merged-branch>` demanded a release
    receipt it could never satisfy -- the receipt binds to the current head, and cleanup
    happens AFTER the merge moved it. The deletes went through `gh api` instead, which is how
    a guard stops measuring anything. The exemption waives the RECEIPT only; every other
    refusal still applies. The publishing forms matter far more than the happy path here,
    because a wrong `True` waives a gate."""

    def test_a_plain_branch_delete_is_exempt(self):
        for command in (
            "git push origin --delete feature/done",
            "git push origin -d feature/done",
            f"git -C {REPO} push origin --delete feature/done",
            "git push origin --delete feature/one feature/two",
        ):
            with self.subTest(command=command):
                self.assertTrue(gate.is_branch_deletion_only(command))

    def test_forms_that_could_publish_are_not_exempt(self):
        for command in (
            # No --delete at all: an ordinary push.
            "git push origin feature/done",
            # A refspec can publish even alongside --delete.
            "git push origin --delete HEAD:main",
            "git push origin --delete feature/done main:main",
            # Leading + is a force refspec.
            "git push origin --delete +feature/done",
            # These act on refs the command never names.
            "git push origin --delete --mirror",
            "git push origin --delete --all",
            "git push origin --delete --tags feature/done",
            "git push origin --delete --prune feature/done",
            "git push origin -u --delete feature/done",
            # Chained: a delete stapled to something else must not launder the something else.
            "git push origin --delete feature/done && git push origin main",
            "git push origin --delete feature/done; git push origin main",
            # Deleting a trunk is not cleanup.
            "git push origin --delete main",
            "git push origin --delete master",
            "git push origin --delete develop",
            "git push origin --delete refs/heads/main",
            # Nothing named to delete.
            "git push --delete",
            "git push origin --delete",
        ):
            with self.subTest(command=command):
                self.assertFalse(gate.is_branch_deletion_only(command))

    def test_a_value_taking_flag_cannot_smuggle_the_delete_word(self):
        """Demonstrated against a real remote, 2026-08-09: this PUBLISHED a commit at rc=0.

        Git consumes `--delete` as the VALUE of `--push-option`, so the effective command is an
        ordinary publishing push carrying a push-option named `--delete`. A membership test over
        the token list cannot see that: position, not presence, decides what a token means once
        a value-taking flag is in play.
        """
        for command in (
            "git push -o --delete origin feature/x",
            "git push --push-option --delete origin feature/x",
            "git push --push-option=--delete origin feature/x",
            "git push -o=--delete origin feature/x",
            "git push --repo --delete origin feature/x",
            "git push --receive-pack --delete origin feature/x",
            "git push --exec --delete origin feature/x",
            # Still disqualifying alongside a genuine delete: the static read can no longer say
            # which token git will treat as the ref.
            "git push -o ci.skip origin --delete feature/done",
            # Raised by an independent review and confirmed by running it against a real
            # remote: git swallows `--delete` as the value here too. It happens to abort
            # ("fatal: bad recurse-submodules argument: --delete") because the value is
            # enum-checked, so it cannot publish -- but that is git's validation saving us,
            # not this guard, and the guard read the command wrongly either way.
            "git push --recurse-submodules --delete origin feature",
            "git push --signed --delete origin feature",
        ):
            with self.subTest(command=command):
                self.assertFalse(gate.is_branch_deletion_only(command))

    def test_deleting_a_tag_is_not_branch_cleanup(self):
        """Demonstrated against a real remote, 2026-08-09: this REMOVED a release tag at rc=0.

        `tag` selects the tag namespace and `refs/tags/...` names it outright. Unlike a merged
        branch, a deleted tag is not reconstructible from the remote.
        """
        for command in (
            "git push origin --delete tag v1.0",
            "git push origin --delete refs/tags/v1.0",
            "git push origin -d tag v1.0",
            "git push origin --delete refs/tags/release-2026-08",
        ):
            with self.subTest(command=command):
                self.assertFalse(gate.is_branch_deletion_only(command))

    def test_only_the_two_admissible_shapes_are_recognised(self):
        """The exemption is a positive shape match. An unrecognised program or an alias is not
        reasoned about -- it simply falls through to the gate."""
        for command in (
            "/usr/bin/git push origin --delete feature/done",
            "sudo git push origin --delete feature/done",
            "git -c alias.nuke=push nuke origin --delete feature/done",
            "$(echo git) push origin --delete feature/done",
            "g$(true)it push origin --delete feature/done",
            "git -C push origin --delete feature/done",
            'git push "unterminated --delete feature/done',
            # The program must be the FIRST token, not merely present somewhere. A branch
            # named `git` puts the word in the token list while another program runs:
            # mutation control found this one -- every other case here stayed green when the
            # shape match was loosened to `"git" in tokens`, because the later `rest[0] ==
            # "push"` requirement masked it.
            "sudo push origin --delete git",
        ):
            with self.subTest(command=command):
                self.assertFalse(gate.is_branch_deletion_only(command))

    def test_the_hook_waives_a_delete_and_still_blocks_a_publish(self):
        """End to end through the real hook: the waiver must be narrow enough that an ordinary
        publish alongside it is still refused, and force is still refused even for a delete.

        The hook is pointed at an empty NON-REPOSITORY directory on purpose. Any command that
        is not waived reaches `verify_receipt()`, and `verify_receipt` RE-RUNS the test commands
        recorded in the receipt. In this repository that command is `scripts/handoff-loop.sh`,
        which runs this very suite -- so with a valid receipt present in the worktree, driving
        the hook into the receipt path from inside a test forks a new suite per case, each of
        which forks again. That is not hypothetical: it was hit here on 2026-08-10 and had to be
        killed. Resolving to a non-repository makes `repo_state()` fail immediately, so these
        cases assert the refusal without ever entering the receipt path, and the suite's
        behaviour no longer depends on whether a receipt happens to exist.
        """
        def run(command, cwd):
            return subprocess.run(
                ["python3", str(ROOT / "scripts/pr_release_gate.py"), "hook"],
                input=json.dumps({
                    "tool_name": "Bash",
                    "tool_input": {"command": command, "cwd": cwd},
                }),
                text=True, capture_output=True, check=False,
            )

        with tempfile.TemporaryDirectory() as outside:
            waived = run("git push origin --delete feature/done", outside)
            self.assertEqual(waived.returncode, 0, waived.stderr)
            # A silent 0 is indistinguishable from a pass, so the waiver must announce itself.
            self.assertIn("branch-deletion push", waived.stderr)

            for command in (
                "git push origin feature/done",
                "git push origin --delete tag v1.0",
                "git push -o --delete origin feature/x",
                "git push --force origin --delete feature/done",
                "git push --no-verify origin --delete feature/done",
            ):
                with self.subTest(command=command):
                    result = run(command, outside)
                    self.assertEqual(result.returncode, 2, command)
                    # None of these may be waived; the refusal must come from somewhere else.
                    self.assertNotIn("branch-deletion push", result.stderr, command)


class ReviewChecklistTests(unittest.TestCase):
    """PASS is an enumerable checklist, and each clause must be able to REFUSE one.

    Schema 1 defined PASS as an absence of findings and checked coverage against a
    seven-string constant, so a reviewer that read a fraction of the diff and found
    nothing returned a legitimate PASS. Every test below plants the specific defect
    that regime could not see, and requires the gate to reject it.
    """

    @contextlib.contextmanager
    def _repo(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "config", "user.name", "Test")
            (repo / "base.txt").write_text("base\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "feature")
            (repo / "one.py").write_text("one\n")
            (repo / "two.py").write_text("two\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "change")
            head = git(repo, "rev-parse", "HEAD")
            yield repo, base, head

    def _review(self, repo: Path, base: str, head: str, **overrides) -> Path:
        report = {
            "schema": gate.REVIEW_SCHEMA,
            "implementation_agent": "claude",
            "reviewer_agent": "codex",
            "reviewer_session_id": "independent",
            "base_sha": base, "head_sha": head,
            "verdict": "PASS", "blocking_findings": [],
            "checklist": passing_checklist("one.py"),
            "coverage": {"reviewed": ["one.py", "two.py"], "not_reviewed": []},
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
        }
        report.update(overrides)
        path = repo / "reviewer-report.json"
        path.write_text(json.dumps(report))
        return path

    def _load(self, path: Path, repo: Path, base: str, head: str):
        return gate.load_review(path, "claude", base, head, repo)

    # The control: without this passing, every rejection below could be rejecting
    # for some unrelated reason and the suite would prove nothing.
    def test_a_complete_schema_2_pass_is_accepted(self):
        with self._repo() as (repo, base, head):
            review = self._load(self._review(repo, base, head), repo, base, head)
            self.assertEqual(review["verdict"], "PASS")

    # --- reviewer independence (RA-7255) ----------------------------------------------------
    # The rule was `reviewer == primary`, so a different SPELLING of the implementing agent, or
    # a subagent of it, released its own work. One owner now: reviewer_independence_problem.
    def _load_as(self, primary: str, path: Path, repo: Path, base: str, head: str):
        return gate.load_review(path, primary, base, head, repo)

    def test_the_implementing_agent_by_another_spelling_is_not_independent(self):
        same_agent = ["claude", "Claude", "claude-code", "Claude Code", "claude_code",
                      "claude (subagent of claude)", "claude/opus", "CLAUDE-OPUS-5.5",
                      "claude-sonnet", "anthropic/claude"]
        with self._repo() as (repo, base, head):
            for name in same_agent:
                with self.subTest(reviewer=name):
                    path = self._review(repo, base, head, reviewer_agent=name)
                    with self.assertRaisesRegex(ValueError, "independent"):
                        self._load_as("claude", path, repo, base, head)

    def test_a_subagent_is_refused_whatever_else_its_name_says(self):
        with self._repo() as (repo, base, head):
            for name in ("codex-subagent", "codex (subagent)", "Codex Sub-Agent", "subagent"):
                with self.subTest(reviewer=name):
                    path = self._review(repo, base, head, reviewer_agent=name)
                    with self.assertRaisesRegex(ValueError, "subagent"):
                        self._load_as("claude", path, repo, base, head)

    def test_the_same_rule_binds_a_codex_primary(self):
        with self._repo() as (repo, base, head):
            for name in ("codex", "Codex CLI", "codex-cloud", "codex (subagent of codex)"):
                with self.subTest(reviewer=name):
                    path = self._review(repo, base, head, implementation_agent="codex",
                                        reviewer_agent=name)
                    with self.assertRaisesRegex(ValueError, "independent|subagent"):
                        self._load_as("codex", path, repo, base, head)

    def test_every_reviewer_the_estate_uses_is_still_admitted(self):
        # Control for the three tests above: names from lane_registry.LANES, the
        # reasoning-only lanes the runner writes as <lane>/<model> (taken from the gate's own
        # REASONING_ONLY_LANES, so this list cannot drift from it), and kimi/codexish from
        # the receipt-reader policy tests. A refusal rule that also refused these would be
        # "working" by refusing everything.
        def report(repo, base, head, name, **extra):
            checklist = passing_checklist("one.py")
            if name.startswith(gate.REASONING_ONLY_LANES):
                # No shell, so no mutant: these lanes answer mutation-control N/A.
                checklist = [{"id": i["id"], "verdict": "N/A", "evidence": "no shell",
                              "reason": "reasoning-only lane"}
                             if i["id"] == "mutation-control" else i for i in checklist]
            return self._review(repo, base, head, reviewer_agent=name, checklist=checklist,
                                **extra)

        with_model = [f"{lane}/some-model-1.5" for lane in gate.REASONING_ONLY_LANES]
        lanes = ["codex", "cursor", "minimax", "deepseek", "kimi", "codexish",
                 *gate.REASONING_ONLY_LANES, *with_model]
        with self._repo() as (repo, base, head):
            for name in lanes:
                with self.subTest(primary="claude", reviewer=name):
                    path = report(repo, base, head, name)
                    self.assertEqual(
                        self._load_as("claude", path, repo, base, head)["verdict"], "PASS")
            for name in ("claude", "cursor", *with_model):
                with self.subTest(primary="codex", reviewer=name):
                    path = report(repo, base, head, name, implementation_agent="codex")
                    self.assertEqual(
                        self._load_as("codex", path, repo, base, head)["verdict"], "PASS")

    def test_a_blank_reviewer_is_refused(self):
        with self._repo() as (repo, base, head):
            for name in ("", "   ", "---"):
                with self.subTest(reviewer=name):
                    path = self._review(repo, base, head, reviewer_agent=name)
                    with self.assertRaisesRegex(ValueError, "independent"):
                        self._load(path, repo, base, head)

    # --- a PASS that read nothing (RA-7255) ---------------------------------------------------
    def test_a_pass_that_reviewed_no_file_is_refused(self):
        with self._repo() as (repo, base, head):
            skipped = [{"path": "one.py", "reason": "generated"},
                       {"path": "two.py", "reason": "generated"}]
            for reviewed in ([], [""], None):
                with self.subTest(reviewed=reviewed):
                    path = self._review(repo, base, head, coverage={
                        "reviewed": reviewed, "not_reviewed": skipped})
                    with self.assertRaisesRegex(ValueError, "reviewed is empty"):
                        self._load(path, repo, base, head)
            # Paths are exact (repo_paths, UNI-3950): "  " is a name, not an empty entry,
            # and it is not in this diff.
            path = self._review(repo, base, head, coverage={
                "reviewed": ["  "], "not_reviewed": skipped})
            with self.assertRaisesRegex(ValueError, "not in this diff"):
                self._load(path, repo, base, head)

    # --- RA-9097: joined names and a path both read and not read ---------------------------
    def test_a_joined_spelling_of_the_implementing_agent_is_not_independent(self):
        for primary, name in (("claude", "ClaudeCode"), ("claude", "claudecode"),
                              ("claude", "claude_opus5"), ("claude", "anthropicclaude"),
                              ("codex", "codexreviewer"), ("codex", "OpenAICodex")):
            with self.subTest(primary=primary, reviewer=name):
                problem = gate.reviewer_independence_problem(primary, name)
                self.assertIsNotNone(problem)
                self.assertIn("independent", problem)

    def test_control_estate_lane_names_are_still_independent_of_both_primaries(self):
        with_model = [f"{lane}/some-model-1.5" for lane in gate.REASONING_ONLY_LANES]
        lanes = ["codex", "cursor", "minimax", "deepseek", "kimi", "codexish",
                 *gate.REASONING_ONLY_LANES, *with_model]
        for name in lanes:
            with self.subTest(primary="claude", reviewer=name):
                self.assertIsNone(gate.reviewer_independence_problem("claude", name))
        for name in ("claude", "cursor", "kimi", "deepseek", *with_model):
            with self.subTest(primary="codex", reviewer=name):
                self.assertIsNone(gate.reviewer_independence_problem("codex", name))

    def test_a_path_listed_as_both_reviewed_and_not_reviewed_is_refused(self):
        review = {"coverage": {"reviewed": ["one.py"],
                               "not_reviewed": [{"path": "one.py", "reason": "skipped"}]}}
        with self.assertRaisesRegex(ValueError, r"both reviewed and not_reviewed.*one\.py"):
            gate.check_review_coverage(review, {"one.py"})

    def test_a_padded_reviewed_path_is_another_path_and_refused(self):
        # Paths are exact (repo_paths, UNI-3950-D7-01): " one.py" is a different file from
        # "one.py", so it is not in this diff, never merged into the skipped one.
        review = {"coverage": {"reviewed": [" one.py"],
                               "not_reviewed": [{"path": "one.py", "reason": "skipped"}]}}
        with self.assertRaisesRegex(ValueError, r"not in this diff.*' one\.py'"):
            gate.check_review_coverage(review, {"one.py"})

    def test_a_padded_reviewed_path_does_not_account_for_the_changed_file(self):
        # One exact key set serves every check (repo_paths, UNI-3950): " one.py " does not
        # account for "one.py"; the real file name does.
        review = {"coverage": {"reviewed": [" one.py "], "not_reviewed": []}}
        with self.assertRaisesRegex(ValueError, r"omits 1 changed file.*'one\.py'"):
            gate.check_review_coverage(review, {"one.py"})
        exact = {"coverage": {"reviewed": ["one.py"], "not_reviewed": []}}
        self.assertEqual(gate.check_review_coverage(exact, {"one.py"}), [])

    def test_reviewer_codexish_is_refused_for_codex_primary(self):
        # Control, not a fail-first test: main already refuses this by the 4+ character
        # containment rule ("codex" is inside "codexish"). Kept so that rule stays pinned.
        problem = gate.reviewer_independence_problem("codex", "codexish")
        self.assertIsNotNone(problem)
        self.assertIn("independent", problem)

    def test_control_disjoint_reviewed_and_not_reviewed_paths_are_accepted(self):
        review = {"coverage": {"reviewed": ["one.py"],
                               "not_reviewed": [{"path": "two.py", "reason": "lockfile"}]}}
        self.assertEqual(gate.check_review_coverage(review, {"one.py", "two.py"}), ["two.py"])

    def test_a_lockfile_heavy_pass_with_one_file_read_is_still_accepted(self):
        # No percentage threshold: one file read, the rest declared with reasons, is allowed.
        with self._repo() as (repo, base, head):
            path = self._review(repo, base, head, coverage={
                "reviewed": ["one.py"],
                "not_reviewed": [{"path": "two.py", "reason": "lockfile"}]})
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self._load(path, repo, base, head)["verdict"], "PASS")

    def test_an_empty_diff_needs_no_reviewed_file(self):
        self.assertEqual(gate.check_review_coverage(
            {"coverage": {"reviewed": [], "not_reviewed": []}}, set()), [])

    # --- receipt-to-SHA binding -----------------------------------------------------------
    # Added 2026-08-18 after a mutation control exposed the gap: replacing the staleness check
    # in load_review with `if False:` left all 41 tests green. The single most important
    # property of a receipt — that it belongs to THIS commit — was asserted nowhere, so a
    # regression permitting a receipt from an older head would have shipped green.
    def test_stale_base_sha_is_rejected(self):
        with self._repo() as (repo, base, head):
            stale = self._review(repo, base, head, base_sha="0" * 40)
            with self.assertRaises(ValueError) as caught:
                self._load(stale, repo, base, head)
            self.assertIn("stale", str(caught.exception).lower())

    def test_stale_head_sha_is_rejected(self):
        with self._repo() as (repo, base, head):
            stale = self._review(repo, base, head, head_sha="0" * 40)
            with self.assertRaises(ValueError) as caught:
                self._load(stale, repo, base, head)
            self.assertIn("stale", str(caught.exception).lower())

    def test_receipt_from_a_previous_head_cannot_release_the_current_one(self):
        # The realistic shape: a genuine PASS was issued, then another commit landed. The old
        # receipt must not carry the new head.
        with self._repo() as (repo, base, head):
            (repo / "three.py").write_text("three\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "later change")
            new_head = git(repo, "rev-parse", "HEAD")
            old_receipt = self._review(repo, base, head)
            with self.assertRaises(ValueError):
                self._load(old_receipt, repo, base, new_head)

    # --- worktree cleanliness -------------------------------------------------------------
    # Same mutation control: making clean() return True unconditionally also left 41 tests
    # green, so nothing asserted that a dirty tree blocks a release. Uncommitted content is
    # content nobody reviewed.
    def test_clean_detects_a_dirty_worktree(self):
        with self._repo() as (repo, base, head):
            self.assertTrue(gate.clean(repo))
            (repo / "unreviewed.py").write_text("never reviewed\n")
            git(repo, "add", ".")
            self.assertFalse(
                gate.clean(repo),
                "a staged, uncommitted file must make the worktree unclean — otherwise "
                "content nobody reviewed rides along with a release",
            )

    def test_clean_detects_an_untracked_file(self):
        with self._repo() as (repo, base, head):
            (repo / "stray.py").write_text("untracked\n")
            self.assertFalse(gate.clean(repo))

    def test_schema_1_cannot_release(self):
        with self._repo() as (repo, base, head):
            path = self._review(repo, base, head, schema=1,
                                reviewed_dimensions=sorted(gate.REQUIRED_DIMENSIONS))
            with self.assertRaisesRegex(ValueError, "schema must be 2"):
                self._load(path, repo, base, head)

    def test_a_ledger_that_omits_a_changed_file_is_refused(self):
        """The failure schema 1 could not see: clean report over a partial read."""
        with self._repo() as (repo, base, head):
            path = self._review(repo, base, head,
                                coverage={"reviewed": ["one.py"], "not_reviewed": []})
            with self.assertRaisesRegex(ValueError, "omits 1 changed file"):
                self._load(path, repo, base, head)

    def test_a_ledger_from_another_head_is_refused(self):
        with self._repo() as (repo, base, head):
            path = self._review(repo, base, head, coverage={
                "reviewed": ["one.py", "two.py", "elsewhere.py"], "not_reviewed": []})
            with self.assertRaisesRegex(ValueError, "not in this diff"):
                self._load(path, repo, base, head)

    def test_a_not_reviewed_file_needs_a_reason_but_is_allowed_with_one(self):
        with self._repo() as (repo, base, head):
            silent = self._review(repo, base, head, coverage={
                "reviewed": ["one.py"], "not_reviewed": [{"path": "two.py"}]})
            with self.assertRaisesRegex(ValueError, "carries no reason"):
                self._load(silent, repo, base, head)

            stated = self._review(repo, base, head, coverage={
                "reviewed": ["one.py"],
                "not_reviewed": [{"path": "two.py", "reason": "generated"}]})
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                self._load(stated, repo, base, head)
            self.assertIn("two.py", buffer.getvalue())

    def test_every_checklist_item_must_be_present_answered_and_evidenced(self):
        with self._repo() as (repo, base, head):
            full = [{"id": n, "verdict": "PASS", "evidence": "e"}
                    for n in sorted(gate.REVIEW_CHECKLIST)]
            cases = {
                "omits required items": full[1:],
                "has no evidence": [{**full[0], "evidence": "  "}, *full[1:]],
                "is not one of": [{**full[0], "verdict": "SKIPPED"}, *full[1:]],
                "N/A without a reason": [{**full[0], "verdict": "N/A"}, *full[1:]],
                "unknown items": [*full, {"id": "invented", "verdict": "PASS",
                                          "evidence": "e"}],
            }
            for expected, checklist in cases.items():
                with self.subTest(expected=expected):
                    path = self._review(repo, base, head, checklist=checklist)
                    with self.assertRaisesRegex(ValueError, expected):
                        self._load(path, repo, base, head)

    def test_a_missing_checklist_is_refused(self):
        with self._repo() as (repo, base, head):
            report = json.loads(self._review(repo, base, head).read_text())
            del report["checklist"]
            path = repo / "reviewer-report.json"
            path.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "no `checklist` list"):
                self._load(path, repo, base, head)

    # --- RA-7876: a mutation-control PASS carries a mutant record, not prose ----------------
    def test_mutant_record_case_table(self):
        """Shared with test_independent_review_facts.py so the two validators cannot drift."""
        for label, entry, reviewer, expected in mutant_cases.cases():
            with self.subTest(label):
                review = mutant_cases.review_with(entry, reviewer, gate.REVIEW_CHECKLIST)
                if expected is None:
                    gate.check_review_checklist(review)
                    continue
                with self.assertRaises(ValueError) as caught:
                    gate.check_review_checklist(review)
                self.assertIn(expected, str(caught.exception))

    def test_a_prose_only_mutation_control_pass_says_the_rule_is_new(self):
        """Cutover is fail-closed: a report written before RA-7876 must read as needing a
        fresh review, not as a broken reviewer."""
        with self._repo() as (repo, base, head):
            checklist = passing_checklist("one.py")
            for item in checklist:
                item.pop("mutants", None)
            path = self._review(repo, base, head, checklist=checklist)
            with self.assertRaisesRegex(ValueError, "RA-7876.*fresh review"):
                self._load(path, repo, base, head)
class ProvisioningTests(unittest.TestCase):
    """Cover for 16/08/2026: step 3 ran the repository's checks against an INHERITED
    environment it never established.

    In Synthex, `npm run type-check` on origin/main @ f6795c99 exited 1 with 90 errors on a
    developer host while the same commit was green in CI. Two generated artefacts were stale:
    `node_modules/.prisma/client` (89 errors) and a `file:`-linked package's `dist` (1 error).
    The second could not be fixed by reinstalling at all -- `dist/` is gitignored, the package
    is reparse-pointed into node_modules, and the root manifest declares no `workspaces`.

    These pin the RULE rather than those two commands: the steps are discovered by parsing the
    repository, a failing step blocks, and a wrong runtime refuses instead of being repaired.
    """

    def _write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _npm_lock(self, root: Path) -> None:
        """The declaration that makes `npm` this fixture's package manager."""
        self._write(root / "package-lock.json", json.dumps({"lockfileVersion": 3}))

    def test_a_declared_node_mismatch_is_a_problem_and_a_match_is_not(self):
        """Positive control first: the same check must return empty on a matching host, or an
        always-fires assert would look identical to a working one."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / ".node-version", "22.14.0\n")
            problems = gate.node_version_problems(root, 20)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn(".node-version", problems[0])
            self.assertIn("22.14.0", problems[0])
            self.assertIn("20", problems[0])
            self.assertEqual(gate.node_version_problems(root, 22), [])

    def test_an_undeclared_node_version_asserts_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json", json.dumps({"name": "x", "version": "1.0.0"}))
            self.assertEqual(gate.node_version_problems(root, 20), [])
            gate.assert_node_version(root)

    def test_engines_node_is_read_and_a_floor_stays_a_floor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json",
                        json.dumps({"name": "x", "engines": {"node": ">=22"}}))
            self.assertEqual(len(gate.node_version_problems(root, 20)), 1)
            self.assertEqual(gate.node_version_problems(root, 24), [])
            self._write(root / "package.json",
                        json.dumps({"name": "x", "engines": {"node": "22.x"}}))
            self.assertEqual(len(gate.node_version_problems(root, 24)), 1,
                             "a pinned major accepted a different major")

    def test_alternatives_in_an_engines_range_are_all_admissible(self):
        """RestoreAssist declares `"20.x || 22.x"`. Reading only the first alternative would
        have refused a valid Node 22 host and stopped releases on it."""
        for major, expected in ((20, 0), (22, 0), (18, 1)):
            self.assertEqual(
                gate.node_requirement_met("20.x || 22.x", major), expected == 0, major)

    def test_a_missing_node_is_reported_not_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / ".node-version", "22\n")
            problems = gate.node_version_problems(root, None)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("PATH", problems[0])

    def test_the_node_assert_runs_before_any_provisioning_step(self):
        """The refusal must arrive before `npm ci` is attempted, not after it fails.

        The fixture has no lockfile, so `npm ci` would exit non-zero if it ran; the raised
        message says which of the two happened.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json", json.dumps({"name": "x", "version": "1.0.0"}))
            self._write(root / ".node-version", "99\n")
            with self.assertRaises(ValueError) as caught:
                gate.provision(root)
            self.assertIn("NODE VERSION MISMATCH", str(caught.exception))
            self.assertNotIn("provisioning failed", str(caught.exception))
            self.assertFalse((root / "node_modules").exists(),
                             "provisioning installed despite refusing the runtime")

    def test_file_dependencies_are_discovered_by_parsing_the_manifest(self):
        """The generic half. Three dependencies, one qualifying, and nothing is matched by
        name -- the fixture's package names appear nowhere in the gate source."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json", json.dumps({
                "name": "app",
                "dependencies": {
                    "left-pad": "^1.3.0",
                    "@acme/theme-tokens": "file:./packages/theme-tokens",
                    "@acme/plain-notes": "file:./packages/plain-notes",
                },
            }))
            # Qualifies: a build script AND a declared entrypoint the compiler resolves.
            self._write(root / "packages/theme-tokens/package.json", json.dumps({
                "name": "@acme/theme-tokens", "main": "dist/index.js",
                "scripts": {"build": "tsc -p ."},
            }))
            # Does not: no build script, so there is no generated output to establish.
            self._write(root / "packages/plain-notes/package.json", json.dumps({
                "name": "@acme/plain-notes", "main": "index.js",
            }))
            self._npm_lock(root)
            steps = gate.provision_steps(root)
            self.assertEqual(steps[0], (root, "npm ci"))
            builds = [(cwd, command) for cwd, command in steps if command == "npm run build"]
            self.assertEqual(
                builds, [((root / "packages/theme-tokens").resolve(), "npm run build")], steps)
            source = (ROOT / "scripts" / "pr_release_gate.py").read_text(encoding="utf-8")
            for hardcoded in ("theme-tokens", "plain-notes"):
                self.assertNotIn(hardcoded, source,
                                 "discovery is matching a package name, not parsing")

    def test_a_registry_dependency_is_never_built(self):
        """Negative control for the discovery above: same shape, `file:` removed."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json", json.dumps({
                "name": "app", "dependencies": {"@acme/theme-tokens": "^1.0.0"},
            }))
            self._write(root / "packages/theme-tokens/package.json", json.dumps({
                "name": "@acme/theme-tokens", "main": "dist/index.js",
                "scripts": {"build": "tsc -p ."},
            }))
            self._npm_lock(root)
            self.assertEqual(gate.provision_steps(root), [(root, "npm ci")])

    def test_a_linked_package_with_no_entrypoint_is_not_built(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json", json.dumps({
                "name": "app", "devDependencies": {"@acme/scripts": "file:./tools/scripts"},
            }))
            self._write(root / "tools/scripts/package.json", json.dumps({
                "name": "@acme/scripts", "scripts": {"build": "echo nothing published"},
            }))
            self._npm_lock(root)
            self.assertEqual(gate.provision_steps(root), [(root, "npm ci")])

    def test_install_flags_come_from_the_repositorys_own_workflows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json", json.dumps({"name": "app"}))
            self._write(root / "package-lock.json", json.dumps({"lockfileVersion": 3}))
            self.assertEqual(gate.install_command(root), "npm ci")
            self._write(root / ".github/workflows/ci.yml",
                        "jobs:\n  lint:\n    steps:\n      - run: npm ci --legacy-peer-deps\n"
                        "  build:\n    steps:\n      - run: npm ci --legacy-peer-deps\n")
            self.assertEqual(gate.install_command(root), "npm ci --legacy-peer-deps")
            self.assertEqual(gate.provision_steps(root)[0],
                             (root, "npm ci --legacy-peer-deps"))

    def test_the_package_manager_is_the_one_the_repository_declares(self):
        """Estate reality 2026-08-16: Synthex and CARSI are npm, RestoreAssist and
        Authority-Site declare `packageManager: pnpm@9`. A hardcoded `npm ci` would have
        blocked half the estate on an install failure that says nothing about the candidate.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json",
                        json.dumps({"name": "app", "packageManager": "pnpm@9.15.9"}))
            self.assertEqual(gate.declared_package_manager(root)[0], "pnpm")
            self.assertEqual(gate.install_command(root), PNPM_INSTALL)
            # No corepack field: the committed lockfile decides.
            self._write(root / "package.json", json.dumps({"name": "app"}))
            self._write(root / "pnpm-lock.yaml", "lockfileVersion: '9.0'\n")
            self.assertEqual(gate.install_command(root), PNPM_INSTALL)

    def test_pnpm_install_never_stops_at_the_modules_purge_prompt(self):
        """2026-10-16, DR-NRPG deps-1016e: node_modules came from a clone installed with
        another store. pnpm 9 printed its purge prompt with no TTY, installed nothing and
        exited 0, and provisioning reported success over packages from another lockfile.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json",
                        json.dumps({"name": "app", "packageManager": "pnpm@9.15.9"}))
            self.assertIn("--config.confirm-modules-purge=false",
                          gate.install_command(root).split())

    def test_an_undecidable_package_manager_blocks_rather_than_guessing(self):
        for manifest in (
            {"name": "app"},                                  # nothing declared at all
            {"name": "app", "packageManager": "yarn@4.1.0"},  # declared, but unsupported here
        ):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self._write(root / "package.json", json.dumps(manifest))
                with self.assertRaisesRegex(ValueError, "cannot provision"):
                    gate.provision_steps(root)

    def test_prisma_generate_is_declared_by_the_schema_being_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json", json.dumps({"name": "app"}))
            self._npm_lock(root)
            self.assertNotIn((root, "npx prisma generate"), gate.provision_steps(root))
            self._write(root / "prisma/schema.prisma", "generator client {}\n")
            steps = gate.provision_steps(root)
            self.assertEqual(steps, [(root, "npm ci"), (root, "npx prisma generate")])

    def test_a_manifest_with_a_byte_order_mark_is_still_parsed(self):
        """Found 16/08/2026 by a fixture, not by review: a BOM made the manifest parse fail,
        the failure returned `{}`, and `{}` declares no `file:` dependencies -- so the gate
        provisioned nothing and reported success. The silent skip this step exists to remove,
        reproduced inside the step itself.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({
                "name": "app", "dependencies": {"@acme/kit": "file:./vendored/kit"},
            }).encode())
            self._write(root / "vendored/kit/package.json", json.dumps({
                "name": "@acme/kit", "main": "dist/index.js", "scripts": {"build": "tsc"},
            }))
            self._npm_lock(root)
            self.assertEqual(
                gate.provision_steps(root),
                [(root, "npm ci"), ((root / "vendored/kit").resolve(), "npm run build")])

    def test_an_unreadable_manifest_blocks_rather_than_provisioning_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json", "{ not json at all")
            with self.assertRaisesRegex(ValueError, "cannot read"):
                gate.provision_steps(root)

    def test_a_non_node_repository_provisions_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(gate.provision_steps(Path(tmp)), [])

    def test_a_failing_provisioning_step_blocks(self):
        """Provisioning must never be able to make a red gate look green, so a step that
        fails raises rather than warning. The fixture's lockfile does not satisfy its
        manifest, which `npm ci` refuses outright -- a real failure, not a stubbed one.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "package.json", json.dumps({
                "name": "app", "version": "1.0.0", "dependencies": {"left-pad": "^1.3.0"},
            }))
            self._npm_lock(root)
            with self.assertRaisesRegex(ValueError, "provisioning failed"):
                gate.provision(root)

    def test_the_recorder_provisions_before_it_runs_any_test(self):
        """The receipt binds exit codes to a head; those exit codes must come from a
        provisioned tree, so the call order inside `issue` is part of the contract. Since
        RA-8585 the part of `issue` that runs after the cheap checks and the lock is
        `issue_after_preflight`; the order inside it is what this reads."""
        source = (ROOT / "scripts" / "pr_release_gate.py").read_text(encoding="utf-8")
        body = source.split("def issue_after_preflight(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("provision(root)", body)
        self.assertLess(body.index("provision(root)"), body.index("run_tests(root"),
                        "tests are recorded before the artefacts they read are established")


class ReviewReportPersistenceTests(unittest.TestCase):
    """RA-7534: a receipt's evidence must survive cleanup of the disposable review
    worktree the skill has the reviewer work in. Before this, `issue` bound the receipt
    straight to the reviewer's own path, and `git worktree remove` on that worktree --
    the obvious cleanup once a branch is pushed -- silently deleted the only evidence a
    later `verify`/`gh pr ready` for that exact head needed.
    """

    # `issue` runs ci_mirror.py over the repo's pull_request workflows (19/09/2026), and
    # a repo with none at all fails closed -- "nothing was mirrored" is not evidence that
    # nothing would run. So the fixture carries one, or these tests would be asserting
    # against a shape no real release target has.
    WORKFLOW = (
        "name: Fixture\n"
        "on:\n  pull_request:\n"
        "jobs:\n"
        "  check:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - name: Check\n"
        "        run: {run}\n"
    )

    def setUp(self):
        # These tests run ci_mirror.py for real; keep its lock off the real HOME.
        isolate_mirror_home(self)

    def test_fixture_mirror_does_not_wait_for_a_live_mirror(self):
        import fcntl
        # setUp's HOME stands in for the machine's: read it from the environment, not from
        # the helper, so a helper that changed nothing locks the HOME the child would use.
        live_home = Path(os.environ["HOME"])
        state = live_home / ".local" / "state" / "pr-release-gate" / "ci-mirror"
        state.mkdir(parents=True, exist_ok=True)
        held = open(state / ".mirror.lock", "w")
        self.addCleanup(held.close)
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a release's mirror is running
        except BlockingIOError:
            pass  # one already is: the lock is busy either way
        isolate_mirror_home(self)
        env = {k: v for k, v in os.environ.items() if k != "CI_MIRROR_NESTED"}
        env["PR_RELEASE_GATE_MIN_FREE_GB"] = "0"  # this probes the lock, not the disk
        env["CI_MIRROR_SLOTS"] = "1"  # one slot: a free second slot would hide a shared HOME
        # A real run, not `--help`: since 22/10/2026 `--help` answers before the lock is
        # touched, so it would return here even with the isolation gone.
        tmp, repo, _base, head = self._repo()
        self.addCleanup(tmp.cleanup)
        report = Path(tmp.name + "-report.json")
        self.addCleanup(report.unlink, missing_ok=True)
        try:
            r = subprocess.run([sys.executable, str(ROOT / "scripts" / "ci_mirror.py"),
                                "--repo", str(repo), "--json", str(report)],
                               env=env, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            self.fail("the fixture mirror waited for the live mirror's lock")
        self.assertEqual(json.loads(report.read_text())["head_sha"], head, r.stderr[-500:])

    def test_fixture_mirror_never_sweeps_the_machines_temp_dirs(self):
        # A scratch dir a dead run left a week ago, in the temp root the child will use:
        # a mirror that sweeps removes it.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        planted = Path(temp.name) / "ci-mirror-planted0"
        planted.mkdir()
        week_ago = time.time() - 7 * 24 * 3600
        os.utime(planted, (week_ago, week_ago))
        env = {k: v for k, v in os.environ.items() if k != "CI_MIRROR_NESTED"}
        env["PR_RELEASE_GATE_MIN_FREE_GB"] = "0"
        env["TMPDIR"] = temp.name
        tmp, repo, _base, _head = self._repo()
        self.addCleanup(tmp.cleanup)
        report = Path(tmp.name + "-report.json")
        self.addCleanup(report.unlink, missing_ok=True)
        try:
            subprocess.run([sys.executable, str(ROOT / "scripts" / "ci_mirror.py"),
                            "--repo", str(repo), "--json", str(report)],
                           env=env, capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            self.fail("the fixture mirror was still sweeping the machine's temp dirs after 300 s")
        self.assertTrue(planted.is_dir(), "the fixture mirror swept the machine's temp dirs")

    def _repo(self, run: str = "true"):
        tmp = tempfile.TemporaryDirectory()
        repo = Path(tmp.name)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "Test")
        (repo / "base.txt").write_text("base\n")
        (repo / ".github" / "workflows").mkdir(parents=True)
        (repo / ".github" / "workflows" / "fixture.yml").write_text(self.WORKFLOW.format(run=json.dumps(run)))
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(repo, "switch", "-qc", "feature")
        (repo / "change.txt").write_text("change\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "change")
        head = git(repo, "rev-parse", "HEAD")
        base = git(repo, "rev-parse", "origin/main")
        return tmp, repo, base, head

    def _review(self, worktree: Path, base: str, head: str, session: str = "independent") -> Path:
        report = {
            "schema": gate.REVIEW_SCHEMA,
            "implementation_agent": "claude",
            "reviewer_agent": "codex",
            "reviewer_session_id": session,
            "base_sha": base, "head_sha": head,
            "verdict": "PASS", "blocking_findings": [],
            "checklist": passing_checklist("change.txt"),
            "coverage": {"reviewed": ["change.txt"], "not_reviewed": []},
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
        }
        path = worktree / "reviewer-report.json"
        path.write_text(json.dumps(report))
        return path

    def test_persist_review_report_copies_outside_any_worktree(self):
        with tempfile.TemporaryDirectory() as state_raw, tempfile.TemporaryDirectory() as wt_raw:
            worktree = Path(wt_raw)
            review = worktree / "reviewer-report.json"
            review.write_text('{"ok": true}')
            old_state = gate.STATE_DIR
            gate.STATE_DIR = Path(state_raw)
            try:
                stable = gate.persist_review_report(review, "deadbeef" * 5)
            finally:
                gate.STATE_DIR = old_state
            self.assertTrue(stable.is_absolute())
            self.assertNotEqual(stable.parent, worktree)
            self.assertEqual(stable.read_bytes(), review.read_bytes())
            shutil.rmtree(worktree)
            self.assertTrue(stable.exists(), "copy must survive the source worktree's removal")

    def test_stored_evidence_is_never_replaced_by_different_content(self):
        """RA-8698: the rule every receipt-bound file is stored by. A second report for the
        same head is kept beside the first; the same report lands on the same name."""
        with tempfile.TemporaryDirectory() as state_raw:
            old_state = gate.STATE_DIR
            gate.STATE_DIR = Path(state_raw)
            try:
                head = "deadbeef" * 5
                first = gate.store_evidence("reviews", head, b'{"review": 1}')
                second = gate.store_evidence("reviews", head, b'{"review": 2}')
                kept = first.stat().st_ino
                again = gate.store_evidence("reviews", head, b'{"review": 1}')
            finally:
                gate.STATE_DIR = old_state
            self.assertNotEqual(first, second)
            self.assertEqual(first, again)
            self.assertEqual(first.stat().st_ino, kept, "storing the same content replaced the file")
            self.assertEqual(first.read_bytes(), b'{"review": 1}')
            self.assertEqual(second.read_bytes(), b'{"review": 2}')
            self.assertEqual(first.stat().st_mode & 0o777, 0o600)
            self.assertEqual(sorted(p.name for p in first.parent.iterdir()),
                             sorted([first.name, second.name]), "a temporary file was left behind")

    def test_worktree_cleanup_after_issue_does_not_invalidate_the_receipt(self):
        tmp, repo, base, head = self._repo()
        try:
            with tempfile.TemporaryDirectory() as wt_raw, \
                    tempfile.TemporaryDirectory() as state_raw:
                worktree = Path(wt_raw)
                review = self._review(worktree, base, head)

                old_state, old_key, old_reused = gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused
                gate.STATE_DIR = Path(state_raw)
                gate.KEY_PATH = gate.STATE_DIR / "attestation.key"
                # ensure_branch_not_reused shells out to `gh`, which has nothing to talk
                # to against a throwaway local-only fixture repo; that check is not what
                # this test is about, so it is isolated here rather than dragged in.
                gate.ensure_branch_not_reused = lambda root, *_: None
                try:
                    gate.KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
                    gate.KEY_PATH.write_bytes(b"test-key")
                    old_cwd = os.getcwd()
                    os.chdir(repo)
                    try:
                        args = argparse.Namespace(
                            primary_agent="claude", review_report=str(review), test=["test -d ."],
                        )
                        self.assertEqual(gate.issue(args), 0)
                    finally:
                        os.chdir(old_cwd)

                    # The disposable review worktree is gone -- the natural next step
                    # after `issue` + push, per the skill's own step 4/7 sequencing.
                    shutil.rmtree(worktree)

                    # Before the fix this raised "independent review report is missing".
                    self.assertEqual(gate.verify_receipt(repo, rerun_tests=False), 0)
                finally:
                    gate.STATE_DIR, gate.KEY_PATH = old_state, old_key
                    gate.ensure_branch_not_reused = old_reused
        finally:
            tmp.cleanup()

    def test_verify_refuses_a_receipt_whose_mirror_report_was_altered(self):
        """`verify` must re-check the mirror, not only `issue`. Review of 1d17806 replaced
        the check_ci_mirror call in verify_receipt with `pass` and 67 tests stayed green."""
        tmp, repo, base, head = self._repo()
        try:
            with tempfile.TemporaryDirectory() as wt_raw, \
                    tempfile.TemporaryDirectory() as state_raw:
                review = self._review(Path(wt_raw), base, head)
                old_state, old_key, old_reused = gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused
                gate.STATE_DIR = Path(state_raw)
                gate.KEY_PATH = gate.STATE_DIR / "attestation.key"
                gate.ensure_branch_not_reused = lambda root, *_: None
                try:
                    gate.KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
                    gate.KEY_PATH.write_bytes(b"test-key")
                    old_cwd = os.getcwd()
                    os.chdir(repo)
                    try:
                        args = argparse.Namespace(
                            primary_agent="claude", review_report=str(review), test=["test -d ."],
                        )
                        self.assertEqual(gate.issue(args), 0)
                    finally:
                        os.chdir(old_cwd)
                    # The copy the receipt binds, wherever the gate keeps it (RA-8698).
                    receipt = json.loads(gate.receipt_path(repo).read_text())
                    report = Path(receipt["ci_mirror"]["report_path"])
                    data = json.loads(report.read_text())
                    data["verdict"] = "FAIL"
                    report.write_text(json.dumps(data))
                    with self.assertRaises(ValueError) as caught:
                        gate.verify_receipt(repo, rerun_tests=False)
                    self.assertIn("ci-mirror", str(caught.exception))
                finally:
                    gate.STATE_DIR, gate.KEY_PATH = old_state, old_key
                    gate.ensure_branch_not_reused = old_reused
        finally:
            tmp.cleanup()

    def test_issue_refuses_when_a_pull_request_workflow_step_fails(self):
        """The control for the test above: it must be the mirror passing that let `issue`
        through, not the mirror being ignored. Same fixture, one workflow step that exits
        non-zero -- which is exactly the case that reached the founder red on PR #782.
        """
        tmp, repo, base, head = self._repo(run="exit 1")
        try:
            with tempfile.TemporaryDirectory() as wt_raw, \
                    tempfile.TemporaryDirectory() as state_raw:
                worktree = Path(wt_raw)
                review = self._review(worktree, base, head)
                old_state, old_key, old_reused = gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused
                gate.STATE_DIR = Path(state_raw)
                gate.KEY_PATH = gate.STATE_DIR / "attestation.key"
                gate.ensure_branch_not_reused = lambda root, *_: None
                try:
                    gate.KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
                    gate.KEY_PATH.write_bytes(b"test-key")
                    old_cwd = os.getcwd()
                    os.chdir(repo)
                    try:
                        args = argparse.Namespace(
                            primary_agent="claude", review_report=str(review), test=["test -d ."],
                        )
                        # `issue` refuses by raising; main() turns that into a non-zero
                        # exit. Asserting the raise keeps the test on the refusal itself
                        # rather than on the CLI wrapper around it.
                        with self.assertRaises(ValueError) as caught:
                            gate.issue(args)
                        self.assertIn("ci-mirror", str(caught.exception))
                    finally:
                        os.chdir(old_cwd)
                    # And it leaves no receipt behind: `verify` must still find nothing,
                    # not a half-written one it could accept.
                    with self.assertRaises(ValueError) as after:
                        gate.verify_receipt(repo, rerun_tests=False)
                    self.assertIn("missing exact-SHA PR release receipt", str(after.exception))
                    # RA-7876: a receipt that was never issued has no ledger line.
                    self.assertFalse((gate.STATE_DIR / "ledger.jsonl").exists())
                finally:
                    gate.STATE_DIR, gate.KEY_PATH = old_state, old_key
                    gate.ensure_branch_not_reused = old_reused
        finally:
            tmp.cleanup()

    # --- RA-7876: disk floor and per-SHA ledger ---------------------------------------------
    @contextlib.contextmanager
    def _issuing(self, floor: str = "0"):
        """A repo, a review, an isolated STATE_DIR and the floor under test, with cwd in the
        repo. The floor is set through the environment because the mirror is a subprocess
        (pr_release_gate.run_ci_mirror); a mock in this process would never reach it."""
        tmp, repo, base, head = self._repo()
        old_state, old_key, old_reused = gate.STATE_DIR, gate.KEY_PATH, gate.ensure_branch_not_reused
        old_floor, old_cwd = os.environ.get("PR_RELEASE_GATE_MIN_FREE_GB"), os.getcwd()
        with tempfile.TemporaryDirectory() as wt_raw, tempfile.TemporaryDirectory() as state_raw:
            gate.STATE_DIR = Path(state_raw)
            gate.KEY_PATH = gate.STATE_DIR / "attestation.key"
            gate.ensure_branch_not_reused = lambda root, *_: None
            gate.KEY_PATH.write_bytes(b"test-key")
            os.environ["PR_RELEASE_GATE_MIN_FREE_GB"] = floor
            os.chdir(repo)
            try:
                review = self._review(Path(wt_raw), base, head)
                yield repo, head, argparse.Namespace(
                    primary_agent="claude", review_report=str(review), test=["test -d ."])
            finally:
                os.chdir(old_cwd)
                os.environ["PR_RELEASE_GATE_MIN_FREE_GB"] = old_floor or "0"
                gate.STATE_DIR, gate.KEY_PATH = old_state, old_key
                gate.ensure_branch_not_reused = old_reused
                tmp.cleanup()

    def test_disk_floor_refuses_issue_before_persisting_anything(self):
        with self._issuing(floor="1e12") as (repo, head, args):
            with self.assertRaises(ValueError) as caught:
                gate.issue(args)
            message = str(caught.exception)
            self.assertIn("PR_RELEASE_GATE_MIN_FREE_GB", message)
            self.assertIn("GB free", message)
            # The floor ran first: issue() persists the review before anything else.
            self.assertFalse((gate.STATE_DIR / "reviews").exists())
            self.assertFalse(gate.receipt_path(repo).exists())

    def test_disk_floor_refuses_a_value_it_cannot_honour(self):
        # nan compares False with everything, so an unrefused nan silently disables the floor.
        for value in ("abc", "", "nan", "inf", "-1"):
            with self.subTest(value=value), self._issuing(floor=value) as (repo, head, args):
                with self.assertRaisesRegex(ValueError, "PR_RELEASE_GATE_MIN_FREE_GB"):
                    gate.issue(args)
                # Refused by issue() itself, before anything ran. The mirror subprocess
                # refuses the same value with the same variable named, so without this a
                # floor that issue() let through still read as a refusal (mutant run, RA-7876).
                self.assertFalse((gate.STATE_DIR / "reviews").exists())

    def test_refused_disk_mirror_is_reported_as_disk_not_a_failing_check(self):
        """A disk refusal is not a failing GitHub check, even when an older PASS report for
        the same head is still on disk (eng-failure / eng-observability, round 1)."""
        with self._issuing(floor="1e12") as (repo, head, args):
            stale = gate.STATE_DIR / "ci-mirror" / f"{head}.latest.json"  # the working report
            stale.parent.mkdir(parents=True)
            stale.write_text(json.dumps({"head_sha": head, "verdict": "PASS", "results": []}))
            with self.assertRaises(ValueError) as caught:
                gate.run_ci_mirror(repo, head)
            message = str(caught.exception)
            self.assertIn("disk", message.lower())
            self.assertNotIn("GitHub PR check would fail", message)

    def test_two_issues_append_two_ledger_lines(self):
        old_umask = os.umask(0o022)
        try:
            with self._issuing() as (repo, head, args):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(gate.issue(args), 0)
                    self.assertEqual(gate.issue(args), 0)
                ledger = gate.STATE_DIR / "ledger.jsonl"
                lines = [json.loads(line) for line in ledger.read_text().splitlines()]
                self.assertEqual(len(lines), 2, "a second issue must append, not overwrite")
                receipt = json.loads(gate.receipt_path(repo).read_text())
                last = lines[-1]
                self.assertEqual(last["schema"], 1)
                self.assertEqual(last["receipt_signature"], receipt["signature"])
                self.assertEqual(last["head_sha"], head)
                self.assertEqual(last["review_report_sha256"], receipt["review_report_sha256"])
                self.assertEqual(last["mutants"], 1)
                self.assertEqual(last["mutation_control_verdict"], "PASS")
                self.assertIsInstance(last["disk_free_gb_start"], float)
                self.assertEqual(ledger.stat().st_mode & 0o777, 0o600)
                self.assertIn("PR_RELEASE_GATE_LEDGER appended=", out.getvalue())
                # UNI-3922: the PASS line is the last word, after the ledger line, so a reader
                # that stops at PASS has not stopped before the ledger was written.
                printed = out.getvalue().splitlines()
                passes = [i for i, l in enumerate(printed) if l.startswith("PR_RELEASE_GATE_PASS")]
                ledgers = [i for i, l in enumerate(printed)
                           if l.startswith("PR_RELEASE_GATE_LEDGER")]
                self.assertEqual(len(passes), 2, printed)
                self.assertEqual(len(ledgers), 2, printed)
                self.assertTrue(all(p > g for p, g in zip(passes, ledgers)), printed)
        finally:
            os.umask(old_umask)

    def test_a_failed_ledger_append_removes_the_receipt(self):
        """No receipt without a ledger line: a pushable receipt with no history is the
        silent gap the ledger exists to close."""
        with self._issuing() as (repo, head, args):
            original = gate.append_ledger

            def broken(line):
                raise OSError(28, "No space left on device")
            gate.append_ledger = broken
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    with self.assertRaisesRegex(ValueError,
                                                "receipt NOT issued: ledger append failed"):
                        gate.issue(args)
            finally:
                gate.append_ledger = original
            self.assertFalse(gate.receipt_path(repo).exists())
            # UNI-3922: seen on the PC, a refused issue still printed PR_RELEASE_GATE_PASS,
            # which a reader or a script takes as a pass.
            self.assertNotIn("PR_RELEASE_GATE_PASS", out.getvalue())

    def test_a_verify_failure_after_the_write_removes_the_receipt_too(self):
        """Independent review round 1 (cursor, P1): the unlink covered only the append, so a
        verify_receipt that raised after the receipt was written left it on disk with no
        ledger line, pushable once whatever made verify raise had passed."""
        with self._issuing() as (repo, head, args):
            original = gate.verify_receipt

            def late_failure(root=None, rerun_tests=True, validated=None, **_):
                raise ValueError("verify failed after the receipt was written")
            gate.verify_receipt = late_failure
            try:
                with self.assertRaisesRegex(ValueError, "receipt NOT issued"):
                    gate.issue(args)
            finally:
                gate.verify_receipt = original
            self.assertFalse(gate.receipt_path(repo).exists())
            self.assertFalse((gate.STATE_DIR / "ledger.jsonl").exists())

    def test_a_torn_ledger_tail_is_not_glued_to_the_next_line(self):
        with self._issuing() as (repo, head, args):
            ledger = gate.STATE_DIR / "ledger.jsonl"
            ledger.write_text('{"schema": 1, "torn')
            # An existing ledger keeps its mode through os.open's create mode; only the
            # explicit chmod on every append narrows it.
            ledger.chmod(0o644)
            with contextlib.redirect_stdout(io.StringIO()):
                gate.issue(args)
            lines = ledger.read_text().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[1])["head_sha"], head)
            self.assertEqual(ledger.stat().st_mode & 0o777, 0o600)

    # --- RA-8698: a second review of the same head must not void the first receipt ----------
    @contextlib.contextmanager
    def _two_issuers(self):
        """Two checkouts of one repository at the same head, sharing one evidence store.

        This is the 28/11/2026 shape (RestoreAssist PR 2734): the builder session issued for
        a head, then the receipt runner reviewed and issued for the same head from its own
        checkout. git keeps `pr-release-gate.json` per worktree, so each has its own receipt;
        STATE_DIR is the machine's, so both write their evidence into the same folders."""
        with self._issuing() as (repo, head, first_args):
            scratch = Path(tempfile.mkdtemp(prefix="second-issuer-"))
            second = scratch / "checkout"
            git(repo, "worktree", "add", "-q", "-b", "feature-second", str(second), head)
            try:
                review = self._review(scratch, git(repo, "rev-parse", "origin/main"), head,
                                      session="second-review")
                yield repo, second, first_args, argparse.Namespace(
                    primary_agent="claude", review_report=str(review), test=["test -d ."])
            finally:
                os.chdir(repo)
                shutil.rmtree(scratch, ignore_errors=True)

    def test_second_review_of_same_head_does_not_void_the_first_receipt(self):
        with self._two_issuers() as (repo, second, first_args, second_args):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gate.issue(first_args), 0)
                first = json.loads(gate.receipt_path(repo).read_text())
                os.chdir(second)
                self.assertEqual(gate.issue(second_args), 0)
                os.chdir(repo)
            later = json.loads(gate.receipt_path(second).read_text())
            # The control: this really was a second, different review of the same head.
            self.assertEqual(first["head_sha"], later["head_sha"])
            self.assertNotEqual(first["review_report_sha256"], later["review_report_sha256"])
            # Nobody edited the first receipt's evidence, so it must still verify. Before
            # the fix this raised "independent review report changed after receipt issue".
            self.assertEqual(gate.verify_receipt(repo, rerun_tests=False), 0)
            self.assertEqual(gate.verify_receipt(second, rerun_tests=False), 0)
            # A receipt issued before RA-8698 points at <head>.json. Neither issue may write
            # that name, or it would replace the evidence such a receipt still depends on.
            head = first["head_sha"]
            for kind in ("reviews", "ci-mirror"):
                self.assertFalse((gate.STATE_DIR / kind / f"{head}.json").exists(),
                                 f"{kind}/<head>.json was written")
            self.assertEqual(list((gate.STATE_DIR / "ci-mirror").glob(".run-*")), [],
                             "a mirror run's own folder was left behind")

    def test_edited_review_report_is_still_refused(self):
        with self._issuing() as (repo, head, args):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gate.issue(args), 0)
            receipt = json.loads(gate.receipt_path(repo).read_text())
            stored = Path(receipt["review_report_path"])
            edited = json.loads(stored.read_text())
            edited["reviewer_session_id"] = "edited-after-issue"  # still a well-formed PASS
            stored.write_text(json.dumps(edited))
            with self.assertRaisesRegex(
                    ValueError, "independent review report changed after receipt issue"):
                gate.verify_receipt(repo, rerun_tests=False)

    def test_edited_mirror_report_is_still_refused(self):
        with self._issuing() as (repo, head, args):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gate.issue(args), 0)
            receipt = json.loads(gate.receipt_path(repo).read_text())
            stored = Path(receipt["ci_mirror"]["report_path"])
            # Still a PASS for this head, so only the sha256 binding can refuse it.
            stored.write_text(stored.read_text() + "\n")
            with self.assertRaisesRegex(
                    ValueError, "ci-mirror report changed after the receipt was issued"):
                gate.verify_receipt(repo, rerun_tests=False)

    # --- RA-8698 discovery sweep: the two ways a later run could still stand in for evidence --
    def test_changed_stored_evidence_is_refused_not_repaired(self):
        """Storing the same bytes again must not put an edited stored file back the way it
        was: a receipt whose evidence was changed would start verifying again. The store
        refuses and leaves the file as it found it."""
        with tempfile.TemporaryDirectory() as state_raw:
            old_state = gate.STATE_DIR
            gate.STATE_DIR = Path(state_raw)
            try:
                head = "deadbeef" * 5
                stored = gate.store_evidence("reviews", head, b'{"verdict": "PASS"}')
                stored.write_bytes(b'{"verdict": "FAIL"}')
                with self.assertRaisesRegex(ValueError, "changed after it was stored"):
                    gate.store_evidence("reviews", head, b'{"verdict": "PASS"}')
            finally:
                gate.STATE_DIR = old_state
            self.assertEqual(stored.read_bytes(), b'{"verdict": "FAIL"}')
            self.assertEqual([p.name for p in stored.parent.iterdir()], [stored.name],
                             "a temporary file was left behind")

    def test_reissue_does_not_repair_an_edited_review_report(self):
        with self._issuing() as (repo, head, args):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gate.issue(args), 0)
            receipt = json.loads(gate.receipt_path(repo).read_text())
            stored = Path(receipt["review_report_path"])
            edited = json.loads(stored.read_text())
            edited["reviewer_session_id"] = "edited-after-issue"
            stored.write_text(json.dumps(edited))
            # The same review issued again is the same bytes, so the same stored name.
            with self.assertRaisesRegex(ValueError, "changed after it was stored"), \
                    contextlib.redirect_stdout(io.StringIO()):
                gate.issue(args)
            with self.assertRaisesRegex(
                    ValueError, "independent review report changed after receipt issue"):
                gate.verify_receipt(repo, rerun_tests=False)

    def test_mirror_run_that_writes_no_report_cannot_reuse_an_earlier_pass(self):
        """The mirror's report is looked for only where this run was told to write it, in a
        folder made for this run. An earlier PASS for the same head is never read, under
        the working name or the pre-RA-8698 name."""
        with self._issuing() as (repo, head, args), tempfile.TemporaryDirectory() as raw:
            store = gate.STATE_DIR / "ci-mirror"
            store.mkdir(parents=True)
            earlier = [f"{head}.latest.json", f"{head}.json"]
            for name in earlier:
                (store / name).write_text(
                    json.dumps({"head_sha": head, "verdict": "PASS", "results": []}))
            silent = Path(raw) / "silent_mirror.py"
            silent.write_text("raise SystemExit(0)\n")
            old_mirror = gate.CI_MIRROR
            gate.CI_MIRROR = silent
            try:
                with self.assertRaisesRegex(ValueError, "produced NO report"):
                    gate.run_ci_mirror(repo, head)
            finally:
                gate.CI_MIRROR = old_mirror
            self.assertEqual(sorted(p.name for p in store.iterdir()), sorted(earlier),
                             "something was stored, or the run's own folder was left behind")


ZERO = "0" * 40


class PrePushHookExemptionTests(unittest.TestCase):
    """Drive the RENDERED pre-push hook with the ref lines git hands it on stdin.

    The receipt check is swapped for a stub that exits 3, so exit 3 means "this push
    reached the gate" and exit 0 means "the hook waved it through". The remote URL is
    a network URL on purpose, so the temp-remote exemption can never be what passed.

    Founder ruling, 28/09/2026 (RA-7789): mesh runner work branches are exempt. Only
    `refs/heads/mesh/*`, only a new branch or a fast-forward, and never alongside any
    other branch. A PR from a mesh branch is still gated, because opening, readying and
    merging it run through `pr_release_gate.py hook`, which this does not touch.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        installer = load("install_pr_release_gate", ROOT / "scripts" / "install_pr_release_gate.py")
        stub = base / "gate_stub.py"
        stub.write_text("import sys\nsys.exit(3)\n")
        installer.LAUNCHER = stub  # the hook calls the release-copy launcher (UNI-3944)
        self.hook = base / "pre-push"
        self.hook.write_text(installer.render_hook(base / "no-previous-hook"))
        self.repo = base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "t")
        self.old = self._commit("one")
        self.new = self._commit("two")
        git(self.repo, "checkout", "-q", "--detach", self.old)
        self.unrelated = self._commit("elsewhere")

    def tearDown(self):
        self.tmp.cleanup()

    def _commit(self, text: str) -> str:
        (self.repo / "f").write_text(text)
        git(self.repo, "add", "f")
        git(self.repo, "commit", "-q", "-m", text)
        return git(self.repo, "rev-parse", "HEAD")

    def _push(self, *refs: tuple[str, str, str]):
        stdin = "".join(f"refs/heads/x {local} {remote_ref} {remote}\n"
                        for local, remote_ref, remote in refs)
        env = {**os.environ, "PR_RELEASE_GATE_HUMAN_OVERRIDE": "0"}
        return subprocess.run(["sh", str(self.hook), "origin", "https://github.com/o/r.git"],
                              input=stdin, cwd=self.repo, text=True,
                              capture_output=True, env=env)

    def test_the_gate_is_handed_the_ref_lines(self):
        """UNI-3381: `git push origin HEAD:other` publishes to `other`, which only the ref
        lines name. The gate must receive them, so it can check that branch's PR history."""
        stub = Path(self.tmp.name) / "gate_stub.py"
        seen = Path(self.tmp.name) / "seen.txt"
        stub.write_text(
            "import sys\nfrom pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "i = args.index('--pre-push-refs')\n"
            f"Path({str(seen)!r}).write_text(Path(args[i + 1]).read_text())\n"
            "sys.exit(3)\n")
        result = self._push((self.new, "refs/heads/other-name", ZERO))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("refs/heads/other-name", seen.read_text())

    def test_a_new_mesh_branch_is_waved_through_and_says_so(self):
        result = self._push((self.new, "refs/heads/mesh/pc/ra-1-abc", ZERO))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("mesh runner branch", result.stderr)

    def test_a_fast_forward_of_a_mesh_branch_is_waved_through(self):
        result = self._push((self.new, "refs/heads/mesh/pc/ra-1-abc", self.old))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_mesh_history_rewrite_still_needs_a_receipt(self):
        """A force-push replaces the remote tip with a commit that does not contain it."""
        result = self._push((self.unrelated, "refs/heads/mesh/pc/ra-1-abc", self.new))
        self.assertEqual(result.returncode, 3, result.stderr)

    def test_an_unknown_remote_tip_on_a_mesh_branch_fails_closed(self):
        result = self._push((self.new, "refs/heads/mesh/pc/ra-1-abc", "f" * 40))
        self.assertEqual(result.returncode, 3, result.stderr)

    def test_a_non_mesh_branch_still_needs_a_receipt(self):
        """GREEN CONTROL for the exemption: without it every row here is 3."""
        for ref in ("refs/heads/main", "refs/heads/fix/x", "refs/heads/meshy/x",
                    "refs/heads/feat/mesh/x"):
            with self.subTest(ref=ref):
                self.assertEqual(self._push((self.new, ref, ZERO)).returncode, 3)

    def test_a_mesh_branch_cannot_carry_another_branch_past_the_gate(self):
        result = self._push((self.new, "refs/heads/mesh/pc/ra-1-abc", ZERO),
                            (self.new, "refs/heads/main", self.old))
        self.assertEqual(result.returncode, 3, result.stderr)

    def test_a_mesh_branch_cannot_carry_a_deletion_past_the_gate(self):
        mesh = (self.new, "refs/heads/mesh/pc/ra-1-abc", ZERO)
        delete = (ZERO, "refs/heads/feat/old", self.old)
        for refs in ((mesh, delete), (delete, mesh)):
            with self.subTest(order=refs[0][1]):
                self.assertEqual(self._push(*refs).returncode, 3)

    def test_the_deletion_exemption_is_unchanged(self):
        self.assertEqual(self._push((ZERO, "refs/heads/fix/x", self.old)).returncode, 0)
        self.assertEqual(self._push((ZERO, "refs/heads/main", self.old)).returncode, 3)

    def test_a_protected_name_is_protected_as_the_last_path_component(self):
        """Mirrors pr_release_gate.is_branch_deletion_only, which reads the last component."""
        for ref in ("refs/heads/foo/main", "refs/heads/backup/master"):
            with self.subTest(ref=ref):
                self.assertEqual(self._push((ZERO, ref, self.old)).returncode, 3)


if __name__ == "__main__":
    unittest.main()
