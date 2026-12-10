"""The fleet commit probe reaches the node as written, runs in any POSIX shell, and the
Windows scan includes the home folder (UNI-3824, 11/12/2026).

Three faults, each measured on the PC on 11/12/2026:
1. fleet_ssh sent its probe with text=True. On Windows that turns every "\\n" into "\\r\\n"
   on the way into ssh, so the Mini's zsh read `sha="$1"\\r` and a line continuation broken
   by "\\r". `fleet_sha_resolves("a6aa4342")` answered False after 50.7 s for a commit that
   `git -C ~/.claude cat-file -t a6aa4342` on the Mini calls a commit.
2. The probe ended with `exit 1` after a `find | while ... exit 0` pipeline. Only zsh runs
   the last pipeline stage in the main shell; in sh or bash a found commit still exited 1.
3. On Windows the repo scan started at the drive roots only, two levels deep, so a repo at
   C:\\Users\\<name>\\<repo> (three levels) was never found.

Run: python hooks/Stop/test_05_fleet_probe_lf.py
"""
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("cv", HERE / "05_claim_verifier.py")
cv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cv)

failures = []


def check(ok, label):
    print(f"{'PASS' if ok else 'FAIL'} | {label}")
    if not ok:
        failures.append(label)


# --- 1. the bytes ssh receives on stdin are the probe, byte for byte --------------------
received = pathlib.Path(tempfile.mkdtemp(prefix="cv-lf-")) / "stdin.bin"
ECHO = ("import sys; d = sys.stdin.buffer.read(); open(sys.argv[1], 'wb').write(d); "
        "sys.stdout.write('FOUND /x\\n')")
real_run = subprocess.run


def stand_in_ssh(argv, **kw):
    # The real subprocess.run with the caller's own keyword arguments, so any newline
    # translation the caller asks for (text=True) really happens; only ssh is replaced.
    if argv and argv[0] == "ssh":
        argv = [sys.executable, "-c", ECHO, str(received)]
    return real_run(argv, **kw)


cv.subprocess.run = stand_in_ssh
cv.reset_fleet_reachability()
try:
    answered = cv.fleet_sha_resolves("a6aa4342")
finally:
    cv.subprocess.run = real_run
got = received.read_bytes() if received.exists() else b""
check(answered, "[positive control] a node that prints FOUND resolves the commit")
cr = got.count(b"\r")
check(cr == 0, f"no carriage return reaches the node (found {cr})")
check(got == cv.FLEET_SHA_PROBE.encode(), "the node receives the probe byte for byte")


# --- 2. the probe itself, run by a real POSIX shell against a temporary HOME ------------
def posix_sh():
    for c in (shutil.which("sh"), r"C:\Program Files\Git\usr\bin\sh.exe", "/bin/sh"):
        if c and os.path.isfile(c):
            return c
    return None


sh = posix_sh()
git = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"
if sh is None or not os.path.isfile(git) and shutil.which(git) is None:
    check(False, "no POSIX sh or git to run the probe with: this check cannot run here")
else:
    home = pathlib.Path(tempfile.mkdtemp(prefix="cv-home-"))
    repo = home / ".claude"
    repo.mkdir()
    g = [git, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo)]
    real_run(g[:1] + ["init", "-q", str(repo)], check=True)
    real_run(g + ["commit", "-q", "--allow-empty", "-m", "probe"], check=True)
    sha = real_run(g + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    env = dict(os.environ, HOME=home.as_posix())

    def probe(s):
        return real_run([sh, "-s", "--", s], input=cv.FLEET_SHA_PROBE.encode(),
                        capture_output=True, env=env, timeout=120)

    hit = probe(sha[:8])
    out = hit.stdout.decode("utf-8", "replace")
    check(hit.returncode == 0 and out.startswith("FOUND ") and ".claude" in out,
          f"a commit in $HOME/.claude is FOUND by sh (exit {hit.returncode}, out {out.strip()!r})")
    miss = probe("0000000deadbeef1")
    check(miss.returncode != 0 and not miss.stdout.startswith(b"FOUND "),
          f"a made-up commit is not found (exit {miss.returncode})")


# --- 3. the Windows scan includes the home folder ----------------------------------------
saved = cv.os.name
cv.os.name = "nt"
try:
    parents = cv._scan_parents()
finally:
    cv.os.name = saved
home_dir = os.path.expanduser("~")
check(any(os.path.normcase(p) == os.path.normcase(home_dir) for p in parents),
      f"on Windows the scan parents include the home folder ({home_dir})")
# The budget is shared in order; home first spent it and dropped 39 D:\ repos.
check(bool(parents) and os.path.normcase(parents[-1]) == os.path.normcase(home_dir),
      "the home folder is scanned last, so it cannot take budget from a drive root")

print(f"{'PASS' if not failures else 'FAIL'}: fleet probe and home scan ({len(failures)} failing)")
sys.exit(1 if failures else 0)
