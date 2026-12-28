#!/usr/bin/env python3
"""Two routine commands the secrets gate refused although they print no credential (UNI-3584).

1. ls, wc, stat and the other NON_EMITTING programs over a glob of more than 256 files. The gate
   expanded every word before it asked whether the program prints anything, so the file-count cap
   refused a command that cannot emit a file. The cap stays for every program that can print.
2. python3 -c code that only writes a file whose text contains `os.environ`. The environment rule
   matched the words in the code. It now permits only code made entirely of an allow-listed shape
   (open/Path, a write call, string constants); every other shape keeps the old verdict.

Every case goes through the real hook as a process with a JSON payload and checks BOTH the exit
code and, for a refusal, the reason text, so an unrelated refusal cannot pass for the control.
Nothing is executed. The files hold no real credential: the live-looking value is made at run time.
"""
import json
import os
import secrets
import shlex
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks", "lib"))
from hook_entry import home_env  # noqa: E402

GATE = os.environ.get("GATE_PATH") or os.path.join(
    os.path.dirname(HERE), "hooks", "PreToolUse", "cloud_secrets_gate.py")
TMP = tempfile.mkdtemp(prefix="gate-falsepos-")
HOMEDIR = os.path.join(TMP, "home")
ELSEWHERE = os.path.join(TMP, "elsewhere")
for d in (HOMEDIR, ELSEWHERE):
    os.makedirs(d)


def folder_of(name, count):
    path = os.path.join(TMP, name)
    os.makedirs(path)
    for n in range(count):
        with open(os.path.join(path, f"g{n:03d}.txt"), "w") as fh:
            fh.write("PORT=3000\n")
    return path


BIG = folder_of("big", 300)
EDGE_OK = folder_of("edge256", 256)
EDGE_OVER = folder_of("edge257", 257)
SMALL = folder_of("small", 100)
CRED = os.path.join(TMP, "app.env")
with open(CRED, "w") as fh:  # made at run time, never printed
    fh.write("API_" + "TOKEN=" + secrets.token_urlsafe(24) + "\n")

BLOCK, PERMIT = 2, 0
q = shlex.quote   # every path in a command is quoted: the review folder's name holds spaces
CAP = "glob matches"          # the cap's own words
ENVWORDS = "whole process environment"


def run(command, cwd=ELSEWHERE, payload_cwd=None):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": payload_cwd or cwd}
    done = subprocess.run([sys.executable, GATE], input=json.dumps(payload), text=True,
                          capture_output=True, env=dict(os.environ, **home_env(HOMEDIR)),
                          cwd=cwd, timeout=60)
    return done.returncode, done.stderr + done.stdout


