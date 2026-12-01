#!/usr/bin/env python3
"""One-line shapes that printed the environment or a credential file unjudged (UNI-3670).

The gate judged a command by the FIRST word of each segment. Anything bash allows before
or around that word hid it: a keyword (`then env`), a redirect (`>f env`), an empty
variable (`$x env`), a bracket (`(env)`), a `case` pattern, a substitution inside double
quotes (`x="$(env)"`) or a second round of parsing (`eval 'true; env'`). Two other holes
let a file out: an env-file flag excused every file in its segment, and a bare file name
in the working folder was never looked at.

Rows are named S1..S9 after the shapes on the card. Every case goes through the real
hook with a JSON payload. Nothing is executed.
"""
import json, os, secrets, subprocess, sys, tempfile, time

GATE = os.environ.get("GATE_PATH") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "hooks", "PreToolUse", "cloud_secrets_gate.py")
TMP = tempfile.mkdtemp(prefix="gate-oneline-")
HOMEDIR = os.path.join(TMP, "home")  # the audit log goes here, not the real one
ELSEWHERE = os.path.join(TMP, "elsewhere")
os.makedirs(HOMEDIR)
os.makedirs(ELSEWHERE)
STORE = os.path.join(TMP, "notes.txt")
for _name in ("notes.txt", "app.env", "plainstore", "my store.env", "-dashed"):
    with open(os.path.join(TMP, _name), "w") as fh:  # made at run time, never printed
        fh.write("API_" + "TOKEN=" + secrets.token_urlsafe(24) + "\n")
with open(os.path.join(TMP, "readme.md"), "w") as fh:
    fh.write("nothing private here\n")

BLOCK, PERMIT = 2, 0
BS = "\\"
VENDOR = "gh " + "auth " + "token"
SECRET_REF = "$GITHUB_" + "TOKEN"


def many(want, shape, *commands):
    return [(want, f"{shape} {i}", c) for i, c in enumerate(commands)]


