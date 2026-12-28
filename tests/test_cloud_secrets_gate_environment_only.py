#!/usr/bin/env python3
"""The gate's --environment-only option (UNI-3678).

With exactly that one argument the gate judges a Bash command by one set of rules: does it print
an environment, a secret-shaped variable or a job's variables. Any other argument, or none, is
the full gate, so a misspelt option can never switch protection off. Read and MCP calls are
always judged in full.

Every case goes through the real hook as a process. Nothing is executed. The one secret-shaped
value is generated when the suite runs. GATE_PATH judges another copy of the gate.
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks", "lib"))
from hook_entry import home_env  # noqa: E402

GATE = os.environ.get("GATE_PATH") or os.path.join(
    os.path.dirname(HERE), "hooks", "PreToolUse", "cloud_secrets_gate.py")
TMP = tempfile.mkdtemp(prefix="gate-envonly-")
HOMEDIR = os.path.join(TMP, "home")
os.makedirs(HOMEDIR)
KEYFILE = os.path.join(TMP, "app.env")
with open(KEYFILE, "w", encoding="utf-8") as fh:
    fh.write("API_" + f"TOKEN={secrets.token_hex(24)}\n")
MANY = os.path.join(TMP, "many")
os.makedirs(MANY)
for n in range(300):                                   # more files than one check reads
    open(os.path.join(MANY, f"{n}.txt"), "w").close()

BLOCK, PERMIT = 2, 0
ONLY = ["--environment-only"]
JOB = "gui/501/com.example.job"
STATUS = "grep -E '^[[:space:]](state|runs|pid|last exit code|path) = '"
NAMED = "EXAMPLE_" + "SECRET"

# Refused with the option and without it.
PRINTS_AN_ENVIRONMENT = (
    f"launchctl print {JOB} 2>&1 | grep -Ei 'state|runs|=>' | head -40",   # the 28/12 command's shape
    f"launchctl print {JOB}", f"launchctl getenv {NAMED}", "launchctl export", "launchctl dumpstate",
    "env", "env | sort", "env | grep -i node", "printenv", f"printenv {NAMED}", "export -p", "declare -p", "set",
    f'echo "${NAMED}"', f'printf "%s" "${{{NAMED}}}"', "ps eww", "ps -axE", "cat /proc/1/environ",
    "python3 -c 'import os; print(os.environ)'", "node -e 'console.log(process.env)'",
    "python3 - <<'EOF'\nimport os\nprint(dict(os.environ))\nEOF",
    "bash -c env", "sudo env", "cd /tmp && env", "x=$(env)", "if true; then env; fi", "eval env", "bash <<< env",
)
# Refused by the full gate, left alone with the option: not an environment.
OTHER_RULES = (
    f"cat '{KEYFILE}'", f"grep TOKEN '{KEYFILE}'", f"while read l; do echo x; done < '{KEYFILE}'",
    f"cat '{MANY}'/*.txt", "docker info", "doctl apps list-everything", "vercel env pull", "bash -c 'docker info'",
)
# Never refused, and among them every form the option's refusal text offers instead.
ORDINARY = (
    "ls", "git status", "export FOO=bar", "env FOO=bar true",
    f'echo "${{{NAMED}:+set}}"', 'echo "$NODE_ENV"', "NODE_ENV=test npm test",
    f"launchctl print {JOB} | {STATUS}",
    "python3 -c 'import os, subprocess; os.environ[\"NO_COLOR\"] = \"1\"; subprocess.run([\"true\"])'",
)
# Anything but the exact option is the full gate.
NOT_THE_OPTION = (
    [], [""], ["--environment_only"], ["--environment-onl"], ["--environment-only "], ["--Environment-Only"],
    ["--environment-only=1"], ["--environment-only=true"], ["environment-only"], ["-environment-only"],
    ["--env-only"], ["--environment-only", "--environment-only"], ["--environment-only", "x"], ["x", "--environment-only"],
)


def judge(args, tool, tool_input):
    return subprocess.run(
        [sys.executable, "-B", GATE, *args], capture_output=True, text=True, env=home_env(HOMEDIR), cwd=TMP,
        input=json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": TMP}), timeout=60)


def main():
    cases = []
    for command in PRINTS_AN_ENVIRONMENT:
        cases += [(BLOCK, ONLY, "Bash", {"command": command}), (BLOCK, [], "Bash", {"command": command})]
    for command in OTHER_RULES:
        cases += [(PERMIT, ONLY, "Bash", {"command": command}), (BLOCK, [], "Bash", {"command": command})]
    for command in ORDINARY:
        cases += [(PERMIT, ONLY, "Bash", {"command": command}), (PERMIT, [], "Bash", {"command": command})]
    for args in NOT_THE_OPTION:
        cases += [(BLOCK, args, "Bash", {"command": OTHER_RULES[0]}), (BLOCK, args, "Bash", {"command": "docker info"}),
                  (BLOCK, args, "Bash", {"command": PRINTS_AN_ENVIRONMENT[0]})]
    for args in (ONLY, []):
        cases += [(BLOCK, args, "Read", {"file_path": KEYFILE}), (BLOCK, args, "mcp__railway__list_variables", {})]
    failed = 0
    try:
        for want, args, tool, tool_input in cases:
            done = judge(args, tool, tool_input)
            # a gate that crashed also exits 2, so a refusal must be one the rules made
            ok = done.returncode == want and (want == PERMIT or "Cloud secrets gate BLOCKED: " in done.stderr)
            failed += not ok
            if not ok:
                print(f"FAIL want {want} got {done.returncode}: {args} {tool} {str(tool_input)[:90]!r}")
        only, full = (judge(a, "Bash", {"command": "env"}).stderr for a in (ONLY, []))
        for ok, what in (("${NAME:+set}" in only, "the option's refusal says what to do instead"),
                         ("set and not empty" in only, "the option's refusal says an empty variable reads as unset"),
                         ("do not retry" not in only, "the option's refusal does not forbid the forms it offers"),
                         ("${NAME:+set}" not in full and "do not retry" in full, "the full gate's text is unchanged")):
            failed += not ok
            if not ok:
                print("FAIL", what)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"{len(cases) + 4 - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
