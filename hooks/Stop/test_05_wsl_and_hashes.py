"""Grill 17 Q4 (07/11/2026): WSL commits and paths, and labelled file hashes.

subprocess is faked, so each rule is proven both ways on a machine without WSL. The last
part runs the hook's own main(), so a rule that is written but not wired in fails here.
Run: python hooks/Stop/test_05_wsl_and_hashes.py
"""
import importlib.util
import io
import json
import pathlib
import subprocess
import sys
import tempfile

spec = importlib.util.spec_from_file_location(
    "cv", pathlib.Path(__file__).resolve().parent / "05_claim_verifier.py")
cv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cv)

SHA = "0d0fa08d"
DIGEST = "242c452440a36ca7"
WSL_FILE = "~/real/absent-from-windows-wsl-test-3642.md"
calls = []


def fake_run(argv, **kw):
    calls.append(argv)
    if argv[:4] == ["wsl.exe", "-e", "bash", "-c"] and "cat-file" in argv[4]:
        ok = argv[6:] == ["~/agent-work/skills-library-main", SHA]
        return subprocess.CompletedProcess(argv, 0 if ok else 1, "", "")
    if argv[:4] == ["wsl.exe", "-e", "bash", "-c"] and "test -e" in argv[4]:
        return subprocess.CompletedProcess(argv, 0 if argv[6:] == [WSL_FILE] else 1, "", "")
    return subprocess.CompletedProcess(argv, 1, "", "")


cv.subprocess.run = fake_run
failures = []


def check(ok, label):
    print(f"{'PASS' if ok else 'FAIL'} | {label}")
    if not ok:
        failures.append(label)


def wsl_calls():
    return [c for c in calls if c[0] == "wsl.exe"]


inline = "wsl.exe -e bash -lc 'cd ~/agent-work && git clone -q x skills-library-main; cd skills-library-main && git log -1'"
check(cv.wsl_git_dirs([inline]) == ["~/agent-work", "~/agent-work/skills-library-main"],
      "a relative cd joins onto the last absolute cd")
check(len(cv.wsl_git_dirs(["; ".join(f"cd ~/d{i}" for i in range(60))])) == 40,
      "at most 40 dirs are asked")
check(cv.wsl_sha_resolves(SHA, [inline]),
      "[positive control] a WSL dir the turn named, where git has the commit, resolves")
calls.clear()
check(not cv.wsl_sha_resolves(SHA, [f"wsl.exe -e bash -lc 'echo {SHA}'"]) and calls == [],
      "a WSL echo of the sha is NOT proof, and asks nothing")
check(not cv.wsl_sha_resolves("deadbeef", [inline]),
      "a made-up commit in a named WSL dir does not resolve")
calls.clear()
check(not cv.wsl_sha_resolves(SHA + "^", [inline]) and calls == [],
      "a token that is not plain hex is never asked")
check(not cv.wsl_sha_resolves(SHA, ["git -C ~/agent-work/skills-library-main log"]),
      "a dir named outside any WSL command is not asked")
calls.clear()
check(not cv.wsl_sha_resolves(SHA, ["wsl.exe -e bash -lc 'cd /mnt/c/x && git log'"]) and calls == [],
      "/mnt/ dirs are the Windows disk and are not asked through WSL")

with tempfile.TemporaryDirectory() as tmp:
    script = pathlib.Path(tmp) / "job.sh"
    script.write_text("#!/bin/bash\ngit -C ~/agent-work/skills-library-main cat-file -t x\n",
                      encoding="utf-8")
    check(cv.wsl_sha_resolves(SHA, [f'bash "C:/x/.local/bin/run-on" wsl "{script}"']),
          "[positive control] a dir named inside a script handed to run-on wsl resolves")
check(not cv.wsl_sha_resolves(SHA, ['bash "run-on" wsl "C:/no/such/script.sh"']),
      "a run-on script that cannot be read names nothing")

check(cv.wsl_path_exists(WSL_FILE), "[positive control] a WSL file that exists passes")
check(not cv.wsl_path_exists("~/made/up.tgz"), "a made-up WSL path fails")
calls.clear()
check(not cv.wsl_path_exists("C:/Users/x/file.txt") and calls == [],
      "a Windows path is never sent to WSL")
check(not cv.wsl_path_exists("~/it's.tgz") and calls == [], "a path with a quote is never sent")


# A WSL that is absent or hung is asked once, not once per dir.
def unanswered(exc):
    def run(argv, **kw):
        calls.append(argv)
        raise exc
    return run


for name, exc in (("is not installed", FileNotFoundError("wsl.exe")),
                  ("does not answer", subprocess.TimeoutExpired("wsl.exe", 20))):
    calls.clear()
    cv._wsl_left, cv.subprocess.run = cv.WSL_SECONDS, unanswered(exc)
    check(not cv.wsl_sha_resolves(SHA, [inline]) and not cv.wsl_path_exists(WSL_FILE)
          and len(calls) == 1, f"a WSL that {name} proves nothing and is asked once")


# One that answers slowly is asked only while the run's 20 seconds last.
clock = [100.0]


def slow(argv, timeout, **kw):
    calls.append(timeout)
    clock[0] += 6
    return subprocess.CompletedProcess(argv, 1, "", "")


real_clock, cv.time.monotonic = cv.time.monotonic, lambda: clock[0]
cv._wsl_left, cv.subprocess.run = cv.WSL_SECONDS, slow
calls.clear()
many = "wsl.exe -e bash -lc '" + "; ".join(f"cd ~/d{i}" for i in range(30)) + "'"
check(not cv.wsl_sha_resolves(SHA, [many]) and not cv.wsl_path_exists(WSL_FILE)
      and calls == [20.0, 14.0, 8.0, 2.0], "every question of a run shares the same 20 seconds")
cv.time.monotonic = real_clock
cv._wsl_left, cv.subprocess.run = cv.WSL_SECONDS, fake_run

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


# main(), end to end. Nothing on this machine holds these; only the new rules can pass them.
cv.sha_resolves = lambda *a, **k: False


def blocked(reply, command):
    cv._wsl_left = cv.WSL_SECONDS
    calls.clear()
    turn = [{"type": "user", "message": {"content": "go"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "input": {"command": command}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}]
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


check(not blocked(f"The work is in commit `{SHA}`.", inline),
      "[main, positive control] a commit WSL's git has is accepted")
check(blocked("The work is in commit `deadbeef`.", inline) and wsl_calls(),
      "[main] a commit WSL's git does not have is refused, after asking")
check(blocked(f"The work is in commit `{SHA}`.", "git log -1") and not wsl_calls(),
      "[main] with no WSL command in the turn, WSL is not asked about a commit")
check(not blocked(f"The backup is at `{WSL_FILE}`.", inline),
      "[main, positive control] a file on the WSL disk is accepted")
check(blocked("The backup is at `~/made/up-wsl-test-3642.md`.", inline),
      "[main] a file not on the WSL disk is refused")
check(not blocked(f"The file's sha256 hash is `{DIGEST}`.", inline),
      "[main, positive control] a labelled file digest is not read as a commit")
check(blocked(f"HEAD `{DIGEST}` pushed, sha256 verified.", inline),
      "[main] a commit claim beside a digest label is refused")

print(f"{'PASS' if not failures else 'FAIL'}: WSL and file-hash rules ({len(failures)} failing)")
sys.exit(1 if failures else 0)