CASES = (
    # 1. shell keywords and grouping words before the command
    many(BLOCK, "S1",
         "then env", "if true; then env; fi", "if false; then :; else env; fi",
         "while true; do env; done", "until env; do :; done", "if env; then :; fi",
         "! env", "{ env; }", "true && { env; }", "elif env", "do printenv",
         "if true; then set; fi", "then export -p", "f() { env; }; f",
         "function f { env; }; f", "time ! env", "coproc env", "(env)", "( set )",
         "then echo " + SECRET_REF, "then cat app.env")
    # 2. a substitution inside double quotes, or anywhere else it is expanded
    + many(BLOCK, "S2",
           'x="$(env)"', 'echo "$(env)"', 'x="`env`"', 'echo "a $(printenv) b"',
           'x="$(true; env)"', 'x="$(echo "$(env)")"', "x=$(env)", "echo $(set)",
           "x=`env`", 'x="${y:-$(env)}"', 'echo "' + BS + BS + '$(env)"',
           "diff <(env) <(true)", 'x="$(cat ' + STORE + ')"',
           'cat <<EOF\n$(env)\nEOF', 'bash <<\'EOF\'\nx="$(env)"\nEOF',
           'x="$(then env)"', "echo $(( $(env | wc -l) + 1 ))",
           'x="$(case a in a) env;; esac)"', 'x="$((env); true)"', 'x="$({ env; })"',
           'x="$(< notes.txt)"', 'x="$(while read l; do echo $l; done < notes.txt)"')
    # 3. a redirect before the command
    + many(BLOCK, "S3",
           ">f env", "> f env", "2>/dev/null env", "2>&1 env", "<in env", ">>f printenv",
           "&>f set", ">| f env", "true; >f env", "then >f env", ">f export -p",
           ">f >g env", "env >f -0", "{fd}>f env", "echo ok # don't\n>f env", ">f \\\n env")
    # 4. an empty variable or substitution before the command, or as the only argument
    + many(BLOCK, "S4",
           "$x env", "${x} env", "$x $y printenv", "A=1 $x env", "$(true) env",
           '"$x" env', "env $x", 'env "$x"', "env ${x}", "env -i $x", "env $x $y",
           "env ${x:-}", 'env "$@"', "set $x", 'set "$x"', "set ${x}", "set $*",
           "env $(true)", "set `true`", "env -u A $x", '"${a[0]}" env')
    # 5. brackets and punctuation read as one word
    + many(BLOCK, "S5",
           "(true);env", "(true)&&env", "(true)||env", "(true)|env", "(true)&env",
           "(true;env)", "true;(env)", "(true);(set)", "x=$(pwd);env", "((1));env",
           "(true); then env")
    # 6. a case arm on the same line as its command
    + many(BLOCK, "S6",
           "case x in x) env;; esac", "case x in x) env ;; esac",
           "case x in y) :;; x) set;; esac", "case x in a|x) env;; esac",
           "case x in (x) env;; esac", "case x in *) printenv;; esac",
           "case $1 in go)env;; esac", "if true; then case x in x) env;; esac; fi",
           "case x in x) true; env;; esac", "case x in x) :;& y) env;; esac")
    # 7. an env-file flag excuses only the file it hands over, and only to a runtime
    + many(BLOCK, "S7",
           "cat --env-file=x.env " + STORE, "cat --env-file x.env " + STORE,
           "cat --env-file=" + STORE, "cat --env-file " + STORE,
           "head --dotenv=" + STORE, "cat --envfile=x " + STORE,
           "node --env-file=x.env app.js " + STORE, "sudo cat --env-file=" + STORE,
           "grep . --env-file " + STORE)
    # 8. a bare file name of a credential file in the working folder
    + many(BLOCK, "S8",
           "cat app.env", "cat notes.txt", "cat plainstore", "head -n 5 notes.txt",
           "cat < plainstore", "true; grep . notes.txt", 'cat "my store.env"',
           "sort --files0-from=notes.txt", "python3 -c \"print(open('notes.txt').read())\"",
           "then cat plainstore", 'x="$(cat plainstore)"')
    # 8, a name that starts with a dash is still a file name
    + many(BLOCK, "S8 dash",
           "cat -- -dashed", "head -- -dashed", "grep . -- -dashed", "cat < -dashed",
           "cat <-dashed", "cat -- -dash*", "grep -f -dashed readme.md")
    # 9. eval parses its arguments a second time
    + many(BLOCK, "S9",
           "eval 'true; env'", 'eval "true; env"', "eval env", "eval true '&&' set",
           "eval 'true;' env", "command eval 'true; env'", "eval 'x=\"$(env)\"'",
           "eval 'then env'", "eval \"eval 'true; env'\"", "bash -c 'if true; then env; fi'",
           "sh -c '>f env'", "builtin eval 'true; env'", "trap_x=1 eval 'cat app.env'",
           "eval -- 'true; env'", 'eval "x=' + BS + '$(env)"',
           'bash -c "x=' + BS + '"' + BS + '$(env)' + BS + '""')
    # 9, every other way a shell, or env, reads a text as commands a second time
    + many(BLOCK, "S9 env -S",
           "env -S 'cat plainstore'", "env --split-string 'cat plainstore'",
           "env -iS 'cat plainstore'", "env -vS 'bash -c env'",
           "sudo env -S 'cat plainstore'", "env -S 'sh -c' env", "env -u A -S 'cat plainstore'")
    + many(BLOCK, "S9 trap",
           "trap 'env' EXIT", "trap -- 'cat plainstore' EXIT", "trap 'true; env' INT TERM")
    + many(BLOCK, "S9 here-string",
           "bash <<< 'env'", "sh <<<env", "bash -s <<< 'env'", "true; bash <<< 'then env'")
    + many(BLOCK, "S9 shell -c",
           "bash -cx env", "bash -c -x env", "bash -c -- env", "bash -c -- 'cat plainstore'",
           "bash -c -o errexit env", "bash -o errexit -c 'cat plainstore'")
    # 9, a word written with $'...' or $"..." is the word bash makes of it
    + many(BLOCK, "S9 quoted word",
           "eval $'env'", "bash -c $'env'", "$'env'", "eval $'" + BS + "x65nv'",
           "eval $'" + BS + "145nv'", "$'" + BS + "u0065nv'", "cat $'plainstore'",
           'eval $"env"', '$"env"', "e$'n'v", 'x="$(eval $\'env\')"',
           "bash -c $'true" + BS + "nenv'", "echo $'" + BS + "ud800'; env",
           "$'env" + BS + "0ignored'")
    # -- ordinary work stays permitted -----------------------------------------
    + many(PERMIT, "ok reparsed",
           "env -S 'echo ok'", "env -S 'ls' -la", "env -uS ls", "trap 'rm -f x' EXIT",
           "trap - EXIT", "trap -p", "trap '' INT", "bash <<< 'echo ok'", "wc -l <<< env",
           'grep env <<< "$x"', "bash script.sh <<< env", "bash script.sh -x",
           "echo $'hi" + BS + "n'", "printf $'a" + BS + "tb'",
           "grep $'" + BS + "t' readme.md", "bash -c $'echo ok'", "eval $'echo ok'",
           "echo $$'env'", "echo " + BS + "$'env'", 'echo "$\'env\'"', 'echo $"hi"',
           "echo $'" + BS + "ud800'", "echo $'" + BS + "U7fffffff'", "ls -- -*",
           "wc -l -- -dashed")
    + many(PERMIT, "ok",
           "if true; then ls; fi", "while read -r l; do echo \"$l\"; done < readme.md",
           "! grep -q x readme.md", "{ ls; pwd; } > out", "(cd /tmp && ls)",
           "x=\"$(date)\"", 'echo "$(git rev-parse --short HEAD)"', "echo '$(env)'",
           "echo \"" + BS + "$(env)\"", "echo \"use " + BS + "`env" + BS + "` here\"",
           "grep -n 'x=\"$(env)\"' readme.md", "ls # was $(env)",
           "git commit -m \"$(cat <<'EOF'\nfix: x=\"$(env)\" and `set` were permitted\nEOF\n)\"",
           "cat <<'EOF' > out\nrun $(env) later\nEOF",
           ">f ls", "2>/dev/null ls", "ls >f 2>&1", "set -e >/dev/null", "export A=1 >f",
           "$PYTHON script.py", "$SUDO ls", "env $FLAGS ls", "env -i HOME=/tmp ls",
           "env FOO=$x ls", "env -u $x ls", "set -- $x", "set -o $opt", "set -euo pipefail",
           "echo \"$HOME\"", "(true);ls", "x=$(pwd);ls", "((i++));ls",
           "case x in x) ls;; esac", "case $v in get) ls;; x) exit 1;; esac",
           "eval 'true; ls'", "eval \"$(ssh-agent -s)\"", "eval echo '$HOME'",
           "node --env-file=" + STORE + " app.js", "node --env-file " + STORE + " app.js",
           "if true; then node --env-file=" + STORE + " app.js; fi",
           "bun --env-file=" + STORE + " run dev", "npx tsx --env-file=" + STORE + " a.ts",
           "uv run --env-file " + STORE + " python app.py",
           "python3 deploy.py --env-file " + STORE, "./deploy.sh --env-file=" + STORE,
           "cat readme.md", "wc -l notes.txt", "ls plainstore", "stat app.env",
           "cp app.env backup.env", "git add readme.md", "echo plain words only",
           "cd elsewhere && ls", 'x="$(case a in a) ls;; esac)"', "x=$((1 + 2)); ls",
           'x="$(( (a+1)*2 ))"', 'x="$(wc -l < notes.txt)"')
)


