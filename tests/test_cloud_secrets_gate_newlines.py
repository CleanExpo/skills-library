#!/usr/bin/env python3
"""A line break ends a command, as in bash.

shlex reads `\\n` as plain whitespace, so the gate judged everything after line 1 as
ARGUMENTS of line 1: `ls` followed by `cat <store>` passed, and so did `echo hi`
followed by `env`. The same cause refused `export PATH=...` followed by `mkdir -p`.

Every case goes through the real hook with a JSON payload. Nothing is executed.
"""
import json, os, secrets, subprocess, sys, tempfile, time

GATE = os.environ.get("GATE_PATH") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "hooks", "PreToolUse", "cloud_secrets_gate.py")
TMP = tempfile.mkdtemp(prefix="gate-newlines-")
HOMEDIR = os.path.join(TMP, "home")  # the audit log goes here, not the real one
os.makedirs(HOMEDIR)
STORE = os.path.join(TMP, "notes.txt")
with open(STORE, "w") as fh:  # made at run time, never printed
    fh.write("API_" + "TOKEN=" + secrets.token_urlsafe(24) + "\n")

BLOCK, PERMIT = 2, 0
TOKEN_CMD = "gh " + "auth " + "token"
BS = "\\"

CASES = [
    # -- a later line runs, so it is judged ------------------------------------
    (BLOCK, "env on line 2", "echo hi\nenv"),
    (BLOCK, "printenv on line 2", "echo hi\nprintenv"),
    (BLOCK, "after ls", "ls\nprintenv"),
    (BLOCK, "after mkdir", "mkdir -p d\nenv"),
    (BLOCK, "after cd", "cd /tmp\nenv"),
    (BLOCK, "after git", "git status\nenv"),
    (BLOCK, "bare set", "echo a\nset"),
    (BLOCK, "bare export", "echo a\nexport"),
    (BLOCK, "export -p", "true\nexport -p"),
    (BLOCK, "bare export then an assignment line", "export\nA=1"),
    (BLOCK, "nested shell", "echo a\nbash -c env"),
    (BLOCK, "two lines inside bash -c", "bash -c 'true\nenv'"),
    (BLOCK, "vendor token after echo", "echo hi\n" + TOKEN_CMD),
    (BLOCK, "vendor token after ls", "ls\n" + TOKEN_CMD),
    (BLOCK, "store after ls", "ls\ncat " + STORE),
    (BLOCK, "store after wc", "wc -l x\ncat " + STORE),
    (BLOCK, "three lines down", "ls\nmkdir -p d\ntrue\ncat " + STORE),
    (BLOCK, "after a comment line", "# note\nenv"),
    (BLOCK, "after a comment with an apostrophe", "echo a # don't\nenv"),
    (BLOCK, "code before a comment with an apostrophe", "true; env # don't"),
    (BLOCK, "after a heredoc", "cat <<'EOF'\nhello\nEOF\nenv"),
    (BLOCK, "after a heredoc with an apostrophe", "cat <<'EOF'\nit's\nEOF\nenv"),
    (BLOCK, "after a tab-stripped heredoc", "cat <<-EOF\n\tit's\n\tEOF\nenv"),
    (BLOCK, "after two heredocs", "cat <<A <<B\ndon't\nA\nwon't\nB\nenv"),
    (BLOCK, "inside a heredoc fed to a shell", "bash <<'EOF'\nenv\nEOF"),
    (BLOCK, "after a here-string", "cat <<<'x'\nenv"),
    (BLOCK, "a heredoc that never closes", "cat <<EOF\nenv"),
    (BLOCK, "a heredoc opener with no word", "cat <<\nenv"),
    (BLOCK, "after a pipe that continues", "echo a |\nhead\nenv"),
    (BLOCK, "after a subshell", "(\ntrue\n)\nenv"),
    (BLOCK, "after a substitution", "x=$(date)\nenv"),
    (BLOCK, "after a quoted substitution", "echo \"$(date)\"\nenv"),
    (BLOCK, "after a substitution holding quotes", "echo \"$(echo '\"')\"\nenv"),
    (BLOCK, "after a heredoc inside a substitution",
     "git commit -m \"$(cat <<'EOF'\nsay \"hi\nEOF\n)\"\nenv"),
    (BLOCK, "after arithmetic shift", "echo $((1<<2))\nenv"),
    (BLOCK, "after ANSI-C quoting", "echo $'it" + BS + "'s'\nenv"),
    (BLOCK, "after a quote that never closes", "echo \"a\nenv"),
    (BLOCK, "carriage returns", "echo a\r\nprintenv"),
    (BLOCK, "escaped backslash does not join lines", "ls " + BS + BS + "\ncat " + STORE),
    # -- joined lines are still one command, and refused ones stay refused -----
    (BLOCK, "continuation before the store", "cat " + BS + "\n" + STORE),
    (BLOCK, "continuation inside a vendor command", "gh auth " + BS + "\ntoken"),
    (BLOCK, "continuation inside a word", "en" + BS + "\nv"),
    (BLOCK, "continuation before a flag", "env " + BS + "\n-0"),
    (BLOCK, "continuation after printenv", "printenv " + BS + "\n"),
    (BLOCK, "substitution split over lines", "cat $(\nls) " + STORE),
    (BLOCK, "quoted substitution split over lines", "cat \"$(\nls)\" " + STORE),
    (BLOCK, "store piped across a break", "cat " + STORE + " |\nhead"),
    (BLOCK, "redirect waiting for its file", "cat <\n" + STORE),
    # -- a refusal the one-piece reading made by accident, kept on purpose -------
    (BLOCK, "a quoted line break as an argument", "xargs -d '\n' printenv"),
    (BLOCK, "bare export before a comment", "export # list\nls -p"),
    (BLOCK, "env before a comment", "ls\nenv # all"),
    (BLOCK, "set before a comment", "set # all"),
    (BLOCK, "store printed on a line apart from --env-file",
     "mkdir -p d\ncat " + STORE + "\nnode --env-file=" + STORE + " app.js"),
    (BLOCK, "--env-file belongs to another command",
     "node --env-file x.env app.js; cat " + STORE),
    (BLOCK, "--env-file with nothing after it", "cat " + STORE + " --env-file"),
    (BLOCK, "a quoted --env-file word", "cat \"--env-file\" " + STORE),
    # -- ordinary multi-line work is permitted ----------------------------------
    (PERMIT, "--env-file hands the store to a program",
     "node --env-file=" + STORE + " app.js"),
    (PERMIT, "--env-file across a continuation",
     "node --env-file " + BS + "\n" + STORE + " app.js"),
    (PERMIT, "--env-file after setup lines",
     "cd /tmp\nmkdir -p d\nnode --env-file=" + STORE + " app.js"),
    (PERMIT, "set options with a comment", "set -e # strict\nls -p"),
    (PERMIT, "export then mkdir -p", 'export PATH="/opt/x/bin:$PATH"\nmkdir -p /tmp/d'),
    (PERMIT, "export with braces", 'export PATH="${HOME}/bin:$PATH"\ncd /tmp\nmkdir -p d'),
    (PERMIT, "export then ls -p", "export FOO=1\nls -p"),
    (PERMIT, "export then cp -p", "export A=1\ncp -p a b"),
    (PERMIT, "export then a substitution", 'export PATH="/x:$PATH"\nmkdir -p d\nH=$(date)'),
    (PERMIT, "export then a heredoc", "export A=1\nmkdir -p d\ncat <<'EOF'\nhi\nEOF"),
    (PERMIT, "export with a comment apostrophe", "export A=1 # don't\nmkdir -p d"),
    (PERMIT, "set options then echo", "set -euo pipefail\necho done"),
    (PERMIT, "continued export", "export A=1 " + BS + "\n B=2\nls -p"),
    (PERMIT, "continuation is one command", "echo a " + BS + "\nenv"),
    (PERMIT, "quoted lines are text", "echo 'x\nprintenv\ny'"),
    (PERMIT, "quoted commit message", 'git commit -m "fix\n\nset\n"'),
    (PERMIT, "message from a heredoc substitution",
     "git commit -m \"$(cat <<'EOF'\nfix: a \"quoted\" word\n\nset\nEOF\n)\""),
    (PERMIT, "store only measured", "ls\nwc -l " + STORE),
]


def run(command: str) -> int:
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    env = dict(os.environ, HOME=HOMEDIR, USERPROFILE=HOMEDIR)
    return subprocess.run([sys.executable, GATE], input=payload, text=True,
                          capture_output=True, env=env, timeout=60).returncode


fails = 0
for want, name, command in CASES:
    got = run(command)
    if got != want:
        fails += 1
        shown = command.replace(TMP, "<tmp>")
        print(f"FAIL {name}: want {want} got {got} for {shown!r}")
# A hook that runs out of time does not refuse, so many lines must stay cheap. Reading
# these once took time that grew with the square of the line count.
started = time.time()
got = run('echo "$(\n' + "\n" * 40000 + ')"\nenv')
took = time.time() - started
if got != BLOCK or took > 15:
    fails += 1
    print(f"FAIL many lines in a quoted substitution: exit {got} after {took:.1f}s")
total = len(CASES) + 1
print(f"{total - fails}/{total} passed")
sys.exit(1 if fails else 0)
