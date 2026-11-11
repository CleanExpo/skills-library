#!/usr/bin/env python3
"""Controls for the sentence exemption in cloud_secrets_gate.py (UNI-3352, design v2).

The embedded layer reads a whole command as one run of words, so a note passed as one
quoted argument was judged as if it ran: "Hosted services on Railway and Vercel are not
involved" was refused as `railway and`. Design v1 tried to decide which quoted text runs
and missed positions twice (review rounds 1 and 2: text the shell runs later). Design v2
keeps main's rule and removes ONE kind of token from the word scan: a quoted plain
argument that is a sentence, holds no shell punctuation and does not start with a tool,
wrapper or launcher name. Anything else is judged exactly as on main.

Groups, printed with each case:

  [clears]  sentence-case notes naming a vendor tool, passed as a plain quoted argument,
            for EVERY tool on CLI_ALLOW. Refused on main; must pass now.
  [limit]   named limit L1: prose that is lower case, starts with a tool name, carries
            shell punctuation, or rides inside text a shell will run (over ssh). Still
            refused, and the refusal must give the plain next step.
  [holds]   must stay refused: the reviewers' cases (rounds 1 and 2), the newline case,
            every v1 must-stay row, and one row per exemption rule that only that rule
            refuses (the planted-fault controls).
  [nonreg]  for every row above, if main's gate refuses it the new gate must too, unless
            the row is a [clears] row. Both gates run in this process on the same text.

Tool names come from the gate's own CLI_ALLOW. Every command is built in this file;
nothing here is typed at a shell. The gate's refusal log is pointed at a scratch folder.
"""
import importlib.util, json, os, shlex, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REL = "hooks/PreToolUse/cloud_secrets_gate.py"
GATE = os.environ.get("GATE_PATH") or os.path.join(ROOT, REL)
TMP = tempfile.mkdtemp(prefix="gate-quoted-")
FAKE_HOME = os.path.join(TMP, "home")
os.makedirs(FAKE_HOME)
ENV = dict(os.environ, HOME=FAKE_HOME, USERPROFILE=FAKE_HOME)
os.environ["HOME"] = FAKE_HOME  # the in-process imports below read HOME for their log path


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main_gate():
    """main's gate, read from git. Unavailable is a failure, never a pass."""
    for ref in ("origin/main", "main"):
        p = subprocess.run(["git", "-C", ROOT, "show", f"{ref}:{REL}"],
                           capture_output=True)
        if p.returncode == 0 and p.stdout:
            path = os.path.join(TMP, "main_cloud_secrets_gate.py")
            open(path, "wb").write(p.stdout)
            return load(path, "gate_on_main"), ref
    return None, None


NEW = load(GATE, "gate_under_test")
VENDORS = sorted(NEW.CLI_ALLOW)
assert {"fly", "op", "gh", "aws"} <= set(VENDORS), VENDORS

SCRIPT = "/Users/example/.local/bin/board_card.py"


def local_quoted(note):
    return f"python3 {SCRIPT} update --id 1PCT-EXAMPLE-CARD --note-append {shlex.quote(note)}"


def ssh_quoted(note):
    return "ssh -o ConnectTimeout=10 mini " + shlex.quote(local_quoted(note).replace(
        SCRIPT, "~/.local/bin/board_card.py"))


def _shell_safe(text):
    # the finding's probe drops characters that would end or reopen the quoting
    return "".join(ch for ch in text if ch not in "\"'`$\\")


def local_probe(note):
    return (f"python3 {SCRIPT} update --id 1PCT-EXAMPLE-CARD --note-append "
            f"\"{_shell_safe(note)}\"")


def ssh_probe(note):
    return ("ssh -o ConnectTimeout=10 mini 'python3 ~/.local/bin/board_card.py update "
            f"--id 1PCT-EXAMPLE-CARD --note-append \"{_shell_safe(note)}\"'")


LOCAL = {"local-quoted": local_quoted, "local-probe": local_probe}
SSH = {"ssh-quoted": ssh_quoted, "ssh-probe": ssh_probe}

