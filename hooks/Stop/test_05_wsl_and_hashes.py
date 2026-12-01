"""Grill 17 Q4 (07/11/2026): WSL commits and paths, and labelled file hashes.

WSL is played by this machine's own bash with HOME in a temporary folder, so the scripts sent
to WSL really run, against real git repositories, on a machine without WSL. The last part runs
the hook's own main(), so a rule that is written but not wired in fails here.
Run: python hooks/Stop/test_05_wsl_and_hashes.py
"""
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

spec = importlib.util.spec_from_file_location(
    "cv", pathlib.Path(__file__).resolve().parent / "05_claim_verifier.py")
cv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cv)

# On Windows a bare `bash` can be WSL itself, with the real home folder.
GIT_BASH = pathlib.Path(r"C:\Program Files\Git\bin\bash.exe")
BASH = (str(GIT_BASH) if GIT_BASH.is_file() else None) if sys.platform == "win32" else shutil.which("bash")
if not BASH:
    print("FAIL: no bash here to play WSL (on Windows: Git Bash)")
    sys.exit(1)

real_run = subprocess.run
work = tempfile.TemporaryDirectory()
HOME = pathlib.Path(work.name) / "home"
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "MSYS"))}
ENV.update(HOME=HOME.as_posix(), USERPROFILE=str(HOME), GIT_CONFIG_NOSYSTEM="1",
           GIT_CONFIG_GLOBAL=os.devnull)
DIGEST = "242c452440a36ca7"
WSL_FILE = "~/real/absent-from-windows-wsl-test-3642.md"
calls = []


def git(where, *args):
    r = real_run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(where), *args],
                 env=ENV, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def repo(rel):
    d = HOME / rel
    d.mkdir(parents=True)
    git(d, "init", "-q")
    git(d, "commit", "-q", "--allow-empty", "-m", rel)
    return git(d, "rev-parse", "HEAD")


def wsl_is_this_bash(argv, timeout=None, **kw):
    calls.append(argv)
    if argv[:4] == ["wsl.exe", "-e", "bash", "-c"]:
        return real_run([BASH, "-c", *argv[4:]], env=ENV, capture_output=True, timeout=60)
    return subprocess.CompletedProcess(argv, 1, "", "")


failures = []


def check(ok, label):
    print(f"{'PASS' if ok else 'FAIL'} | {label}")
    if not ok:
        failures.append(label)


def wsl_calls():
    return [c for c in calls if c[0] == "wsl.exe"]


def fresh(run=wsl_is_this_bash):
    calls.clear()
    cv._wsl_left, cv.subprocess.run = cv.WSL_SECONDS, run


def has(sha, *places):
    fresh()
    return cv.wsl_sha_resolves(sha, places)


SHA, TOP = repo("agent-work/skills-library-main"), repo("top")
OTHER = repo("other")
(HOME / "top" / "sub").mkdir()
(HOME / "top" / "run.sh").write_text("x", encoding="utf-8")
TREE = git(HOME / "top", "rev-parse", "HEAD^{tree}")
git(HOME / "top", "worktree", "add", "-q", "--detach", str(HOME / "linked"))
git(HOME / "linked", "commit", "-q", "--allow-empty", "-m", "linked")
LINKED = git(HOME / "linked", "rev-parse", "HEAD")
(HOME / "real").mkdir()
(HOME / "real" / pathlib.PurePosixPath(WSL_FILE).name).write_text("x", encoding="utf-8")

for label, sha, places in (
        ("a commit in the one place named", TOP, ["~/top"]), ("its short form", TOP[:8], ["~/top"]),
        ("a commit in the last of many places", SHA, ["~/none", "~/top", "~/agent-work/skills-library-main"]),
        ("a place given without ~", TOP, [(HOME / "top").as_posix()]),
        ("a folder inside the repository", TOP, ["~/top/sub"]),
        ("a file inside the repository", TOP, ["~/top/run.sh"]),
        ("a file there that is now gone", TOP, ["~/top/gone.sh"]),
        ("a linked worktree", LINKED, ["~/linked"])):
    check(has(sha, *places) and len(wsl_calls()) == 1, f"[positive control] {label} resolves, in one call")
