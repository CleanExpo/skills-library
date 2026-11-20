#!/usr/bin/env python3
"""Controls for four false alarms of cloud_secrets_gate.py seen on 20/11/2026.

  [clears]  refused on main, must pass now:
            1. a package manifest whose dependency NAME holds a credential word
               (google-auth-library), with every dependency-spec shape npm accepts;
            2. prose inside a sed substitution ("supabase authority");
            2b. prose inside a quoted-delimiter heredoc written by cat ("Supabase
               read-only query_logs tool");
            3. the ops board's filler_key, a dedup label `<repo>:<TASK>`.
  [holds]   must stay refused: a generated value under the same names, a dependency
            spec carrying a token, a sed script that executes (`e` flag) or whose
            output is piped to a shell, a heredoc piped to a shell, an unquoted
            heredoc running a CLI, a heredoc marker inside quotes, process substitution.
  [control] allowed on main and now (values under 16 characters were never read).
  [red]     every [clears] row is refused by main's gate, so the row tests the change.

Every secret-shaped value is generated at run time from a fixed seed; none is real and
none has a vendor's shape. Nothing is typed at a shell. HOME points at a scratch folder.
"""
import importlib.util, json, os, random, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REL = "hooks/PreToolUse/cloud_secrets_gate.py"
GATE = os.environ.get("GATE_PATH") or os.path.join(ROOT, REL)
TMP = tempfile.mkdtemp(prefix="gate-false-alarms-")
FAKE_HOME = os.path.join(TMP, "home")
os.makedirs(FAKE_HOME)
os.environ["HOME"] = FAKE_HOME
FILES = os.path.join(TMP, "files")
os.makedirs(FILES)

rng = random.Random(20261120)
MIXED = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"


def token(n=24):
    while True:
        t = "".join(rng.choice(MIXED) for _ in range(n))
        if any(c.isdigit() for c in t) and any(c.isalpha() for c in t) and len(set(t)) >= 12:
            return t


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main_gate():
    """main's gate, read from git. Unavailable is a failure, never a pass."""
    out = os.path.join(TMP, "main")
    os.makedirs(out, exist_ok=True)
    for ref in ("origin/main", "main"):
        ok = True
        for rel in (REL, "hooks/PreToolUse/supabase_write_gate.py", "hooks/lib/block_log.py"):
            p = subprocess.run(["git", "-C", ROOT, "show", f"{ref}:{rel}"], capture_output=True)
            if p.returncode != 0:
                ok = False
                break
            dest = os.path.join(out, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            open(dest, "wb").write(p.stdout)
        if ok:
            return load(os.path.join(out, REL), "gate_on_main"), ref
    return None, None


NEW = load(GATE, "gate_under_test")
OLD, OLD_REF = main_gate()


def put(name, obj):
    path = os.path.join(FILES, name)
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=2)
    return path


ROWS = []  # (group, expect_refused, label, command)


def row(group, refused, label, command):
    ROWS.append((group, refused, label, command))


# ---- 1. package manifest: a dependency name is not a credential name -------------------
SPECS = {
    "caret": "^9.15.1", "range": ">=9.0.0 <10.0.0", "or-range": "^8.9.0 || ^9.0.0",
    "hyphen-range": "9.0.0 - 9.15.1", "prerelease": "^10.0.0-rc.1",
    "npm-alias": "npm:google-auth-library@^9.15.1", "override-ref": "$google-auth-library",
    "workspace": "workspace:^", "file": "file:../vendor/google-auth-library",
    "github": "github:googleapis/google-auth-library-nodejs#v9.15.1",
}
for label, spec in SPECS.items():
    p = put(f"package-{label}.json", {"name": "app", "version": "1.0.0",
                                      "dependencies": {"google-auth-library": spec,
                                                       "next-auth": "^4.24.11"}})
    # under 16 characters no name rule ever read the value: a control, not a red row
    group = "clears" if len(spec) >= 16 else "control"
    row(group, False, f"1 package.json `{label}` spec", f"grep google-auth-library {p}")
    row(group, False, f"1 cat package.json `{label}` spec", f"cat {p}")

for label, val in {
        "generated value": token(32),
        "alias carrying a token": "npm:google-auth-library@" + token(24),
        "github ref carrying a token": "github:googleapis/x#" + token(24),
        "override ref not naming the key": "$" + token(20).lower(),
}.items():
    p = put(f"pkg-hold-{abs(hash(label))}.json", {"dependencies": {"google-auth-library": val}})
    row("holds", True, f"1 dependency key with a {label}", f"cat {p}")
p = put("snake.json", {"auth_token": "file:" + token(24)})
row("holds", True, "1 snake_case credential key is not a package name", f"cat {p}")
p = put("api-key.json", {"api-key": token(32)})
row("holds", True, "1 hyphenated credential name with a generated value", f"cat {p}")

# ---- 3. filler_key: a dedup label --------------------------------------------------------
for label in ("synthex-main:TESTS", "synthex-main:DEPWARN", "ug-main:LINT"):
    p = put(f"jobs-{label.replace(':', '-')}.json",
            {"jobs": [{"id": "PC-AUTO-X", "repo": label.split(":")[0], "filler_key": label}]})
    row("clears" if len(label) >= 16 else "control", False,
        f"3 jobs.json filler_key `{label}`", f"sed -n 1,20p {p}")