# (want exit, reason fragment for a refusal, label, command, payload cwd)
CASES = [
    # --- 1. the cap, non-emitting programs: permitted ------------------------------------
    (PERMIT, "", "ls over 300 files", f"ls {q(BIG)}/*.txt", None),
    (PERMIT, "", "ls -l over 300 files", f"ls -l {q(BIG)}/*.txt", None),
    (PERMIT, "", "wc -l over 300 files", f"wc -l {q(BIG)}/*.txt", None),
    (PERMIT, "", "stat over 300 files", f"stat {q(BIG)}/*.txt", None),
    (PERMIT, "", "shasum over 300 files", f"shasum {q(BIG)}/*.txt", None),
    (PERMIT, "", "ls a bare glob in the working folder", "ls *.txt", BIG),
    (PERMIT, "", "wc -l a bare glob in the working folder", "wc -l *.txt", BIG),
    (PERMIT, "", "ls piped to wc", f"ls {q(BIG)}/*.txt | wc -l", None),
    # exactly at the cap, and one past it, for a program that does not print
    (PERMIT, "", "ls at 256 files", f"ls {q(EDGE_OK)}/*.txt", None),
    (PERMIT, "", "ls at 257 files", f"ls {q(EDGE_OVER)}/*.txt", None),
    # --- 1. the cap, programs that print: still refused, by the cap --------------------------
    (BLOCK, CAP, "cat over 300 files", f"cat {q(BIG)}/*.txt", None),
    (BLOCK, CAP, "cat a bare glob over 300 files", "cat *.txt", BIG),
    (BLOCK, CAP, "head over 300 files", f"head -n1 {q(BIG)}/*.txt", None),
    (PERMIT, "", "cat under the cap, harmless", f"cat {q(SMALL)}/*.txt", None),
    (BLOCK, CAP, "cat at 257 files", f"cat {q(EDGE_OVER)}/*.txt", None),
    # diff and cmp print against /dev/null, so they are not relieved of the cap
    (BLOCK, CAP, "diff /dev/null over 300 files", f"diff /dev/null {q(BIG)}/*.txt", None),
    (BLOCK, CAP, "cmp /dev/null over 300 files", f"cmp /dev/null {q(BIG)}/*.txt", None),
    # a relieved program does not relieve its neighbour in the same command
    (BLOCK, "app.env", "ls the big glob, then cat a credential file",
     f"ls {q(BIG)}/*.txt; cat {q(CRED)}", None),
    (BLOCK, CAP, "ls the big glob, then cat the big glob",
     f"ls {q(BIG)}/*.txt && cat {q(BIG)}/*.txt", None),
    # the credential file itself: cat refuses it, ls only names it (as on main)
    (BLOCK, "app.env", "cat of the credential file", f"cat {q(CRED)}", None),
    (PERMIT, "", "ls of the credential file prints only its name", f"ls -l {q(CRED)}", None),
    # --- 2. inline python that only writes text ---------------------------------------------
    (PERMIT, "", "python -c writes text that names os.environ",
     "python3 -c \"open('notes.md','w').write('uses os.environ for the home folder')\"", None),
    (PERMIT, "", "python -c with-open write of text naming os.environ",
     "python3 -c \"with open('n.md','a') as f: f.write('read os.environ here')\"", None),
    (PERMIT, "", "python -c Path.write_text of text naming os.environ",
     "python3 -c \"from pathlib import Path; Path('n.md').write_text('os.environ is not read')\"", None),
    # --- 2. everything outside that shape keeps the old verdict ----------------------------
    (BLOCK, ENVWORDS, "print(os.environ)", "python3 -c \"print(os.environ)\"", None),
    (BLOCK, ENVWORDS, "dict(os.environ)", "python3 -c \"import os; x = dict(os.environ)\"", None),
    (BLOCK, ENVWORDS, "write of the real environment",
     "python3 -c \"open('x','w').write(str(os.environ))\"", None),
    (BLOCK, ENVWORDS, "exec of a string that reads it",
     "python3 -c \"exec('print(os.environ)')\"", None),
    (BLOCK, ENVWORDS, "eval of a string that reads it",
     "python3 -c \"eval('os.environ')\"", None),
    (BLOCK, ENVWORDS, "__import__ beside the text",
     "python3 -c \"__import__('os').system('env'); open('n','w').write('os.environ')\"", None),
    (BLOCK, ENVWORDS, "a call the allow-list does not name",
     "python3 -c \"open('n','w').write(open('src').read() + 'os.environ')\"", None),
    (BLOCK, ENVWORDS, "code that does not parse",
     "python3 -c \"open('n','w').write('os.environ'\"", None),
    (BLOCK, ENVWORDS, "os.environ outside any string, next to a write",
     "python3 -c \"open('n','w').write('x'); os.environ\"", None),
    (BLOCK, ENVWORDS, "a dump carried by bash -c",
     "bash -c 'python3 -c \"print(os.environ)\"'", None),
    (BLOCK, ENVWORDS, "string built by concatenation",
     "python3 -c \"open('n','w').write('os.environ' + 'x')\"", None),
    (BLOCK, ENVWORDS, "aliased pathlib import",
     "python3 -c \"from pathlib import Path as P; P('n').write_text('os.environ')\"", None),
    (BLOCK, ENVWORDS, "an extra argument after the code",
     "python3 -c \"open('n','w').write('os.environ')\" extra", None),
    (BLOCK, ENVWORDS, "f-string that reads it",
     "python3 -c \"open('n','w').write(f'{os.environ}')\"", None),
    (BLOCK, ENVWORDS, "import os beside the write",
     "python3 -c \"import os; open('n','w').write('os.environ')\"", None),
    (BLOCK, ENVWORDS, "with-target used for a read",
     "python3 -c \"with open('n','w') as f: f.write(f.read('os.environ'))\"", None),
    (BLOCK, ENVWORDS, "node -e keeps the old rule", "node -e \"console.log(process.env)\"", None),
    (BLOCK, ENVWORDS, "script on stdin keeps the old rule",
     "python3 - <<'PY'\nprint(os.environ)\nPY", None),
    # ordinary single-key use stays permitted, as before
    (PERMIT, "", "os.environ.get of a named key", "python3 -c \"import os; os.environ.get('HOME')\"", None),
]