for label, sha, places in (
        ("a made-up commit", "deadbeef" * 5, ["~/top", "~/other"]), ("a made-up short commit", "0d0fa08d", ["~/top"]),
        ("a commit held only where nothing pointed", OTHER, ["~/top"]),
        ("a commit, asked about in a folder that is no repository", TOP, ["~/real"]),
        ("a commit, asked about in a place that is not there", TOP, ["~/no/such/place"]),
        ("a tree, which is not a commit", TREE, ["~/top"])):
    check(not has(sha, *places) and len(wsl_calls()) == 1, f"{label} is asked about and does not resolve")
check(not has(TOP) and calls == [], "with no place to look, WSL is not started")
for sha in (TOP + "^", "HEAD", "main", TOP[:6], "A" * 40, "", TOP + "0"):
    check(not has(sha, "~/top") and calls == [], f"{sha!r} is not a plain commit id and is never asked")
check("\n" not in cv._WSL_SHA + cv._WSL_EXISTS, "both scripts are one line, which is what reaches WSL whole")

check(cv.wsl_places("cd ~/a && git -C '/home/u/b.c' log; ls ~/a/ C:/x /mnt/c/y", 'see "~/d".', "~/e.")
      == ["~/e", "~/d", "~/a", "/home/u/b.c"], "places are the ~/ and /home/ paths, the last named first")
many = cv.wsl_places(" ".join(f"~/d{i}" for i in range(60)))
check(len(many) == 40 and many[0] == "~/d59", "at most 40 places, the latest ones")
check(cv.wsl_places("no paths", "") == [], "a text with no such path names no place")

fresh()
check(cv.wsl_path_exists(WSL_FILE), "[positive control] a WSL file that exists passes")
check(cv.wsl_path_exists("~/top"), "[positive control] a WSL folder that exists passes")
check(not cv.wsl_path_exists("~/made/up.tgz"), "a made-up WSL path fails")
fresh()
for p in ("C:/Users/x/file.txt", "/mnt/c/x.txt", "/etc/passwd", "rel/x.md", "~/it's.tgz", '~/a"b.tgz'):
    check(not cv.wsl_path_exists(p) and calls == [], f"{p} is never sent to WSL")


# A WSL that is absent or hung is asked once.
def unanswered(exc):
    def run(argv, **kw):
        calls.append(argv)
        raise exc
    return run


for name, exc in (("is not installed", FileNotFoundError("wsl.exe")),
                  ("does not answer", subprocess.TimeoutExpired("wsl.exe", 20))):
    fresh(unanswered(exc))
    check(not cv.wsl_sha_resolves(SHA, ["~/top"]) and not cv.wsl_path_exists(WSL_FILE) and len(calls) == 1,
          f"a WSL that {name} proves nothing and is asked once")

# One that answers slowly is asked only while the run's 20 seconds last.
clock = [100.0]


def slow(argv, timeout, **kw):
    calls.append(timeout)
    clock[0] += 6
    return subprocess.CompletedProcess(argv, 1, "", "")


real_clock, cv.time.monotonic = cv.time.monotonic, lambda: clock[0]
fresh(slow)
asked = [cv.wsl_sha_resolves(SHA, ["~/top"]) or cv.wsl_path_exists(WSL_FILE) for _ in range(3)]
check(asked == [False] * 3 and calls == [20.0, 14.0, 8.0, 2.0],
      "every question of a run shares the same 20 seconds")
cv.time.monotonic = real_clock

