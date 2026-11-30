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
with open(os.path.join(TMP, "app.env"), "w") as fh:  # named bare: the gate runs in TMP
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
    # an end word may be any word, so quote marks in such a body hide nothing
    (BLOCK, "between heredocs ended by a number", "cat <<1\n'\n1\nenv\ncat <<1\n'\n1"),
    (BLOCK, "between heredocs ended by a symbol", "cat <<@\n'\n@\nenv\ncat <<@\n'\n@"),
    (BLOCK, "between heredocs ended by a variable name",
     "cat <<$X\n'\n$X\nenv\ncat <<$X\n'\n$X"),
    # where bash pairs quotes in a way the reader does not follow, every line is judged
    (BLOCK, "after a quote in a pattern inside quotes",
     "echo \"${x#'\"'}\"\nenv\necho \"${x#'\"'}\""),
    (BLOCK, "after a quote past a nested expansion inside quotes",
     "echo \"${x:-${y:-1}'\"'}\"\nenv\necho \"${x:-${y:-1}'\"'}\""),
    (BLOCK, "after a quote in backticks inside quotes",
     "echo \"`echo '\"'`\"\nenv\necho \"`echo '\"'`\""),
    (BLOCK, "after case inside a quoted substitution",
     "echo \"$(case x in x) echo '\"';; esac)\"\nenv\n"
     "echo \"$(case x in x) echo '\"';; esac)\""),
    (BLOCK, "after a heredoc body line that joins the next",
     "cat <<E\nx " + BS + "\nE\n'\nE\nenv\ncat <<E\nx " + BS + "\nE\n'\nE"),
    # a cut must never turn a word that is not a command into the command of its line
    (BLOCK, "a case arm that looks like a listing", "case ls in\nls) cat " + STORE + " ;;\nesac"),
    (BLOCK, "a case arm after an assignment",
     'mode=git\ncase "$mode" in\n  git) cat ' + STORE + " ;;\nesac"),
    (BLOCK, "a case arm before a vendor token", "case echo in\necho) " + TOKEN_CMD + " ;;\nesac"),
    # nothing hides a later line, whatever surrounds it
    (BLOCK, "after a hash that follows a substitution", "echo $(true)#'\n'\nenv\n# '"),
    (BLOCK, "after a hash inside an expansion", "echo ${x/ #/y} 'a\n'\nenv\n# '"),
    (BLOCK, "after a shift taken for a heredoc", ": $((1<<2))\necho 'a\n'; env\n# it's"),
    (BLOCK, "after an end word in ANSI-C quotes", ": <<$'Q'\nQ\necho 'a\n'; env\n# it's"),
    (BLOCK, "after a heredoc closed by its bracket",
     "x=\"$(cat <<Q\nhi\nQ)\"\necho 'a\n'; env\n# it's"),
    (BLOCK, "after a continuation inside a quote opener",
     "echo $" + BS + "\n'" + BS + "''\necho 'a\n'; env\necho ''"),
    (BLOCK, "after a continuation inside a heredoc opener", "cat <" + BS + "\n<E\n'\nE\nenv\n: '"),
    (BLOCK, "a message heredoc that bash ends early",
     "git commit -m \"$(cat <<'EOF'\nEOF)\"; env; echo \"\nEOF\n)\""),
    (BLOCK, "a message heredoc whose early end is followed by its bracket",
     "git commit -m \"$(cat <<'EOF'\nsay \"\nEOF)\"; env; echo '\"'\n)\""),
    (PERMIT, "a comment with an apostrophe and a semicolon",
     "ls\nls # don't; env\nmkdir -p d"),
    # shlex reads `);` as one word, so a later line must not rely on it to find the break
    (BLOCK, "after a substitution closed against a semicolon", "ls\ny=$(pwd); env"),
    (BLOCK, "after a subshell closed against a semicolon", "ls\n(true);env"),
    (PERMIT, "a comment naming the store after a listing",
     "ls\n# next reads " + STORE + " at boot\nnpm run build"),
    (PERMIT, "a comment naming a vendor command",
     "echo start\n# check " + "vercel " + "env pull later\nnpm test"),
    (PERMIT, "comments with apostrophes", "ls\n# don't\n# can't\nmkdir -p d"),
    (BLOCK, "env above a comment", "env\n# the rest"),
    (PERMIT, "a continued env wrapper after a substitution",
     "x=$(date)\nenv -i " + BS + "\n  PATH=/bin " + BS + "\n  ls"),
    (BLOCK, "a continued line that names no command", "x=$(date)\nenv -i " + BS + "\n  PATH=/bin"),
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
    # -- whatever the one-piece reading made of a continued line, it still reads --
    # shlex splits at a continuation followed by a blank; these were refused that way
    (BLOCK, "a negated command on a continued line", "true; ! " + BS + "\n  env"),
    (BLOCK, "eval on a continued line", "eval " + BS + "\n  env"),
    (BLOCK, "an if condition on a continued line", "if " + BS + "\n  env; then :; fi"),
    (BLOCK, "an empty argument on a continued line",
     "env " + BS + "\n  ${unset_name}"),
    # a backslash read as a path separator, as a Windows path, still names the file
    (BLOCK, "a file name before a final continuation", "cat app.env" + BS + "\n"),
    (BLOCK, "a file name before a continuation", "cat app.env" + BS + "\n -n"),
    (BLOCK, "a file name before a continuation, on line 2", "true\ncat app.env" + BS + "\n"),
    # a continuation holds no command: it changes nothing about what follows it
    (BLOCK, "a redirect still waiting after a continuation",
     "cat < " + BS + "\n\n" + STORE),
    (BLOCK, "after a comment on a continued line",
     "ls " + BS + "\n# it's\nenv\n# it's"),
    # zsh reads <-> as a number pattern, so a hash after it is part of the word
    (BLOCK, "after a hash that follows a number pattern", "x=<->#'\n'\nenv\n#'"),
    (PERMIT, "a comment ending in an angle bracket",
     "ls # see <dir>\necho 'steps:\nset\ndone'"),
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
                          capture_output=True, env=env, cwd=TMP, timeout=60).returncode


