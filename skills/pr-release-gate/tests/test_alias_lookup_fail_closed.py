"""The persisted-alias check must fail closed and read the config git itself will read.

CI run 46565761427 (01/12/2026, loaded self-hosted runner): `git shipit` with
`alias.shipit = push` in ~/.gitconfig was ALLOWED. The hook's `git config --get alias.shipit`
timed out (5 s limit) or failed, and "could not read the alias" was treated as "no alias".
The same design let `git -C <repo> shipit` through when the alias lived in <repo>'s own
config: the lookup read the hook's directory, not the one git would use.

Rule pinned here: a git subcommand that is not one of git's own commands is allowed only when
its alias was read in the config git will read and does not release. Anything else refuses.
Git's own commands (status, log, push...) never run an alias, so they stay allowed.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "hooks" / "lib"))
from user_home import home_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "pr_release_gate.py"
REAL_GIT = shutil.which("git")

# Wraps the real git. FAKE_MODE=error makes only `git ... config --get alias.*` fail with 128,
# the way git does on an unreadable config; every other call is the real git.
FAKE_GIT = """#!/bin/sh
for a in "$@"; do
  case "$a" in alias.*)
    if [ "$FAKE_MODE" = "error" ]; then echo "fatal: bad config line 1" >&2; exit 128; fi ;;
  esac
