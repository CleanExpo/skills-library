"""CARSI merges are Phill's only (Phill, 23/11/2026, by pop-up).

A claude.ai/code cloud session readied and merged CARSI #1286 and #1287 under the
CleanExpo login within about a minute of green CI, relying on CARSI being named in
UG-AUTONOMY-001. The ruling: agents never mark a CleanExpo/CARSI PR ready and never
merge one. Returning a PR to draft (`--undo`) stays allowed.

Every case below runs the real hook function with the receipt, publication and
GitHub-check steps patched to PASS. That models the strongest agent position, a valid
receipt on a green head (the autonomy-lane path), so a refusal here can only come from
the founder-merge rule. Each refusal is asserted by its own message, so a case cannot
pass because some other check fired first.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = ROOT / "scripts" / "pr_release_gate.py"
RULE = "CARSI merges are Phill's only"
CARSI = "https://github.com/CleanExpo/CARSI.git"
UNITE = "https://github.com/CleanExpo/Unite-Group.git"
RESTORE = "https://github.com/CleanExpo/RestoreAssist.git"


def load(name: str, source: str | None = None) -> types.ModuleType:
    """The gate as a module; `source` replaces its text (the mutant)."""
    if source is None:
        spec = importlib.util.spec_from_file_location(name, GATE_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader
        spec.loader.exec_module(module)
        return module
    module = types.ModuleType(name)
    module.__file__ = str(GATE_PATH)
    sys.modules[name] = module
    exec(compile(source, str(GATE_PATH), "exec"), module.__dict__)
    return module


gate = load("pr_release_gate_founder_merge")


def repo(test: unittest.TestCase, **remotes: str) -> Path:
    path = Path(tempfile.mkdtemp(prefix="founder-merge-"))
    test.addCleanup(shutil.rmtree, path, True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "fixture"], check=True)
    for name, url in remotes.items():
        subprocess.run(["git", "-C", str(path), "remote", "add", name, url], check=True)
    return path


def run_hook(module, command: str, cwd: Path, env: dict | None = None) -> tuple[int, str]:
    """Call the hook in process with every receipt and GitHub check patched to PASS."""
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)})
    err = io.StringIO()
    here = os.getcwd()
    clean = {k: v for k, v in os.environ.items()
             if k not in ("PR_RELEASE_GATE_HUMAN_OVERRIDE", "GH_REPO", "GIT_DIR", "GIT_WORK_TREE")}
    clean.update(env or {})
    clean["CONTROL_BLOCK_LOG"] = os.devnull
    try:
        with mock.patch.dict(os.environ, clean, clear=True), \
                mock.patch.object(module, "verify_receipt", lambda *a, **k: 0), \
                mock.patch.object(module, "publish_if_required", lambda *a, **k: 0), \
                mock.patch.object(module, "remote_checks_problems", lambda *a, **k: []), \
                mock.patch.object(module, "head_github_problems", lambda *a, **k: []), \
                mock.patch.object(module, "log_human_override", lambda *a, **k: None), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)), \
                contextlib.redirect_stderr(err):
            status = module._hook()
    finally:
        os.chdir(here)
    return status, err.getvalue()


REFUSED = [
    "gh pr merge 1286",
    "gh pr merge 1286 --squash --delete-branch",
    "gh pr merge --auto --squash 1287",
    "gh pr merge",
    "gh pr ready 1286",
    "gh pr ready",
    "gh pr ready 1286 --undo=false",
    "gh pr ready 1286 --undo --undo=false",
]


class FounderMergeOnlyTests(unittest.TestCase):
    def assertFounderRefusal(self, module, command, cwd, env=None):
        status, err = run_hook(module, command, cwd, env)
        self.assertEqual(status, 2, f"{command!r} in {cwd} was allowed: {err}")
        self.assertIn(RULE, err, f"{command!r} refused for another reason: {err}")

    def test_ready_is_refused_on_carsi(self):
        carsi = repo(self, origin=CARSI)
        for command in [c for c in REFUSED if " ready" in c]:
            with self.subTest(command=command):
                self.assertFounderRefusal(gate, command, carsi)

    def test_merge_is_refused_on_carsi(self):
        carsi = repo(self, origin=CARSI)
        for command in [c for c in REFUSED if " merge" in c]:
            with self.subTest(command=command):
                self.assertFounderRefusal(gate, command, carsi)

    def test_every_spelling_of_the_repository_is_caught(self):
        """Case, ssh form, a second remote gh may resolve to, a PR URL, and gh's repo flags."""
        cases = [
            (repo(self, origin="git@github.com:cleanexpo/carsi.git"), "gh pr merge 7", None),
            (repo(self, origin="https://github.com/CleanExpo/CARSI"), "gh pr ready 7", None),
            (repo(self, origin="https://github.com/someone/CARSI.git", upstream=CARSI),
             "gh pr merge 7", None),
            (repo(self, origin=UNITE), "gh pr merge https://github.com/CleanExpo/CARSI/pull/7", None),
            (repo(self, origin=UNITE), "gh pr ready https://github.com/cleanexpo/carsi/pull/7", None),
            (repo(self, origin=UNITE), "gh pr merge 7 --repo CleanExpo/CARSI", None),
            (repo(self, origin=UNITE), "gh pr merge 7 -R cleanexpo/carsi", None),
            (repo(self, origin=UNITE), "gh pr merge 7", {"GH_REPO": "CleanExpo/CARSI"}),
        ]
        for cwd, command, env in cases:
            with self.subTest(command=command, env=env):
                self.assertFounderRefusal(gate, command, cwd, env)

    def test_the_human_override_is_not_an_exception(self):
        carsi = repo(self, origin=CARSI)
        for command in ("gh pr merge 1286", "gh pr ready 1286"):
            with self.subTest(command=command):
                self.assertFounderRefusal(gate, command, carsi,
                                          {"PR_RELEASE_GATE_HUMAN_OVERRIDE": "1"})

    def test_wrapped_merges_are_still_refused(self):
        """Ordinary wrappers: whatever check answers, the merge must not run."""
        carsi = repo(self, origin=CARSI)
        for command in ("env A=1 gh pr merge 5", "command gh pr merge 5", "gh pr merge 5 && true",
                        "true; gh pr ready 5", "gh pr ready 4 --undo && gh pr ready 5",
                        "sh -c 'gh pr merge 5'", "bash -c \"gh pr ready 5\""):
            with self.subTest(command=command):
                status, err = run_hook(gate, command, carsi)
                self.assertEqual(status, 2, f"{command!r} was allowed: {err}")

    def test_undo_back_to_draft_stays_allowed_on_carsi(self):
        carsi = repo(self, origin=CARSI)
        for command in ("gh pr ready 1286 --undo", "gh pr ready --undo 1286"):
            with self.subTest(command=command):
                status, err = run_hook(gate, command, carsi)
                self.assertEqual(status, 0, err)
                self.assertNotIn(RULE, err)

    def test_undo_through_the_real_hook_needs_no_receipt(self):
        carsi = repo(self, origin=CARSI)
        payload = json.dumps({"tool_name": "Bash", "cwd": str(carsi),
                              "tool_input": {"command": "gh pr ready 1286 --undo"}})
        env = dict(os.environ, CONTROL_BLOCK_LOG=os.devnull)
        env.pop("PR_RELEASE_GATE_HUMAN_OVERRIDE", None)
        result = subprocess.run([sys.executable, str(GATE_PATH), "hook"], input=payload, text=True,
                                capture_output=True, cwd=str(carsi), env=env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_real_hook_names_the_rule_for_a_carsi_merge(self):
        carsi = repo(self, origin=CARSI)
        payload = json.dumps({"tool_name": "Bash", "cwd": str(carsi),
                              "tool_input": {"command": "gh pr merge 1286 --squash"}})
        env = dict(os.environ, CONTROL_BLOCK_LOG=os.devnull)
        result = subprocess.run([sys.executable, str(GATE_PATH), "hook"], input=payload, text=True,
                                capture_output=True, cwd=str(carsi), env=env)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(RULE, result.stderr)

    def test_other_carsi_pr_actions_are_untouched(self):
        carsi = repo(self, origin=CARSI)
        for command in ("gh pr view 1286", "gh pr checks 1286", "gh pr create --draft --fill"):
            with self.subTest(command=command):
                status, err = run_hook(gate, command, carsi)
                self.assertEqual(status, 0, err)
                self.assertNotIn(RULE, err)

    def test_unite_group_and_restoreassist_are_unchanged(self):
        """With a valid receipt and green checks, merge and ready pass exactly as before."""
        for url in (UNITE, RESTORE, "git@github.com:CleanExpo/RestoreAssist.git"):
            cwd = repo(self, origin=url)
            for command in ("gh pr merge 12 --squash", "gh pr ready 12", "gh pr ready 12 --undo"):
                with self.subTest(url=url, command=command):
                    status, err = run_hook(gate, command, cwd)
                    self.assertEqual(status, 0, err)
                    self.assertNotIn(RULE, err)

    def test_a_name_that_only_contains_carsi_is_not_carsi(self):
        for url in ("https://github.com/CleanExpo/CARSI-docs.git",
                    "https://github.com/CleanExpo/old-CARSI.git",
                    "https://github.com/OtherOrg/CARSI.git"):
            cwd = repo(self, origin=url)
            with self.subTest(url=url):
                status, err = run_hook(gate, "gh pr merge 3", cwd)
                self.assertEqual(status, 0, err)
                self.assertNotIn(RULE, err)

    def test_the_protected_list_has_one_owner(self):
        self.assertEqual(gate.FOUNDER_ONLY_MERGE_REPOS, frozenset({"cleanexpo/carsi"}))
        source = GATE_PATH.read_text()
        self.assertEqual(source.count("cleanexpo/carsi"), 1,
                         "the protected repository is named in more than one place")

    def test_a_mutant_that_drops_the_carsi_check_is_killed(self):
        """Remove every call to the rule: the same cases must flip to allowed."""
        source = GATE_PATH.read_text()
        call = "founder_merge_reason("
        calls = source.count(call) - source.count("def " + call)
        self.assertGreaterEqual(calls, 1, "the hook no longer calls the rule")
        mutant_source = source.replace("def " + call, "def @KEPT@").replace(
            call, "(lambda *a, **k: None)(").replace("def @KEPT@", "def " + call)
        self.assertNotEqual(mutant_source, source, "the mutant did not apply")
        mutant = load("pr_release_gate_founder_merge_mutant", mutant_source)
        carsi = repo(self, origin=CARSI)
        for command in ("gh pr merge 1286", "gh pr ready 1286"):
            with self.subTest(command=command):
                status, err = run_hook(mutant, command, carsi)
                self.assertEqual(status, 0, f"mutant still refused {command!r}: {err}")
                self.assertNotIn(RULE, err)


if __name__ == "__main__":
    unittest.main()