fails = 0
for want, name, command in CASES:
    got = run(command)
    if got != want:
        fails += 1
        shown = command.replace(TMP, "<tmp>")
        print(f"FAIL {name}: want {want} got {got} for {shown!r}")
# -- the check itself must finish -----------------------------------------------
# A hook that runs out of time does not refuse. Splitting by line twice made a long
# command slow enough for that, so there are two controls: the text the rules read grows
# only in step with the command, and the gate refuses by itself at its own time limit.
extra = []

# A hook that runs out of time does not refuse, so many lines must stay cheap. Reading
# these once took time that grew with the square of the line count.
started = time.time()
got = run('echo "$(\n' + "\n" * 40000 + ')"\nenv')
took = time.time() - started
extra.append((got == BLOCK and took <= 15,
              f"many lines in a quoted substitution: exit {got} after {took:.1f}s"))


def drive(body: str, payload: dict) -> subprocess.CompletedProcess:
    """Load the real gate as a module in a child process and run `body` against it."""
    code = ("import importlib.util, re, sys, time, types\n"
            "spec = importlib.util.spec_from_file_location('gate', sys.argv[1])\n"
            "gate = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(gate)\n" + body)
    env = dict(os.environ, HOME=HOMEDIR, USERPROFILE=HOMEDIR)
    return subprocess.run([sys.executable, "-c", code, GATE], input=json.dumps(payload),
                          text=True, capture_output=True, env=env, timeout=120)


