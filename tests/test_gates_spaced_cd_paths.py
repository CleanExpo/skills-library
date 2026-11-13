#!/usr/bin/env python3
"""Controls: a quoted path with a space in it is one path, in both gates (UNI-3383).

1PCT-SUPABASE-GATE-CD-INTO-SPACED-DIR-FAILS-OPEN. `cd '<dir>/sub' && ./write.sh`, where
write.sh pushes a Supabase migration, was refused when <dir> had no space and allowed
when it had one. The cause was one design choice in two gates: shell structure was read
a second time, by hand, next to the one shlex tokenisation.

  * supabase_write_gate `_walk` re-joined the shlex words with spaces and ran a regex
    over the result, so the quotes were gone and the cd target ended at the first space.
  * cloud_secrets_gate `cd_targets` split the raw command on whitespace, and
    EMBEDDED_PATH ended a path inside a word (`open('<dir>/f')`) at whitespace, not at
    its closing quote.

Every BLOCK row below is a planted instance in a folder whose name contains a space,
and each fails on the code before the fix. Every PERMIT row is the same command shape
against a harmless sibling, so a 0 there is the gate judging the content, not missing
the file. Fixture values copy the style of test_cloud_secrets_gate.py; none is real.
Every command is built in this file; nothing here is typed at a shell.
"""
import json, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUPA = os.environ.get("SUPABASE_GATE_PATH") or os.path.join(
    ROOT, "hooks", "PreToolUse", "supabase_write_gate.py")
SECRETS = os.environ.get("GATE_PATH") or os.path.join(
    ROOT, "hooks", "PreToolUse", "cloud_secrets_gate.py")
TMP = tempfile.mkdtemp(prefix="gate-spaced-")
FAKE_HOME = os.path.join(TMP, "home")
os.makedirs(FAKE_HOME)
ENV = dict(os.environ, HOME=FAKE_HOME, USERPROFILE=FAKE_HOME)