# UNI-3607: exercise Read itself with synthetic data only. Never open a project template.
def check_pem_examples():
    begin = "-----BEGIN " + "PRIVATE KEY-----"
    end = "-----END " + "PRIVATE KEY-----"
    prefix = 'EXAMPLE_KEY="' + begin + r'\n'
    suffix = r'\n' + end + '"'
    stub = prefix + "..." + suffix
    sample = secrets.token_hex(32)
    vendor = "gh" + "p_" + secrets.token_hex(18)
    cases = [
        (PERMIT, stub), (PERMIT, stub + "\r\nENABLED=false\r\n"),
        (BLOCK, prefix + sample + suffix), (BLOCK, begin),
        (BLOCK, prefix + "placeholder" + suffix),
        (BLOCK, stub + sample), (BLOCK, stub + "\n" + begin),
        (BLOCK, stub + "\nAPI_SECRET=" + sample),
        (BLOCK, stub + "\r\nAPI_SECRET=" + sample + "\r\n"),
        (BLOCK, stub + "\nnote " + vendor),
        (BLOCK, stub + "\n" + prefix + sample + suffix),
    ]
    path = os.path.join(TMP, ".env.example")
    errors = 0
    for number, (expected, body) in enumerate(cases):
        with open(path, "w", newline="") as stream:
            stream.write(body)
        payload = {"tool_name": "Read", "tool_input": {"file_path": path}, "cwd": TMP}
        result = subprocess.run([sys.executable, GATE], input=json.dumps(payload),
                                text=True, capture_output=True, timeout=30,
                                env=dict(os.environ, **home_env(HOMEDIR)), cwd=TMP)
        diagnostic = result.stdout + result.stderr
        reason = ""
        if expected == BLOCK:
            line = 2 if body.startswith((stub + "\n", stub + "\r\n")) else 1
            reason = (f"line {line}, name `API_SECRET`" if "API_SECRET=" in body
                      else f"private key marker (line {line})")
        if vendor in body:
            reason = "vendor credential (line 2)"
            with open(os.path.join(HOMEDIR, ".claude", "logs", "cloud-secrets-gate.jsonl")) as log:
                record = json.loads(log.readlines()[-1])
            if reason not in record["reason"] or vendor[:12] in record["reason"]:
                print("FAIL synthetic refusal audit redaction")
                errors += 1
                continue
        if (result.returncode != expected or sample in diagnostic or vendor[:12] in diagnostic
                or "-----BEGIN" in diagnostic or reason not in diagnostic
                or (expected == BLOCK and "BLOCKED" not in diagnostic)):
            print(f"FAIL synthetic PEM case {number}: expected {expected}, got {result.returncode}")
            errors += 1
    return errors, len(cases)


fails, pem_count = check_pem_examples()
for want, fragment, label, command, payload_cwd in CASES:
    code, text = run(command, payload_cwd=payload_cwd)
    shown = command.replace(TMP, "<tmp>")
    if code != want:
        fails += 1
        print(f"FAIL {label}: want exit {want}, got {code} for {shown!r}")
    elif want == BLOCK and fragment not in text:
        fails += 1
        print(f"FAIL {label}: refused, but not for the expected reason {fragment!r}: {text.strip()[:160]!r}")

print(f"{len(CASES) + pem_count - fails}/{len(CASES) + pem_count} passed")
sys.exit(1 if fails else 0)
