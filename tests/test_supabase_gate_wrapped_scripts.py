"""A script run behind a wrapper or a prefix is read like a bare one (03/12/2026).

Two linked defects in hooks/PreToolUse/supabase_write_gate.py:

1. The read-only `estate verify` call was refused as "cannot be tokenised". bin/estate holds
   a `case` inside `$( )`, which the gate could not bound, and a `find ... -name prisma`,
   which it read as running prisma.
2. The direct-script branch looked up the FIRST word of a segment. Behind `env`, an
   assignment, `timeout`, `sudo`, `if` and the like, that word is not the script, so a
   script holding a database write passed unread.

Fixing 2 without 1 would refuse every env-prefixed `estate apply`, so both are held here.
Every refusal must name the script that was read, so a refusal for some other reason does
not count. Every kind of refusal has a permit control beside it.

Run: python3 tests/test_supabase_gate_wrapped_scripts.py
SUPABASE_GATE_UNDER_TEST points it at another copy of the hook (used to watch it fail).
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GATE = Path(os.environ.get("SUPABASE_GATE_UNDER_TEST")
            or REPO / "hooks" / "PreToolUse" / "supabase_write_gate.py")

REMOTE = "db.abcdefghijklmnop.supabase.co"
WRITE = f'psql -h {REMOTE} -c "DROP TABLE users"'
READ = f'psql -h {REMOTE} -c "SELECT 1"'

# The constructs of the estate runner that the gate refused: a case inside $( ), arms that
# run commands, a find that prunes a folder called prisma, and a `[[ ]]` file test whose
# `-e "$2"` follows `&&` (read as a PowerShell encoded command).
ESTATE_LIKE = """#!/bin/zsh
emulate -L zsh
run_row() {
  local out rc
  out=$( case "$1" in
    worktree)          git -C "$2" status ;;
    trash)             print -r -- "$(git -C "$2" rev-parse HEAD)" ;;
    *) print -r -- "no automatic method" ;;
  esac 2>&1 ); rc=$?
  print -r -- "$out"
}
scan() {
  [[ -d "$1" ]] || return 0
  # a clone's own list is read below, not by walking its files (never inside one).
  find "$1" -maxdepth 6 \\( -name .git -print -prune \\) -o \\( -type d \\( -name node_modules \\
    -o -name lib -o -name prisma -o -name scripts \\) -prune \\) 2>/dev/null >> "$1.raw"
}
v_rename() {
  [[ ! -e "$1" && -e "$2" && ! -f "$2/.git" ]] || { echo "FAIL rename $1 -> $2"; return 1; }
}
run_row "$@"
"""

# Each form runs the script {s}. The shell runs it in every one.
RUNS_SCRIPT = (
    "{s}",
    "{s} apply Repo row",
    "X=1 {s}",
    "A=1 B='two words' {s} verify",
    "env X=1 {s}",
    "env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=gc.auto GIT_CONFIG_VALUE_0=0 {s} apply Repo row",
    "env -i X=1 {s}",
    "env -u FOO {s}",
    "env -- {s}",
    "timeout 5 {s}",
    "timeout -s KILL 5 {s}",
    "nice -n 10 {s}",
    "sudo {s}",
    "sudo -u deploy {s}",
    "sudo -u deploy env X=1 {s}",
    "nohup {s} &",
    "time {s}",
    "time -p {s}",
    "command {s}",
    "exec {s}",
    "stdbuf -oL {s}",
    "xargs -n1 {s}",
    "doppler run -- {s}",
    "/usr/bin/env X=1 {s}",
    "true && env X=1 {s}",
    "if {s}; then echo done; fi",
    "if true; then {s}; fi",
    "while {s}; do break; done",
    "until {s}; do break; done",
    "! {s}",
    "( {s} )",
    "(true);{s}",
    "{{ {s}; }}",
    "f() {{ {s}; }}; f",
    "case x in x) {s} ;; esac",
    "X=$(date) {s}",
    "X=$(date -u) env Y=2 {s}",
    "X=`date -u` {s}",
    "2>/dev/null {s}",
    ">out.log {s}",
    "2>&1 env X=1 {s}",
    "DATABASE_URL=postgresql://u@localhost/db {s}",
    "{s} python3",
    "{s} supabase status",
    "env X=1 {s} supabase status",
    "lockf /tmp/x.lock {s}",
    "lockf -k -t 10 /tmp/x.lock env X=1 {s}",
    "sudo lockf /tmp/x.lock {s}",
    "flock /tmp/x.lock {s}",
    "caffeinate -i {s}",
)

# These name the script and do not run it, or only check it.
NAMES_SCRIPT_ONLY = (
    "ls -l {s}",
    "cat {s}",
    "env X=1 cat {s}",
    "sudo cat {s}",
    "time grep -c x {s}",
    "grep -n '(' {s}",
    "git add {s}",
    "chmod +x {s}",
    "bash -n {s}",
    "if cat {s}; then echo; fi",
    "lockf /tmp/x.lock cat {s}",
)


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "my dir"
        self.dir.mkdir()
        self.env = dict(os.environ, HOME=self.tmp.name, USERPROFILE=self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def script(self, name: str, body: str) -> Path:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def run_gate(self, command: str, tool: str = "Bash") -> subprocess.CompletedProcess:
        payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(self.dir)}
        return subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload),
                              capture_output=True, text=True, cwd=self.dir, env=self.env,
                              timeout=60)

    def assert_blocks(self, command: str, naming: str, tool: str = "Bash"):
        result = self.run_gate(command, tool)
        self.assertEqual(result.returncode, 2, f"permitted: {command}\n{result.stderr}")
        self.assertIn(naming, result.stderr, f"refused for another reason: {command}")

    def assert_permits(self, command: str, tool: str = "Bash"):
        result = self.run_gate(command, tool)
        self.assertEqual(result.returncode, 0, f"refused: {command}\n{result.stderr}")


class WrappedAndPrefixedScripts(GateCase):
    def test_a_write_script_is_read_in_every_form_that_runs_it(self):
        s = shlex.quote(str(self.script("write-rows.sh", f"#!/bin/bash\n{WRITE}\n")))
        for form in RUNS_SCRIPT:
            with self.subTest(form=form):
                self.assert_blocks(form.format(s=s), "write-rows.sh")

    def test_a_read_script_stays_permitted_in_those_forms(self):
        s = shlex.quote(str(self.script("read-rows.sh", f"#!/bin/bash\n{READ}\n")))
        for form in RUNS_SCRIPT:
            if "python3" in form or "supabase status" in form or "DATABASE_URL" in form:
                continue  # the arguments are judged on their own, as before
            with self.subTest(form=form):
                self.assert_permits(form.format(s=s))

    def test_naming_a_write_script_without_running_it_stays_permitted(self):
        s = shlex.quote(str(self.script("write-rows.sh", f"#!/bin/bash\n{WRITE}\n")))
        for form in NAMES_SCRIPT_ONLY:
            with self.subTest(form=form):
                self.assert_permits(form.format(s=s))

    def test_a_relative_script_after_cd_is_read(self):
        self.script("sub/write-rows.sh", f"#!/bin/bash\n{WRITE}\n")
        self.assert_blocks("cd sub && env X=1 ./write-rows.sh", "write-rows.sh")

    def test_a_shebang_script_with_no_suffix_is_read(self):
        s = shlex.quote(str(self.script("runner", f"#!/bin/zsh\n{WRITE}\n")))
        self.assert_blocks(f"env X=1 {s} apply", "runner")
        self.assert_blocks(f"timeout 5 {s} apply", "runner")

    def test_a_program_script_that_writes_is_read(self):
        body = ("#!/usr/bin/env python3\nimport psycopg2\n"
                f"c = psycopg2.connect(host='{REMOTE}')\n"
                "c.cursor().execute('DELETE FROM users')\n")
        s = shlex.quote(str(self.script("purge.py", body)))
        self.assert_blocks(f"env X=1 {s}", "purge.py")
        self.assert_blocks(f"sudo -u deploy {s}", "purge.py")

    def test_a_source_file_passed_to_a_package_runner_is_an_argument(self):
        self.script("lib/db.ts", "import { Client } from 'pg'\n"
                    "const c = new Client(); c.connect(); c.query('DELETE FROM users')\n")
        self.assert_permits("npx eslint lib/db.ts")
        self.assert_permits("pnpm prettier --check lib/db.ts")

    def test_powershell_runs_a_script_inside_a_block(self):
        s = str(self.script("write-rows.ps1", f"{WRITE}\n"))
        self.assert_blocks(f"if ($true) {{ & '{s}' }}", "write-rows.ps1", tool="PowerShell")


class ReadingAScriptNeverGrantsAPass(GateCase):
    """A migration tool installed as a script is still judged by its subcommand."""

    def setUp(self):
        super().setUp()
        self.bin = shlex.quote(str(self.script("node_modules/.bin/prisma",
                                               "#!/usr/bin/env node\nrequire('../build')\n")))

    def test_a_write_subcommand_is_refused_bare_and_wrapped(self):
        for form in ("{p} migrate deploy", "env X=1 {p} migrate deploy",
                     "timeout 60 {p} db push"):
            with self.subTest(form=form):
                self.assert_blocks(form.format(p=self.bin), "not a known read-only subcommand")

    def test_a_read_subcommand_stays_permitted(self):
        self.assert_permits(f"{self.bin} generate")
        self.assert_permits(f"env X=1 {self.bin} validate")


class EstateRunnerConstructs(GateCase):
    # The third form is the call refused on 05/12/2026: a double-quoted path holding spaces.
    FORMS = ("{s} verify Repo row",
             "env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=gc.auto GIT_CONFIG_VALUE_0=0 {s} apply Repo row",
             '"{p}" plan RestoreAssist')

    def check(self, body: str, naming: str | None):
        path = self.script("estate", body)
        s = shlex.quote(str(path))
        for form in self.FORMS:
            with self.subTest(form=form):
                command = form.format(s=s, p=path)
                if naming:
                    self.assert_blocks(command, naming)
                else:
                    self.assert_permits(command)

    def test_the_read_only_runner_is_permitted(self):
        self.check(ESTATE_LIKE, None)

    def test_a_write_after_the_runner_constructs_is_refused(self):
        self.check(ESTATE_LIKE + WRITE + "\n", "in ")

    def test_a_write_inside_a_case_arm_inside_a_substitution_is_refused(self):
        body = ESTATE_LIKE.replace('git -C "$2" status ;;', f"{WRITE} ;;")
        self.assertIn(WRITE, body)
        self.check(body, "estate")


class ShellParameterIsNotAnEncodedCommand(GateCase):
    def test_a_file_test_on_a_positional_parameter_is_permitted(self):
        for command in ('[[ -n "$1" && -e "$2" ]]',
                        '[[ -e "$1" || -e "${2}" ]]',
                        'if [[ -n x &&\n -e $2 ]]; then echo; fi'):
            with self.subTest(command=command):
                self.assert_permits(command)

    def test_an_unreadable_encoded_command_is_still_refused(self):
        # Only a positional parameter inside an open `[[` is a file test. Anything
        # PowerShell could be given stays refused.
        for command in ("powershell -e $2",
                        "pwsh -EncodedCommand $1",
                        "-e $2",
                        "true && -e $2",
                        "[[ -n x ]] && -e $2",
                        "echo [[ && -e $2",
                        "-e not*base64*",
                        "[[ -n x && -e $payload ]]",
                        "[[ -n x && -e $2$payload ]]",
                        "[[ -n x && powershell -e $2 ]]"):
            with self.subTest(command=command):
                self.assert_blocks(command, "BLOCKED")

    def test_a_bare_encoded_flag_from_powershell_is_still_refused(self):
        for command in ("-e $2", "-e $payload"):
            with self.subTest(command=command):
                self.assert_blocks(command, "BLOCKED", tool="PowerShell")

    def test_a_test_that_is_not_one_closed_bracket_pair_gives_no_pass(self):
        # The exemption holds only from a real `[[` to its `]]`, joined by && or ||.
        for command in ("'[[' x; -e $2",
                        '"[[" x && -e $2 && echo "]]"',
                        "\\[[ x && -e $2 && echo \\]]",
                        "[[ x; -e $2 ]]",
                        "[[ x\n-e $2 ]]",
                        "[[ x | -e $2 ]]",
                        "[[ x && -e $2",
                        "[[ x && -e $2; echo ]]",
                        "''[[ x && -e $2 ]]",
                        '""[[ x && -e $2 ]]',
                        "[\\[ x && -e $2 ]]",
                        "[''[ x && -e $2 ]]",
                        "''[[ x && -e $2 ]] && echo ' [[ '",
                        "[[ x && -e $2 && echo ]\\]",
                        "[[ x && -e $2 && echo ]''] "):
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assert_blocks(command, "BLOCKED", tool=tool)

    def test_a_character_class_elsewhere_does_not_end_the_exemption(self):
        self.assert_permits("[[ -n x && -e $2 ]] && grep '[[:space:]]' f")


class CommentsAndQuotes(GateCase):
    """The reader of lines and comments must follow the shell, or a later line goes unread."""

    HIDDEN = (
        "# the clone's list\ngrep x f\n",
        'ls  # a "quoted word\ngrep x f\n',
        "grep 'a\\' f\n",
        "grep 'a\\' f\ngrep x f\n",
        "ls a#b; ",
        "ls a#b && ",
        "echo $#; ",
        "echo ${#x}; ",
    )

    def test_a_write_after_a_comment_or_hash_is_refused(self):
        for before in self.HIDDEN:
            with self.subTest(before=before):
                self.assert_blocks(before + WRITE, "BLOCKED")

    def test_a_script_hiding_a_write_the_same_way_is_refused(self):
        for before in self.HIDDEN:
            with self.subTest(before=before):
                s = shlex.quote(str(self.script("hidden.sh", f"#!/bin/bash\n{before}{WRITE}\n")))
                self.assert_blocks(f"env X=1 {s}", "hidden.sh")

    def test_quoted_hashes_and_ansi_quotes_do_not_hide_a_write(self):
        for before in ("echo '# x'\n", 'echo "a # b"; ', "echo \\# ; ", "grep x $'a\\'b'\n"):
            with self.subTest(before=before):
                self.assert_blocks(before + WRITE, "BLOCKED")

    def test_comments_stay_data(self):
        for command in ("# the clone's list\ngrep x f",
                        "ls # don't\n" + READ,
                        f"{READ} # {WRITE}",
                        f"# {WRITE}\n{READ}",
                        f"{READ} ;# {WRITE}",
                        f"(# {WRITE}\n{READ} )",
                        "echo 'a # b'\n" + READ):
            with self.subTest(command=command):
                self.assert_permits(command)


class CaseInsideSubstitution(GateCase):
    ARMS = f'case "$1" in a) bash -n x.sh ;; b) {WRITE} ;; esac'

    def test_a_write_in_any_arm_is_refused(self):
        for command in (self.ARMS,
                        f"out=$( {self.ARMS} )",
                        f"cat $( {self.ARMS} )",
                        f"echo $( {self.ARMS} )",
                        f'echo "$({self.ARMS})"',
                        f"cat $( case x in a) npx supabase db push ;; esac )",
                        f"cat $( echo $( case x in a) {WRITE} ;; esac ) )",
                        f"out=$( case x in a) echo ;; esac ); cat $({WRITE})",
                        f"cat <<EOF\n$( {self.ARMS} )\nEOF"):
            with self.subTest(command=command):
                self.assert_blocks(command, "BLOCKED")

    def test_reads_in_every_arm_are_permitted(self):
        arms = f'case "$1" in a) {READ} ;; b) echo none ;; esac'
        self.assert_permits(f"out=$( {arms} )")
        self.assert_permits(f"cat $( {arms} )")


class CaseArmsMainRefusedStayRead(GateCase):
    """main refused every substitution holding a `case`. Reading one must find every arm."""

    BODIES = (
        "case x in\n a) echo ;;\n (cat) {w} ;;\n esac",
        "case x in (a) echo ;; (echo) {w} ;; esac",
        "case x\nin\n echo) {w} ;;\n esac",
        "case x in a) echo hi ;| cat) {w} ;; esac",
        "case x in a) echo hi ;;& cat) {w} ;; esac",
        "case x in\n cat | echo) {w} ;;\n esac",
        "case x in \")\") echo ;; cat) {w} ;; esac",
        "case x in a) ;; cat) {w}\n esac",
    )

    def test_a_write_in_any_arm_spelling_is_refused(self):
        for body in self.BODIES:
            for frame in ("out=$( {b} )", "cat $( {b} )", "{b}"):
                command = frame.format(b=body.format(w=WRITE))
                with self.subTest(command=command):
                    self.assert_blocks(command, "BLOCKED")

    def test_a_script_run_after_a_cd_inside_an_arm_is_read(self):
        self.script("sub/write-rows.sh", f"#!/bin/bash\n{WRITE}\n")
        for command in ("out=$( case x in a) cd sub && ./write-rows.sh ;; esac )",
                        "case x in\n a) cd sub\n ./write-rows.sh ;;\n esac",
                        "out=$( case x in (a) cd sub ;; esac; ./write-rows.sh )"):
            with self.subTest(command=command):
                self.assert_blocks(command, "write-rows.sh")

    def test_a_cd_inside_an_arm_does_not_hide_a_script_in_the_starting_folder(self):
        self.script("rows.sh", f"#!/bin/bash\n{WRITE}\n")
        self.script("sub/rows.sh", f"#!/bin/bash\n{READ}\n")
        self.assert_blocks("case x in\n a) cd sub ;;\n esac\n./rows.sh", "rows.sh")

    def test_a_heredoc_holding_a_case_substitution_is_refused(self):
        for owner in ("cat", "tee out.txt", "python3", "psql -h " + REMOTE):
            for inner in ("case x in a) echo ;; esac", f"case x in a) {WRITE} ;; esac"):
                command = f"{owner} <<EOF\n$({inner})\nEOF"
                with self.subTest(command=command):
                    self.assert_blocks(command, "BLOCKED")
                    self.assert_blocks(f"out=$(\n{command}\n)", "BLOCKED")

    def test_a_quoted_heredoc_holding_case_text_stays_data(self):
        self.assert_permits("cat <<'EOF'\n$(case x in a) echo ;; esac)\nEOF\n" + READ)


class FindPatterns(GateCase):
    # A pattern is data in ONE proven shape only: a `find` standing alone, with nothing but
    # tests and printing, its list going into an ordinary file, not piped, not substituted.
    INERT = (
        "find . -name {n} > list.txt",
        "find . -maxdepth 3 -type d -name {n} -prune -o -name x -print >> list.txt",
        "find . -iname {n} -mtime -5 -size -10k 1> list.txt && wc -l list.txt",
        'find "$r" -maxdepth 6 \\( -name .git -print -prune \\) -o \\( -type d \\( -name lib '
        '-o -name {n} \\) -prune \\) 2>/dev/null >> "$L.raw"',
        "find . -name {n} \\\n  > list.txt; sort list.txt",
        'for r in a b; do\n  find "$r" -name {n} >> list.txt\ndone',
        'find . -name {n} > list.txt || echo none',
    )
    # Whatever takes the list here is permitted on its own, so only the find can refuse.
    # Every other shape keeps the reading origin/main gave it. None of these names a database
    # tool anywhere but in the find test, so only that word can refuse them.
    NOT_INERT = (
        # find runs a word, or does more than test and print
        "find . -name {n} -exec ./write.sh \\;",
        "find . -name {n} -exec ./write.sh {{}} +",
        "find . -name {n} -exec {{}} db push \\;",
        "find . -name {n} -exec {{}} db push \\; > list",
        "find . -name {n} -execdir ./write.sh \\; > list",
        "find . -name {n} -ok ./write.sh \\; > list",
        "find . -name {n} -okdir ./write.sh \\; > list",
        "find . -name {n} -delete > list",
        "find . -name {n} -fprint list",
        "find . -name {n} -printf %p > list",
        # the list can reach another command
        "find . -name {n}",
        "find . -name {n} 2>/dev/null",
        "find . -name {n} | xargs -I{{}} {{}} db push",
        "find . -name {n} 2>/dev/null | xargs -I{{}} {{}} db push",
        "find . -name {n} 2> list | xargs -I{{}} {{}} db push",
        "find . -name {n} > list | xargs -I{{}} {{}} db push",        # zsh sends it to BOTH
        "find . -name {n} >> list | xargs -I{{}} {{}} db push",
        "find . -name {n} > list |& xargs -I{{}} {{}} db push",
        "find . -name {n} > list |\nxargs -I{{}} {{}} db push",
        "find . -name {n} > list \\\n| xargs -I{{}} {{}} db push",
        "find . -name {n} > list; find . -name {n}",
        "find . -name {n} > /dev/stdout | xargs -I{{}} {{}} db push",
        "find . -name {n} > /dev/fd/1",
        "find . -name {n} > >(xargs -I{{}} {{}} db push)",
        "find . -name {n} 3>&1 > list 1>&3",
        "find . -name {n} > list >&1",
        '"$(find . -name {n})" db push',
        '"$(find . -name {n} > list)" db push',
        "`find . -name {n}` db push",
        "P=$(find . -name {n}); $P db push",
        "diff <(find . -name {n}) x",
        "find . -name {n} | while read p; do \"$p\" db push; done",
        "( find . -name {n} ) | xargs -I{{}} {{}} db push",
        "{{ find . -name {n}; }} | xargs -I{{}} {{}} db push",
        # the target is not provably a file: a loop or group pipe could get the list back
        "find . -name {n} > list",
        "for x in 1; do\n  find . -name {n} > /dev/stdout\ndone | xargs -I{{}} {{}} db push",
        "for x in 1; do\n  find . -name {n} > //dev/stdout\ndone | xargs -I{{}} {{}} db push",
        "for x in 1; do\n  find . -name {n} > /proc/self/fd/1\ndone | xargs -I{{}} {{}} db push",
        "for x in 1; do\n  find . -name {n} > $OUT\ndone | xargs -I{{}} {{}} db push",
        "{{ true\n  find . -name {n} > ${{OUT}}\n}} | xargs -I{{}} {{}} db push",
        "find . -name {n} > list.txt > /dev/stdout",
        "find . -name {n} > list.txt <<E | xargs -I{{}} {{}} db push\nx\nE",
        "find . -name {n} -newer '>' list.txt",
        "find . -name {n} -newer \\> list.txt",
        "''find . -name {n} > list.txt",
        # not a find standing alone
        "sudo find . -name {n} > list",
        "xargs find . -name {n} > list",
    )

    def test_a_pattern_naming_a_tool_is_data_in_the_inert_shape(self):
        for name in ("prisma", "psql", "supabase"):
            for form in self.INERT:
                command = form.replace("{n}", name)
                with self.subTest(command=command):
                    self.assert_permits(command)

    # `supabase` with flags only was never refused, so only the forms that give it a write
    # subcommand can fail for it.
    NOT_INERT_SUPABASE = (
        "find . -name supabase -exec {} db push \\;",
        "find . -name supabase | xargs -I{} {} db push",
        '"$(find . -name supabase)" db push',
        "`find . -name supabase` db push",
        "diff <(find . -name supabase) x",
    )

    def test_the_consumer_alone_is_permitted(self):
        # The control for the controls: if this were refused, the pipe cases would prove nothing.
        self.assert_permits("true | xargs -I{} {} db push")
        self.assert_permits("for x in 1; do\n  true\ndone | xargs -I{} {} db push")

    def test_every_other_shape_keeps_the_refusal(self):
        self.script("write.sh", f"#!/bin/sh\n{WRITE}\n")
        commands = [form.format(n=name) for name in ("prisma", "psql") for form in self.NOT_INERT]
        for command in commands + list(self.NOT_INERT_SUPABASE):
            with self.subTest(command=command):
                self.assert_blocks(command, "BLOCKED")

    def test_a_tool_that_find_runs_is_refused(self):
        for command in ("find . -exec prisma migrate deploy \\;",
                        "find . -name x -exec prisma migrate deploy \\;",
                        "find . -execdir supabase db push \\;",
                        "find . -ok prisma db push \\;",
                        "find . -exec env -name prisma migrate deploy \\;",
                        f"find . -name x -exec {WRITE} \\;",
                        "find . -name prisma && npx prisma migrate deploy",
                        "find . -name $(npx supabase db push)"):
            with self.subTest(command=command):
                self.assert_blocks(command, "BLOCKED")


if __name__ == "__main__":
    unittest.main(verbosity=1)
