"""A release sent over ssh to a registered host is decided by the gate installed there (06/12/2026).

Founder approval 06/12/2026 ("approve 1-3", item 3): the agent pushes its own branch after the
exact-commit gate passes. The PC gate cannot read the Mac mini's repository or receipt, so it
refused every `ssh mini 'git -C ... push ...'` and each push waited for the founder. These tests
pin the hand-off: the admitted shape reaches the remote gate, every other ssh release shape is
refused, the remote gate's refusal is a refusal, a failed ssh is a refusal, and the refusals that
run first (force, --no-verify, agent merge) still run first.
"""
from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pr_release_gate_ssh", ROOT / "scripts" / "pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(gate)

HOSTS = {"mini"}
INNER = 'git -C "/Volumes/Mini Mini 2T Storage/worktrees/Synthex/pr-1" push origin fix/x'
PUSH = f"ssh mini '{INNER}'"


class SshReleasePartsTests(unittest.TestCase):
    def test_not_ssh_is_none(self):
        self.assertIsNone(gate.ssh_release_parts("git -C /tmp/r push origin fix/x", HOSTS))

    def test_ssh_that_releases_nothing_is_none(self):
        for command in ("ssh mini 'git -C /r log --oneline -1'", "ssh mini 'ls /tmp'",
                        "ssh -o BatchMode=yes mini 'cat /tmp/x'"):
            with self.subTest(command=command):
                self.assertIsNone(gate.ssh_release_parts(command, HOSTS))

    def test_admitted_push_shape(self):
        self.assertEqual(gate.ssh_release_parts(PUSH, HOSTS), ("mini", INNER))

    def test_refused_shapes(self):
        for command in (
            f"ssh -p 22 mini '{INNER}'",                           # ssh option
            f"ssh evil '{INNER}'",                                  # host not registered
            "ssh mini git -C /r push origin fix/x",                 # not one string
            "ssh mini 'git -C /r push origin fix/x; rm -rf /tmp/a'",  # chained
            "ssh mini 'git -C /r push origin fix/x && echo y'",     # chained
            "ssh mini 'git -C $HOME/r push origin fix/x'",          # expansion
            "ssh mini 'git -C /r push origin fix/*'",               # glob
            "ssh mini 'cd /r; git push origin fix/x'",              # chained
            "ssh 'mini;x' 'git -C /r push origin fix/x'",           # host is not a name
            "ssh mini 'gh pr create --draft' extra",                # extra word
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    gate.ssh_release_parts(command, HOSTS)

    def test_hosts_file_is_the_allow_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hosts.json"
            path.write_text(json.dumps({"hosts": ["mini", "bad host", 7]}), encoding="utf-8")
            self.assertEqual(gate.remote_gate_hosts(path), {"mini"})
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(gate.remote_gate_hosts(path), set())
            self.assertEqual(gate.remote_gate_hosts(Path(tmp) / "missing.json"), set())

    def test_shipped_hosts_file_lists_the_approved_hosts(self):
        # mini: founder approval 06/12/2026. macbook: founder approval 11/12/2026 (UNI-3888).
        # Any other host needs its own founder approval before it is added here.
        self.assertEqual(gate.remote_gate_hosts(), {"mini", "macbook"})


class SshDelegatedHookTests(unittest.TestCase):
    def _runner(self, returncode=0, stdout="", stderr=""):
        calls = []

        def runner(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
        return runner, calls

    def _quiet(self):
        return mock.patch("sys.stdout", new=io.StringIO()), mock.patch("sys.stderr", new=io.StringIO())

    def test_allow_only_when_remote_gate_allows(self):
        runner, calls = self._runner(0, f"PR_RELEASE_GATE_PASS head=abc\n{gate.hook_allow_line([INNER])}\n")
        out, err = self._quiet()
        with out as o, err:
            self.assertEqual(gate.ssh_delegated_hook("mini", INNER, runner=runner), 0)
        self.assertIn("PR_RELEASE_GATE_PASS", o.getvalue())
        args, kwargs = calls[0]
        self.assertEqual(args, ["ssh", "-o", "BatchMode=yes", "mini", gate.SSH_GATE])
        self.assertEqual(json.loads(kwargs["input"])["tool_input"]["command"], INNER)

    def test_exit_zero_without_this_commands_allow_line_is_a_refusal(self):
        other = gate.hook_allow_line(["git push origin other"])
        for stdout in ("", "{}", "garbage\n", f"{other}\n",
                       f"{gate.hook_allow_line([INNER])}\ntrailing\n"):
            with self.subTest(stdout=stdout):
                runner, _ = self._runner(0, stdout)
                out, err = self._quiet()
                with out, err as e:
                    self.assertEqual(gate.ssh_delegated_hook("mini", INNER, runner=runner), 2)
                self.assertIn("no allow answer", e.getvalue())

    def test_remote_gate_is_asked_to_attest(self):
        self.assertTrue(gate.SSH_GATE.endswith(" hook --attest"))

    def test_remote_refusal_is_a_refusal(self):
        runner, _ = self._runner(2, "", "PR release gate BLOCKED: no receipt\n")
        out, err = self._quiet()
        with out, err as e:
            self.assertEqual(gate.ssh_delegated_hook("mini", INNER, runner=runner), 2)
        self.assertIn("refused", e.getvalue())

    def test_ssh_failure_is_a_refusal(self):
        def runner(args, **kwargs):
            raise OSError("ssh: connect to host mini: timed out")
        out, err = self._quiet()
        with out, err as e:
            self.assertEqual(gate.ssh_delegated_hook("mini", INNER, runner=runner), 2)
        self.assertIn("could not run", e.getvalue())


class SshHookIntegrationTests(unittest.TestCase):
    """_hook_command routes the admitted shape to the remote gate and refuses the rest."""

    def _run(self, command, tool="Bash"):
        with mock.patch.object(gate, "remote_gate_hosts", return_value=HOSTS), \
             mock.patch.object(gate, "ssh_delegated_hook", return_value=0) as delegated, \
             mock.patch("sys.stdout", new=io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()) as err:
            code = gate._hook_command(command, tool, None)
        return code, delegated, err.getvalue()

    def test_admitted_push_is_delegated(self):
        code, delegated, _ = self._run(PUSH)
        self.assertEqual(code, 0)
        delegated.assert_called_once_with("mini", INNER)

    def test_force_and_no_verify_refused_before_delegation(self):
        for command in (f"ssh mini '{INNER} --force'", f"ssh mini '{INNER} -f'",
                        f"ssh mini '{INNER} --no-verify'", f"ssh mini '{INNER} --force-with-lease'"):
            with self.subTest(command=command):
                code, delegated, _ = self._run(command)
                self.assertEqual(code, 2)
                delegated.assert_not_called()

    def test_agent_merge_and_ready_refused_before_delegation(self):
        for action in ("merge 7", "ready 7"):
            with self.subTest(action=action):
                code, delegated, _ = self._run(f"ssh mini 'gh pr {action}'")
                self.assertEqual(code, 2)
                delegated.assert_not_called()

    def test_unregistered_host_refused(self):
        code, delegated, err = self._run(f"ssh other '{INNER}'")
        self.assertEqual(code, 2)
        delegated.assert_not_called()
        self.assertIn("remote-gate-hosts.json", err)

    def test_served_tool_refused(self):
        code, delegated, _ = self._run(PUSH, tool="mcp__desktop__start_process")
        self.assertEqual(code, 2)
        delegated.assert_not_called()

    def test_pr_creation_over_ssh_refused_before_delegation(self):
        for command in ("ssh mini 'gh pr create --draft --title x --body y'", "ssh mini 'gh pr create'"):
            with self.subTest(command=command):
                code, delegated, err = self._run(command)
                self.assertEqual(code, 2)
                delegated.assert_not_called()
                self.assertIn("not created over ssh", err)

    def test_nested_gh_pr_update_and_view_reach_the_remote_gate(self):
        for action in ("update-branch 7", "view 7"):
            with self.subTest(action=action):
                code, delegated, _ = self._run(f"ssh mini 'gh pr {action}'")
                self.assertEqual(code, 0)
                delegated.assert_called_once_with("mini", f"gh pr {action}")

    def test_non_release_ssh_untouched(self):
        code, delegated, _ = self._run("ssh mini 'git -C /r log --oneline -1'")
        self.assertEqual(code, 0)
        delegated.assert_not_called()



class HookAttestTests(unittest.TestCase):
    """`hook --attest` prints the allow line after an allow, and nothing like it after a refusal."""

    def _hook(self, command):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        with mock.patch("sys.stdin", new=io.StringIO(payload)), \
             mock.patch("sys.stdout", new=io.StringIO()) as out, \
             mock.patch("sys.stderr", new=io.StringIO()):
            code = gate.hook(attest=True)
        return code, out.getvalue()

    def test_allow_prints_the_line_for_this_command(self):
        code, out = self._hook("ls")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip().splitlines()[-1], gate.hook_allow_line(["ls"]))

    def test_refusal_prints_no_allow_line(self):
        code, out = self._hook("git push --no-verify origin x")
        self.assertEqual(code, 2)
        self.assertNotIn(gate.HOOK_ALLOW_MARK, out)


if __name__ == "__main__":
    unittest.main()