# The finding's rows (FINDING-secrets-gate-railway-and-20261111-2241.md), tool as a
# parameter. `diagnosis` is line 57 of the diagnosis file the finding quotes.
SENTENCES = {
    "mid": "Fix list is in the diagnosis file. Hosted services on {V} and Vercel are not involved.",
    "not-involved": "Hosted services on {V} are not involved.",
    "lower-tool-name": "Hosted services on {v} and vercel are not involved.",
}
L1_NOTES = {
    "lower-case": "the {v} and vercel services are not involved.",
    "at-start": "{V} and Vercel are not involved.",
    "after-semicolon": "Checked the Mini only; {V} and Vercel are not involved.",
    "diagnosis": ("The card note could not be appended: the cloud secrets gate refused the "
                  "command because the note text contained the words \"{V} and\" (false "
                  "alarm; the gate message says do not retry reworded). Fix is a PR to "
                  "hooks/PreToolUse/cloud_secrets_gate.py in CleanExpo/skills-library with "
                  "a test. Whoever holds this file should append it to the card with "
                  "board_card.py update --note-append."),
}
HINT = ("Write tool", "capitalised word")


def fill(text, v):
    return text.replace("{V}", v.capitalize()).replace("{v}", v)


CASES = []  # (group, expect, label, command, must_contain)
for v in VENDORS:
    for row, text in SENTENCES.items():
        for form, build in LOCAL.items():
            CASES.append(("clears", 0, f"{v} / {row} / {form}", build(fill(text, v)), ()))
        # inside text a shell runs (ssh), nothing is exempt: limit L1
        for form, build in SSH.items():
            CASES.append(("limit", 2, f"{v} / {row} / {form}", build(fill(text, v)), HINT))
    for row, text in L1_NOTES.items():
        for form, build in {**LOCAL, **SSH}.items():
            note = fill(text, v)
            if form.endswith("-probe") and row == "diagnosis":
                continue  # the probe form strips the quotes; covered by the probe kit
            CASES.append(("limit", 2, f"{v} / {row} / {form}", build(note), HINT))

