#!/usr/bin/env python3
"""UNI-3944: the gate that runs comes from a verified read-only copy, not the live checkout.

The guard: a live checkout with conflict markers in pr_release_gate.py makes Python exit 1,
which a Claude Code hook treats as "carry on". Run through release_copy.py the same call is
still judged by the copy cut from the published commit, and is refused with exit 2.
"""
from __future__ import annotations

import importlib.util
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
REPO = SKILL.parents[1]
sys.path.insert(0, str(REPO / "hooks" / "lib"))
from hook_entry import home_env  # noqa: E402  (sets HOME and USERPROFILE together, UNI-3643)
TOOL = SKILL / "scripts" / "release_copy.py"
GATE_REL = "skills/pr-release-gate/scripts/pr_release_gate.py"
COPIED = ("skills/pr-release-gate", "hooks/lib", "skills/engineering-requirements")
# Refused offline, before any git or GitHub read: two command segments around a PR action.
PAYLOAD = json.dumps({"tool_name": "Bash",
                      "tool_input": {"command": "echo x | gh pr create --draft --title t --body-file b.md"}})
MARKERS = "<<<<<<< HEAD\n=======\n>>>>>>> theirs\n"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def writable_rmtree(path: Path) -> None:
    def fix(func, target, _exc):
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        func(target)
    if path.exists():
        for dirpath, _dirs, _files in os.walk(path):
            os.chmod(dirpath, 0o700)
        shutil.rmtree(path, onerror=fix)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


