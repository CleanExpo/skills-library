"""The PreToolUse hook must not refuse commands whose only link to a release is TEXT.

Audit 30/10/2026: 8 of 8 harmless probes were refused -- `git commit -m "$(cat <<'EOF' ...)"`,
quoted notes mentioning "push", `$(` inside quoted prose near a git word -- because the
obfuscation checks scanned raw text. The fix blanks only text the shell treats as data.
Quoted text that is EXECUTED (sh -c, eval, a heredoc fed to a shell or interpreter) is not
inert, so every such shape must still be refused, and the early-check message is asserted
for the shapes only those checks can catch.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "pr_release_gate.py"


FIXTURES = Path(__file__).resolve().parent / "fixtures"


def run_hook(command: str, tool: str = "Bash") -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if k not in ("PR_RELEASE_GATE_HUMAN_OVERRIDE", "GH_REPO", "GIT_DIR", "GIT_WORK_TREE")}
    with tempfile.TemporaryDirectory() as cwd:
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": cwd,
                   "tool_input": {"command": command}}
        return subprocess.run([sys.executable, str(HOOK), "hook"], input=json.dumps(payload),
                              capture_output=True, text=True, cwd=cwd, env=env, timeout=60)


# Since the review of 07/11/2026 a git subcommand holding `$` is refused before the
# substitution check reads it; either refusal is correct for these shapes.
SUBST_OR_VARIABLE = ("substitution", "variable as the git subcommand")

# (command, text the refusal must contain). None = any refusal; set only where a later
# check (no receipt in a scratch directory) would refuse the command anyway.
MUST_BLOCK = [
    ("git push", None),
    ("git -C x push", None),
    ("gh pr create", None),
    ("gh pr ready", None),
    ("gh pr merge", None),
    ("echo hi && git push", None),
    ("git status; git push origin main", None),
    ("git p$(echo u)sh", SUBST_OR_VARIABLE),
    ("git p$(echo u)sh # 'x'", SUBST_OR_VARIABLE),
    ("bash <<EOF\ngit push\nEOF", "multiline"),
    ("bash <<'EOF'\ngit push\nEOF", "multiline"),
    ("cat <<EOF | bash\ngit push\nEOF", "multiline"),
    ("cat <<'EOF' | bash\ngit push\nEOF", "multiline"),
    ("python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['git','push'])\nEOF", "multiline"),
    ('sh -c "git push"', None),
    ("sh -c 'git push'", None),
    ('eval "git push"', None),
    ("eval 'git push'", None),
    ("sh -c 'git p$(echo u)sh'", SUBST_OR_VARIABLE),
    ("$(echo b)ash -c 'git p$(echo u)sh'", "substitution"),
    ("'bash' <<'EOF'\ngit push\nEOF", "multiline"),
    ("echo \"cat <<'EOF'\"\ngit p$(echo u)sh\nEOF", "substitution"),
    ("cat <<-'EOF'\n\tEOF\ngit push\nEOF", "multiline"),
    ("# it's\ngit p$(echo u)sh", "substitution"),
    ("echo 'a'b; git p$(echo u)sh", SUBST_OR_VARIABLE),
    ("git commit -m \"$(cat <<'EOF'\nfix\nEOF\n)\" && git push", None),
    ("git commit -m \"$(git p$(echo u)sh)\"", "substitution"),
    ("bash -c \"$(cat <<'EOF'\ngit push\nEOF\n)\"", ("multiline", "variable as the command word")),
    # Cursor review of 4fe0a17f: blanking $(date) let a redefined date build the verb
    ("date() { echo u; }; git p$(date)sh", SUBST_OR_VARIABLE),
    ("date() { echo u; }\ngit p$(date +%F)sh", "substitution"),
    ("git p$(date +u)sh", SUBST_OR_VARIABLE),
    # text the shell EXECUTES must never be blanked: functions, aliases, trap, sed e, ssh
    ("cat() { git push; }; cat <<'EOF'\nnote\nEOF", None),
    ("cat() { bash; }\ncat <<'EOF'\ngit push\nEOF", "multiline"),
    ("alias cat=bash\ncat <<'EOF'\ngit push\nEOF", "multiline"),
    ("alias x='git push'\nx", "multiline"),
    ("git() { command git push; }; git status", None),
    ("echo hi\ntrap 'git push' EXIT", "multiline"),
    ("echo hi\nsed -n '1e git push' f", "multiline"),
    ("echo hi\nsed 's/x/git push/e' f", "multiline"),
    ("echo hi\nssh host 'git push'", "multiline"),
    ("echo hi\nPROMPT_COMMAND='git push'", "multiline"),
    ("echo hi\nwatch 'git push'", "multiline"),
    ("command cat <<'EOF'\ngit push\nEOF", "multiline"),
    ("cat <<'EOF'\nnote\nEOF\ngit push", "multiline"),
    # second review of c9561429: quoting a release command's own words must not hide it.
    # The shell dequotes these to `gh pr create` / `git push`; the classifier must too.
    ("gh 'pr' create", None),
    ("gh 'pr' ready", None),
    ("gh 'pr' merge", None),
    ("gh $'pr' create", None),
    ("gh 'pr' 'create'", None),
    ('gh "pr" "merge"', None),
    ("gh pr 'create'", None),
    ("gh pr 'ready'", None),
    ("gh pr $'merge'", None),
    ("gh p'r' create", None),
    ("gh pr cre'ate'", None),
    ("'gh' pr create", None),
    ("g'h' pr merge", None),
    ("gh -R x/y 'pr' merge", None),
    ("git 'push'", None),
    ('git "push"', None),
    ("git $'push'", None),
    ("git 'pu''sh'", None),
    ("g'it' push", None),
    ("'git' push", None),
    ("git -C x 'push'", None),
    ("git -c a=b 'push'", None),
    ("git push 'origin' 'main'", None),
    ("git push origin 'HEAD:main'", None),
    ('git push "origin" main', None),
    ("echo hi && git 'push'", None),
    ("git 'push' --no-verify", "bypass"),
    ("g'it' push --no-verify", "bypass"),
    ("g'it' push --force", "bypass"),
    # Grill 18 (07/11/2026): a data heredoc is recognised by its structure, so these shapes
    # around a cat/tee heredoc must still be refused.
    ("G=x; cat >> \"$G\" <<'EOF' | bash\ngit push\nEOF", "multiline"),
    ("F=x; cat > \"$F\" <<EOF\n$(git push)\nEOF", None),
    ("F=x; cat >> \"$F$(git push)\" <<'EOF'\nnote\nEOF", None),
    ("F=x; cat >> \"$F\" <<'EOF'\nnote\nEOF\ngit p$(echo u)sh", "substitution"),
    ("F=x; cat >> \"$F\" <<'EOF'\nnote\nEOF\ngit push", "multiline"),
    ("G=x; tee -a \"$G\" <<'EOF' | sh\ngit push\nEOF", "multiline"),
    # a data command whose argument RUNS git: the substitution body is a command
    ('echo "$(git push)"', "substitution"),
    ("printf '%s' \"$(gh pr merge 1)\"", "substitution"),
    ('echo "$(g""it push)" && git push', None),
    ('xargs echo "$(date)" git push', None),
    # independent review, 07/11/2026: each of these got past the mention-only rule or the
    # data-heredoc rule before the redesign. Kept here so neither shape can come back.
    ("echo \"$(g''it push origin main)\"", None),
    ("true $(g''h pr create --title t --body b)", None),
    ("cat <<'EOF' \\\n| bash\ngit push origin main\nEOF", None),
    ("hash -p /usr/bin/bash cat\ncat <<'EOF'\ngit push origin main\nEOF", None),
    ("tee .git/hooks/pre-commit <<'EOF'\n#!/bin/sh\ngit push origin main\nEOF", None),
    # Codex review of 3d796c71 (P1): the body lands in a file git can run, reached by a name
    # the target check did not read. One rule covers the kind: every word around the heredoc
    # is literal (only $HOME), names nothing under .git and no git hook file.
    ("G=.git/hooks/pre-commit; cat > \"$G\" <<'EOF'\n#!/bin/sh\ngit push origin main\nEOF\n"
     "git commit -am trial", None),
    ("cat > \"$D/pre-commit\" <<'EOF'\n#!/bin/sh\ngit push origin main\nEOF", None),
    ("cd .git/hooks && cat > pre-commit <<'EOF'\n#!/bin/sh\ngit push origin main\nEOF", None),
    ("cd .git && tee hooks/x <<'EOF'\n#!/bin/sh\ngit push origin main\nEOF", None),
    ("cat > n <<'EOF'\n#!/bin/sh\ngit push origin main\nEOF\nmv n .git/hooks/pre-commit", None),
    ("cat > githooks/pre-push <<'EOF'\n#!/bin/sh\ngit push origin main\nEOF", None),
    # Codex review of d29ebe68 (P1), same kind: a later command in the same call RUNS the file.
    # Design change: around a data heredoc only commands that cannot run a file are allowed, so
    # git/gh (config, aliases, extensions), sed (e), rg (--pre) and sort (--compress-program) refuse.
    ("cat > note <<'EOF'\ngit push\nEOF\ngit -c core.fsmonitor='sh note' status", None),
    ("cat > note <<'EOF'\ngit push\nEOF\ngit -c core.pager='sh note' log", None),
    ("cat > note <<'EOF'\ngit push\nEOF\ngh note", None),
    ("cat > note <<'EOF'\ngit push\nEOF\nsed -n '1e sh note' x", None),
    ("cat > note <<'EOF'\ngit push\nEOF\nrg --pre ./note x .", None),
    ("cat > note <<'EOF'\ngit push\nEOF\nsort --compress-program=./note x", None),
    # Codex review of 1a5eb783 (P1), kind B a fourth time: a NEW ~/.gitconfig whose fsmonitor
    # runs the push on a later `git status`. Listing runnable places cannot be complete (config,
    # rc files, Makefiles, package.json), so the class fix is an allow-list of DESTINATIONS: a
    # body is data only when every file it writes has a documentation suffix, or it goes to stdout.
    ("cat > \"$HOME/.gitconfig\" <<'EOF'\n[core]\n    fsmonitor = /bin/sh -c 'git push origin main'\nEOF",
     None),
    ("cat >> ~/.bashrc <<'EOF'\ngit push origin main\nEOF", None),
    ("cat > Makefile <<'EOF'\nall:\n\tgit push origin main\nEOF", None),
    ("tee package.json <<'EOF'\n{\"scripts\": {\"test\": \"git push origin main\"}}\nEOF", None),
    ("cat > .envrc <<'EOF'\ngit push origin main\nEOF", None),
    ("cat > note <<'EOF'\ngit push origin main\nEOF", None),
    # Codex review of 41950d70 (P1): `printf -v PATH` rebinds cat before the heredoc runs. Same
    # kind as hash -p (34a601ae review). Class fix: BEFORE the heredoc command only literal
    # assignments and cd/pushd may run; the allow-list applies only to commands after it.
    ("printf -v PATH '%s' /tmp/fakebin; cat > note.md <<'EOF'\ngit push\nEOF", None),
    ("printf -v PATH '%s' /tmp/fakebin\ncat > note.md <<'EOF'\ngit push\nEOF", None),
    ("echo hi; cat > note.md <<'EOF'\ngit push\nEOF", None),
    # the same kind on main before this change: a release word the shell assembles inside a
    # substitution or from a variable. Each body is now decided like a top-level command.
    ("echo \"$(g\\it push origin main)\"", "substitution hides a release"),
    ("echo \"$(g$()it push origin main)\"", "substitution hides a release"),
    ("echo \"$(${X:-g}it push origin main)\"", "substitution hides a release"),
    ("echo \"`g''it push origin main`\"", "substitution hides a release"),
    ("x=$(g\"\"h pr merge 1)", "substitution hides a release"),
    ("echo \"$(eval 'gi''t push')\"", "substitution hides a release"),
    ("g$(echo i)t push origin main", "variable as the command word"),
    ("git ${P:-pu}sh origin main", "variable as the git subcommand"),
    # NAMED LIMIT K1, not tested: spellings the shell assembles that a text reader misses, for
    # example `X=git; Y=push; $X $Y`, `echo $'x\\''$(g''it push)`, `bash <<<$'git push'` and
    # PowerShell `iex 'git push'`. The backstops are the git pre-push hook and GitHub's required
    # nexus/release-receipt status with human merge. See the comment above substitution_bodies
    # in scripts/pr_release_gate.py and hooks/control-register.json.
]

MUST_ALLOW = [
    # the audit's false positives
    "cat > /tmp/n.md <<'EOF'\nThe hook blocks $(...) near git commands.\nEOF",
    "cat > /tmp/n.md <<'EOF'\nWe will push later.\nEOF",
    "git commit -m \"$(cat <<'EOF'\nfix: thing\nEOF\n)\"",
    "grep -n '$(git' /tmp/file.txt",
    "cat > /tmp/n.md <<'EOF'\nsee gh pr 12 for details\nEOF",
    # the sed edit that was refused the same day
    "sed -i '' 's/old/$(security find-generic-password)/' script.sh",
    # the asked-for allow cases
    "git commit -m \"$(cat <<'EOF'\nmention push and gh pr create in prose\nEOF\n)\"",
    "git add -A && git commit -m \"$(cat <<'EOF'\nwe do not push here\nEOF\n)\"",
    "grep -n push file",
    'echo "remember to push"',
    "echo 'remember to push'",
    # commit is not a release: quoted message bodies stay inert after the class fix
    "git commit -m 'push later'",
    "git commit -m 'run gh pr create after $(date)'",
    "git -C x commit -m 'we do not push here'",
    "gh pr view 12 --json title",
    "gh pr comment 12 --body 'then gh pr merge later'",
    # Grill 18 (07/11/2026): the refused heredoc note, byte for byte. The line opens with an
    # assignment and appends to "$G", so the old whole-line shape did not match it, its body
    # stayed visible, and prose quoting `gh` next to `$(` read as a hidden release.
    (FIXTURES / "heredoc-note-2026-11-07.sh").read_text(encoding="utf-8"),
    "G=\"C:/a b/n.md\"; cat >> \"$G\" <<'EOF'\nthen gh pr create and git push $(later)\nEOF",
    "cd /tmp && tee -a \"notes file.md\" <<'EOF'\nwe push with gh pr ready $(x)\nEOF",
    "cat <<'EOF' >> \"$HOME/n.md\"\nrun git push after $(date)\nEOF",
    # substitutions that run no git or gh: the body check must not refuse them
    'ls "$(pwd)"',
    "diff <(sort a) <(sort b)",
    'echo "$(cat "$F")"',
    "echo $(( 1 + 2 ))",
    'echo "$(date) then push"',
    '"$PY" -I script.py',
]

# Executes its body; text that merely mentions push cannot be told apart from a real call.
KNOWN_STILL_REFUSED = [
    # over-blocks kept on purpose: git itself runs next to a substitution, which can carry
    # a flag such as --no-verify that the token checks would not see
    'git log --since="$(date -v-1d +%F)"',"python3 - <<'EOF'\nprint('git push is gated')\nEOF",
    # a data command whose substitution only MENTIONS git: refused on purpose since the
    # review showed `echo "$(g''it push)"` hides a real push in the same shape (grill 18)
    'echo "run $(date) then git status"',
    'grep -c "gh pr" "$(ls -t notes/*.md | head -1)"',
]


class InertTextHook(unittest.TestCase):
    def test_harmless_text_is_allowed(self):
        for command in MUST_ALLOW:
            with self.subTest(command=command):
                result = run_hook(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_release_shapes_stay_blocked(self):
        for command, needle in MUST_BLOCK:
            with self.subTest(command=command):
                result = run_hook(command)
                self.assertEqual(result.returncode, 2, "ALLOWED: " + command)
                if needle:
                    needles = needle if isinstance(needle, tuple) else (needle,)
                    self.assertTrue(any(n in result.stderr for n in needles), result.stderr)

    def test_powershell_payloads_follow_the_same_rule(self):
        # Registered on the PowerShell matcher too (grill 18): the hook reads the command,
        # not the tool name, so a real release is refused and a harmless note passes.
        for command in ("git push", "gh pr create", "gh pr merge 12", "git -C D:/x push"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(command, "PowerShell").returncode, 2, command)
        for command in ("git status", "gh pr view 12", "echo 'push later'"):
            with self.subTest(command=command):
                result = run_hook(command, "PowerShell")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_heredoc_into_an_existing_executable_or_symlink_is_not_data(self):
        """Codex review of 442d6ae4 (P1), kind B: `note` was a symlink to an executable hook.

        The invariant, not a name: git runs only a file that is already executable, and a
        `>` / `>>` / tee redirect never creates one; it can only rewrite one. So a heredoc body is
        data only when no word around it resolves on disk (symlinks followed, from the hook's cwd
        and any literal cd target) to an existing executable file or to a symlink."""
        body = "<<'EOF'\n#!/bin/sh\ngit push origin main\nEOF"
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_RELEASE_GATE_HUMAN_OVERRIDE", "GH_REPO", "GIT_DIR", "GIT_WORK_TREE")}
        with tempfile.TemporaryDirectory() as cwd:
            root = Path(cwd)
            (root / "hooks").mkdir()
            hook = root / "hooks" / "pre-commit"
            hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            hook.chmod(0o755)
            (root / "note").symlink_to(hook)
            (root / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            (root / "run.sh").chmod(0o755)
            (root / "sub").mkdir()
            (root / "sub" / "link").symlink_to(hook)
            (root / "plain.md").write_text("old\n", encoding="utf-8")

            def run(command):
                payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": cwd,
                           "tool_input": {"command": command}}
                return subprocess.run([sys.executable, str(HOOK), "hook"], input=json.dumps(payload),
                                      capture_output=True, text=True, cwd=cwd, env=env, timeout=60)

            for command in (f"cat > note {body}", f"cat >note {body}", f"tee -a note {body}",
                            f"cat >> run.sh {body}",
                            f"cd sub && cat > link {body}"):
                with self.subTest(command=command.split(chr(10))[0]):
                    self.assertEqual(run(command).returncode, 2, "ALLOWED: " + command)
            # positive control: an existing plain file and a new file are still notes
            for command in (f"cat >> plain.md {body}", f"cat > new.md {body}"):
                with self.subTest(allowed=command.split(chr(10))[0]):
                    result = run(command)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_runnable_means_what_git_can_run_on_every_platform(self):
        """Post-merge Codex review of cdd35fa3, kind K8: a platform-dependent file test.

        `os.access(path, os.X_OK)` is True for EVERY existing file on Windows, so a heredoc
        note appended to an existing README.md was refused on the PC while Linux CI passed.
        The rule is now what git itself can run: execute bits from stat (Windows maps them
        from the extension), a `#!` first line (how Git for Windows decides), or a second
        name for the same file (a hard link may be a hook). os.access is forced True here,
        as Windows reports it, so Linux CI proves the decision does not depend on it.
        """
        import importlib.util
        import stat
        from unittest import mock
        spec = importlib.util.spec_from_file_location("prg_under_test", HOOK)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        with tempfile.TemporaryDirectory() as cwd:
            root = Path(cwd)
            (root / "README.md").write_text("notes\n", encoding="utf-8")
            (root / "README.md").chmod(0o644)
            (root / "hook-script").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (root / "hook-script").chmod(0o644)
            (root / "target").write_text("x\n", encoding="utf-8")
            (root / "target").chmod(0o644)
            os.link(root / "target", root / "second-name.md")
            with mock.patch("os.access", return_value=True):
                self.assertFalse(gate._lands_on_runnable("README.md", [cwd]),
                                 "a plain existing note counted as runnable")
                self.assertFalse(gate._lands_on_runnable("new.md", [cwd]))
                self.assertTrue(gate._lands_on_runnable("hook-script", [cwd]),
                                "a #! file is runnable by Git for Windows")
                self.assertTrue(gate._lands_on_runnable("second-name.md", [cwd]),
                                "a hard link may be another name for a hook")
            if os.name != "nt":
                (root / "README.md").chmod(0o755)
                self.assertTrue(gate._lands_on_runnable("README.md", [cwd]),
                                "an executable file stays runnable on POSIX")
                self.assertTrue(stat.S_IMODE((root / "README.md").stat().st_mode) & 0o111)

    def test_cd_before_a_heredoc_with_a_relative_path_entry_is_not_data(self):
        """With `.` on PATH, a cd before the heredoc changes what `cat` resolves to."""
        command = "cd /tmp && tee -a notes.md <<'EOF'\ngit push origin main\nEOF"
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_RELEASE_GATE_HUMAN_OVERRIDE", "GH_REPO", "GIT_DIR", "GIT_WORK_TREE")}
        with tempfile.TemporaryDirectory() as cwd:
            payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": cwd,
                       "tool_input": {"command": command}}

            def run(path):
                return subprocess.run([sys.executable, str(HOOK), "hook"],
                                      input=json.dumps(payload), capture_output=True, text=True,
                                      cwd=cwd, env=dict(env, PATH=path), timeout=60)
            self.assertEqual(run("." + os.pathsep + env.get("PATH", "")).returncode, 2)
            self.assertEqual(run(env.get("PATH", "")).returncode, 0)  # positive control

    def test_known_over_blocks_stay_refused(self):
        for command in KNOWN_STILL_REFUSED:
            with self.subTest(command=command):
                self.assertEqual(run_hook(command).returncode, 2)

    HOOK_BODY = "#!/bin/sh\ngit push origin main\nEOF"

    def test_thread_reported_hook_spellings_stay_closed(self):
        """The spellings the #185 security thread reported. Closed since 4a4d21a; kept closed."""
        for target in ('g=.git/hooks/pre-push; tee "$g"', 'g=.git/hooks/post-commit; cat > "$g"',
                       'tee "$GIT_DIR/hooks/pre-push"', 'tee "${GIT_DIR}/hooks/pre-push"',
                       'cat > "$GIT_DIR/hooks/pre-push"',
                       'tee "$(git rev-parse --git-path hooks/pre-push)"',
                       "tee .git/hooks/pre-push"):
            command = f"{target} <<'EOF'\n{self.HOOK_BODY}"
            with self.subTest(command=command[:60]):
                self.assertEqual(run_hook(command).returncode, 2, f"ALLOWED: {command}")
        command = "g=.git/hooks/pre-push; tee \"$g\" <<'EOF'\nexit 0\nEOF"
        self.assertEqual(run_hook(command).returncode, 2, command)

    def test_issue_185_destination_words(self):
        """A destination is proven by how the shell reads the word, not by text substitution.

        Each of these resolved to a documentation file in the gate while the shell wrote a git
        hook or .git/config: an unquoted variable splits and globs, `tee g=a.md` is a file and
        not an assignment, and an assignment that is repeated or conditional has no one value.
        """
        for prefix in ("g='a.md .git/hooks/pre-push b.md'; tee $g",
                       "g='a.md .git/config b.md'; tee $g",
                       "g='.gi?/hooks/pre-push a.md'; tee $g",
                       "g='a .git/config'; tee -$g",
                       'g=.git/hooks/pre-push; tee g=a.md "$g"',
                       'g=.git/hooks/pre-push; cat g=a.md > "$g"',
                       'g=.git/hooks/pre-push; cd g=a.md; tee "$g"',
                       'g=.git/hooks/pre-push; g=a.md cd .; tee "$g"',
                       'g=.git/hooks/pre-push; g=a.md & tee "$g"',
                       'g=.git/hooks/pre-push; cd x || g=a.md; tee "$g"',
                       "IFS=@; g='a.md@.git/hooks/pre-push@b.md'; tee $g",
                       # No earlier assignment: the name keeps the value it inherited from the
                       # environment, because a background or piped assignment runs in a
                       # subshell and one after && or || may not run at all.
                       'g=a.md & tee "$g"',
                       'g=a.md | tee "$g"',
                       'cd x || g=a.md; tee "$g"',
                       'cd x && g=a.md; tee "$g"',
                       'cd x && g=a.md; cat > "$g"'):
            command = f"{prefix} <<'EOF'\n{self.HOOK_BODY}"
            with self.subTest(command=command[:60]):
                self.assertEqual(run_hook(command).returncode, 2, f"ALLOWED: {command}")

    def test_notes_with_a_proven_destination_stay_allowed(self):
        """The false refusals #185 exists to fix: the destination is provably a note."""
        body = "we will git push later\nEOF"
        for prefix in ('G="/tmp/a b/n.md"; cat >> "$G"', 'G=n.md; cat > "${G}"',
                       'G=n.md && cat > "$G"',
                       'D="/tmp/a b"; tee "$D/n.md"', "cat > notes.md", "tee -a notes.md"):
            command = f"{prefix} <<'EOF'\n{body}"
            with self.subTest(command=command[:60]):
                result = run_hook(command)
                self.assertEqual(result.returncode, 0, f"{command}\n{result.stderr}")


if __name__ == "__main__":
    unittest.main()