# Count the characters handed to the regular expressions, per character of command. A
# rule that rereads the whole command for every line makes that number grow with the
# line count. Nothing here depends on how fast the machine is.
COUNT_WORK = r'''
read = [0]
NAMES = ("search", "match", "fullmatch", "findall", "finditer", "split", "sub")

def counting(fn, name, skip):
    def call(*args, **kw):
        at = skip + (1 if name == "sub" else 0)
        # a call given a start position reads from there, not the whole text
        if name == "sub" or len(args) == at + 1:
            read[0] += len(args[at])
        return fn(*args, **kw)
    return call

class Counted:
    def __init__(self, pattern):
        self.pattern = pattern
    def __getattr__(self, name):
        real = getattr(self.pattern, name)
        return counting(real, name, 0) if name in NAMES else real

for key, value in list(vars(gate).items()):
    if isinstance(value, re.Pattern):
        setattr(gate, key, Counted(value))
    elif isinstance(value, tuple) and value and all(isinstance(v, re.Pattern) for v in value):
        setattr(gate, key, tuple(Counted(v) for v in value))
gate.re = types.SimpleNamespace(**{k: getattr(re, k) for k in dir(re) if not k.startswith("__")})
for name in NAMES:
    setattr(gate.re, name, counting(getattr(re, name), name, 1))

SHAPES = {
    "plain lines": lambda n: "echo hello\n" * n,
    "interpreter lines after a heredoc":
        lambda n: "cat <<'EOF'\nx\nEOF\n" + "python3 -\n" * n,
    "env-file lines": lambda n: "node --env-file=x.env app.js\n" * n,
    "commented lines": lambda n: "echo a # b\n" * n,
    "comment-only lines": lambda n: "ls\n" + "# b\n" * n,
    "lines after a construct": lambda n: "x=$(date)\n" + "echo hello\n" * n,
    "a long quoted substitution": lambda n: 'echo "$(\n' + "true\n" * n + ')"',
    "lines with backslashes": lambda n: "ls a" + chr(92) + "b\n" * n,
}
bad = []
for name, shape in SHAPES.items():
    per = []
    for n in (100, 400):
        command = shape(n)
        read[0] = 0
        gate.bash_reason(command)
        per.append(read[0] / len(command))
    if not 0 < per[1] <= 2 * per[0]:
        bad.append(f"{name}: {per[0]:.0f} then {per[1]:.0f} characters read per character")
print("; ".join(bad))
sys.exit(1 if bad else 0)
'''
done = drive(COUNT_WORK, {})
extra.append((done.returncode == 0, "work grows faster than the command: "
              + (done.stdout + done.stderr).strip()[-600:]))

# The gate's own limit: a check that is still running refuses, on every branch.
SLOW = r'''
gate.CHECK_SECONDS = 0.5
gate.bash_reason = lambda command: time.sleep(8)
gate._expand = lambda *args: time.sleep(8) or []
sys.exit(gate.main())
'''
for tool, tool_input in (("Bash", {"command": "ls"}), ("Read", {"file_path": "/tmp/x"})):
    started = time.time()
    done = drive(SLOW, {"tool_name": tool, "tool_input": tool_input})
    took = time.time() - started
    extra.append((done.returncode == BLOCK and took < 6 and "took more than" in done.stderr,
                  f"a slow {tool} check: exit {done.returncode} after {took:.1f}s"))

# A permit is granted only by a check that finished inside the limit, whatever the timer
# has managed to do by then, and recording a late refusal cannot delay it. The last two
# stall the record, so only the exit code and the time taken can show the refusal.
LATE = '''
gate.CHECK_SECONDS = 0.1
gate._decide = lambda: time.sleep(0.4) or 0
'''
STALL = "gate.audit = lambda record: time.sleep(30)\n"
NO_TIMER_TURN = "gate._out_of_time = lambda: None\n"
for name, body in (
        ("finished late while the timer was still writing",
         LATE + "gate.audit = lambda record: time.sleep(0.8)\n"),
        ("finished late before the timer had its turn", LATE + NO_TIMER_TURN),
        ("still running, and recording the refusal stalls",
         LATE + STALL + "gate._decide = lambda: time.sleep(30) or 0\n"),
        ("finished late, and recording the refusal stalls",
         LATE + STALL + NO_TIMER_TURN)):
    started = time.time()
    done = drive(body + "sys.exit(gate.main())", {})
    took = time.time() - started
    extra.append((done.returncode == BLOCK and took < 6 and "BLOCKED" in done.stderr,
                  f"{name}: exit {done.returncode} after {took:.1f}s"))

# ...and a check that finished in time leaves no limit running behind it.
QUICK = r'''
gate.CHECK_SECONDS = 0.5
code = gate.main()
time.sleep(1.5)
sys.exit(code)
'''
done = drive(QUICK, {"tool_name": "Bash", "tool_input": {"command": "ls"}})
extra.append((done.returncode == PERMIT, f"a quick check: exit {done.returncode}"))

done = drive("sys.exit(0 if 0 < gate.CHECK_SECONDS <= 30 else 1)", {})
extra.append((done.returncode == 0, "the gate's limit must be set, and at most 30 seconds"))

for passed, name in extra:
    if not passed:
        fails += 1
        print(f"FAIL {name}")
total = len(CASES) + len(extra)
print(f"{total - fails}/{total} passed")
sys.exit(1 if fails else 0)