for clause, is_file, label in (
        (f"The list's sha256 starts `{DIGEST}`, the same as on the other machine", True,
         "a token labelled sha256 is a file digest, not a commit"),
        (f"The file's sha256 hash is `{DIGEST}`", True, "sha256 beside the word hash is a file digest"),
        (f"md5 checksum `{DIGEST}`", True, "md5 is a file digest"),
        (f"The list's hash starts `{DIGEST}`", False,
         "plain 'hash' with no digest label is still checked as a commit"),
        (f"sha `{DIGEST}`", False, "plain 'sha' is still checked as a commit"),
        ("the sha is `be681d6c`, and its sha256 matches", False,
         "plain 'sha' beside a digest label is still checked as a commit"),
        ("commit `be681d6c` (sha256 of the bundle differs)", False,
         "a clause that says commit is still checked even beside sha256"),
        ("committed as `be681d6c`, checksum verified", False,
         "'committed' keeps the check too"),
        ("HEAD `be681d6c` pushed, sha256 verified", False,
         "a clause that says HEAD or pushed is still checked even beside sha256")):
    check(cv.is_file_hash_clause(clause) is is_file, label)


# main(), end to end. Nothing on this machine's own disk may answer; only the new rules can pass these.
cv.sha_resolves = lambda *a, **k: False


def blocked(reply, command="git log -1", result="ok"):
    fresh()
    turn = [{"type": "user", "message": {"content": "go"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "input": {"command": command}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": result}]}}]
    with tempfile.TemporaryDirectory() as d:
        t = pathlib.Path(d) / "t.jsonl"
        t.write_text("\n".join(json.dumps(e) for e in turn) + "\n", encoding="utf-8")
        real = sys.stdin, sys.stdout
        sys.stdin = io.StringIO(json.dumps({"transcript_path": str(t), "last_assistant_message": reply}))
        sys.stdout = out = io.StringIO()
        try:
            cv.main()
        finally:
            sys.stdin, sys.stdout = real
    if "DID NOT RUN" in out.getvalue():
        check(False, "the hook did not run to its end: " + out.getvalue())
    return '"block"' in out.getvalue()


check(not blocked(f"The work is in commit `{SHA}`.", "wsl.exe -e bash -lc 'git -C ~/agent-work/skills-library-main log'"),
      "[main, positive control] a commit in a place a command named is accepted")
check(not blocked(f"The work is in commit `{SHA}`.", "run-on wsl job.sh", "in ~/agent-work/skills-library-main\nok"),
      "[main, positive control] a commit in a place a result named is accepted")
check(not blocked(f"The work is in commit `{SHA}`, in ~/agent-work/skills-library-main."),
      "[main, positive control] a commit in a place the reply names is accepted")
check(blocked("The work is in commit `0d0fa08d`.", "echo 'cd ~/top; git log # 0d0fa08d'", "0d0fa08d in ~/top") and wsl_calls(),
      "[main] a made-up commit is refused after asking, whatever the turn printed about it")
check(blocked(f"The work is in commit `{SHA}`.") and not wsl_calls(),
      "[main] with no place named, WSL is not asked about a commit")
check(not blocked(f"The backup is at `{WSL_FILE}`."),
      "[main, positive control] a file on the WSL disk is accepted")
check(blocked("The backup is at `~/made/up-wsl-test-3642.md`."),
      "[main] a file not on the WSL disk is refused")
check(not blocked(f"The file's sha256 hash is `{DIGEST}`."),
      "[main, positive control] a labelled file digest is not read as a commit")
check(blocked(f"HEAD `{DIGEST}` pushed, sha256 verified."),
      "[main] a commit claim beside a digest label is refused")

# The WSL rules sit beside main's other sources. Each must still be asked, or it is lost unseen.
for source, reply in (("remote_sha_resolves", "The work is in commit `0d0fa08d`."),
                      ("fleet_sha_resolves", "The work is in commit `0d0fa08d`."),
                      ("fleet_rel_path_exists", "The note is at `docs/plan-wsl-test-3642.md`.")):
    real_source = getattr(cv, source)
    refused = blocked(reply)
    setattr(cv, source, lambda *a, **k: True)
    check(refused and not blocked(reply), f"[main] {source} is still asked, and its answer counts")
    setattr(cv, source, real_source)

cv.subprocess.run = real_run
work.cleanup()
print(f"{'PASS' if not failures else 'FAIL'}: WSL and file-hash rules ({len(failures)} failing)")
sys.exit(1 if failures else 0)
