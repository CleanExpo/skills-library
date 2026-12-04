"""The shared sandbox of the pull-request owner suites (UNI-3748, spec section 13). Not a suite.

The suites run on the Mac mini, which is the real board host, so nothing here may reach the
real board, GitHub, Telegram or this account's state. Every test gets its own folder holding:

  * a copy of the scripts folder under test, with the board path rewritten to a temporary one
    (heartbeat, watcher stamp and the Mini pause file follow it);
  * a stand-in Telegram sender where the real one would be loaded from;
  * a temporary HOME with the repository's jobs_lock.py;
  * shims for gh, ssh, git push, launchctl, claude and codex first on PATH. gh answers from a
    JSON "world"; ssh runs the remote command here; anything else refuses with exit 97.

PR_OWNER_SCRIPTS names the scripts folder under test, so a suite can be run against the
unchanged scripts on main and be seen to fail there.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("PR_OWNER_SCRIPTS") or TESTS.parent / "scripts").resolve()
FIXTURES = TESTS / "fixtures" / "pr_owner"
BOARD_LINE = "BOARD = "  # the one line of board_outbox.py naming the board, whatever it names now
RECEIPT = "nexus/release-receipt"
CODEX_PASS = "PASS reviewer=codex review=0123456789ab"
PUBLISHER = 501
RA = "CleanExpo/RestoreAssist"
OLD = "2026-01-01T00:00:00Z"
MODULES = ("board_outbox", "bot_receipt", "pr_shepherd", "pr_merge_ready", "receipt_autopublish",
           "state_write", "shepherd_watch", "lane_registry", "tier_classify", "ci_mirror")

FAKE_GH = r'''
import json, os, subprocess, sys, time
ROOT = @ROOT@
RECEIPT, PUBLISHER, CODEX_PASS = "nexus/release-receipt", 501, "PASS reviewer=codex review=0123456789ab"
args = sys.argv[1:]
line = " ".join(a for a in args if not a.startswith("query="))
with open(os.path.join(ROOT, "gh.log"), "a") as f:
    f.write(line + "\n")
with open(os.path.join(ROOT, "world.json")) as f:
    world = json.load(f)
def out(x):
    print(json.dumps(x)); sys.exit(0)
def fail(why, code=1, body=""):
    sys.stdout.write(body); sys.stderr.write(why + "\n"); sys.exit(code)
for needle in world.get("hang", []):
    if needle in line:
        # a grandchild that keeps the pipes open, as a credential helper or proxy would
        child = subprocess.Popen(["/bin/sleep", "600"])
        with open(os.path.join(ROOT, "hang.pids"), "a") as f:
            f.write("%d\n" % child.pid)
        time.sleep(600)
for needle, seconds in world.get("slow", []):
    if needle in line:
        time.sleep(seconds)
for needle in world.get("fail", []):
    if needle in line:
        fail("gh: HTTP 502: " + needle)
def repo_of(name):
    for k, v in world["repos"].items():
        if k.lower() == name.lower():
            return v
    fail("gh: HTTP 404: no repository " + name)
def flag(*names):
    for i, a in enumerate(args):
        if a in names:
            return args[i + 1]
def sha_of(p):
    return p.get("github_head") or p["head"]
def receipts(p):
    kind = p.get("receipt")
    if not kind:
        return []
    return [{"context": RECEIPT, "state": "success" if kind in ("codex", "foreign") else kind,
             "description": CODEX_PASS if kind in ("codex", "foreign") else None,
             "created_at": p.get("receipt_at", "2026-01-01T00:00:00Z"),
             "creator": {"id": PUBLISHER if kind != "foreign" else 1, "login": "gate"}}]
def check_runs(p):
    return [{"name": c["name"], "status": c.get("status", "completed"),
             "conclusion": c.get("conclusion", "success") if c.get("status", "completed") == "completed" else None,
             "app": {"slug": c.get("app", "github-actions")}, "check_suite": {"id": c.get("suite", 1)}}
            for c in p.get("checks", [{"name": "build"}])]
def page_of(items, url):
    """The page GitHub gives for this URL: 30 an answer unless it asks for more."""
    q = dict(x.split("=", 1) for x in url.split("?", 1)[1].split("&")) if "?" in url else {}
    n, size = int(q.get("page", 1)), int(q.get("per_page", 30))
    return items[(n - 1) * size:n * size]
def statuses(p):
    """Newest first: `newer_statuses` of other checks stand above the receipt."""
    newer = [{"context": "ci/other-%d" % i, "state": "success", "description": "ok",
              "created_at": "2026-02-01T00:00:00Z", "creator": {"id": 7, "login": "ci"}}
             for i in range(p.get("newer_statuses", 0))]
    return newer + receipts(p)
def row(p):
    rollup = [{"name": c["name"], "status": c["status"].upper(), "conclusion": (c["conclusion"] or "").upper()}
              for c in check_runs(p)]
    rollup += [{"context": RECEIPT, "state": r["state"].upper()} for r in receipts(p)]
    return {"number": p["number"], "title": p.get("title", "A change"), "headRefOid": p["head"],
            "headRefName": p.get("branch", "feat/x"), "isDraft": p.get("draft", False),
            "author": {"login": p.get("author", "CleanExpo")}, "statusCheckRollup": rollup}
def open_rows(r):
    return [p for p in r["prs"] if p.get("state", "OPEN") == "OPEN" and not p.get("unlisted")]
def by_sha(r, sha):
    for p in r["prs"]:
        if sha_of(p) == sha:
            return p
    fail("gh: HTTP 404: no commit " + sha)
def by_number(r, n):
    for p in r["prs"]:
        if p["number"] == int(n):
            return p
    fail("gh: HTTP 404: no pull request " + str(n))

if args[0] == "api" and any(a in ("-X", "--method") or a.startswith("--method=")
                            or (a in ("-f", "-F") and args[1] != "graphql") for a in args):
    fail("gh shim: refused, a write: " + line, code=97)
if args[:2] == ["api", "user"]:
    out({"id": PUBLISHER})
if args[:2] == ["api", "graphql"]:
    field = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("query="))
    p = by_number(repo_of(field["owner"] + "/" + field["name"]), field["n"])
    thread = {"isResolved": False, "path": "app/x.ts", "line": 7,
              "comments": {"nodes": [{"author": {"login": "someone"}, "body": "Potential issue"}]}}
    out({"data": {"repository": {"pullRequest": {
        "state": p.get("state", "OPEN"), "isDraft": p.get("draft", False),
        "mergeStateStatus": p.get("merge_state", "CLEAN"), "headRefOid": sha_of(p),
        "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [thread] * p.get("threads", 0)}}}}})
if args[0] == "api" and args[1].startswith("repos/"):  # a write, as `api -X PUT`, is refused below
    url = args[1].split("?")[0].split("/")
    r = repo_of(url[1] + "/" + url[2])
    rest = url[3:]
    if rest[:2] == ["branches", "main"] and rest[2:] == ["protection", "required_status_checks"]:
        if r.get("answers_404"):
            fail("gh: %s (HTTP 404)" % r["answers_404"], body=json.dumps({"message": r["answers_404"]}))
        if r.get("required") is None:
            fail("gh: Branch not protected (HTTP 404)", body=json.dumps({"message": "Branch not protected"}))
        out({"contexts": r["required"], "checks": []})
    if rest[:2] == ["rules", "branches"]:
        out([])
    if rest[0] == "commits":
        sha = rest[1]
        main = r.get("main", "f" * 40)
        if sha == "main":
            out({"sha": main})
        if len(rest) == 2:
            out({"date": by_sha(r, sha).get("committed", "2026-01-01T00:00:00Z")})
        if sha == main and rest[2] == "check-runs":
            runs = r.get("main_runs", [{"name": "build", "status": "completed", "conclusion": "success"}])
            if "--jq" in args:  # the caller asks for the array alone: it gets one page of it
                out([{k: x.get(k) for k in ("name", "conclusion", "status")} for x in page_of(runs, args[1])])
            out({"total_count": r.get("main_total", len(runs)), "check_runs": page_of(runs, args[1])})
        if sha == main and rest[2] == "statuses":  # newest first, as GitHub gives them
            out(page_of(r.get("main_statuses", []), args[1]))
        p = by_sha(r, sha)
        if rest[2] == "statuses":
            out(page_of(statuses(p), args[1]))
        if rest[2] == "status":
            s = [{k: x[k] for k in ("context", "state", "description")} for x in receipts(p)]
            bad = any(x["state"] in ("failure", "error") for x in s)
            out({"state": "failure" if bad else "success" if s else "pending", "total_count": len(s), "statuses": s})
        if rest[2] == "check-runs":
            c = check_runs(p)
            out({"total_count": len(c), "check_runs": c})
    if rest[:2] == ["actions", "runs"] and len(rest) == 2:
        sha = args[1].split("head_sha=")[1].split("&")[0]
        w = r.get("main_workflows", []) if sha == r.get("main", "f" * 40) else by_sha(r, sha).get("runs", [])
        out({"total_count": len(w), "workflow_runs": w})
    if rest[:2] == ["actions", "runs"] and rest[3:] == ["jobs"]:
        for p in r["prs"]:
            if rest[2] in p.get("jobs", {}):
                j = p["jobs"][rest[2]]
                out({"total_count": len(j), "jobs": j})
        fail("gh: HTTP 404: no run " + rest[2])
    if rest[0] == "compare":
        p = by_sha(r, rest[1].split("...")[0])
        out({"n": p.get("behind", 0)})
    if rest[0] == "pulls" and len(rest) == 2:
        out({"association": by_number(r, rest[1]).get("assoc", "OWNER")})
if args[:2] == ["pr", "list"]:
    r = repo_of(flag("--repo", "-R"))
    out([row(p) for p in open_rows(r)][:int(flag("--limit"))])
if args[:2] == ["pr", "view"]:
    out({"state": by_number(repo_of(flag("--repo", "-R")), args[2]).get("state", "OPEN")})
if args[:2] == ["pr", "comment"]:
    sys.exit(0)
fail("gh shim: refused: " + line, code=97)
'''

FAKE_SSH = '''#!/bin/sh
# stand-in ssh: log, then run the remote command here, as the remote shell would
echo "$@" | /usr/bin/head -c 200 >> "@ROOT@/ssh.log"
echo >> "@ROOT@/ssh.log"
if [ -e "@ROOT@/ssh.down" ]; then echo "ssh: connect to host mini port 22: Operation timed out" >&2; exit 255; fi
if [ -e "@ROOT@/ssh.hang" ]; then /bin/sleep 600 & /bin/sleep 600; fi
if [ -e "@ROOT@/ssh.empty" ]; then exit 0; fi
while [ "$1" = "-o" ]; do shift 2; done
shift
exec /bin/sh -c "$*"
'''

FAKE_TELEGRAM = '''import json
ROOT = @ROOT@
def telegram(text):
    try:
        mode = open(ROOT + "/telegram.mode").read().strip()
    except OSError:
        mode = "ok"
    with open(ROOT + "/telegram.log", "a") as f:
        f.write(json.dumps({"text": text, "mode": mode}) + "\\n")
    if mode == "ok":
        return True, "sent"
    if mode == "noenv":
        return False, "no hermes env"
    return False, "send failed: URLError"
'''

REFUSE = '#!/bin/sh\necho "$0 $*" >> "@ROOT@/refused.log"\necho "shim: refused: $0" >&2\nexit 97\n'


PR_ID = "PR-OWNER-CLEANEXPO-RESTOREASSIST-2715"
MERGE_ID = "MAC-MERGE-READY-RESTOREASSIST-2715"
RECEIPT_ID = "MAC-RECEIPT-RESTOREASSIST-2715"
GATE_MARK = '''import sys
with open(%r, "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
print("attested")
'''


def hold(kind="review", head="a" * 40, ident="h1"):
    return {"hold_id": ident, "head": head, "kind": kind, "link": "https://example.test/review/" + ident,
            "recorded_by": "captain", "recorded_at": OLD, "passed_head": None, "clear_link": None,
            "cleared_at": None}


def pr_card(*holds, step=None, card_id=PR_ID, url="https://github.com/%s/pull/2715" % RA):
    founder = None if step is None else {"text": step, "recorded_by": "captain", "recorded_at": OLD,
                                         "cleared_at": None}
    return {"id": card_id, "title": "owner record", "status": "todo", "url": url, "schema": 1,
            "holds": list(holds),
            "founder_step": founder}


def merge_row(card_id=MERGE_ID, number=2715, **kw):
    """A plain ready card already standing on the board."""
    return dict({"id": card_id, "title": "ready", "status": "todo", "needs_phill": True, "head": "a" * 40,
                 "note": "READY", "url": "https://github.com/%s/pull/%d" % (RA, number)}, **kw)


def ps(*args):
    """What /bin/ps printed, or None where it may not be asked (a Codex sandbox refuses it)."""
    try:
        r = subprocess.run(["/bin/ps", *args], capture_output=True, text=True)
    except OSError:
        return None
    if r.returncode == 0:
        return r.stdout
    # `-p` answers 1 and nothing at all when there is no such process; anything else is no answer
    return "" if args[0] == "-p" and r.returncode == 1 and not r.stderr.strip() else None


def exists(pid, signal_to=os.kill):
    """Whether the kernel still knows this process (or group). It can only over-report."""
    try:
        signal_to(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


class PlantingFailed(Exception):
    """A mutant whose text is not in the script. Deliberately not an AssertionError: a mutant is
    counted as seen red by catching one, so a plant that missed would otherwise count as red."""


class Sandbox:
    """One test's whole world. `case` is the TestCase, which cleans it up."""

    def __init__(self, case, scripts: Path = SCRIPTS):
        self.root = Path(tempfile.mkdtemp(prefix="pr-owner-")).resolve()
        self.groups = set()  # process groups run() started that still had members when it returned
        case.addCleanup(self.close)
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        self.ops = self.root / "ops"
        self.skills = self.root / "skills"
        self.scripts = self.skills / "pr-release-gate" / "scripts"
        self.state = self.home / ".local/state/pr-shepherd"
        self.board = self.ops / "jobs.json"
        for d in (self.bin, self.ops, self.home / ".local/bin", self.root / "tmp", self.skills / "guardian/scripts"):
            d.mkdir(parents=True, exist_ok=True)
        shutil.copytree(scripts, self.scripts, ignore=shutil.ignore_patterns("__pycache__", "*.bak*"))
        lock = scripts.parents[1] / "guardian" / "scripts" / "jobs_lock.py"
        shutil.copy2(lock, self.home / ".local/bin/jobs_lock.py")
        shutil.copy2(lock, self.skills / "guardian/scripts/jobs_lock.py")
        self.put(self.skills / "guardian/scripts/jev-cap-watcher.py", FAKE_TELEGRAM, repr(str(self.root)))
        self.point_board()
        # repository discovery globs volumes of this machine by name: send those here too
        found = self.scripts / "receipt_autopublish.py"
        found.write_text(found.read_text().replace('"/Volumes/', '"%s/Volumes/' % self.root))
        self.seed()
        self.world = {"repos": {RA: {"prs": [], "required": [RECEIPT]}}}
        self.save_world()
        # No stand-in names the interpreter in its `#!` line: that line is cut at the first space,
        # and a runner's virtual environment here sits in a folder whose name holds spaces.
        self.put(self.root / "gh_stand_in.py", FAKE_GH, repr(str(self.root)))
        self.put(self.bin / "gh", '#!/bin/sh\nexec "%s" "@ROOT@/gh_stand_in.py" "$@"\n' % sys.executable,
                 str(self.root), mode=0o755)
        self.put(self.bin / "ssh", FAKE_SSH, str(self.root), mode=0o755)
        for name in ("launchctl", "claude", "codex"):
            self.put(self.bin / name, REFUSE, str(self.root), mode=0o755)
        self.put(self.bin / "git", '#!/bin/sh\nfor a in "$@"; do if [ "$a" = "push" ]; then\n'
                 '  echo "git $*" >> "@ROOT@/refused.log"; echo "shim: refused: git" >&2; exit 97; fi; done\n'
                 'exec /usr/bin/git "$@"\n',
                 str(self.root), mode=0o755)
        self.put(self.bin / "python3", '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable, "", mode=0o755)
        # The wrapper sets PATH itself, so the shims are put back by the interpreter it is given.
        self.put(self.bin / "shepherd-python", '#!/bin/sh\nPATH="@ROOT@/bin:/usr/bin:/bin"; export PATH\n'
                 'exec "%s" "$@"\n' % sys.executable, str(self.root), mode=0o755)

    def close(self):
        self.kill_strays()
        for p in self.root.rglob("*"):
            if p.is_dir() and not p.is_symlink():
                p.chmod(0o700)
        shutil.rmtree(self.root, True)

    def point_board(self):
        """The copy under test names the temporary board. An export whose board line was already
        redirected by hand is taken too; a copy without exactly one such line is refused."""
        lines = [x for x in (self.scripts / "board_outbox.py").read_text().split("\n") if x.startswith(BOARD_LINE)]
        if len(lines) != 1:
            raise PlantingFailed("planting failed: %d board lines in board_outbox.py, wanted 1" % len(lines))
        self.edit("board_outbox.py", "\n" + lines[0] + "\n", "\nBOARD = %r\n" % str(self.board))

    def hung_children(self):
        """The grandchildren the hanging stand-ins started that are still running."""
        alive = []
        for line in self.log("hang.pids"):
            said = ps("-p", line, "-o", "command=")
            if said is None:  # ps refused: ask the kernel, giving a killed child a moment to be reaped
                limit = time.monotonic() + 2
                while exists(int(line)) and time.monotonic() < limit:
                    time.sleep(0.05)
                said = "sleep 600" if exists(int(line)) else ""
            if "sleep 600" in said:
                alive.append(int(line))
        return alive

    def kill_strays(self):
        """Kill any process still running from this sandbox (a detached lane outlives its parent).

        First the process groups run() itself started, which needs no process list. Then the
        recorded hanging grandchildren. Then, where ps answers, every process naming this sandbox,
        with its group. Where ps is refused that last sweep cannot be made: a detached process
        that records no pid is left to the sandbox that refused ps."""
        for group in sorted(self.groups):
            try:
                os.killpg(group, signal.SIGKILL)
            except OSError:
                pass
        self.groups.clear()
        for pid in self.hung_children():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        for line in (ps("-axo", "pid=,command=") or "").splitlines():
            pid, _, command = line.strip().partition(" ")
            if str(self.root) in command and int(pid) != os.getpid():
                try:
                    os.killpg(os.getpgid(int(pid)), signal.SIGKILL) if os.getpgid(int(pid)) != os.getpgrp() \
                        else os.kill(int(pid), signal.SIGKILL)
                except OSError:
                    pass

    @staticmethod
    def put(path, text, root, mode=0o644):
        path.write_text(text.replace("@ROOT@", root))
        path.chmod(mode)

    def edit(self, script, old, new, count=1):
        """Rewrite one thing in the sandbox's copy of a script: planting, never on the real file."""
        p = self.scripts / script
        text = p.read_text()
        if text.count(old) != count:
            raise PlantingFailed("planting failed: %r appears %d times in %s, wanted %d"
                                 % (old, text.count(old), script, count))
        p.write_text(text.replace(old, new))

    def env(self, **extra):
        env = {"HOME": str(self.home), "PATH": "%s:/usr/bin:/bin" % self.bin, "TMPDIR": str(self.root / "tmp"),
               "BOARD_SSH_HOST": "owner-test.invalid", "PYTHONDONTWRITEBYTECODE": "1",
               "LANG": "en_AU.UTF-8", "PR_OWNER_SANDBOX": str(self.root),
               # should a path ever reach the real sender, it answers "not sent" under this
               "JEV_WATCH_DRY": "1"}
        env.update(extra)
        return {k: v for k, v in env.items() if v is not None}

    def run(self, argv, timeout=120, **extra):
        """A time limit kills the whole group: a limit that killed only the first child would
        wait here on whatever it left holding the pipes."""
        argv = [str(a) for a in argv]
        p = subprocess.Popen(argv, env=self.env(**extra), cwd=str(self.root), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            self.kill_strays()
            p.communicate(timeout=30)
            raise
        # a group with members left keeps its number, so it is safe to kill at cleanup; an empty
        # one is forgotten, because its number may be given to another process
        if exists(p.pid, os.killpg):
            self.groups.add(p.pid)
        return subprocess.CompletedProcess(argv, p.returncode, out, err)

    def py(self, script, *args, **kw):
        return self.run([sys.executable, self.scripts / script, *args], **kw)

    def wrapper(self, repos="%s:/nowhere" % RA, timeout=120, **extra):
        """pr_shepherd_all.sh as launchd runs it. repos=None runs it with its own repo list."""
        extra = dict({"SHEPHERD_SCRIPTS": str(self.scripts), "SHEPHERD_PYTHON": str(self.bin / "shepherd-python"),
                      "SHEPHERD_REPOS": repos}, **extra)
        return self.run(["/bin/bash", self.scripts / "pr_shepherd_all.sh"], timeout=timeout, **extra)

    def checkout(self, folder, origin):
        """A checkout under the temporary HOME whose origin is github.com/<origin>."""
        path = self.home / folder
        for argv in (["git", "init", "-q", path],
                     ["git", "-C", path, "remote", "add", "origin", "https://github.com/%s.git" % origin]):
            r = self.run(argv)
            if r.returncode:
                raise AssertionError("could not make the checkout: " + r.stderr)
        return path

    def report(self):
        p = self.state / "latest.txt"
        return p.read_text() if p.is_file() else ""

    def view(self):
        p = self.state / "view.md"
        return p.read_text() if p.is_file() else ""

    def heartbeat(self):
        p = self.ops / "pr-owner" / "heartbeat.json"
        return json.loads(p.read_text()) if p.is_file() else None

    def local_receipt(self):
        """A local clone whose worktree holds a receipt, and a stand-in gate that records each
        attest. Returns (clone, head, attest log)."""
        local = self.root / "local"
        git = ["git", "-C", local, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        for argv in (["git", "init", "-q", local], git + ["commit", "-q", "--allow-empty", "-m", "one"]):
            r = self.run(argv)
            if r.returncode:
                raise AssertionError("could not make the local clone: " + r.stderr)
        head = self.run(git + ["rev-parse", "HEAD"]).stdout.strip()
        (local / ".git/pr-release-gate.json").write_text("{}")
        gate = self.home / ".claude/skills/pr-release-gate/scripts/pr_release_gate.py"
        gate.parent.mkdir(parents=True)
        log = self.root / "attest.log"
        gate.write_text(GATE_MARK % str(log))
        return local, head, log

    def shepherd(self, local="/nowhere", *args, repo=RA, **env):
        """pr_shepherd.py for one repo."""
        return self.py("pr_shepherd.py", "--repo", repo, "--local", local, *args, **env)

    # ---- the board and the world ---------------------------------------------------------

    def seed(self, *rows):
        self.board.write_text(json.dumps({"jobs": [{"id": "MAC-OTHER-1", "title": "unrelated", "status": "todo"},
                                                   *rows]}))

    def rows(self):
        return {j["id"]: j for j in json.loads(self.board.read_text())["jobs"]}

    def todo_ids(self):
        return sorted(i for i, j in self.rows().items() if j.get("status") == "todo")

    def save_world(self):
        (self.root / "world.json").write_text(json.dumps(self.world))

    def prs(self, *prs, repo=RA, **repo_fields):
        r = self.world["repos"].setdefault(repo, {"required": [RECEIPT]})
        r["prs"] = list(prs)
        r.update(repo_fields)
        self.save_world()

    def flag(self, name, on=True):
        p = self.root / name
        if on:
            p.write_text("")
        elif p.exists():
            p.unlink()

    def log(self, name):
        p = self.root / name
        return p.read_text().splitlines() if p.is_file() else []

    def messages(self):
        return [json.loads(line) for line in self.log("telegram.log")]

    def load(self, case, *names):
        """Import modules from the sandbox copy, in this process, with HOME and PATH faked."""
        patch = mock.patch.dict(os.environ, self.env(), clear=True)
        patch.start()
        case.addCleanup(patch.stop)
        saved = {m: sys.modules.pop(m) for m in MODULES if m in sys.modules}

        def restore():
            for m in MODULES:
                sys.modules.pop(m, None)
            sys.modules.update(saved)
        case.addCleanup(restore)
        sys.path.insert(0, str(self.scripts))
        case.addCleanup(sys.path.remove, str(self.scripts))
        out = []
        for name in names:
            spec = importlib.util.spec_from_file_location(name, self.scripts / (name + ".py"))
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            out.append(mod)
        return out[0] if len(out) == 1 else out


def pr(number=2715, head="a" * 40, **kw):
    """A world PR: green and unsigned unless told otherwise."""
    return dict({"number": number, "head": head}, **kw)


def ready(number=2715, head="a" * 40, **kw):
    """A PR the shared rule passes: green, a Codex receipt from the gate publisher, merge state CLEAN."""
    return pr(number, head, **dict({"receipt": "codex"}, **kw))


def red(number=2715, head="a" * 40, run_id="900", conclusion="failure", actor="User", attempt=1,
        runner="r1", steps=5, **kw):
    """A PR with one failed workflow run and its job."""
    return pr(number, head, **dict({
        "checks": [{"name": "build", "conclusion": "failure"}], "merge_state": "BLOCKED",
        "runs": [{"id": int(run_id), "name": "CI", "status": "completed", "conclusion": conclusion,
                  "workflow_id": 7, "check_suite_id": 1, "created_at": OLD, "run_attempt": attempt,
                  "triggering_actor": {"type": actor}}],
        "jobs": {run_id: [{"conclusion": "failure", "name": "build", "run_attempt": attempt,
                           "runner_name": runner, "steps": [{}] * steps}]}}, **kw))
