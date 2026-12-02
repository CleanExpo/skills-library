#!/usr/bin/env python3
"""Hook lag and plugin shapes, on planted copies (UNI-3641).

Every case builds its own "GitHub" (a bare repository on disk) and its own .claude folder cloned
from it, then plants one fault. Nothing here reads the machine's real ~/.claude or the network.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CHECKER = Path(__file__).resolve().with_name("check-enforcement-wiring.py")
spec = importlib.util.spec_from_file_location("wiring", CHECKER)
wiring = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wiring)

GATE, GUARD = "hooks/PreToolUse/gate.py", "skills/rel/scripts/guard.py"
FILES = {GATE: b"print('gate')\n", "hooks/lib/rule.py": b"RULE = 1\n",
         "hooks/test_gate.py": b"# a test is a hooks/ file too\n", GUARD: b"print('guard')\n",
         "skills/rel/notes.md": b"not a hook\n"}

# A verdict here is about what the checker reads, never how fast this machine is (UNI-3669). The
# checker's own time limits are stretched out of the way; the tests of a slow git plant the timeout.
PATIENCE = 30
HANG = 600  # seconds: only a hung process reaches this


def git(*args, cwd):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")   # no hooks of this machine
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "core.autocrlf=false", *args], cwd=str(cwd), env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def put(root, files):
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)


def hook(command, matcher="Bash", **extra):
    return {"matcher": matcher, "hooks": [{"type": "command", "command": command, **extra}]}


class Machine(unittest.TestCase):
    def setUp(self):
        patient = mock.patch.object(wiring, "GIT_PATIENCE", PATIENCE)
        patient.start()
        self.addCleanup(patient.stop)
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.remote = self.tmp / "CleanExpo" / "skills-library.git"
        self.remote.mkdir(parents=True)
        git("init", "-q", "--bare", "-b", "main", ".", cwd=self.remote)
        self.work = self.tmp / "work"
        git("clone", "-q", self.remote.as_posix(), str(self.work), cwd=self.tmp)
        git("checkout", "-q", "-B", "main", cwd=self.work)
        self.publish(FILES)
        self.home = self.tmp / "Home Folder 4"          # a home with spaces, like the PC's
        self.home.mkdir()
        self.claude = self.home / ".claude"
        git("clone", "-q", "-c", "core.autocrlf=false", self.remote.as_posix(), str(self.claude),
            cwd=self.tmp)
        self.settings({"PreToolUse": [hook(f'python3 "{self.claude / GATE}"'),
                                      hook(f'python3 "$HOME/.claude/{GUARD}" hook')]})

    def publish(self, files):
        put(self.work, files)
        git("add", "-A", cwd=self.work)
        git("commit", "-qm", "x", cwd=self.work)
        git("fetch", "-q", self.work.as_posix(), "+HEAD:refs/heads/main", cwd=self.remote)
        self.sha = git("rev-parse", "HEAD", cwd=self.work)

    def settings(self, hooks):
        (self.claude / "settings.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")

    def lag(self):
        state, findings, notes = wiring.hook_lag(self.claude)
        return state, "\n".join(findings), "\n".join(notes)

    def expect(self, state, *words):
        got, findings, _ = self.lag()
        self.assertEqual(got, state, findings)
        for w in words:
            self.assertIn(w, findings)


class Current(Machine):
    def test_a_matching_copy_is_current_and_names_the_sha_and_the_count(self):
        state, findings, notes = self.lag()
        self.assertEqual((state, findings), ("CURRENT", ""))
        self.assertIn(self.sha[:8], notes)
        self.assertIn("4 files compared", notes)       # three under hooks/ and the guard

    def test_crlf_against_lf_is_the_same_file(self):
        put(self.claude, {GATE: FILES[GATE].replace(b"\n", b"\r\n")})
        self.expect("CURRENT")

    def test_a_change_outside_hooks_that_nothing_runs_is_not_lag(self):
        self.publish({"skills/rel/notes.md": b"new words\n"})
        self.expect("CURRENT")

    def test_every_spelling_of_the_home_folder_is_read(self):
        back = str(self.claude).replace("/", "\\")
        fwd = str(self.claude).replace("\\", "/")
        for spelled in (f"{back}\\hooks\\PreToolUse\\gate.py", f"{fwd}/{GATE}", f"~/.claude/{GATE}",
                        f"$HOME/.claude/{GATE}", "${HOME}/.claude/" + GATE,
                        f"%USERPROFILE%\\.claude\\{GATE}", f"$env:USERPROFILE/.claude/{GATE}"):
            for entry in (hook(f'python3 "{spelled}"'), hook(f"python3 {spelled}"),
                          hook("python3", args=[spelled])):
                with self.subTest(entry=entry):
                    self.settings({"PreToolUse": [entry]})
                    self.expect("CURRENT")

    def test_the_check_writes_nothing_into_the_folder_it_reads(self):
        def snap():
            return {str(p.relative_to(self.claude)): (p.stat().st_mtime_ns, p.read_bytes())
                    for p in self.claude.rglob("*") if p.is_file()}
        self.publish({GATE: b"print('newer')\n"})
        before = snap()
        self.expect("LAG")
        self.assertEqual(before, snap())


    def test_another_ref_that_ends_like_main_is_not_main(self):
        # ls-remote matches the end of a name, so this one is answered too, and first.
        git("update-ref", "refs/a/refs/heads/main", self.sha, cwd=self.remote)
        self.publish({GATE: b"print('newer')\n"})
        self.expect("LAG", GATE)

    def test_git_variables_of_the_caller_do_not_choose_the_repository(self):
        with mock.patch.dict(os.environ, GIT_DIR=str(self.tmp / "nowhere")):
            self.expect("CURRENT")


class Lag(Machine):
    def test_a_machine_that_stopped_fetching_is_behind(self):
        # The PC's case: its own copy of main is old, so only GitHub can say it lags.
        self.publish({GATE: b"print('newer')\n"})
        self.expect("LAG", f"differs from main: {GATE}")

    def test_a_hooks_file_nothing_runs_still_counts(self):
        put(self.claude, {"hooks/lib/rule.py": b"RULE = 2\n"})
        self.expect("LAG", "differs from main: hooks/lib/rule.py")

    def test_a_script_outside_hooks_that_settings_runs_counts(self):
        put(self.claude, {GUARD: b"print('old guard')\n"})
        self.expect("LAG", f"differs from main: {GUARD}")

    def test_one_byte_is_enough(self):
        put(self.claude, {GATE: FILES[GATE] + b"\n"})
        self.expect("LAG", GATE)

    def test_a_missing_file_is_lag(self):
        (self.claude / "hooks/lib/rule.py").unlink()
        self.expect("LAG", "missing here: hooks/lib/rule.py")

    def test_a_new_hooks_file_on_main_is_lag(self):
        self.publish({"hooks/Stop/new.py": b"x = 1\n"})
        self.expect("LAG", "missing here: hooks/Stop/new.py")

    def test_a_script_main_does_not_carry(self):
        put(self.claude, {"hooks/Stop/local only.py": b"x = 1\n"})
        for command in (f'python3 "{self.claude}/hooks/Stop/local only.py"',
                        "bash -c 'python3 $HOME/.claude/hooks/Stop/local_only.py --x'"):
            with self.subTest(command=command):
                self.settings({"Stop": [hook(command), hook(f"python3 ~/.claude/{GATE}")]})
                self.expect("LAG", "main has no copy: hooks/Stop/local")

    def test_one_gate_twice_under_one_matcher(self):
        # Two interpreters, two spellings: still one gate that runs twice.
        for a, b in (("Bash", "Bash"), ("Bash", "Bash|PowerShell"), ("Edit, Bash", "Bash"),
                     ("*", "Bash"), ("", "Bash"), (None, "Bash"), ("mcp__.*db.*", "mcp__my_db"),
                     ("mcp__.*db.*", "mcp__.*db.*")):
            with self.subTest(a=a, b=b):
                self.settings({"PreToolUse": [hook(f"/usr/bin/python3 ~/.claude/{GATE}", a),
                                              hook(f'"C:/Py/python.exe" "{self.claude / GATE}"', b)]})
                self.expect("LAG", f"runs twice under PreToolUse", GATE)

    def test_two_copies_inside_one_entry(self):
        item = hook(f"python3 ~/.claude/{GATE}")
        item["hooks"] *= 2
        self.settings({"PreToolUse": [item]})
        self.expect("LAG", "runs twice under PreToolUse")

    def test_one_command_that_runs_the_gate_twice(self):
        g = f"$HOME/.claude/{GATE}"
        for entry in (hook(f"python3 {g} && python3 {g}"), hook("python3", args=[g, g]),
                      hook(f"python3 {g}", args=[g]), hook(f"bash -c 'python3 {g}; python3 {g}'"),
                      hook(f'[ -f "{g}" ] && python3 "{g}" || python3 "{g}"')):
            with self.subTest(entry=entry):
                self.settings({"PreToolUse": [entry]})
                self.expect("LAG", "runs twice under PreToolUse", GATE)

    def test_a_command_that_only_looks_for_the_gate_first_runs_it_once(self):
        g = f"$HOME/.claude/{GATE}"
        for command in (f'[ -f "{g}" ] && python3 "{g}"', f"test -x {g} && {g}",
                        f"bash -c '[[ -e {g} ]] && python3 {g}'",
                        f"[ -e ~/.claude/skills/rel ] && python3 {g}"):
            with self.subTest(command=command):
                self.settings({"PreToolUse": [hook(command)]})
                state, findings, notes = self.lag()
                self.assertEqual((state, findings), ("CURRENT", ""))
                self.assertNotIn("not compared", notes)

    def test_no_hooks_folder_at_all(self):
        shutil.rmtree(str(self.claude / "hooks"))
        state, findings, notes = self.lag()
        self.assertEqual(state, "LAG")
        self.assertEqual(findings.split("\n"), [f"missing here: {p}" for p in sorted(FILES) if p.startswith("hooks/")])
        self.assertNotIn("cannot list", notes)

    def test_a_changed_script_under_any_spelling_that_reaches_this_folder(self):
        put(self.claude, {GUARD: b"old\n", "skills/rel/run": b"local\n"})
        fwd = self.claude.as_posix()
        spelled = [f"{fwd}/{GUARD}", f"{fwd}/../.claude/{GUARD}", f"~/.claude/skills/../{GUARD}",
                   f"~/x/../.claude/skills/../{GUARD}", f"{self.home.as_posix()}/./.claude/{GUARD}",
                   f"~//.claude//{GUARD}", f"~/.claude/./{GUARD}"]
        if fwd.lower() != fwd and os.path.exists(fwd.lower()):      # a disk that ignores case
            spelled.append(f"{fwd.lower()}/{GUARD}")
        if fwd[1] == ":":
            spelled.append(f"/{fwd[0].lower()}{fwd[2:]}/{GUARD}")
        (self.home / "x").mkdir()
        link = self.home / "link"
        try:
            os.symlink(str(self.claude), str(link), target_is_directory=True)
            spelled += [f"{link.as_posix()}/{GUARD}", f"~/link/{GUARD}"]
        except OSError:
            pass                                                    # Windows without the right to link
        for path in spelled:
            for entry in (hook(f'python3 "{path}"'), hook("python3", args=[path])):
                with self.subTest(entry=entry):
                    self.settings({"PreToolUse": [hook(f"python3 ~/.claude/{GATE}")], "Stop": [entry]})
                    self.expect("LAG", f"differs from main: {GUARD}")

    def test_a_script_without_an_extension(self):
        put(self.claude, {"skills/rel/run": b"local\n"})
        for command in ("~/.claude/skills/rel/run", f'"{self.claude.as_posix()}/skills/rel/run" now'):
            with self.subTest(command=command):
                self.settings({"Stop": [hook(command)]})
                self.expect("LAG", "main has no copy: skills/rel/run (settings.json runs it)")

    def test_a_bare_name_that_path_finds_in_this_folder(self):
        name = "uni3641tool.cmd" if os.name == "nt" else "uni3641tool"
        put(self.claude, {f"bin/{name}": b"#!/bin/sh\n"})
        os.chmod(str(self.claude / "bin" / name), 0o755)
        self.settings({"Stop": [hook(f"python3 ~/.claude/{GATE}"), hook("uni3641tool now")]})
        with mock.patch.dict(os.environ, PATH=str(self.claude / "bin") + os.pathsep + os.environ["PATH"]):
            self.expect("LAG", "main has no copy: bin/uni3641tool")

    def test_a_linked_script_of_this_folder(self):
        put(self.home, {"away/g.py": b"x"})
        try:
            os.symlink(str(self.home / "away" / "g.py"), str(self.claude / "hooks" / "linked.py"))
        except OSError:
            self.skipTest("this account may not make a link")
        self.settings({"Stop": [hook(f'python3 "{self.home.as_posix()}/./.claude/hooks/linked.py"')]})
        self.expect("LAG", "main has no copy: hooks/linked.py (settings.json runs it)")

    def test_one_gate_twice_under_two_spellings(self):
        self.settings({"PreToolUse": [hook(f"python3 ~/.claude/{GATE}"),
                                      hook(f'python3 "{self.claude.as_posix()}/../.claude/{GATE}"')]})
        self.expect("LAG", "runs twice under PreToolUse", GATE)

    def test_a_file_under_hooks_that_is_not_known_to_be_harmless(self):
        for name in ("hooks/Stop/runner", "hooks/Stop/tool.rb", "hooks/Stop/TOOL.PY", "hooks/Stop/a.bin"):
            with self.subTest(name=name):
                put(self.claude, {name: b"x"})
                self.expect("LAG", f"main has no copy: {name}")
                (self.claude / name).unlink()

    def test_a_linked_folder_under_hooks_is_not_called_current(self):
        put(self.home, {"away/gate2.py": b"x"})
        try:
            os.symlink(str(self.home / "away"), str(self.claude / "hooks" / "linked"), target_is_directory=True)
        except OSError:
            self.skipTest("this account may not make a link")
        self.expect("UNKNOWN")

    def test_a_script_only_this_machine_keeps_under_hooks(self):
        put(self.claude, {"hooks/Stop/unpublished.py": b"x = 1\n"})
        self.expect("LAG", "main has no copy: hooks/Stop/unpublished.py")

    def test_caches_and_logs_under_hooks_are_not_scripts(self):
        put(self.claude, {"hooks/lib/__pycache__/rule.cpython-311.pyc": b"x", "hooks/run.log": b"x",
                          "hooks/lib/__pycache__/odd.py": b"x", "hooks/.pytest_cache/v/odd.py": b"x",
                          "hooks/state.json": b"{}", "hooks/gate.py.bak-20261012": b"x", "hooks/NOTES.md": b"x"})
        self.expect("CURRENT")

    def test_a_script_main_removed_and_settings_still_runs_alone(self):
        put(self.claude, {"hooks/Stop/local_only.py": b"x = 1\n"})
        self.settings({"Stop": [hook("python3 ~/.claude/hooks/Stop/local_only.py")]})
        state, findings, _ = self.lag()
        self.assertEqual((state, findings), ("LAG", "main has no copy: hooks/Stop/local_only.py (settings.json runs it)"))

    def test_one_gate_under_separate_matchers_or_events_is_not_twice(self):
        run = f"python3 ~/.claude/{GATE}"
        self.settings({"PreToolUse": [hook(run, "Bash"), hook(run, "PowerShell"),
                                      hook(run, "mcp__.*[Ss]upabase.*")],
                       "PostToolUse": [hook(run, "Bash")]})
        self.expect("CURRENT")

    def test_two_patterns_that_may_meet_are_said_not_guessed(self):
        run = f"python3 ~/.claude/{GATE}"
        self.settings({"PreToolUse": [hook(run, "mcp__.*a"), hook(run, "mcp__.*b")]})
        state, _, notes = self.lag()
        self.assertEqual(state, "UNKNOWN")
        self.assertIn("cannot tell", notes)


class Unknown(Machine):
    def drop_git(self):
        wiring.shutil.rmtree(self.claude / ".git", onerror=lambda f, p, _: (os.chmod(p, 0o700), f(p)))

    def test_no_repository(self):
        self.drop_git()
        state, findings, notes = self.lag()
        self.assertEqual((state, findings), ("UNKNOWN", ""))
        self.assertIn("not a git checkout", notes)  # TMPDIR may itself sit inside a checkout

    def test_a_git_that_says_no_is_reported_with_its_exit_code(self):
        git("init", "-q", ".", cwd=self.home)  # a checkout around the folder must not change this
        self.drop_git()
        (self.claude / ".git").write_text("not a gitdir\n")
        state, findings, notes = self.lag()
        self.assertEqual((state, findings), ("UNKNOWN", ""))
        self.assertIn("is not a git checkout: git rev-parse failed (exit ", notes)

    def test_a_slow_git_says_so_and_is_not_called_no_checkout(self):
        real, limits = subprocess.run, []

        def slow(cmd, *a, **kw):
            if cmd[1:3] == ["rev-parse", "--show-cdup"]:
                limits.append(kw["timeout"])
                raise subprocess.TimeoutExpired(cmd, kw["timeout"])
            return real(cmd, *a, **kw)
        with mock.patch.object(wiring.subprocess, "run", slow):
            state, findings, notes = self.lag()
        self.assertEqual((state, findings), ("UNKNOWN", ""))
        self.assertIn(f"git rev-parse gave no answer in {limits[0]}s (TimeoutExpired)", notes)
        self.assertNotIn("is not a git checkout", notes)

    def test_a_repository_around_the_folder_is_not_its_repository(self):
        self.test_no_repository()
        git("init", "-q", ".", cwd=self.home)
        git("remote", "add", "origin", self.remote.as_posix(), cwd=self.home)
        self.expect("UNKNOWN")

    def test_no_answer_from_github(self):
        self.remote.rename(self.tmp / "CleanExpo" / "gone.git")
        self.expect("UNKNOWN")

    def test_github_has_no_main(self):
        git("update-ref", "-d", "refs/heads/main", cwd=self.remote)
        self.expect("UNKNOWN")

    def test_another_origin_is_not_main(self):
        other = self.tmp / "Other" / "skills-library.git"
        shutil.copytree(self.remote, other)
        git("remote", "set-url", "origin", other.as_posix(), cwd=self.claude)
        self.expect("UNKNOWN")

    def test_no_settings_or_settings_that_cannot_be_read_or_run_nothing(self):
        s = self.claude / "settings.json"
        for text in (None, "{", "[]", "{}", '{"hooks": {}}', '{"hooks": []}',
                     json.dumps({"hooks": {"Stop": [hook("python3 /elsewhere/x.py")]}})):
            with self.subTest(text=text):
                s.unlink() if text is None else s.write_text(text)
                self.expect("UNKNOWN")

    def test_main_with_no_hooks_folder_is_nothing_to_compare(self):
        shutil.rmtree(self.work / "hooks")
        self.publish({"README.md": b"x\n"})
        self.settings({"Stop": [hook(f"python3 ~/.claude/{GUARD}")]})
        self.expect("UNKNOWN")

    def test_an_entry_that_cannot_be_read_is_not_current(self):
        self.settings({"PreToolUse": [hook(f"python3 ~/.claude/{GATE}"), "a bare string"]})
        self.expect("UNKNOWN")

    def test_a_command_hook_without_a_command_is_not_current(self):
        for bad in ({"type": "command", "command": ""}, {"type": "command", "command": "  "},
                    {"type": "command"}, {}):
            with self.subTest(bad=bad):
                self.settings({"PreToolUse": [hook(f"python3 ~/.claude/{GATE}"),
                                              {"hooks": [bad]}]})
                self.expect("UNKNOWN")

    def test_a_hook_of_another_type_needs_no_command(self):
        self.settings({"PreToolUse": [hook(f"python3 ~/.claude/{GATE}"),
                                      {"hooks": [{"type": "prompt", "prompt": "x"}]}]})
        self.expect("CURRENT")

    def test_a_crash_is_unknown(self):
        with mock.patch.object(wiring, "settings_scripts", side_effect=RuntimeError("boom")):
            self.expect("UNKNOWN")

    def test_a_hooks_folder_that_cannot_be_listed_is_unknown(self):
        real = os.scandir

        def scandir(path="."):
            if not isinstance(path, int) and Path(path).name == "PreToolUse":
                raise PermissionError(13, "no", str(path))
            return real(path)
        with mock.patch.object(os, "scandir", scandir):
            state, findings, notes = self.lag()
        self.assertEqual((state, findings), ("UNKNOWN", ""))
        self.assertIn("cannot list hooks/PreToolUse", notes)

    def test_git_that_never_answers_is_unknown(self):
        with mock.patch.object(wiring.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("git", 1)):
            state, _, notes = self.lag()
        self.assertEqual(state, "UNKNOWN")
        self.assertNotIn("the check broke", notes)

    def test_a_token_in_the_origin_address_is_never_printed(self):
        git("remote", "set-url", "origin",
            "https://user:PLANTED@127.0.0.1:1/CleanExpo/skills-library.git", cwd=self.claude)
        state, findings, notes = self.lag()
        self.assertEqual(state, "UNKNOWN")
        self.assertNotIn("PLANTED", findings + notes)

    def test_a_script_elsewhere_is_said_not_compared(self):
        put(self.home, {"tools/y.py": b"x", "tools/prog x.py": b"x", "other repo/.claude/hooks/PreToolUse/gate.py": b"x"})
        other = (self.home / "other repo/.claude" / GATE).as_posix()
        self.settings({"Stop": [hook(f"python3 ~/.claude/{GATE}"), hook('python3 "$HOME/tools/y.py"'),
                                hook(f'python3 "{other}"'), hook("true"),
                                hook("python3", args=[str(self.home / "tools" / "y.py"), "start", "--tool", "x"]),
                                hook(str(self.home / "tools" / "prog x.py")),
                                hook(f'python3 ~/.claude/{GUARD} && python3 "$HOME/tools/y.py"'),
                                hook("bash -c 'true; python3 $HOME/tools/y.py; true'"),
                                hook("python3 ~/.claude/../tools/y.py"),
                                hook("git clone git@github.com:a/b.git && curl -s https://x.invalid/y")]})
        state, findings, notes = self.lag()
        self.assertEqual((state, findings), ("CURRENT", ""), notes)
        self.assertIn("not compared: 9", notes)

    def test_a_command_not_proved_to_be_elsewhere_is_unknown(self):
        (self.home / "bin").mkdir()
        fwd = self.claude.as_posix()
        for command in (f"python3 $CLAUDE_ROOT/{GUARD}", f'python3 "${{CLAUDE_ROOT}}/{GUARD}"', "$GATE",
                        "python3 %GATE%", "python3 `cat gate`", f"cd ~/.claude && python3 {GUARD}",
                        f"cd {fwd!r} && ./run", f"python3 {GUARD}", "python3 guard.py", "./guard", ".guard",
                        "skills/rel/run", "~/.claude/nothing-here", "~/.claude/../.claude",
                        "bash -c '~/.claude/skills/rel/notes.md guard.py'", "python3 ~/.claude/../nowhere/guard.py",
                        f"python3 backup~/.claude/{GUARD}", f"python3 ~other/.claude/{GUARD}",
                        "~/.claude/skills/rel",
                        f"PATH=~/.claude/skills:$PATH rel", "python3 ~/.claude/skills/*/scripts/guard.py",
                        f"python3 -c 'import runpy; runpy.run_path(p + \"/{GUARD}\")'"):
            with self.subTest(command=command):
                self.settings({"PreToolUse": [hook(f"python3 ~/.claude/{GATE}")], "Stop": [hook(command)]})
                state, findings, notes = self.lag()
                self.assertEqual((state, findings), ("UNKNOWN", ""), notes)
                self.assertIn("1 Stop command(s)", notes)
                self.assertNotIn(command, notes)

    def test_an_argument_not_proved_to_be_elsewhere_is_unknown(self):
        self.settings({"Stop": [hook(f"python3 ~/.claude/{GATE}"), hook("python3", args=["$X/y.py"])]})
        self.expect("UNKNOWN")

    def test_what_is_not_proved_never_hides_lag(self):
        put(self.claude, {GATE: b"old\n"})
        self.settings({"Stop": [hook(f"python3 ~/.claude/{GATE}"), hook("python3 $X/y.py")]})
        self.expect("LAG", f"differs from main: {GATE}")


class Checkout(Machine):
    """checkout_problem() on a real clone (UNI-3686). A git that failed is never a clean main."""
    drop_git = Unknown.drop_git

    def problem(self):
        return wiring.checkout_problem(self.claude)

    def test_main_and_current_is_clean(self):  # the control: without it "always drift" would pass
        self.assertEqual(self.problem(), "")

    def test_behind_is_drift(self):
        self.publish({"skills/rel/more.md": b"more\n"})
        git("fetch", "-q", cwd=self.claude)
        self.assertEqual(self.problem(), f"DRIFT {self.claude} is 1 commit(s) behind origin/main")

    def test_a_detached_head_is_drift(self):
        git("checkout", "-q", "--detach", cwd=self.claude)
        self.assertIn("detached HEAD", self.problem())

    def test_a_folder_with_no_git_is_not_a_checkout(self):
        self.drop_git()
        self.assertEqual(self.problem(), "")

    def test_a_git_that_fails_is_drift_not_clean(self):
        self.drop_git()
        (self.claude / ".git").write_text("not a gitdir\n")
        got = self.problem()
        self.assertIn("DRIFT cannot tell whether", got)
        self.assertIn("git branch failed (exit ", got)

    def test_no_origin_main_to_count_against_is_drift_not_clean(self):
        git("update-ref", "-d", "refs/remotes/origin/main", cwd=self.claude)
        self.assertIn("git rev-list failed (exit ", self.problem())

    def test_a_git_that_cannot_start_is_drift_not_clean(self):
        with mock.patch.object(wiring.subprocess, "run", side_effect=FileNotFoundError("git")):
            got = self.problem()
        self.assertIn("git branch gave no answer (FileNotFoundError)", got)


class GitCannotStart(Machine):
    """_git when git itself cannot be started: OSError is no answer, never 'git said no'."""

    def test_oserror_is_not_known_and_not_git_failed(self):
        with mock.patch.object(wiring.subprocess, "run", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(wiring.NotKnown) as caught:
                wiring._git(self.claude, "rev-parse", "--show-cdup")
        self.assertNotIsInstance(caught.exception, wiring.GitFailed)
        self.assertEqual(str(caught.exception), "git rev-parse gave no answer (PermissionError)")

    def test_hook_lag_says_no_answer_not_no_checkout(self):
        with mock.patch.object(wiring.subprocess, "run", side_effect=FileNotFoundError("git")):
            state, findings, notes = self.lag()
        self.assertEqual((state, findings), ("UNKNOWN", ""))
        self.assertIn("git rev-parse gave no answer (FileNotFoundError)", notes)
        self.assertNotIn("is not a git checkout:", notes)


class PluginShapes(Machine):
    def whole(self, plugin_hooks=None, enabled=True):
        """The checker as fleet.py runs it: source on stdin, HOME pointing at the planted machine."""
        if plugin_hooks is not None:
            put(self.claude, {"plugins/cache/own/plug/1/hooks/hooks.json":
                              json.dumps(plugin_hooks).encode()})
            data = json.loads((self.claude / "settings.json").read_text())
            data["enabledPlugins"] = {"plug@own": enabled}
            (self.claude / "settings.json").write_text(json.dumps(data))
        source, shipped = CHECKER.read_bytes(), b"\nGIT_PATIENCE = 1 "
        self.assertEqual(source.count(shipped), 1)      # the shipped limits are the unstretched ones
        source = source.replace(shipped, b"\nGIT_PATIENCE = %d " % PATIENCE)
        p = subprocess.run([sys.executable, "-"], input=source, capture_output=True,
                           timeout=HANG, env=dict(os.environ, HOME=str(self.home)))
        return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")

    def here(self):
        self.settings({"Stop": [hook(f'"{Path(sys.executable).as_posix()}" "{(self.claude / GATE).as_posix()}"')]})

    def test_the_modules_shape_is_skipped_and_said(self):
        self.here()
        rc, out = self.whole({"hooks": {"modules": ["./register.tsx"]}})
        self.assertEqual(rc, 0, out)
        self.assertIn("plugin plug@own: 1 module(s) skipped", out)
        self.assertIn("hook lag CURRENT", out)

    def test_modules_without_the_outer_key(self):
        self.here()
        rc, out = self.whole({"description": "x", "modules": ["./register.ts"]})
        self.assertEqual(rc, 0, out)
        self.assertIn("1 module(s) skipped", out)

    def test_modules_do_not_hide_a_real_entry_beside_them(self):
        self.here()
        gone = hook("python3 ${CLAUDE_PLUGIN_ROOT}/gone.py")
        for blob in ({"modules": ["./r.ts"], "PreToolUse": [gone]},
                     {"modules": ["./r.ts", gone]},
                     {"PreToolUse": ["a string", gone]}):
            with self.subTest(blob=blob):
                rc, out = self.whole({"hooks": blob})
                self.assertEqual(rc, 1, out)
                self.assertIn("MISSING", out)
                self.assertIn("gone.py", out)

    def test_an_entry_that_cannot_be_read_is_a_finding_not_a_crash(self):
        self.here()
        for blob in ({"PreToolUse": ["x"]}, {"PreToolUse": [{"hooks": ["x"]}]},
                     {"PreToolUse": hook("python3 x.py")}, {"PreToolUse": [{"hooks": {"a": 1}}]},
                     {"PreToolUse": "x"}, {"modules": "x"}, {"modules": [1]},
                     {"PreToolUse": [hook(["python3"])]}, {"PreToolUse": [hook("a", args="b")]},
                     {"PreToolUse": [hook("a", args=[1])]}):
            with self.subTest(blob=blob):
                rc, out = self.whole({"hooks": blob})
                self.assertEqual(rc, 1, out)
                self.assertIn("DRIFT unreadable hook entry in plugin plug@own", out)
                self.assertNotIn("Traceback", out)
        for blob in (["x"], {"hooks": ["x"]}):
            with self.subTest(blob=blob):
                rc, out = self.whole(blob)
                self.assertEqual(rc, 1, out)
                self.assertIn("DRIFT unreadable hook entry", out)

    def test_a_plugin_file_that_is_not_json_is_a_finding(self):
        self.here()
        self.whole({})
        put(self.claude, {"plugins/cache/own/plug/1/hooks/hooks.json": b"{"})
        rc, out = self.whole()
        self.assertEqual(rc, 1, out)
        self.assertIn("DRIFT unreadable hook entry in plugin plug@own", out)

    def test_a_plugin_list_that_cannot_be_read_is_a_finding_not_a_crash(self):
        self.here()
        for bad in (["plug@own"], 1, "plug@own"):
            with self.subTest(bad=bad):
                self.whole({"hooks": {}}, enabled=True)
                data = json.loads((self.claude / "settings.json").read_text())
                data["enabledPlugins"] = bad
                (self.claude / "settings.json").write_text(json.dumps(data))
                rc, out = self.whole()
                self.assertEqual(rc, 1, out)
                self.assertIn("DRIFT unreadable hook entry in settings.json: enabledPlugins", out)
                self.assertIn("registered hook commands", out)

    def test_a_disabled_plugin_is_still_only_noted(self):
        self.here()
        rc, out = self.whole({"hooks": {"PreToolUse": ["x"]}}, enabled=False)
        self.assertEqual(rc, 0, out)

    def test_autogit_behind_a_modules_list_is_still_found(self):
        self.settings({"modules": ["./x.ts"], "Stop": [hook("autogit ship")]})
        self.assertIn("DRIFT autogit", self.whole()[1])

    def test_lag_and_unknown_fail_the_whole_run(self):
        self.here()
        self.publish({GATE: b"print('newer')\n"})
        rc, out = self.whole()
        self.assertEqual(rc, 1, out)
        self.assertIn("DRIFT hook lag LAG", out)
        self.remote.rename(self.tmp / "CleanExpo" / "gone.git")
        rc, out = self.whole()
        self.assertEqual(rc, 1, out)
        self.assertIn("DRIFT hook lag UNKNOWN", out)

    def test_no_settings_says_unknown_too(self):
        (self.claude / "settings.json").unlink()
        rc, out = self.whole()
        self.assertEqual(rc, 1, out)
        self.assertIn("DRIFT hook lag UNKNOWN", out)
        self.assertIn("registered hook commands", out)     # fleet.py reads this as "the check ran"

    def test_settings_without_hooks_are_not_read_as_a_plugin_file(self):
        (self.claude / "settings.json").write_text('{"permissions": {"allow": []}, "env": {}}')
        rc, out = self.whole()
        self.assertEqual(rc, 1, out)
        self.assertNotIn("unreadable", out)
        self.assertIn("DRIFT hook lag UNKNOWN", out)

    def test_the_built_in_self_test_holds(self):
        p = subprocess.run([sys.executable, str(CHECKER), "--self-test"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