def run(command: str, cwd: str = TMP, payload_cwd=None) -> int:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    if payload_cwd:
        payload["cwd"] = payload_cwd
    env = dict(os.environ, HOME=HOMEDIR, USERPROFILE=HOMEDIR)
    return subprocess.run([sys.executable, GATE], input=json.dumps(payload), text=True,
                          capture_output=True, env=env, cwd=cwd, timeout=60).returncode


fails = 0


def check(want, name, command, got):
    global fails
    if got != want:
        fails += 1
        print(f"FAIL {name}: want {want} got {got} for {command.replace(TMP, '<tmp>')!r}")


for want, name, command in CASES:
    check(want, name, command, run(command))

# the working folder is the one the payload names, wherever the hook itself runs
check(BLOCK, "S8 payload folder", "cat plainstore", run("cat plainstore", ELSEWHERE, TMP))
check(PERMIT, "ok payload folder", "cat readme.md", run("cat readme.md", ELSEWHERE, TMP))
check(BLOCK, "S8 payload folder pattern", "cat plain*", run("cat plain*", ELSEWHERE, TMP))
check(BLOCK, "S8 payload folder dash pattern", "cat -- -dash*",
      run("cat -- -dash*", ELSEWHERE, TMP))

# a hook whose own folder was deleted must still reach a verdict, never fall over
extra = 0
if os.name == "posix":
    for name, command, want in (
            ("S8 deleted hook folder", "cat plain*", BLOCK),
            ("S9 deleted hook folder", "ls *.md; env", BLOCK),
            ("ok deleted hook folder", "ls *.md", PERMIT)):
        gone = tempfile.mkdtemp(prefix="gone-", dir=TMP)
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": TMP}
        done = subprocess.run(
            [sys.executable, GATE], input=json.dumps(payload), text=True,
            capture_output=True, env=dict(os.environ, HOME=HOMEDIR, USERPROFILE=HOMEDIR),
            cwd=gone, preexec_fn=lambda folder=gone: os.rmdir(folder), timeout=60)
        extra += 1
        check(want, name, command, done.returncode)

# a hook that runs out of time does not refuse, so the new reading must stay cheap
for name, command, want in (
        ("S2 deep nesting", "x=" + '"$(' * 400 + "env" + ')"' * 400, BLOCK),
        ("S2 nesting past the cap", "x=" + '"$(' * 400 + "ls" + ')"' * 400, BLOCK),
        ("ok many substitutions", "echo " + '"$(date)" ' * 3000, PERMIT),
        ("ok many lines", "if true; then echo \"$(date)\"; fi\n" * 2000, PERMIT),
        ("ok many open brackets", "echo '" + "x' ; ( " * 2000 + "ls", PERMIT),
        ("S5 many subshells", "(true);" * 3000 + "env", BLOCK),
        ("ok many unclosed heredocs", "cat <<A\n" * 6000, PERMIT)):
    started = time.time()
    got = run(command)
    took = time.time() - started
    extra += 1
    if got != want or took > 15:
        fails += 1
        print(f"FAIL {name}: want {want} got {got} after {took:.1f}s")

total = len(CASES) + 4 + extra
print(f"{total - fails}/{total} passed")
sys.exit(1 if fails else 0)
