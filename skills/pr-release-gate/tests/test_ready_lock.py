"""UNI-2440 (Phill, ruled 22/11/2026): agents never mark a PR ready.

The pr-release-gate hook refuses every spelling of a ready an agent can type through the
Bash tool -- `gh pr ready` without an effective `--undo`, the GraphQL
markPullRequestReadyForReview mutation, a REST draft=false, a PR opened without --draft, and
the same commands hidden in a shell script or a gh alias -- with one plain message. A draft
then waits for Phill to click Ready, then Merge.

Each refusal asserts the UNI-2440 message, not only the exit code: on origin/main several of
these were already refused for other reasons (no receipt, "gh api PR mutation"), so an
exit-code test could not tell the lock from the old behaviour. The green-path test mocks a
valid receipt and green checks, where origin/main ALLOWED `gh pr ready`.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
GATE = ROOT / "scripts" / "pr_release_gate.py"
LOCK = "UNI-2440"
MUTATION = "markPullRequestReadyForReview"


def load():
    spec = importlib.util.spec_from_file_location("pr_release_gate_ready_lock", GATE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = load()


class ReadyLockHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        # A fake gh first on PATH: the lock must never need the network, and `gh alias list`
        # is answered from here.
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        fake = self.bin / "gh"
        fake.write_text("#!/bin/sh\n"
                        "if [ \"$1 $2\" = \"alias list\" ]; then\n"
                        "  printf 'co: pr checkout\\nrd: pr ready\\nsh-rd: !gh pr ready \"$1\"\\n'\n"
                        "  exit 0\nfi\nexit 1\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.env = dict(os.environ, PATH=f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}")
        self.env.pop("PR_RELEASE_GATE_HUMAN_OVERRIDE", None)
        self.env.pop("GH_REPO", None)

    def tearDown(self):
        self.tmp.cleanup()

    def hook(self, command: str):
        payload = json.dumps({"tool_name": "Bash",
                              "tool_input": {"command": command, "cwd": str(self.dir)}})
        return subprocess.run([sys.executable, str(GATE), "hook"], input=payload, text=True,
                              capture_output=True, cwd=self.dir, env=self.env, timeout=60)

    def write(self, name: str, text: str, executable: bool = False) -> Path:
        path = self.dir / name
        path.write_text(text)
        if executable:
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return path

    def assert_locked(self, command: str):
        result = self.hook(command)
        self.assertEqual(result.returncode, 2, f"{command!r} was not refused: {result.stderr}")
        self.assertIn(LOCK, result.stderr, f"{command!r} refused without the UNI-2440 message")
        self.assertIn("Agents never mark a PR ready; leave it as a draft for Phill", result.stderr)

    # --- gh pr ready ---------------------------------------------------------------------
    def test_plain_ready_refused(self):
        for command in ("gh pr ready 12", "gh pr ready", "gh pr ready 12 --undo=false",
                        "gh pr ready 12 --undo --undo=false", "gh pr ready 12 -- --undo",
                        "gh pr ready 12 # --undo", "gh -R CleanExpo/X pr ready 12"):
            with self.subTest(command=command):
                self.assert_locked(command)

    def test_undo_as_an_option_value_refused(self):
        for command in ("gh pr ready 12 -R --undo", "gh pr ready 12 --repo --undo",
                        "gh --repo --undo pr ready 12"):
            with self.subTest(command=command):
                self.assert_locked(command)

    def test_draft_create_forms_pass_the_lock(self):
        for command in ("gh pr create --draft --title x", "gh pr create -d -t x",
                        "gh pr create -dt x", "gh pr create --title --draft-notes --draft",
                        "gh pr create --draft=true"):
            with self.subTest(command=command):
                self.assertIsNone(gate.ready_lock_reason(command, str(self.dir)), command)

    def test_undo_allowed(self):
        for command in ("gh pr ready 12 --undo", "gh pr ready --undo 12",
                        "gh pr ready 12 --undo=true"):
            with self.subTest(command=command):
                result = self.hook(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_quoted_and_obfuscated_ready_refused(self):
        for command in ('gh pr "ready" 12', "gh pr re''ady 12", "gh pr r\\eady 12",
                        "gh pr $'\\x72eady' 12", "'gh' pr ready 12",
                        "/opt/homebrew/bin/gh pr ready 12", "GH_DEBUG=1 gh pr ready 12",
                        "env gh pr ready 12", "bash -c 'gh pr ready 12'",
                        'sh -c "gh pr ready 12"', "git status; gh pr ready 12",
                        "git status && gh  pr   ready 12", "wsl.exe -- gh pr ready 12",
                        "gh pr ready 12 --undo\ngh pr ready 13",
                        "bash <<'EOF'\ngh pr ready 12\nEOF", "gh pr $ACTION 12",
                        "gh rd 12", "gh sh-rd 12", "find . -exec gh pr ready 12 \\;",
                        "flock /tmp/x gh pr ready 12", "if true; then gh pr ready 12; fi",
                        "{ gh pr ready 12; }", "cmd.exe /c gh pr ready 12",
                        'powershell -Command "gh pr ready 12"', "xargs gh pr ready < ids.txt"):
            with self.subTest(command=command):
                self.assert_locked(command)

    # --- GraphQL and REST -------------------------------------------------------------------
    def test_graphql_mutation_refused(self):
        query = f'mutation {{ {MUTATION}(input: {{pullRequestId: "PR_x"}}) {{ clientMutationId }} }}'
        self.write("q.graphql", query)
        self.write("body.json", json.dumps({"query": query}))
        for command in (f"gh api graphql -f query='{query}'",
                        f"gh api graphql --raw-field=query='{query}'",
                        f'gh api graphql -f query="{query}"',
                        f"gh api graphql -F query=@q.graphql",
                        f"gh api graphql --input body.json",
                        "gh api graphql -F query=@-", "gh api graphql --input -",
                        "gh api graphql -F query=@missing.graphql",
                        'gh api graphql -f query="$Q"',
                        "gh api graphql -f query=\"mutation { markPull\"'RequestReadyForReview(input:{}) { x } }'",
                        f"gh api /graphql -f query='{query}'"):
            with self.subTest(command=command):
                self.assert_locked(command)

    def test_joined_field_spelling_read_like_the_spaced_one(self):
        """Codex verdict round 3: `-Fquery=@file` is the same option as `-F query=@file`, so
        the one field reader must read the file and refuse stdin in every spelling."""
        query = f'mutation {{ {MUTATION}(input: {{pullRequestId: "PR_x"}}) {{ clientMutationId }} }}'
        self.write("q.graphql", query)
        for command in ("gh api graphql -Fquery=@q.graphql", "gh api graphql -Fquery=@-",
                        "gh api graphql -fquery=@q.graphql -Fquery=@q.graphql",
                        "gh api graphql -F=query=@q.graphql",
                        "gh api -XPATCH repos/CleanExpo/X/pulls/12 -Fdraft=false"):
            with self.subTest(command=command):
                self.assert_locked(command)
        self.write("read.graphql", "query { viewer { login } }")
        for command in ("gh api graphql -Fquery=@read.graphql",
                        "gh api -XPATCH repos/CleanExpo/X/pulls/12 -Fdraft=true"):
            with self.subTest(command=command):
                self.assertNotIn(LOCK, self.hook(command).stderr, command)

    def test_rest_draft_false_refused(self):
        for command in ("gh api -X PATCH repos/CleanExpo/X/pulls/12 -f draft=false",
                        "gh api --method PATCH repos/{owner}/{repo}/pulls/12 -F draft=false"):
            with self.subTest(command=command):
                self.assert_locked(command)

    def test_rest_draft_true_is_not_a_ready(self):
        """Codex discovery round 1 (P2): draft=true returns a PR to draft; the lock's message
        is for a ready only. Other API rules still decide the write."""
        self.assertIsNone(gate.ready_lock_reason(
            "gh api -X PATCH repos/a/b/pulls/12 -f draft=true", str(self.dir)))
        self.assertIsNotNone(gate.ready_lock_reason(
            "gh api -X PATCH repos/a/b/pulls/12 -f draft=true -f draft=false", str(self.dir)))

    def test_graphql_reads_allowed(self):
        for command in ("gh api graphql -f query='query { viewer { login } }'",
                        "gh api graphql -F n=12 -f query='query($n: Int!) { repository(owner: \"a\", "
                        "name: \"b\") { pullRequest(number: $n) { isDraft } } }'",
                        "gh pr view 12 --json isDraft"):
            with self.subTest(command=command):
                result = self.hook(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    # --- creation without --draft -------------------------------------------------------
    def test_create_without_draft_refused(self):
        # A flag's spelling used as another option's value is that value, not the flag
        # (Codex discovery round 1: `--body "--draft"` opened a ready PR).
        for command in ("gh pr create --title x --body y", "gh pr create",
                        "gh pr create --draft=false --title x", "gh pr create -d --draft=false",
                        'gh pr create --title x --body "--draft"', "gh pr create --body -d",
                        "gh pr create -t --draft -b y", "gh pr create -b --draft",
                        "gh pr create --title=x --body-file --draft", "gh pr create -- --draft"):
            with self.subTest(command=command):
                self.assert_locked(command)

    # --- scripts (the 21/11 vector was a ready script) ---------------------------------
    def test_script_files_refused(self):
        self.write("ready.sh", "#!/bin/bash\nset -e\ngh pr ready 1203\ngh pr ready 1204\n", True)
        self.write("noext", "#!/usr/bin/env bash\ngh pr ready 9\n", True)
        self.write("outer.sh", "bash ready.sh\n")
        self.write("gql.sh", f"gh api graphql -f query='mutation {{ {MUTATION}(input:{{}}) {{ x }} }}'\n")
        for command in ("bash ready.sh", "sh ./ready.sh", "./ready.sh", "source ready.sh",
                        ". ready.sh", "./noext", "bash -e ready.sh", "zsh outer.sh", "bash gql.sh",
                        f"bash {shlex.quote(str(self.dir / 'ready.sh'))}"):
            with self.subTest(command=command):
                self.assert_locked(command)

    def test_uninspectable_script_refused(self):
        """Codex discovery round 1: a script too big to read, or named through a variable or a
        glob, may still run. Not being able to inspect it is not 'nothing to run'."""
        self.write("big.sh", "#!/bin/bash\n" + ("# padding\n" * 120_001) + "gh pr ready 12\n", True)
        self.write("ready.sh", "gh pr ready 12\n", True)
        for command in ("bash big.sh", "./big.sh", 'bash "$SCRIPT"', "bash $DIR/ready.sh",
                        "bash ./read*.sh", "source `echo ready.sh`", '"$DIR"/ready.sh',
                        "$GH pr ready 12"):
            with self.subTest(command=command):
                self.assert_locked(command)

    def test_startup_files_named_on_the_command_line_refused(self):
        """Codex verdict round (UNI-2440): `bash --rcfile f -ic true` runs f before `true`.
        Every file the command line names for a shell to run is read like a script."""
        self.write("rc.sh", "gh pr ready 12\n")
        self.write("safe-rc.sh", "export X=1\n")
        for command in ("bash --rcfile rc.sh -ic true", "bash --init-file rc.sh -ic true",
                        "bash --rcfile=rc.sh -i", "sudo bash --rcfile rc.sh -ic true",
                        "BASH_ENV=rc.sh bash -c true", "env BASH_ENV=rc.sh bash -c true",
                        "ENV=rc.sh sh -c true", 'bash --rcfile "$RC" -ic true',
                        "ZDOTDIR=/tmp/z zsh -c true"):
            with self.subTest(command=command):
                self.assert_locked(command)
        for command in ("bash --rcfile safe-rc.sh -ic true", "BASH_ENV=safe-rc.sh bash -c true"):
            with self.subTest(command=command):
                self.assertNotIn(LOCK, self.hook(command).stderr, command)

    def test_script_written_then_run_refused(self):
        """A file absent at hook time may be written by the same command, then run."""
        for command in ("printf 'gh pr ready 12\\n' > r.sh; bash r.sh",
                        "echo 'gh pr ready 12' > r.sh && source r.sh",
                        "cp /tmp/elsewhere.sh ./r.sh && ./r.sh",
                        "printf 'gh pr ready 12' | tee r.sh; bash r.sh",
                        "printf 'gh pr ready 12' > r.sh\nbash ~nosuchuser9/x.sh"):
            with self.subTest(command=command):
                self.assert_locked(command)

    def test_shell_behind_an_unknown_word_refused(self):
        self.write("ready.sh", "gh pr ready 12\n", True)
        for command in ("time bash ready.sh", "if true; then bash ready.sh; fi",
                        "flock /tmp/x bash ready.sh", "nice -n 5 sh ready.sh"):
            with self.subTest(command=command):
                self.assert_locked(command)

    def test_ordinary_commands_are_not_locked(self):
        for command in ("brew install bash zsh", "ENV=$STAGE npm run build",
                        "BASH_ENV=x make test", "which bash", "chmod +x ./ready.sh"):
            with self.subTest(command=command):
                self.assertNotIn(LOCK, self.hook(command).stderr, command)

    def test_unknown_option_never_counts_as_draft_or_undo(self):
        """Allow-list: an option the reader does not know may consume the next word."""
        for command in ("gh pr create --unknown-x --draft --title t",
                        "gh pr create -Z --draft", "gh pr ready 12 --bogus --undo"):
            with self.subTest(command=command):
                self.assert_locked(command)

    def test_escaped_mutation_in_json_body_refused(self):
        escaped = "markPull\\u0052equestReadyForReview"
        self.write("body.json", '{"query": "mutation { ' + escaped + '(input: {}) { x } }"}')
        self.assert_locked("gh api graphql --input body.json")

    def test_large_script_is_checked_in_time(self):
        self.write("big-safe.sh", "#!/bin/bash\n" + ("echo fine; gh pr view 1\n" * 10_000))
        started = __import__("time").monotonic()
        result = self.hook("bash big-safe.sh")
        elapsed = __import__("time").monotonic() - started
        self.assertNotIn(LOCK, result.stderr)
        self.assertLess(elapsed, 20, "a script near the size cap must not stall every Bash call")

    def test_missing_script_alone_runs_nothing(self):
        """A lone `bash missing.sh` cannot run anything, so it is not refused; the same name
        after a write in the same command is (test_script_written_then_run_refused)."""
        for command in ("sh script.sh", "bash missing.sh"):
            with self.subTest(command=command):
                self.assertNotIn(LOCK, self.hook(command).stderr, command)
        self.assert_locked("printf 'gh pr ready 1' > missing.sh; bash missing.sh")

    def test_program_run_by_path_is_not_a_script(self):
        """A binary or a non-shell file run by path is not read as a script, however large."""
        binary = self.write("tool", "\x00" * 1_200_000, True)
        self.write("note.py", "#!/usr/bin/env python3\nprint('gh pr ready 12')\n", True)
        for command in ("./tool", "./note.py", f"{shlex.quote(str(binary))} --version"):
            with self.subTest(command=command):
                self.assertNotIn(LOCK, self.hook(command).stderr, command)

    def test_data_heredoc_inside_script_is_text(self):
        """Codex discovery round 1 (P2): a script that only writes a note is not a ready."""
        self.write("note.sh", "cat > note.txt <<'EOF'\nDo not run gh pr ready 12\nEOF\n")
        self.assertNotIn(LOCK, self.hook("bash note.sh").stderr)

    def test_safe_script_allowed(self):
        self.write("undo.sh", "#!/bin/bash\ngh pr ready 1205 --undo\ngh pr view 1205\n", True)
        for command in ("bash undo.sh", "./undo.sh"):
            with self.subTest(command=command):
                result = self.hook(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_text_that_only_mentions_ready_is_allowed(self):
        """The lock reads commands, not prose: a commit message or a heredoc note is data."""
        for command in ('git commit -m "lock gh pr ready for agents"',
                        "cat > notes.md <<'EOF'\nnever run gh pr ready 12\nEOF"):
            with self.subTest(command=command):
                result = self.hook(command)
                self.assertNotIn(LOCK, result.stderr, command)


class ReadyLockGreenPathTests(unittest.TestCase):
    """With a valid receipt and every check green, origin/main ALLOWED `gh pr ready`."""

    def run_hook(self, command: str) -> tuple[int, str]:
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command, "cwd": "/tmp"}})
        err = io.StringIO()
        with mock.patch.object(gate.sys, "stdin", io.StringIO(payload)), \
                mock.patch.object(gate, "release_targets", return_value=["/tmp"]), \
                mock.patch.object(gate.os, "chdir"), \
                mock.patch.object(gate, "verify_receipt", return_value=0), \
                mock.patch.object(gate, "publish_if_required", return_value=0), \
                mock.patch.object(gate, "head_github_problems", return_value=[]), \
                mock.patch.object(gate, "remote_checks_problems", return_value=[]), \
                mock.patch.object(gate, "run_git", return_value="0" * 40), \
                mock.patch.dict(os.environ, {"PR_RELEASE_GATE_HUMAN_OVERRIDE": ""}), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            return gate.hook(), err.getvalue()

    def test_ready_refused_even_when_everything_is_green(self):
        status, err = self.run_hook("gh pr ready 7")
        self.assertEqual(status, 2, err)
        self.assertIn(LOCK, err)

    def test_an_error_inside_the_lock_refuses(self):
        with mock.patch.object(gate, "ready_lock_reason", side_effect=RuntimeError("boom")):
            status, err = self.run_hook("gh pr view 7")
        self.assertEqual(status, 2, err)
        self.assertIn(LOCK, err)

    def test_draft_create_still_allowed_when_green(self):
        status, err = self.run_hook("gh pr create --draft --title x --body y")
        self.assertEqual(status, 0, err)


class ReadyLockDocsTests(unittest.TestCase):
    """The skills agents read must not tell them to ready a PR, or claim a bot does it."""

    def read(self, relative: str) -> str:
        return (REPO / relative).read_text()

    def test_lock_is_documented_where_agents_release(self):
        for relative in ("skills/pr-release-gate/SKILL.md", "skills/merge-gate/SKILL.md",
                         "skills/context-cockpit/references/operating-procedures.md"):
            with self.subTest(relative=relative):
                self.assertIn(LOCK, self.read(relative))

    def test_no_skill_tells_agents_to_ready(self):
        stale = {
            "skills/merge-gate/SKILL.md": ["force-readies"],
            "skills/README.md": ["force-readies"],
            "skills/ci-quality-parity/SKILL.md": ["auto-readies"],
            "skills/shipyard/SKILL.md": ["`gh pr ready` only when"],
            "skills/pr-release-gate/SKILL.md": ["PR ready):", "`gh pr ready` is refused until"],
            "skills/pr-release-gate/references/field-lessons.md": ["After `gh pr ready` on a PR"],
            "skills/context-cockpit/references/operating-procedures.md": ["before opening or readying a PR"],
        }
        for relative, phrases in stale.items():
            text = self.read(relative)
            for phrase in phrases:
                with self.subTest(relative=relative, phrase=phrase):
                    self.assertNotIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
