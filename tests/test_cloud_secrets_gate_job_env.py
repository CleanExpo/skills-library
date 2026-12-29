#!/usr/bin/env python3
"""Commands that print another job's or process's environment (28/12/2026).

`env` and `printenv` were refused, but `launchctl print` lists a job's whole environment and
`ps eww` lists a process's, and both were permitted. That is how a live key reached a session
record. Every case goes through the real hook as a JSON payload. Nothing is executed.
"""
import json, os, subprocess, sys, tempfile

GATE = os.environ.get("GATE_PATH") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "hooks", "PreToolUse", "cloud_secrets_gate.py")
_HOME = tempfile.TemporaryDirectory(prefix="gate-jobenv-")    # removed when the suite exits
HOMEDIR = _HOME.name
BLOCK, PERMIT = 2, 0
JOB = "gui/501/com.example.job"
SAFE = "grep -E '^[[:space:]](state|runs|pid|last exit code|path) = '"
NAMED = "EXAMPLE_" + "SECRET"

CASES = [(BLOCK, c) for c in (
    f"launchctl print {JOB}", "launchctl print gui/501", f"/bin/launchctl print {JOB}",
    f"sudo launchctl print {JOB}", f"cd /tmp && launchctl print {JOB}", f"x=$(launchctl print {JOB})",
    f"launchctl print {JOB} 2>&1 | grep -Ei 'state|runs|=>' | head -40",   # the 28/12 command's shape
    f"launchctl print {JOB} | cat", f"launchctl print {JOB} > out.txt",
    f"launchctl print {JOB} | {SAFE} ; launchctl print {JOB}", f"launchctl print {JOB} | tee f | {SAFE}",
    f"launchctl print {JOB} | {SAFE} other.txt", f"launchctl print {JOB}; true | {SAFE}",
    f"launchctl print $(env) | {SAFE}",
    f"launchctl getenv {NAMED}", f"echo $(launchctl getenv {NAMED})", 'launchctl getenv "$name"', "launchctl export",
    "launchctl getenv", "launchctl getenv 2>&1 | cat",
    "launchctl dumpstate", "launchctl procinfo 12",
    "ps e", "ps eww", "ps eww -p 1", "ps auxe", "ps auxwwE", "ps -E", "ps -axE", "ps -p 1 -E", "ps -wwE -p 1",
    "sudo ps eww", "if true; then ps eww; fi", "/bin/ps -Eww",
)] + [(PERMIT, c) for c in (
    f"launchctl print {JOB} | {SAFE}", f"/bin/launchctl print {JOB} 2>/dev/null | {SAFE}",
    f"launchctl print {JOB} 2>&1 | {SAFE}",
    "launchctl print-disabled gui/501", "launchctl list", "launchctl list | grep example", "launchctl getenv PATH",
    f"launchctl kickstart -k {JOB}", f"launchctl bootout {JOB}", "launchctl version",
    "ps", "ps aux", "ps -ef", "ps -axo pid,etime,comm", "ps -o pid,etime -p 1", "ps -p 1 -o state=",
    "ps -oEtime", "ps -A", "ps -u example", "ps -U Example", "echo 'launchctl print is refused'", "git commit -m 'refuse ps eww'",
)]


def judge(command):
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "cwd": HOMEDIR}
    env = dict(os.environ, HOME=HOMEDIR, USERPROFILE=HOMEDIR, CONTROL_BLOCK_LOG=os.path.join(HOMEDIR, "blocks.jsonl"))
    return subprocess.run([sys.executable, "-B", GATE], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=60)


def main():
    bad = 0
    for want, command in CASES:
        r = judge(command)
        if r.returncode != want:
            bad += 1
            print(f"FAIL want={want} got={r.returncode}: {command}")
    # the refusal has to hand over the form that works
    if SAFE not in judge(f"launchctl print {JOB}").stderr:
        bad += 1
        print("FAIL the launchctl refusal does not give the permitted form")
    print(f"{len(CASES) + 1 - bad} passed, {bad} failed")
    return 1 if bad else 0


def test_job_environment_commands():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