class Fixture(unittest.TestCase):
    """A small source repository holding the gate's files, published as origin/main."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="relcopy-"))
        self.addCleanup(writable_rmtree, self.tmp)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.src = self.tmp / "src"
        for rel in COPIED:
            shutil.copytree(REPO / rel, self.src / rel,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        git(self.src, "init", "-q")
        git(self.src, "config", "user.email", "t@example.invalid")
        git(self.src, "config", "user.name", "t")
        git(self.src, "config", "core.autocrlf", "false")
        self.publish("published gate")
        self.root = self.tmp / "release"
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        PYTHONDONTWRITEBYTECODE="1")

    def publish(self, message: str) -> str:
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "--allow-empty", "-m", message)
        git(self.src, "update-ref", "refs/remotes/origin/main", "HEAD")
        return git(self.src, "rev-parse", "HEAD")

    def tool(self, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOL), *args], input=stdin, capture_output=True,
                              text=True, env=self.env, cwd=str(self.home), timeout=300)

    def cut(self) -> subprocess.CompletedProcess:
        return self.tool("cut", "--repo", str(self.src), "--root", str(self.root))

    def run_gate(self) -> subprocess.CompletedProcess:
        return self.tool("run", "--root", str(self.root), GATE_REL, "hook", stdin=PAYLOAD)

    def tamper(self, sha: str, rel: str = GATE_REL) -> None:
        target = self.root / sha / rel
        os.chmod(target.parent, 0o755)
        os.chmod(target, 0o644)
        with open(target, "a", encoding="utf-8") as handle:
            handle.write("\n# changed after the cut\n")


class ConflictedLiveCheckout(Fixture):
    def test_conflict_markers_in_live_gate_do_not_change_the_gate_that_runs(self):
        cut = self.cut()
        self.assertEqual(cut.returncode, 0, cut.stderr)
        live = self.src / GATE_REL
        live.write_text(MARKERS + live.read_text(encoding="utf-8"), encoding="utf-8")
        # Control: the live file, as every hook calls it today, crashes with exit 1 (fail open).
        old = subprocess.run([sys.executable, str(live), "hook"], input=PAYLOAD, capture_output=True,
                             text=True, env=self.env, cwd=str(self.home), timeout=300)
        self.assertEqual(old.returncode, 1, old.stderr)
        self.assertIn("SyntaxError", old.stderr)
        # Through the release copy the same call is judged and refused.
        new = self.run_gate()
        self.assertEqual(new.returncode, 2, new.stderr)
        self.assertIn("PR release gate BLOCKED", new.stderr)

    def test_cut_reads_the_published_commit_not_the_working_tree(self):
        live = self.src / GATE_REL
        live.write_text(MARKERS + live.read_text(encoding="utf-8"), encoding="utf-8")
        cut = self.cut()
        self.assertEqual(cut.returncode, 0, cut.stderr)
        sha = git(self.src, "rev-parse", "origin/main")
        copied = (self.root / sha / GATE_REL).read_text(encoding="utf-8")
        self.assertNotIn("<<<<<<<", copied)
        self.assertEqual((self.root / "current").read_text().strip(), sha)


class CopyIntegrity(Fixture):
    def test_copy_files_are_read_only_and_verify(self):
        self.assertEqual(self.cut().returncode, 0)
        sha = (self.root / "current").read_text().strip()
        self.assertFalse(os.stat(self.root / sha / GATE_REL).st_mode & stat.S_IWRITE)
        self.assertEqual(self.tool("verify", "--root", str(self.root)).returncode, 0)

    def test_changed_copy_is_refused_and_nothing_runs(self):
        self.assertEqual(self.cut().returncode, 0)
        sha = (self.root / "current").read_text().strip()
        self.tamper(sha)
        self.assertEqual(self.tool("verify", "--root", str(self.root)).returncode, 1)
        result = self.run_gate()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("no verified release copy", result.stderr)

    def test_extra_file_in_copy_is_refused(self):
        self.assertEqual(self.cut().returncode, 0)
        sha = (self.root / "current").read_text().strip()
        cache = self.root / sha / "skills/pr-release-gate/scripts/__pycache__"
        os.chmod(cache.parent, 0o755)
        cache.mkdir()
        (cache / "pr_release_gate.cpython-311.pyc").write_bytes(b"planted")
        self.assertEqual(self.tool("verify", "--root", str(self.root)).returncode, 1)

    def test_changed_current_falls_back_to_the_previous_verified_copy(self):
        self.assertEqual(self.cut().returncode, 0)
        first = (self.root / "current").read_text().strip()
        (self.src / "hooks/lib/README-relcopy.txt").write_text("second\n", encoding="utf-8")
        second = self.publish("second")
        self.assertEqual(self.cut().returncode, 0)
        self.assertEqual((self.root / "current").read_text().strip(), second)
        self.assertEqual((self.root / "previous").read_text().strip(), first)
        self.tamper(second)
        result = self.run_gate()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(first[:12], result.stderr)

    def test_commit_that_does_not_compile_is_never_promoted(self):
        self.assertEqual(self.cut().returncode, 0)
        good = (self.root / "current").read_text().strip()
        live = self.src / GATE_REL
        live.write_text(MARKERS + live.read_text(encoding="utf-8"), encoding="utf-8")
        self.publish("conflicted commit")
        result = self.cut()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not compile", result.stderr)
        self.assertEqual((self.root / "current").read_text().strip(), good)

    def test_run_refuses_a_path_outside_the_copy(self):
        self.assertEqual(self.cut().returncode, 0)
        for rel in ("../outside.py", "skills/other/x.py", "skills/pr-release-gate/scripts/missing.py"):
            result = self.tool("run", "--root", str(self.root), rel)
            self.assertEqual(result.returncode, 3, rel)

    def test_install_puts_the_launcher_from_the_verified_copy(self):
        result = self.tool("install", "--repo", str(self.src), "--root", str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        sha = (self.root / "current").read_text().strip()
        self.assertEqual((self.root / "release_copy.py").read_bytes(),
                         (self.root / sha / "skills/pr-release-gate/scripts/release_copy.py").read_bytes())


class CallersUseTheCopy(unittest.TestCase):
    """Every caller this slice moves resolves the gate beside itself or through the launcher."""

    def test_pre_push_hook_calls_the_launcher(self):
        installer = load("install_pr_release_gate_t", SKILL / "scripts" / "install_pr_release_gate.py")
        text = installer.render_hook(Path(tempfile.gettempdir()) / "no-previous-hook")
        self.assertIn(f'"{installer.LAUNCHER}" run {GATE_REL} verify', text)
        self.assertNotIn(str(installer.GATE), text)

    @unittest.skipUnless(importlib.util.find_spec("fcntl"), "pr_shepherd.py needs fcntl (POSIX)")
    def test_shepherd_resolves_the_gate_beside_itself(self):
        shepherd = load("pr_shepherd_t", SKILL / "scripts" / "pr_shepherd.py")
        self.assertEqual(shepherd.GATE, SKILL / "scripts" / "pr_release_gate.py")

    def test_gate_and_wrapper_resolve_siblings_beside_themselves(self):
        gate = load("pr_release_gate_t", SKILL / "scripts" / "pr_release_gate.py")
        self.assertEqual(gate.ENGINEERING_GATE,
                         REPO / "skills/engineering-requirements/scripts/engineering_gate.py")
        wrapper = (SKILL / "scripts" / "pr_shepherd_all.sh").read_text(encoding="utf-8")
        self.assertNotIn('SCRIPTS="${SHEPHERD_SCRIPTS:-$HOME/.claude', wrapper)

    @unittest.skipUnless(hasattr(os, "getuid"), "the launchd installer needs a POSIX uid")
    def test_autopublish_plist_runs_through_the_launcher_and_refuses_without_it(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, home_env(home)):
            inst = load("install_receipt_autopublish_t", SKILL / "install" / "install-receipt-autopublish.py")
            inst.PLIST.parent.mkdir(parents=True)
            fake = lambda *a: mock.Mock(returncode=0, stderr="")  # noqa: E731
            with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(inst, "launchctl", fake), \
                    mock.patch.object(sys, "argv", ["x"]):
                self.assertEqual(inst.main(), 1)
                self.assertFalse(inst.PLIST.exists())
                inst.LAUNCHER.parent.mkdir(parents=True)
                inst.LAUNCHER.write_text("# launcher\n")
                self.assertEqual(inst.main(), 0)
            args = plistlib.loads(inst.PLIST.read_bytes())["ProgramArguments"]
            self.assertEqual(args[1:], [str(inst.LAUNCHER), "run",
                                        "skills/pr-release-gate/scripts/receipt_autopublish.py"])
            self.assertTrue(inst.is_ours(inst.PLIST))


if __name__ == "__main__":
    unittest.main()