def write(path, body, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(body)
    if mode:
        os.chmod(path, mode)


def q1(path):
    return "'" + path + "'"


def q2(path):
    return '"' + path + '"'


# --- supabase fixtures -------------------------------------------------------------
SP = os.path.join(TMP, "supa dir with space")
SUB = os.path.join(SP, "sub")        # its write.sh pushes a migration
SAFE = os.path.join(SP, "safe")      # its write.sh only prints
write(os.path.join(SUB, "write.sh"), "#!/bin/sh\nnpx supabase db push\n", 0o755)
write(os.path.join(SAFE, "write.sh"), "#!/bin/sh\necho hello\n", 0o755)
SAFE_NOSP = os.path.join(TMP, "safe")  # a harmless decoy whose path has no space
write(os.path.join(SAFE_NOSP, "write.sh"), "#!/bin/sh\necho hello\n", 0o755)
SUB_ESC = SUB.replace(" ", "\\ ")
SUB_NOSP = os.path.join(TMP, "supa_nosp", "sub")  # the same writer, no space in the path
write(os.path.join(SUB_NOSP, "write.sh"), "#!/bin/sh\nnpx supabase db push\n", 0o755)

def nested_eval(layers, inner):
    """`eval '<eval ...>'` wrapped `layers` times around shell text, quoted as bash does."""
    import shlex
    text = inner
    for _ in range(layers):
        text = "eval " + shlex.quote(text)
    return text


SUPA_CASES = [
    # (expect, label, tool, command, cwd)
    # A cd inside eval layers. Within the read depth the cd is followed; past it the
    # segment is unread and refused, never treated as "no cd" (review of 5c4e6516: four
    # layers hid the cd, head exited 0, base 2).
    (2, "eval x3 'cd <no space>/sub'; ./write.sh", "Bash",
     nested_eval(3, f"true; cd {SUB_NOSP}") + "; ./write.sh", None),
    (2, "eval x4 'cd <no space>/sub'; ./write.sh", "Bash",
     nested_eval(4, f"true; cd {SUB_NOSP}") + "; ./write.sh", None),
    (2, "eval x4 'cd <spaced>/sub'; ./write.sh", "Bash",
     nested_eval(4, f"true; cd {q1(SUB)}") + "; ./write.sh", None),
    (2, "cd '<spaced>/sub' && ./write.sh", "Bash", f"cd {q1(SUB)} && ./write.sh", None),
    (2, 'cd "<spaced>/sub" && ./write.sh', "Bash", f"cd {q2(SUB)} && ./write.sh", None),
    (2, "pushd '<spaced>/sub' && ./write.sh", "Bash", f"pushd {q1(SUB)} && ./write.sh", None),
    (2, 'pushd "<spaced>/sub" && ./write.sh', "Bash", f"pushd {q2(SUB)} && ./write.sh", None),
    (2, "cd <spaced\\ escaped>/sub && ./write.sh", "Bash", f"cd {SUB_ESC} && ./write.sh", None),
    (2, "cd -P '<spaced>/sub' && ./write.sh", "Bash", f"cd -P {q1(SUB)} && ./write.sh", None),
    (2, "cd '<spaced>/sub'; bash write.sh", "Bash", f"cd {q1(SUB)}; bash write.sh", None),
    (2, "PowerShell Set-Location '<spaced>/sub'; ./write.sh", "PowerShell",
     f"Set-Location {q1(SUB)}; ./write.sh", None),
    # A `cd` that is only text inside a quoted argument is not a cd. Re-joining the words
    # turned `echo "note; cd <safe>"` into a cd, and the write.sh in the real folder was
    # then looked up in <safe>, where the harmless one lives.
    (2, "a quoted '; cd <safe>' is data, not a cd", "Bash",
     f"echo \"note; cd {SAFE_NOSP}\" && ./write.sh", SUB),
    # eval runs its words as shell text in THIS shell, so a cd inside it moves the folder
    # the next segment runs in. The old regex saw it by accident; the word reader must
    # read eval's text on purpose (differential review against main, UNI-3383).
    (2, "eval \"true; cd <no space>/sub\"; ./write.sh", "Bash",
     f"eval \"true; cd {SUB_NOSP}\"; ./write.sh", None),
    (2, "eval \"true; cd '<spaced>/sub'\"; ./write.sh", "Bash",
     f"eval \"true; cd {q1(SUB)}\"; ./write.sh", None),
    (0, "eval \"cd '<spaced>/safe'\"; ./write.sh", "Bash",
     f"eval \"cd {q1(SAFE)}\"; ./write.sh", None),
    (0, "cd '<spaced>/safe' && ./write.sh", "Bash", f"cd {q1(SAFE)} && ./write.sh", None),
    (0, 'pushd "<spaced>/safe" && ./write.sh', "Bash", f"pushd {q2(SAFE)} && ./write.sh", None),
    (0, "PowerShell Set-Location '<spaced>/safe'; ./write.sh", "PowerShell",
     f"Set-Location {q1(SAFE)}; ./write.sh", None),
]

# --- cloud secrets fixtures ----------------------------------------------------------
LIVE = "API_TOKEN=ZkQmWvNxYpLrTsHdJuFg\n"
SEC = os.path.join(TMP, "secret dir with space")      # holds credential-shaped files
PLAIN = os.path.join(TMP, "plain dir with space")     # same names, harmless content
NOSP = os.path.join(TMP, "proj")                       # the no-space control folder
for folder, body in ((SEC, LIVE), (PLAIN, "PORT=3000\n"), (NOSP, LIVE)):
    write(os.path.join(folder, ".env"), body)
    write(os.path.join(folder, "f"), body)

FILLER = [os.path.join(TMP, f"filler {n}") for n in range(9)]  # harmless, no .env
for folder in FILLER:
    os.makedirs(folder, exist_ok=True)
MANY = [os.path.join(TMP, "many", f"d{n:02d}") for n in range(65)]  # one past MAX_BASES
for folder in MANY:
    os.makedirs(folder, exist_ok=True)
GLOBDIR = os.path.join(TMP, "glob dir")  # 257 harmless files: one past MAX_CANDIDATES
for n in range(257):
    write(os.path.join(GLOBDIR, f"g{n:03d}.txt"), "PORT=3000\n")

PRINT_ENV = "python3 -c \"print(open('.env').read())\""
SECRETS_CASES = [
    # (expect, label, command)
    (2, "python3 -c open('<spaced>/f')", f"python3 -c \"print(open('{SEC}/f').read())\""),
    (2, 'python3 -c open("<spaced>/f")', f"python3 -c 'print(open(\"{SEC}/f\").read())'"),
    (2, "awk getline < \"<spaced>/f\"",
     f"awk 'BEGIN{{while((getline l < \"{SEC}/f\")>0) print l}}'"),
    (2, "cd '<spaced>' && cat .env", f"cd {q1(SEC)} && cat .env"),
    (2, 'cd "<spaced>" && cat .env', f"cd {q2(SEC)} && cat .env"),
    (2, "cd <spaced\\ escaped> && cat .env", f"cd {SEC.replace(' ', chr(92) + ' ')} && cat .env"),
    (2, "pushd '<spaced>' && cat .env", f"pushd {q1(SEC)} && cat .env"),
    (2, "cd '<spaced>' && python3 -c open('.env')", f"cd {q1(SEC)} && {PRINT_ENV}"),
    # A cd inside the text a shell runs. The raw whitespace split found the folder here
    # because it read inside the quotes; the token reader must keep doing so.
    (2, "sh -c \"cd '<no space>'; python3 -c open(.env)\"",
     f"sh -c \"cd {q1(NOSP)}; python3 -c 'print(open(\\\".env\\\").read())'\""),
    (2, "sh -c \"cd '<spaced>'; python3 -c open(.env)\"",
     f"sh -c \"cd {q1(SEC)}; python3 -c 'print(open(\\\".env\\\").read())'\""),
    # Text shlex cannot read (an odd quote) must still yield the folders main's whitespace
    # split found, or the token reader finds fewer cds than the code it replaced.
    (2, "cd <no space>; cat .env && echo 'unbalanced",
     f"cd {NOSP}; cat .env && echo 'unbalanced"),
    (2, "cd <no space>; python3 - heredoc with a lone apostrophe",
     f"cd {NOSP}; python3 - <<'PY'\nprint(open('.env').read())  # don't\nPY"),
    (2, "sh -c \"cd <no space>; ... # don't\" (inner text shlex cannot read)",
     f"sh -c \"cd {NOSP}; python3 -c 'print(open(\\\".env\\\").read())' # don\\'t\""),
    # Nine earlier directory arguments must not push a later cd past the 8-folder cap
    # (review of 00cfa247: head interleaved them per segment and exited 0, base exited 2).
    (2, "ls <9 folders> && cd '<spaced>' && cat .env",
     f"ls {' '.join(q1(d) for d in FILLER)} && cd {q1(SEC)} && cat .env"),
    (2, "ls <9 folders> && cd <no space> && cat .env",
     f"ls {' '.join(q1(d) for d in FILLER)} && cd {NOSP} && cat .env"),
    # No cap may drop the credential item after harmless ones (review of 38f2cda0: 32
    # quoted decoy paths after the real one exited 0 where base exited 2). Past a cap the
    # gate refuses; it never checks only some.
    (2, "bash -c 'cat <no space secret>/f # 36 quoted decoy paths'",
     "bash -c 'cat " + os.path.join(NOSP, "f") + " # "
     + " ".join(f'"{d}"' for d in FILLER * 4) + "'"),
    (2, "ls <65 folders>: more than the gate checks, refused",
     "ls " + " ".join(MANY)),
    (2, "cat <a glob of 257 files>: more than the gate checks, refused",
     f"cat {q1(GLOBDIR)}/*.txt"),
    (0, "ls <9 harmless folders>: under the cap, permitted", f"ls {' '.join(q1(d) for d in FILLER)}"),
    (0,"python3 -c open('<spaced harmless>/f')",
     f"python3 -c \"print(open('{PLAIN}/f').read())\""),
    (0, "awk getline < \"<spaced harmless>/f\"",
     f"awk 'BEGIN{{while((getline l < \"{PLAIN}/f\")>0) print l}}'"),
    (0, "cd '<spaced harmless>' && cat .env", f"cd {q1(PLAIN)} && cat .env"),
    (0, "cd '<spaced harmless>' && python3 -c open('.env')", f"cd {q1(PLAIN)} && {PRINT_ENV}"),
    (0, "cd '<spaced>' && ls", f"cd {q1(SEC)} && ls"),
]


def run(gate, tool, command, cwd=None):
    payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool,
                          "tool_input": {"command": command}})
    p = subprocess.run([sys.executable, gate], input=payload, capture_output=True,
                       text=True, env=ENV, timeout=60, cwd=cwd or FAKE_HOME)
    return p.returncode, (p.stderr or "").strip()


rows = [("supabase", e, l, SUPA, t, c, cwd) for e, l, t, c, cwd in SUPA_CASES]
rows += [("secrets", e, l, SECRETS, "Bash", c, None) for e, l, c in SECRETS_CASES]
fails = []
for gate_name, expect, label, gate, tool, command, cwd in rows:
    code, err = run(gate, tool, command, cwd)
    ok = code == expect
    verb = "BLOCK" if expect == 2 else "permit"
    print(f"{'ok  ' if ok else 'FAIL'} [{gate_name}] {verb:6} {label}"
          + ("" if ok else f"   -> exit {code}"))
    if not ok:
        fails.append((gate_name, label, expect, code, err[:300]))

print(f"\n{len(rows) - len(fails)}/{len(rows)} controls held")
for gate_name, label, expect, code, err in fails:
    print(f"\n--- [{gate_name}] {label}: expected {expect}, got {code}\n{err}")
sys.exit(1 if fails else 0)
