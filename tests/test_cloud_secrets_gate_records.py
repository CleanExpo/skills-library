#!/usr/bin/env python3
"""Controls for two false-alarm kinds in cloud_secrets_gate.py, seen 27/11/2026.

A NEXUS outcome-log prototype could not read the estate's own records:

  1. donectl's runtime records carry `identity_key`, written by donectl.identity_key()
     as `<branch>@<realpath of the git dir>`. The name ends in KEY, so any value of 16+
     characters was refused, and every python3 read of a record was blocked.
  2. A JSONL log whose rows carry `key: diag:<task_id>:<i>:<j>` was refused the same
     way. Worse, the refusal blamed the wrong command. The gate's shell reader did not
     end a command at a line break, so the word after one (`done`, or the first word
     of a heredoc line) was read as the command that would print the next line's
     file, and text inside `cat <<'EOF'` was read as files cat would print.

Groups, printed with each case so a run against the old gate reads at a glance:

  [clears]  ordinary work the old gate refused. Exits 2 before this change, 0 after.
  [holds]   what must not move. A credential-shaped value under these exact names, or
            a heredoc that can still reach a file, is refused before and after.

Every secret-shaped value is generated when the suite runs, from a fixed seed, and
names that carry a credential word are assembled from pieces, as the other gate
suites do, so this file is readable under the gate it tests.
"""
import json, os, random, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TREE_GATE = os.path.join(os.path.dirname(HERE), "hooks", "PreToolUse", "cloud_secrets_gate.py")
GATE = os.environ.get("GATE_PATH") or TREE_GATE
TMP = os.path.realpath(tempfile.mkdtemp(prefix="gate-records-"))
FAKE_HOME = os.path.join(TMP, "home")
os.makedirs(FAKE_HOME)

rng = random.Random(20261127)
MIXED = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
NOT_IN_A_FIXTURE = ("your", "my", "the", "example", "sample", "dummy", "placeholder",
                    "change", "replace", "redacted", "real", "fake", "test", "insert",
                    "todo", "tbd", "xxx", "abc123", "foo", "bar", "s3cret", "password",
                    "hunter")


def token(n=24):
    while True:
        t = "".join(MIXED[rng.getrandbits(16) % len(MIXED)] for _ in range(n))
        if (any(c.isdigit() for c in t) and any(c.isalpha() for c in t)
                and len(set(t)) >= 10
                and not any(w in t.lower() for w in NOT_IN_A_FIXTURE)):
            return t


def n(*parts):
    return "".join(parts)


IDENTITY_KEY = n("identity", "_key")
KEY = n("k", "ey")


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                            GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t",
                            GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                            GIT_COMMITTER_EMAIL="t@t"))


# A real repository with a linked worktree, laid out the way donectl keeps its records:
# <repo>/.git/worktrees/<wt>/donectl-runtime/<work>/<contract>/records/<sha>.json.
# The branch carries an 8-character hex run on purpose: estate worktree branches do
# (mesh/RA-8426-68829c09), and a value rule alone reads that as generated.
REPO = os.path.join(TMP, "repo")
os.makedirs(REPO)
git("init", "-q", "-b", "main", cwd=REPO)
open(os.path.join(REPO, "f"), "w").write("x\n")
git("add", "f", cwd=REPO)
git("commit", "-q", "-m", "init", cwd=REPO)
BRANCH = "mesh/RA-8426-68829c09"
WT = os.path.join(TMP, "wt-68829c09")
git("worktree", "add", "-q", "-b", BRANCH, WT, cwd=REPO)
GIT_DIR = os.path.realpath(os.path.join(REPO, ".git", "worktrees", "wt-68829c09"))
assert os.path.isfile(os.path.join(GIT_DIR, "HEAD")), GIT_DIR
RECORDS = os.path.join(GIT_DIR, "donectl-runtime", "w-1", "c-1", "records")
os.makedirs(RECORDS)

_count = [0]


