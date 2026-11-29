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
        self.assertEqual(args[:4], ["wsl.exe", "-d", "Ubuntu", "--"])
        self.assertEqual(args[-1], gate.WSL_GATE)
        sent = json.loads(kwargs["input"])
        self.assertEqual(sent["tool_input"]["command"], shlex.join(inner))
        self.assertEqual(shlex.split(sent["tool_input"]["command"]), inner)

    def test_no_cd_starts_the_gate_where_the_command_starts(self):
        # Without --cd, wsl.exe runs the command in the caller's folder (translated into
        # WSL), not in ~. The gate must start there too, or it checks another repository.
        runner, calls = self._runner(0)
        with mock.patch("sys.stdout", new=io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()):
            gate.wsl_delegated_hook(None, None, ["git", "push", "origin", "feature/x"],
                                    start_dir=r"D:\work\repo", runner=runner)
        args, kwargs = calls[0]
        self.assertNotIn("--cd", args)
        self.assertEqual(args[:2], ["wsl.exe", "--"])
        self.assertEqual(kwargs.get("cwd"), r"D:\work\repo")
        sent = json.loads(kwargs["input"])
        self.assertNotIn("cwd", sent)
        self.assertNotIn("cwd", sent["tool_input"])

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
                    "Ubuntu", None, ["git", "-C", "/home/u/repo", "push", "origin", "feature/x"],
                    start_dir="/tmp")

    def test_plain_release_inside_wsl_goes_to_wsl_gate(self):
        for command in (
            "WSL.EXE --cd /home/u/repo -- git push origin feature/x",
            "wsl.exe -- git -C /home/u/repo push origin feature/x",
            "/c/Windows/System32/wsl.exe -d Ubuntu -- gh pr create --draft",
            r"'C:\Windows\System32\wsl.exe' -- git push origin feature/x",
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=2) as delegated:
                self.assertEqual(self._hook(command), 2)
                delegated.assert_called_once()
                self.assertIn(delegated.call_args.args[2][0], ("git", "gh"))

    def test_wrapped_release_inside_wsl_is_refused_before_asking_wsl(self):
        # Codex P1 on ace5acf8: `wsl.exe -- bash -lc "git push ..."` was not seen as a
        # release at all and returned 0. Now the command inside an admitted wsl.exe call is
        # held to the plain-release rule on this side, whatever gate version WSL has.
        for command in (
            'wsl.exe -- bash -lc "git -C /home/u/repo push origin feature/x"',
            'wsl.exe -d Ubuntu -- sh -c "gh pr create --draft"',
            'wsl -- /bin/bash -lc "git push origin feature/x"',
            "wsl.exe -- env -C /home/u/other gh pr create --draft",
            "wsl.exe --cd /home/u/r -- sudo git push origin feature/x",
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
                self.assertEqual(self._hook(command), 2)
                delegated.assert_not_called()

    def test_shell_wrapped_release_in_unadmitted_shape_refused(self):
        for command in ('wsl.exe -e bash -lc "git push origin feature/x"',
                        'wsl.exe --exec sh -c "gh pr create --draft"',
                        'wsl.exe -u root -- bash -lc "git push origin feature/x"'):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
                self.assertEqual(self._hook(command), 2)
                delegated.assert_not_called()

    def test_wsl_anywhere_but_the_admitted_outer_form_is_refused(self):
        # Codex P1 on 52c53c2b: `env wsl.exe --cd X -- git push` skipped the WSL hand-off
        # (the first word is env) and the host gate checked the CALLER's repository, so a
        # host receipt let a push of X through. Same kind as the round-1 finding: routing
        # and release detection read the command differently. Routing now asks the one
        # normaliser whether WSL runs anything, and admits only the outer form.
        for command in (
            "env wsl.exe --cd /home/u/other -- git push origin feature/x",
            "sudo wsl.exe -- git push origin feature/x",
            "timeout 60 wsl --cd /home/u/r -- gh pr create --draft",
            "env FOO=1 wsl.exe -d Ubuntu -- ls /home",
            'bash -lc "wsl.exe -- git push origin feature/x"',
            'sh -c "env wsl.exe -- git -C /home/u/r push origin x"',
            "wsl.exe -- ls /home && echo done",
            "echo x | xargs wsl.exe -- git push origin feature/x",
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated, \
                    mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
                self.assertEqual(self._hook(command), 2)
                delegated.assert_not_called()
                host_receipt.assert_not_called()

    def test_release_behind_any_word_but_git_or_gh_is_refused(self):
        # Codex P1 on 26c8d0e9: the gate stripped `env -C OTHER` and checked the CALLER's
        # repository, while the release ran in OTHER. Third finding of the same kind (the gate
        # checks a different place from where the command runs). Instead of modelling what each
        # wrapper does to the directory (a deny-list: `sudo -i` would be the next miss), only a
        # plain git / gh release is decided; anything in front of it is refused.
        for command in (
            # directory changes
            "env -C /home/u/other gh pr create --draft",
            "env --chdir=/home/u/other git push origin feature/x",
            "env -C/home/u/other git push origin feature/x",
            "env -iC /home/u/other git push origin feature/x",
            "sudo -D /home/u/other git push origin feature/x",
            "sudo --chdir /home/u/other gh pr ready 7",
            "sudo -i git push origin feature/x",
            'su - bob -c "git push origin feature/x"',
            'env -S "-C /home/u/other git push origin feature/x"',
            # programs that move the root, the namespace or the user
            "chroot /srv/other git push origin feature/x",
            "nsenter -t 1 -m git push origin feature/x",
            "doas git push origin feature/x",
            "flock /tmp/lock git push origin feature/x",
            # wrappers main used to see through and then check the caller's repository
            "sudo git push origin feature/x",
            "timeout 60 git push origin feature/x",
            "env -i git push origin feature/x",
            "nice -n 5 git push origin feature/x",
            "command git push origin feature/x",
            "exec git push origin feature/x",
            "echo x | xargs git push origin",
            'bash -c "git push origin feature/x"',
            'eval "git push origin feature/x"',
            # before: the push inside `su -c` was not seen at all and returned 0 unchecked
            'su -c "git push origin feature/x" bob',
            'runuser --command="gh pr create --draft" bob',
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
                self.assertEqual(self._hook(command), 2)
                host_receipt.assert_not_called()

    def test_release_the_normaliser_cannot_reach_is_refused(self):
        # Codex P1 on f10f62ce (same on main): these were never seen as releases and returned
        # 0 with no receipt read, because detection looked only at the command position after
        # the wrappers it knew. A segment that is not plain git / gh is now searched from every
        # word and inside every multi-word argument.
        for command in (
            "flock /tmp/lock /usr/bin/git push origin x",
            "chroot /srv/other /usr/bin/git push origin x",
            "nsenter -t 1 -m /usr/bin/git push origin x",
            "nohup flock /tmp/l /usr/bin/git push origin x",
            'flock /tmp/lock sh -c "git push origin x"',
            'parallel ::: "git push origin x"',
            'flock /tmp/lock /usr/bin/gh pr merge 7',
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
                self.assertEqual(self._hook(command), 2)
                host_receipt.assert_not_called()
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
            self.assertEqual(self._hook("wsl.exe -- flock /tmp/lock /usr/bin/git push origin x"), 2)
            delegated.assert_not_called()

    def test_update_branch_takes_the_release_path(self):
        # Merging main brought an update-branch exit that ran before the plain-release rule,
        # so `flock /tmp/l gh pr update-branch 7` reached update_branch_hook and was admitted
        # on a receipt: a wrapper that can change where the command runs (kind K2).
        for command in (
            "flock /tmp/l gh pr update-branch 7",
            "timeout 5 gh pr update-branch 7",
            "bash -c 'gh pr update-branch 7'",
            "env -C /other gh pr update-branch 7",
            "sudo gh pr update-branch 7",
            "gh.exe pr update-branch 7",  # a .exe spelling is not plain, as for git.exe push
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "update_branch_hook", return_value=0) as update, \
                    mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
                self.assertEqual(self._hook(command), 2)
                update.assert_not_called()
                host_receipt.assert_not_called()
        # Every gh pr action the gate treats as a release or an update, read from the gate's
        # own sets, so an action added later cannot reach a decision from behind a wrapper.
        actions = sorted(gate.RELEASE_ACTIONS | gate.UPDATE_ACTIONS)
        self.assertIn("update-branch", actions)
        for action in actions:
            for wrapper in ("flock /tmp/l", "timeout 5", "env -C /other"):
                command = f"{wrapper} gh pr {action} 7"
                with self.subTest(command=command), \
                        mock.patch.object(gate, "update_branch_hook", return_value=0) as update, \
                        mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
                    self.assertEqual(self._hook(command), 2)
                    update.assert_not_called()
                    host_receipt.assert_not_called()
        # --repo keeps its own message and still refuses before the update decision.
        with mock.patch.object(gate, "update_branch_hook", return_value=0) as update:
            self.assertEqual(self._hook("gh pr update-branch 7 --repo o/r"), 2)
            update.assert_not_called()
        # The plain command (gh, or a path to gh) is still decided by update_branch_hook.
        for command in ("gh pr update-branch 7", "/usr/bin/gh pr update-branch"):
            for answer in (0, 2):
                with self.subTest(command=command, answer=answer), \
                        mock.patch.object(gate, "update_branch_hook", return_value=answer) as update:
                    self.assertEqual(self._hook(command), answer)
                    update.assert_called_once()

    def test_wsl_or_an_alias_behind_any_word_is_refused(self):
        # Codex P1 on 0464e7ca: `cmd.exe /c wsl.exe -- git p` returned 0 with neither receipt
        # nor delegation called. `p` can be a git alias for push that exists only inside WSL,
        # where Windows cannot read it. Third finding of the kind "WSL runs a command the gate
        # does not route". Cause: WSL detection read past known wrappers only, and release
        # detection searched every word but knew only the literal word push. One walker now
        # decides both, at every word and inside every multi-word argument: WSL running
        # anything, a git subcommand that is not a built-in that cannot push, or a gh command
        # that is a release or not a known gh command, is refused.
        for command in (
            "cmd.exe /c wsl.exe -- git p",
            "flock /tmp/l wsl.exe -- git p",
            'powershell.exe -Command "wsl.exe -- git p"',
            'cmd /c "wsl -e git p"',
            "cmd.exe /c C:\\Windows\\System32\\wsl.exe -- git p",
            'cmd.exe /c "powershell -Command \\"wsl.exe git p\\""',
            "flock /tmp/l wsl git p",
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated, \
                    mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
                self.assertEqual(self._hook(command), 2)
                delegated.assert_not_called()
                host_receipt.assert_not_called()
        # The same gap without WSL: a Windows alias or a .exe spelling behind an unknown word.
        for command in (
            "flock /tmp/l git p",
            "cmd.exe /c git p",
            "timeout 5 git p origin x",
            'flock /tmp/l sh -c "git p"',
            "cmd.exe /c git.exe push origin x",
            "git.exe push origin x",
            '"C:\\Program Files\\Git\\cmd\\git.exe" push origin x',
            "flock /tmp/l gh co 7",
            "flock /tmp/l gh pr update-branch 7",
            "flock /tmp/l gh extension exec anything",
            "flock /tmp/l git -c alias.s=push s",
            "flock /tmp/l git $SUB origin x",
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
                self.assertEqual(self._hook(command), 2)
                host_receipt.assert_not_called()
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
            self.assertEqual(self._hook("wsl.exe -- flock /tmp/l git p"), 2)
            delegated.assert_not_called()

    def test_every_spelling_of_git_or_gh_is_read_as_git_or_gh(self):
        # Codex P1 on 98f64b57: `gh.exe api -X POST repos/o/r/pulls ...` returned 0 while
        # `gh api ...` was refused. Fourth finding of the kind "a release the gate does not
        # find". Cause: each reader compared the command name its own way (exact word `gh`,
        # basename == "gh", or the walker's own reading). The normaliser now owns the name:
        # it rewrites every spelling (path, case, .exe) of git, gh, the shells and the
        # wrappers once, and every check reads that normalised form.
        for command in (
            "gh.exe api -X POST repos/o/r/pulls -f title=x -f head=x -f base=main",
            "flock /tmp/l gh.exe api -X PUT repos/o/r/pulls/1/merge",
            "gh.exe api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
            "GH api -X PUT repos/o/r/pulls/1/merge",
            '"C:\\Program Files\\GitHub CLI\\gh.exe" api -X PUT repos/o/r/pulls/1/merge',
            "gh.exe pr merge 7",
            "git.exe -c alias.x=push x",
            "Git push origin x",
            'bash.exe -c "git push origin x"',
            'BASH -c "gh.exe pr create --draft"',
            "flock /tmp/l GIT.EXE push origin x",
            "env.exe git push origin x",
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated, \
                    mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
                self.assertEqual(self._hook(command), 2)
                delegated.assert_not_called()
                host_receipt.assert_not_called()
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
            self.assertEqual(self._hook("wsl.exe -- gh.exe api -X PUT repos/o/r/pulls/1/merge"), 2)
            delegated.assert_not_called()
        for command in ("gh.exe pr view 7", "gh.exe api repos/o/r/pulls", "git.exe status",
                        "GIT log --oneline -1"):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "verify_receipt", return_value=2) as host_receipt:
                self.assertEqual(self._hook(command), 0)
                host_receipt.assert_not_called()

    def test_known_commands_behind_a_word_still_run(self):
        for command in (
            "timeout 60 git fetch origin",
            "flock /tmp/l git status",
            "nice git log --oneline -3",
            "cmd.exe /c git.exe status",
            "flock /tmp/l gh pr view 7",
            "timeout 30 gh pr checks 7",
            'python3 tools/report.py "git log"',
            "cmd.exe /c wsl.exe --list --verbose",
            'grep -n "cmd.exe /c wsl.exe -- git p" notes.md',
            'git commit -m "cmd.exe /c wsl.exe -- git p"',
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=2) as delegated, \
                    mock.patch.object(gate, "verify_receipt", return_value=2) as host_receipt:
                self.assertEqual(self._hook(command), 0)
                delegated.assert_not_called()
                host_receipt.assert_not_called()

    def test_data_only_program_mentioning_a_release_is_not_refused(self):
        for command in ('grep -rn "git push" docs/', "echo 'next: git push origin x'",
                        'printf "%s\\n" "git push"', "flock /tmp/lock /usr/bin/git status"):
            with self.subTest(command=command):
                self.assertEqual(self._hook(command), 0)

    def test_wrapper_without_a_release_is_not_refused(self):
        for command in ("env -C /tmp git status", "sudo git status", 'bash -c "git log -1"',
                        'su -c "git status" bob', "timeout 60 git fetch origin"):
            with self.subTest(command=command):
                self.assertEqual(self._hook(command), 0)

    def test_plain_release_still_reaches_the_receipt(self):
        # Control for the allow-list: plain forms are decided by the receipt, as before.
        for command in (
            "git push origin feature/x",
            "git -C /tmp push origin feature/x",
            "/usr/bin/git push origin feature/x",
            "GIT_TRACE=1 git push origin feature/x",
            "gh pr create --draft",
            # `gh pr ready 7` left this list on 24/11/2026: no agent readies a PR (R2), so it
            # is refused before the receipt (test_agent_merge_refused.py).
        ):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "release_targets", return_value=["/tmp"]), \
                    mock.patch.object(gate.os, "chdir"), \
                    mock.patch.object(gate, "publish_if_required", return_value=0), \
                    mock.patch.object(gate, "head_github_problems", return_value=[]), \
                    mock.patch.object(gate, "remote_checks_problems", return_value=[]), \
                    mock.patch.object(gate, "run_git", return_value="0" * 40), \
                    mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
                self.assertEqual(self._hook(command), 0)
                host_receipt.assert_called_once()

    def test_options_are_read_the_way_getopt_reads_them(self):
        # The normaliser still has to FIND a release behind a wrapper so it can be refused.
        # Before: `env -iC /x bash -c "..."` was read as the command `/x`, and the release
        # inside the string was not found.
        for command, runs in (
            ("env -iC /x git push", ["git", "push"]),
            ("sudo --chdir /x git push", ["git", "push"]),
            ("sudo -ED /x git push", ["git", "push"]),
            ("env -C/x git push", ["git", "push"]),
            ("env -i git push", ["git", "push"]),
        ):
            with self.subTest(command=command):
                self.assertEqual(gate.normalise_segment(shlex.split(command))[0], [runs])
        with mock.patch.object(gate, "verify_receipt", return_value=0) as host_receipt:
            self.assertEqual(self._hook('env -iC /x bash -c "git push origin feature/x"'), 2)
            host_receipt.assert_not_called()

    def test_wsl_running_nothing_behind_a_wrapper_is_not_refused(self):
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=2) as delegated:
            self.assertEqual(self._hook("env wsl -l -v"), 0)
            delegated.assert_not_called()

    def test_wsl_release_inside_a_compound_command_is_not_allowed(self):
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
            self.assertNotEqual(self._hook("cd /tmp && wsl.exe -- git push origin feature/x"), 0)
            delegated.assert_not_called()

    def test_unadmitted_wsl_push_refused_without_asking_wsl(self):
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
            self.assertEqual(self._hook("wsl.exe -e git -C /home/u/repo push origin feature/x"), 2)
            delegated.assert_not_called()

    def test_force_push_refused_before_the_hand_off(self):
        with mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
            self.assertEqual(self._hook("wsl.exe -d Ubuntu -- git -C /home/u/repo push --force origin feature/x"), 2)
            delegated.assert_not_called()

    def test_every_admitted_command_is_decided_by_the_wsl_gate(self):
        # Windows cannot read the WSL repository, its aliases or its receipt, so it cannot
        # tell a release from a non-release inside WSL (a variable or alias can hide a push).
        # The WSL gate decides every admitted command, and its answer is final both ways.
        for answer in (0, 2):
            with self.subTest(answer=answer), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=answer) as delegated:
                self.assertEqual(self._hook("wsl.exe -d Ubuntu -- ls /home"), answer)
                delegated.assert_called_once_with("Ubuntu", None, ["ls", "/home"], start_dir="/tmp")

    def test_wsl_without_a_command_is_not_routed(self):
        for command in ("wsl -l -v", "wsl.exe --shutdown", "wsl.exe --install -d Ubuntu"):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=2) as delegated:
                self.assertEqual(self._hook(command), 0)
                delegated.assert_not_called()

    def test_unadmitted_shape_running_any_command_is_refused(self):
        for command in ("wsl.exe -e ls /home", "wsl ls /home", "wsl.exe -u root -- ls /home"):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
                self.assertEqual(self._hook(command), 2)
                delegated.assert_not_called()

    def test_text_refusals_still_run_before_the_hand_off(self):
        for command in ('wsl.exe -- git -C /home/u/repo push --no-verify origin feature/x',
                        'wsl.exe -- bash -lc "git push --force origin feature/x"',
                        'wsl.exe -- bash -lc "$(echo git) push origin feature/x"'):
            with self.subTest(command=command), \
                    mock.patch.object(gate, "wsl_delegated_hook", return_value=0) as delegated:
                self.assertEqual(self._hook(command), 2)
                delegated.assert_not_called()


if __name__ == "__main__":
    unittest.main()
