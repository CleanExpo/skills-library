"""A release run through wsl.exe is decided by the gate installed inside WSL (14/11/2026).

On a Windows PC the hook read `git -C /home/u/repo` as C:\\home\\u\\repo and refused every
WSL push, receipt or not. These tests pin the hand-off: the admitted shape reaches the WSL
gate, every other wsl.exe release shape is refused, the WSL gate's refusal is a refusal, and
the refusals that run before the hand-off (force, for one) still run first.
"""
from __future__ import annotations

import importlib.util
import io
import json
import shlex
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pr_release_gate_wsl", ROOT / "scripts" / "pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(gate)

PUSH = "wsl.exe -d Ubuntu -- git -C /home/u/repo push origin feature/x"


class WslReleasePartsTests(unittest.TestCase):
    def test_not_wsl_is_none(self):
        self.assertIsNone(gate.wsl_release_parts("git -C /tmp/r push origin feature/x"))

    def test_admitted_push_shape(self):
        self.assertEqual(
            gate.wsl_release_parts(PUSH),
            ("Ubuntu", None, ["git", "-C", "/home/u/repo", "push", "origin", "feature/x"]))

    def test_admitted_cd_shape_and_bare_wsl(self):
        self.assertEqual(
            gate.wsl_release_parts("wsl --cd /home/u/repo -- gh pr create --draft"),
            (None, "/home/u/repo", ["gh", "pr", "create", "--draft"]))

    def test_refused_shapes(self):
        for command in (
            "wsl.exe -e git -C /home/u/repo push origin feature/x",       # --exec form
            "wsl.exe -d Ubuntu git -C /home/u/repo push origin feature/x",  # no --
            "wsl.exe -d Ubuntu --",                                       # nothing to run
            "wsl.exe --cd home/u/repo -- git push origin feature/x",      # relative --cd
            "wsl.exe -d 'a;b' -- git push origin feature/x",              # distro is not a name
            "wsl.exe -d Ubuntu -d Debian -- git push origin feature/x",   # repeated option
            "wsl.exe -u root -- git push origin feature/x",               # option not admitted
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    gate.wsl_release_parts(command)


class WslDelegatedHookTests(unittest.TestCase):
    def _runner(self, returncode=0, stdout="", stderr=""):
        calls = []

        def runner(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
        return runner, calls

    def test_allow_only_when_wsl_gate_allows(self):
        runner, calls = self._runner(0, "PR_RELEASE_GATE_PASS head=abc\n")
        inner = ["git", "-C", "/home/u/repo", "-c", "credential.helper=!gh auth git-credential",
                 "push", "origin", "feature/x"]
        with mock.patch("sys.stdout", new=io.StringIO()) as out, mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(gate.wsl_delegated_hook("Ubuntu", None, inner, runner=runner), 0)
        self.assertIn("PR_RELEASE_GATE_PASS", out.getvalue())
        args, kwargs = calls[0]
        self.assertEqual(args[:5], ["wsl.exe", "-d", "Ubuntu", "--cd", "~"])
        self.assertEqual(args[-1], gate.WSL_GATE)
        sent = json.loads(kwargs["input"])
        self.assertEqual(sent["tool_input"]["command"], shlex.join(inner))
        self.assertEqual(shlex.split(sent["tool_input"]["command"]), inner)

    def test_cd_is_passed_as_cwd(self):
        runner, calls = self._runner(0)
        with mock.patch("sys.stdout", new=io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()):
            gate.wsl_delegated_hook(None, "/home/u/repo", ["gh", "pr", "create"], runner=runner)
        args, kwargs = calls[0]
        self.assertEqual(args[:3], ["wsl.exe", "--cd", "/home/u/repo"])
        sent = json.loads(kwargs["input"])
        self.assertEqual((sent["cwd"], sent["tool_input"]["cwd"]), ("/home/u/repo", "/home/u/repo"))

    def test_wsl_gate_refusal_is_a_refusal(self):
        for code in (1, 2, 127):
            runner, _ = self._runner(code, "", "PR release gate BLOCKED: missing exact-SHA PR release receipt\n")
            with self.subTest(code=code), mock.patch("sys.stdout", new=io.StringIO()), \
                    mock.patch("sys.stderr", new=io.StringIO()) as err:
                self.assertEqual(gate.wsl_delegated_hook("Ubuntu", None, ["git", "push"], runner=runner), 2)
                self.assertIn("missing exact-SHA", err.getvalue())

    def test_wsl_unavailable_is_a_refusal(self):
        for exc in (FileNotFoundError("wsl.exe"), subprocess.TimeoutExpired("wsl.exe", 1)):
            def runner(args, **kwargs):
                raise exc
            with self.subTest(exc=type(exc).__name__), mock.patch("sys.stderr", new=io.StringIO()):
                self.assertEqual(gate.wsl_delegated_hook("Ubuntu", None, ["git", "push"], runner=runner), 2)


class HookRoutingTests(unittest.TestCase):
    def _hook(self, command):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/tmp"})
        with mock.patch("sys.stdin", new=io.StringIO(payload)), mock.patch("sys.stderr", new=io.StringIO()), \
                mock.patch("sys.stdout", new=io.StringIO()):
            return gate.hook()

    def test_admitted_push_goes_to_wsl_gate_and_takes_its_answer(self):
        for answer in (0, 2):
            with self.subTest(answer=answer), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=answer) as delegated:
                self.assertEqual(self._hook(PUSH), answer)
                delegated.assert_called_once_with(
                    "Ubuntu", None, ["git", "-C", "/home/u/repo", "push", "origin", "feature/x"])

    def test_unadmitted_wsl_push_refused_without_asking_wsl(self):
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
            self.assertEqual(self._hook("wsl.exe -e git -C /home/u/repo push origin feature/x"), 2)
            delegated.assert_not_called()

    def test_force_push_refused_before_the_hand_off(self):
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
            self.assertEqual(self._hook("wsl.exe -d Ubuntu -- git -C /home/u/repo push --force origin feature/x"), 2)
            delegated.assert_not_called()

    def test_non_release_wsl_command_not_routed(self):
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=2) as delegated:
            self.assertEqual(self._hook("wsl.exe -d Ubuntu -- ls /home"), 0)
            delegated.assert_not_called()


if __name__ == "__main__":
    unittest.main()