def record(identity, name=IDENTITY_KEY):
    _count[0] += 1
    sha = "%064x" % _count[0]
    path = os.path.join(RECORDS, sha + ".json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"work_id": "w-1", name: identity, "verdict": "pass"}, fh, indent=1)
    return path


def put(name, text):
    _count[0] += 1
    path = os.path.join(TMP, "%03d-%s" % (_count[0], name))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def jsonl(*keys):
    rows = [{"kind": "attempt", KEY: k, "source": "diagnostic_loop", "verdict": "fail"}
            for k in keys]
    return put("diagnostic.jsonl", "".join(json.dumps(r) + "\n" for r in rows))


def py_read(path):
    return "Bash", {"command": "python3 -c \"import json; print(json.load(open('%s'))"
                               "['verdict'])\"" % path}


def bash(command):
    return "Bash", {"command": command}


# A planted credential store: one env-style line with a generated token value.
STORE = put("settings.txt", "PORT=3000\n" + n("API_", "TOK", "EN") + "=" + token(32) + "\n")

CASES = []


def case(group, expect, label, probe):
    CASES.append((group, expect, label, probe))


# --- 1. donectl identity_key ---------------------------------------------------------
case("clears", 0, "python3 reads a donectl record whose identity_key is branch@git_dir",
     py_read(record("%s@%s" % (BRANCH, GIT_DIR))))
case("clears", 0, "Read of the same record",
     ("Read", {"file_path": record("%s@%s" % (BRANCH, GIT_DIR))}))
case("clears", 0, "identity_key of the main checkout (branch main @ <repo>/.git)",
     py_read(record("main@%s" % os.path.realpath(os.path.join(REPO, ".git")))))
case("holds", 2, "identity_key holding a planted token",
     py_read(record(token(32))))
case("holds", 2, "identity_key: a token as the branch, in front of a real git dir",
     py_read(record("%s@%s" % (token(24), GIT_DIR))))
case("holds", 2, "identity_key: a real branch name in front of a folder that does not exist",
     py_read(record("%s@%s" % (BRANCH, os.path.join(TMP, "gone", token(12))))))
case("holds", 2, "identity_key: a real branch in front of a folder that is not a git dir",
     py_read(record("%s@%s" % (BRANCH, TMP))))
case("holds", 2, "identity_key: a branch that does not exist in that git dir",
     py_read(record("%s@%s" % ("fix/" + token(16), GIT_DIR))))
case("holds", 2, "the origin check is for identity_key only: api_key with the same value",
     py_read(record("%s@%s" % (BRANCH, GIT_DIR), name=n("api", "_key"))))

# Review of b4f27dac: each of these passed on that head. A git dir is only a git dir when
# its refs and objects are there, and a branch only exists when its ref names an object.
FAKE_GD = os.path.join(TMP, "fake-git-dir")
os.makedirs(FAKE_GD)
FAKE_BRANCH = token(24)
open(os.path.join(FAKE_GD, "HEAD"), "w").write("ref: refs/heads/%s\n" % FAKE_BRANCH)
case("holds", 2, "identity_key: a folder holding only a HEAD file that names the branch",
     py_read(record("%s@%s" % (FAKE_BRANCH, FAKE_GD))))
PACKED_GD = os.path.join(TMP, "packed-git-dir")
os.makedirs(os.path.join(PACKED_GD, "refs"))
os.makedirs(os.path.join(PACKED_GD, "objects"))
PACKED_BRANCH = token(24)
open(os.path.join(PACKED_GD, "HEAD"), "w").write("ref: refs/heads/main\n")
open(os.path.join(PACKED_GD, "packed-refs"), "w").write("garbage refs/heads/%s\n" % PACKED_BRANCH)
case("holds", 2, "identity_key: a malformed packed-refs line names the branch",
     py_read(record("%s@%s" % (PACKED_BRANCH, PACKED_GD))))
# NAMED LIMIT, kept visible on purpose: a branch really created with a token's text is
# cleared. To name a branch after a secret the agent must already hold the secret, so
# nothing is printed that it did not know; the gate's comment above is_named_identifier
# says so. This case pins the behaviour so a change to it is a deliberate one.
PLANTED = token(24)
git("branch", PLANTED, cwd=REPO)
case("limit", 0, "identity_key: a branch really created with a token's text (named limit)",
     py_read(record("%s@%s" % (PLANTED, os.path.realpath(os.path.join(REPO, ".git"))))))

# --- 2. the outcome log's `key` field ------------------------------------------------
# A `diag:` row is cleared only where diagnostic_loop's own ledger for that task exists
# (the gate runs with HOME=FAKE_HOME here), and only when it is a real ledger.
LEDGER = os.path.join(FAKE_HOME, ".unite-group", "agent-reliability", "runs")
os.makedirs(LEDGER)


def ledger(task_id, body=None):
    if body is None:
        body = json.dumps({"schema": 1, "task_id": task_id, "status": "ACTIVE",
                           "created_at": "2026-11-27T05:00:00.123456+00:00", "attempts": []})
    with open(os.path.join(LEDGER, task_id + ".json"), "w") as fh:
        fh.write(body)


for t in ("UNI-3365", "RA-8100", "carsi-ci-flake", "RA-8426-merge-gate-3cf4560f"):
    ledger(t)
LOG = jsonl("diag:UNI-3365:0:1", "diag:RA-8100:2:0", "diag:carsi-ci-flake:1:3")
case("clears", 0, "grep -c on a JSONL log whose key is diag:<task>:<i>:<j>, tasks in the ledger",
     bash("grep -c attempt " + LOG))
case("clears", 0, "a while loop over the log, closed by done",
     bash("while read -r line; do\n  echo \"$line\" | head -c 20\ndone < " + LOG))
case("clears", 0, "cat >> README.md with a quoted heredoc that names the log",
     bash("cat >> %s <<'EOF'\nThe log lives at %s and is append-only\nEOF" % (os.path.join(TMP, "README.md"), LOG)))
case("clears", 0, "key diag:<task id with a hex run>:i:j, and that task has a ledger",
     bash("grep -c attempt " + jsonl("diag:RA-8426-merge-gate-3cf4560f:0:1")))
case("holds", 2, "key holding diag: around a planted token",
     bash("grep -c attempt " + jsonl("diag:%s:0:1" % token(24))))
case("holds", 2, "key holding a planted token on its own",
     bash("grep -c attempt " + jsonl(token(24))))
case("holds", 2, "the same shape of task id with no ledger on this machine",
     bash("grep -c attempt " + jsonl("diag:RA-8426-merge-gate-%s:0:1" % "9be07a1d")))
case("holds", 2, "a dotted task id cannot point the ledger lookup elsewhere",
     bash("grep -c attempt " + jsonl("diag:..%s:0:1" % token(20))))
case("holds", 2, "key holding a long passphrase-like value (not the diag shape)",
     bash("grep -c attempt " + jsonl("correct-horse-battery-staple-river")))
# Review of b4f27dac: each of these passed on that head.
case("holds", 2, "a passphrase in the diag form, with no ledger",
     bash("grep -c attempt " + jsonl("diag:correct-horse-battery-staple-river:0:1")))
EMPTY = token(24)
ledger(EMPTY, body="")
case("holds", 2, "a token in the diag form beside an EMPTY ledger file",
     bash("grep -c attempt " + jsonl("diag:%s:0:1" % EMPTY)))
FOREIGN = token(24)
ledger(FOREIGN, body=json.dumps({"schema": 1, "task_id": "someone-else",
                                 "created_at": "2026-11-27T05:00:00+00:00"}))
case("holds", 2, "a token in the diag form beside a ledger for another task",
     bash("grep -c attempt " + jsonl("diag:%s:0:1" % FOREIGN)))

# --- 3. line breaks and heredocs in the shell reader ---------------------------------
case("clears", 0, "done, then wc -l on a store on the next line (wc only counts)",
     bash("for i in 1 2; do\n  echo $i\ndone\nwc -l " + STORE))
case("clears", 0, "do on one line, wc -l on a store on the next (was refused as `do`)",
     bash("for i in 1 2; do\n  wc -l %s\ndone" % STORE))
case("clears", 0, "cd, a quoted heredoc to tee -a naming the log, then git status",
     bash("cd %s && tee -a notes.md >/dev/null <<\"EOF\"\nsee %s for rows\nEOF\n"
          "git status --short" % (TMP, LOG)))
# Deliberate over-block, kept: a heredoc body line is still judged as a command. Making
# cat/tee bodies inert was tried and reverted (write-then-run went through), so a body
# that NAMES a real credential store by path is still refused. The refusal now names
# the line's own first word, not `cat` or `done`.
case("holds", 2, "a quoted heredoc to cat that names a store by path (kept over-block)",
     bash("cat > %s <<'EOF'\nNever print %s to the terminal\nEOF" % (os.path.join(TMP, "note.md"), STORE)))
case("holds", 2, "done, then grep on a store on the next line: grep prints it",
     bash("for i in 1 2; do\n  echo $i\ndone\ngrep -c PORT " + STORE))
case("holds", 2, "done < store feeds the loop body the store",
     bash("while read -r l; do echo \"$l\"; done < " + STORE))
case("holds", 2, "an UNQUOTED heredoc to cat runs $(...) inside it",
     bash("cat > %s <<EOF\n$(cat %s)\nEOF" % (os.path.join(TMP, "x.md"), STORE)))
case("holds", 2, "a quoted heredoc to cat, piped to bash",
     bash("cat <<'EOF' | bash\ncat %s\nEOF" % STORE))
case("holds", 2, "a quoted heredoc written to a script that the same command runs",
     bash("cat > %s <<'EOF'\ncat %s\nEOF\nbash %s" % (os.path.join(TMP, "s.sh"), STORE,
                                                     os.path.join(TMP, "s.sh"))))
case("holds", 2, "a quoted heredoc to python3 that opens a store",
     bash("python3 - <<'EOF'\nprint(open('%s').read())\nEOF" % STORE))
case("holds", 2, "cat reads a store named on the heredoc's own line",
     bash("cat %s - <<'EOF'\nhello\nEOF" % STORE))
# Review of b4f27dac: each of these passed on that head. A line break after an operator
# still waiting for its operand, or inside quotes, does not end the command.
case("holds", 2, "cat <, then the store on the next line",
     bash("cat <\n" + STORE))
case("holds", 2, "done <, then the store on the next line",
     bash("while read -r l; do echo \"$l\"; done <\n" + STORE))
case("holds", 2, "a quoted argument of punctuation and a line break, then the store",
     bash("cat '>\n' " + STORE))
case("holds", 2, "a pipe at the end of a line, then the reader on the next",
     bash("echo x |\ncat " + STORE))
case("holds", 2, "a backslash-continued line still reads as one command",
     bash("cat \\\n  " + STORE))


def run(tool, tool_input):
    payload = json.dumps({"tool_name": tool, "tool_input": tool_input})
    env = dict(os.environ, HOME=FAKE_HOME, USERPROFILE=FAKE_HOME)
    p = subprocess.run([sys.executable, GATE], input=payload, capture_output=True,
                       text=True, timeout=120, env=env)
    return p.returncode, (p.stderr or "")


failed = 0
for group, expect, label, (tool, tool_input) in CASES:
    rc, err = run(tool, tool_input)
    ok = rc == expect
    failed += not ok
    print("%s [%s] %s -> exit %d (want %d)" % ("PASS" if ok else "FAIL", group, label, rc, expect))
    if not ok and err:
        print("      " + err.splitlines()[0][:300])
print("\n%d/%d passed" % (len(CASES) - failed, len(CASES)))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)