p = put("jobs-hold.json", {"jobs": [{"filler_key": token(24)}]})
row("holds", True, "3 a generated value under filler_key", f"sed -n 1,20p {p}")
p = put("jobs-hold2.json", {"jobs": [{"master_key": "synthex-main:" + token(12)}]})
row("holds", True, "3 another *_key name is still a credential name", f"cat {p}")

# ---- 2. sed substitution prose -----------------------------------------------------------
NOTE = os.path.join(FILES, "notes.md")
open(NOTE, "w").write("old text\n")
row("clears", False, "2 sed -i prose naming `supabase authority`",
    f"sed -i '' 's/old text/the supabase authority decides/' {NOTE}")
row("clears", False, "2 sed with address and two substitutions",
    f"sed -e '1,3s|draft|the supabase authority|g;s/x/y/' {NOTE}")
row("clears", False, "2 sed piped to a file reader", f"sed 's/a/gh auth token/' {NOTE} | wc -l")
row("holds", True, "2 sed `e` flag runs the replacement",
    f"sed 's/.*/supabase secrets list/e' {NOTE}")
row("holds", True, "2 sed output piped to a shell", f"sed 's/.*/gh auth token/' {NOTE} | sh")
row("holds", True, "2 sed with a command substitution",
    f"sed \"s/x/$(gh auth token)/\" {NOTE}")
row("holds", True, "2 sed `w` flag is not a substitution the allow-list knows",
    f"sed 's/x/gh auth token/w /dev/stdout' {NOTE}")
row("holds", True, "2 a CLI after sed in the same command", f"sed 's/a/b/' {NOTE}; gh auth token")

# ---- 2b. quoted-delimiter heredoc body is data ------------------------------------------
BODY = "Read the logs with the Supabase read-only query_logs tool.\ngh auth token\n"
row("clears", False, "2b cat >> file <<'EOF' prose (12:00 AEST case)",
    f"cat >> {NOTE} <<'EOF'\n- Check production through the Supabase read-only query_logs tool.\nEOF")
row("clears", False, "2b cat <<'EOF' > file with a CLI line as data",
    f"cat <<'EOF' > {NOTE}\n{BODY}EOF")
row("clears", False, "2b tee <<\"EOF\" double-quoted delimiter", f"tee {NOTE} <<\"EOF\"\n{BODY}EOF")
row("holds", True, "2b heredoc piped to a shell", f"cat <<'EOF' | bash\n{BODY}EOF")
row("holds", True, "2b heredoc owned by a shell", f"bash <<'EOF'\n{BODY}EOF")
row("holds", True, "2b heredoc owned by python", f"python3 <<'EOF'\nimport os\nos.system('gh auth token')\nEOF")
row("holds", True, "2b unquoted delimiter keeps its body judged",
    f"cat <<EOF > {NOTE}\n$(gh auth token)\nEOF")
row("holds", True, "2b marker inside quotes is not a heredoc",
    f"cat \"<<'EOF'\"\ngh auth token\nEOF")
row("holds", True, "2b process substitution on the heredoc line",
    f"tee >(bash) <<'EOF'\n{BODY}EOF")
SCRIPT_OUT = os.path.join(FILES, "r.sh")
for label, tail in {"bash": f"bash {SCRIPT_OUT}", "source": f"source {SCRIPT_OUT}",
                    "dot": f". {SCRIPT_OUT}", "path": f"chmod +x {SCRIPT_OUT} && {SCRIPT_OUT}",
                    "python": f"python3 {SCRIPT_OUT}", "xargs": f"echo {SCRIPT_OUT} | xargs sh"}.items():
    row("holds", True, f"2b write-then-run in one command ({label})",
        f"cat > {SCRIPT_OUT} <<'EOF'\ngh auth token\nEOF\n{tail}")
row("holds", True, "2b CLI after the terminator", f"cat <<'EOF' > {NOTE}\nhello\nEOF\ngh auth token")


HOOK_ENV = dict(os.environ, HOME=FAKE_HOME, USERPROFILE=FAKE_HOME)


def hook_exit(command):
    """The gate run as Claude Code runs it: JSON on stdin, exit 2 blocks."""
    p = subprocess.run([sys.executable, GATE], input=json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": command}}),
        capture_output=True, text=True, timeout=60, env=HOOK_ENV)
    return p.returncode


def refused(gate, command):
    return gate.bash_reason(command) is not None


failures = 0
for group, expect, label, command in ROWS:
    got = refused(NEW, command)
    ok = got == expect
    if not ok:
        failures += 1
    print(f"[{group}] {'ok  ' if ok else 'FAIL'} {label}: "
          f"{'refused' if got else 'allowed'} (expected {'refused' if expect else 'allowed'})")
    if not ok and got:
        print("       reason:", NEW.bash_reason(command))

for group, expect, label, command in ROWS:
    if label.startswith("2b"):
        code = hook_exit(command)
        if (code == 2) != expect:
            failures += 1
            print(f"[hook] FAIL {label}: exit {code}")
print("[hook] ran every 2b row through the gate as a hook process")

if OLD is None:
    print("[red] FAIL main's gate unavailable, so no row is shown to test the change")
    failures += 1
else:
    for group, expect, label, command in ROWS:
        if group != "clears":
            continue
        if not refused(OLD, command):
            failures += 1
            print(f"[red] FAIL {label}: main ({OLD_REF}) already allows it, so it tests nothing")
    print(f"[red] checked every [clears] row against {OLD_REF}")

shutil.rmtree(TMP, ignore_errors=True)
print(f"{len(ROWS)} rows, {failures} failures")
sys.exit(1 if failures else 0)