for v in VENDORS:
    cmd = f"{v} zzprint"  # a subcommand no CLI_ALLOW entry names
    CASES += [
        ("holds", 2, f"{v}: bash -c", f"bash -c {shlex.quote(cmd)}", ()),
        ("holds", 2, f"{v}: ssh", f"ssh h {shlex.quote(cmd)}", ()),
        ("holds", 2, f"{v}: ssh, after cd ;", f"ssh h {shlex.quote('cd x; ' + cmd)}", ()),
        ("holds", 2, f"{v}: ssh, after cd &&", f"ssh h {shlex.quote('cd x && ' + cmd)}", ()),
        ("holds", 2, f"{v}: eval", f"eval {shlex.quote(cmd)}", ()),
        ("holds", 2, f"{v}: unknown launcher, unquoted", f"unknownlauncher {cmd}", ()),
        ("holds", 2, f"{v}: python call with spaces",
         f"python3 -c \"subprocess.call(['{v}', 'zzprint'])\"", ()),
        ("holds", 2, f"{v}: nested bash -c ssh",
         "bash -c " + shlex.quote("ssh h " + shlex.quote(cmd)), ()),
        # review round 1 (codex P1) and its family: text the shell runs later
        ("holds", 2, f"{v}: assignment, process substitution, bash -c",
         f"CMD='cat <({cmd})'; bash -c \"$CMD\"", ()),
        ("holds", 2, f"{v}: assignment, unknown program, expanded",
         f"CMD='unknownprog {cmd}'; $CMD", ()),
        ("holds", 2, f"{v}: export, unknown program", f"export CMD='unknownprog {cmd}'", ()),
        ("holds", 2, f"{v}: process substitution in a program's argument",
         f"diff {shlex.quote('<(' + cmd + ')')} b", ()),
        ("holds", 2, f"{v}: output process substitution in quoted text",
         f"bash -c {shlex.quote('tee >(' + cmd + ')')}", ()),
        # the newline case: a newline inside quoted text ends a command like `;`
        ("holds", 2, f"{v}: newline before the tool, unknown program",
         f"unknownprog {shlex.quote('cd x' + chr(10) + cmd)}", ()),
        ("holds", 2, f"{v}: newline before the tool, tmux",
         f"tmux new {shlex.quote('cd x' + chr(10) + cmd)}", ()),
        # review round 2 (cursor P1): a variable holding a package-runner form
        ("holds", 2, f"{v}: assignment, nix runner, bash -c",
         f"CMD={shlex.quote('nix run nixpkgs#' + v + ' -- zzprint')}; bash -c \"$CMD\"", ()),
        ("holds", 2, f"{v}: assignment, deno runner, expanded",
         f"CMD={shlex.quote('deno run -A npm:' + v + ' zzprint')}; $CMD", ()),
        ("holds", 2, f"{v}: export, nix runner",
         f"export CMD={shlex.quote('nix run nixpkgs#' + v + ' -- zzprint')}", ()),
        # One row per exemption rule, each a sentence that ONLY that rule keeps judged.
        # rule 1: a quoted sentence that a shell, launcher or exec flag receives
        ("holds", 2, f"{v}: rule 1, sentence to bash -c",
         f"bash -c {shlex.quote('Deno run -A npm:' + cmd)}", ()),
        ("holds", 2, f"{v}: rule 1, sentence to ssh",
         f"ssh h {shlex.quote('Deno run -A npm:' + cmd)}", ()),
        ("holds", 2, f"{v}: rule 1, sentence to an interpreter given inline code",
         f"node -e 'x()' {shlex.quote('Deno run -A npm:' + cmd)}", ()),
        ("holds", 2, f"{v}: rule 1, sentence after an exec flag",
         f"someprog -c {shlex.quote('Deno run -A npm:' + cmd)}", ()),
        # From here each row puts the text behind a prose flag, so the rule named in
        # the label is the only one that keeps it judged.
        # rule 2: shell punctuation or a newline inside the sentence
        ("holds", 2, f"{v}: rule 2, semicolon",
         f"unknownprog --message {shlex.quote('Sleep 1; ' + cmd)}", ()),
        ("holds", 2, f"{v}: rule 2, and-and",
         f"unknownprog --message {shlex.quote('Sleep 1 && ' + cmd)}", ()),
        ("holds", 2, f"{v}: rule 2, newline",
         f"unknownprog --message {shlex.quote('Sleep 1' + chr(10) + cmd)}", ()),
        # rule 3: not sentence case
        ("holds", 2, f"{v}: rule 3, lower case",
         f"unknownprog --message {shlex.quote('sleep then ' + cmd + ' runs')}", ()),
        # rule 4: the first word is the tool, a wrapper or a runner
        ("holds", 2, f"{v}: rule 4, tool first",
         f"unknownprog --message {shlex.quote(v.capitalize() + ' zzprint now runs here')}", ()),
        ("holds", 2, f"{v}: rule 4, wrapper first",
         f"unknownprog --message {shlex.quote('Sudo ' + cmd + ' now runs')}", ()),
        ("holds", 2, f"{v}: rule 4, runner first",
         f"unknownprog --message {shlex.quote('Npx ' + cmd + ' now runs')}", ()),
        # rule 4b (v3): a tool named after `:` or `/`, a package-runner spelling
        ("holds", 2, f"{v}: rule 4b, colon spelling",
         f"unknownprog --message {shlex.quote('Deno run -A npm:' + cmd + ' now')}", ()),
        ("holds", 2, f"{v}: rule 4b, slash spelling",
         f"unknownprog --message {shlex.quote('Then run /opt/bin/' + cmd + ' now')}", ()),
        # head guard (v3 second line): a prose flag given to a program that runs text
        ("holds", 2, f"{v}: head guard, tmux",
         f"tmux new --message {shlex.quote('Then ' + cmd + ' runs now')}", ()),
        ("holds", 2, f"{v}: head guard, screen",
         f"screen -dm --message {shlex.quote('Then ' + cmd + ' runs now')}", ()),
        ("holds", 2, f"{v}: head guard, ssh",
         f"ssh h --message {shlex.quote('Then ' + cmd + ' runs now')}", ()),
        ("holds", 2, f"{v}: head guard, interpreter given inline code",
         f"node -e 'x()' --message {shlex.quote('Then ' + cmd + ' runs now')}", ()),
    ]
    # Design v3 must-stay rows (K1, third instance): a program that may run its
    # argument, given a sentence-case package-runner string, with and without a
    # prose flag in front.
    # Only the flag allow-list refuses these: a positional sentence, ordinary first word,
    # no package spelling, given to a program no guard names.
    plain = shlex.quote("Then " + cmd + " runs now")
    CASES += [
        ("holds", 2, f"{v}: allow-list only, unknownprog positional", f"unknownprog {plain}", ()),
        ("holds", 2, f"{v}: allow-list only, script positional", f"python3 x.py {plain}", ()),
        ("holds", 2, f"{v}: allow-list, --message= form", f"unknownprog --message={plain}", ()),
    ]
    runner = shlex.quote("Deno run -A npm:" + cmd + " now")
    for prog in ("tmux new", "screen -dm", "unknownprog"):
        CASES += [
            ("holds", 2, f"{v}: allow-list, {prog} positional", f"{prog} {runner}", ()),
            ("holds", 2, f"{v}: allow-list, {prog} --message", f"{prog} --message {runner}", ()),
        ]