done
exec "{git}" "$@"
"""


def _clean_env(home: str) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in ("PR_RELEASE_GATE_HUMAN_OVERRIDE", "GH_REPO", "GIT_DIR", "GIT_WORK_TREE",
                        "GIT_CONFIG_GLOBAL")}
    env.update(home_env(home))
    return env


def run_hook(command: str, home: str, fakebin: str | None = None, mode: str = "normal",
             cwd: str | None = None) -> subprocess.CompletedProcess:
    env = _clean_env(home)
    if fakebin:
        env["PATH"] = fakebin + os.pathsep + env.get("PATH", "")
        env["FAKE_MODE"] = mode
    with tempfile.TemporaryDirectory() as scratch:
        where = cwd or scratch
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": where,
                   "tool_input": {"command": command}}
        return subprocess.run([sys.executable, str(HOOK), "hook"], input=json.dumps(payload),
                              capture_output=True, text=True, cwd=where, env=env, timeout=120)


def load_gate():
    spec = importlib.util.spec_from_file_location("pr_release_gate_alias_test", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Fixture(unittest.TestCase):
    def setUp(self):
        self._dirs = [tempfile.TemporaryDirectory() for _ in range(4)]
        self.home, self.repo, self.fakebin, self.other_home = (d.name for d in self._dirs)
        Path(self.home, ".gitconfig").write_text(
            "[alias]\n\tshipit = push\n\tlg = log --oneline\n")
        Path(self.other_home, ".gitconfig").write_text("[alias]\n\tsneak = push\n")
        env = _clean_env(self.home)
        subprocess.run(["git", "init", "-q", self.repo], check=True, env=env)
        for key, value in (("alias.local", "push"), ("alias.deploy", "local"),
                           ("alias.tidy", "status")):
            subprocess.run(["git", "-C", self.repo, "config", key, value], check=True, env=env)
        fake = Path(self.fakebin, "git")
        fake.write_text(FAKE_GIT.replace("{git}", REAL_GIT))
        fake.chmod(0o755)

    def tearDown(self):
        for d in self._dirs:
            d.cleanup()

    def refused(self, command, **kw):
        result = run_hook(command, self.home, **kw)
        self.assertEqual(result.returncode, 2, f"ALLOWED: {command} -> {result.stderr}")
        return result

    def allowed(self, command, **kw):
        result = run_hook(command, self.home, **kw)
        self.assertEqual(result.returncode, 0, f"REFUSED: {command} -> {result.stderr}")


class LookupFailureRefuses(Fixture):
    """The CI failure: an alias table the gate cannot read must never mean "no alias"."""

    def test_lookup_error_refuses_an_alias_that_pushes(self):
        result = self.refused("git shipit", fakebin=self.fakebin, mode="error")
        self.assertIn("could not read", result.stderr)

    def test_lookup_error_refuses_an_unknown_subcommand_too(self):
        # the gate cannot tell a harmless alias from a pushing one it could not read
        self.refused("git lg", fakebin=self.fakebin, mode="error")

    def test_lookup_error_leaves_gits_own_commands_alone(self):
        for command in ("git status", "git log --oneline -3", "git -C . status"):
            with self.subTest(command=command):
                self.allowed(command, fakebin=self.fakebin, mode="error")

    def test_timeout_and_unstartable_git_refuse(self):
        gate = load_gate()
        boom = {
            "timeout": subprocess.TimeoutExpired(["git"], 5),
            "cannot start": FileNotFoundError("git"),
        }
        for label, exc in boom.items():
            with self.subTest(label), mock.patch.object(gate.subprocess, "run", side_effect=exc):
                reason = gate.hidden_release_reason("git shipit", self.home)
                self.assertIsNotNone(reason, f"{label}: allowed")
                self.assertIn("could not read", reason)
                self.assertIsNone(gate.hidden_release_reason("git status", self.home),
                                  f"{label}: git's own command refused")
        with mock.patch.object(gate.shutil, "which", return_value=None):
            self.assertIsNotNone(gate.hidden_release_reason("git shipit", self.home))


class LookupReadsGitsOwnConfig(Fixture):
    """The alias must be read where git will read it, not in the hook's directory.

    Paths are quoted: a runner's temp folder can hold spaces (/Volumes/Mini Mini 2T Storage).
    """

    def setUp(self):
        super().setUp()
        q = shlex.quote
        self.r, self.oh, self.fb = q(self.repo), q(self.other_home), q(self.fakebin)
        self.rgit = q(self.repo + "/.git")

    def test_alias_in_another_repository_is_found(self):
        for command in (f"git -C {self.r} local", f"git --git-dir={self.rgit} local",
                        f"git -C {self.r} deploy"):  # deploy -> local -> push
            with self.subTest(command=command):
                self.refused(command)

    def test_assignment_that_moves_home_is_followed(self):
        self.refused(f"HOME={self.oh} git sneak")
        self.refused(f"env HOME={self.oh} git sneak")

    def test_unknown_context_refuses_non_builtin_subcommands(self):
        for command in (f"cd {self.r} && git local", f"cd {self.r}; git tidy",
                        f"HOME={self.oh}; git sneak", "sudo -u nobody git sneak",
                        f"env -C {self.r} git local", "GIT_DIR=$X git local",
                        # the shell expands ~, so the hook cannot read HOME=~/x as written
                        "HOME=~/elsewhere git sneak", "git -C ~/elsewhere local",
                        # a typed PATH or path can run a different git than the one asked:
                        # `nosuch` has no alias in any config the hook can read, so only the
                        # executable rule can refuse it
                        f"PATH={self.fb}:/usr/bin:/bin git nosuch",
                        f"{q_join(self.fakebin, 'git')} nosuch",
                        "LD_PRELOAD=/x.so git nosuch", "FOO=1 git lg"):
            with self.subTest(command=command):
                self.refused(command)

    def test_harmless_lookalikes_stay_allowed(self):
        for command in ("git lg", f"git -C {self.r} tidy", f"git -C {self.r} status",
                        f"cd {self.r} && git status", f"HOME={self.oh} git status",
                        "git status && git lg", "ls && git lg",
                        f"PATH={self.fb}:/usr/bin:/bin git status", "FOO=1 git status",
                        f"{shlex.quote(REAL_GIT)} lg"):
            with self.subTest(command=command):
                self.allowed(command)


def q_join(*parts: str) -> str:
    return shlex.quote(os.path.join(*parts))


if __name__ == "__main__":
    unittest.main()