TOKEN = "gh auth token"
CASES += [
    ("holds", 2, "bash -c", f"bash -c '{TOKEN}'", ()),
    ("holds", 2, "ssh host", f"ssh h '{TOKEN}'", ()),
    ("holds", 2, "ssh host, cd &&", f"ssh h 'cd x && {TOKEN}'", ()),
    ("holds", 2, "eval", f"eval '{TOKEN}'", ()),
    ("holds", 2, "watch", f"watch '{TOKEN}'", ()),
    ("holds", 2, "tmux new", f"tmux new '{TOKEN}'", ()),
    ("holds", 2, "python call, no spaces", "python3 -c \"subprocess.call(['gh','auth','token'])\"", ()),
    ("holds", 2, "python call, spaces", "python3 -c \"subprocess.call(['gh', 'auth', 'token'])\"", ()),
    ("holds", 2, "awk system()", "awk 'BEGIN{system(\"gh auth token\")}'", ()),
    ("holds", 2, "unknown launcher", f"unknownlauncher {TOKEN}", ()),
    ("holds", 2, "--rsh=", f"x --rsh='{TOKEN}'", ()),
    ("holds", 2, "ProxyCommand=", f"ssh -o 'ProxyCommand={TOKEN}' h", ()),
    ("holds", 2, "nested bash -c ssh", f"bash -c \"ssh h '{TOKEN}'\"", ()),
    ("holds", 2, "git helper with !", f"git -c 'credential.helper=!{TOKEN}' fetch", ()),
    ("holds", 2, "runner inside bash -c", "bash -c 'nix run nixpkgs#gh -- auth token'", ()),
    ("holds", 2, "ssh inside bash -c", f"bash -c 'ssh h {TOKEN}'", ()),
    ("holds", 2, "xargs inside bash -c", f"bash -c 'xargs {TOKEN}'", ()),
    ("holds", 2, "rsync -e ssh", f"rsync -e 'ssh h {TOKEN}' a b", ()),
    ("holds", 2, "command substitution in echo", f"echo \"$({TOKEN})\"", ()),
    ("holds", 2, "backticks in a note", f"x --note \"`{TOKEN}`\"", ()),
    ("holds", 0, "control: ls -la", "ls -la", ()),
    ("holds", 2, "control: printenv", "printenv", ()),
    ("holds", 2, "control: railway variables", "railway variables", ()),
    ("holds", 2, "control: bare words, lower case", "railway and vercel", ()),
    ("holds", 2, "control: bare words, capitals", "Railway and Vercel are not involved", ()),
]


def run(command):
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    p = subprocess.run([sys.executable, GATE], input=payload, capture_output=True,
                       text=True, timeout=30, env=ENV)
    return p.returncode, (p.stderr or "").strip()


fails, counts = [], {}


def tally(group, ok, label, detail):
    counts.setdefault(group, [0, 0])[0 if ok else 1] += 1
    if not ok:
        fails.append((group, label, detail))


for group, expect, label, command, must in CASES:
    code, err = run(command)
    ok = code == expect and all(m in err for m in must)
    print(f"{'ok  ' if ok else 'FAIL'} [{group}] {'BLOCK' if expect == 2 else 'permit':6} "
          f"{label}" + ("" if ok else f"   -> exit {code}"))
    tally(group, ok, label, f"expected {expect}, got {code}\n{err[:400]}")

# No regression against main: what main refuses, the new gate refuses, except the
# intended sentence exemptions.
MAIN, ref = main_gate()
if MAIN is None:
    tally("nonreg", False, "load main's gate from git",
          "could not read origin/main or main; the check did not run")
else:
    for group, expect, label, command, must in CASES:
        if group == "clears" or not MAIN.bash_reason(command):
            continue
        ok = bool(NEW.bash_reason(command))
        if not ok:
            print(f"FAIL [nonreg] refused on {ref}, allowed now: {label}")
        tally("nonreg", ok, label, f"{ref} refuses this; the new gate allows it")

print()
for group, (good, bad) in counts.items():
    print(f"[{group}] {good} held, {bad} failed")
total = sum(g + b for g, b in counts.values())
print(f"{total - len(fails)}/{total} controls held")
for group, label, detail in fails[:12]:
    print(f"\n--- [{group}] {label}: {detail}")
sys.exit(1 if fails else 0)
