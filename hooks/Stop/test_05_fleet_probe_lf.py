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
import shlex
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


def posix_bash():
    # Git's bash or /bin/bash, never a bare "bash": on Windows that can be WSL's launcher.
    for c in (r"C:\Program Files\Git\usr\bin\bash.exe", r"C:\Program Files\Git\bin\bash.exe",
              "/bin/bash", "/usr/bin/bash"):
        if os.path.isfile(c):
            return c
    return None


git = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"


def make_repo(path):
    """A git repo at `path` holding one commit of its own; returns that commit."""
    path.mkdir(parents=True)
    g = [git, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(path)]
    real_run([git, "init", "-q", str(path)], check=True)
    real_run(g + ["commit", "-q", "--allow-empty", "-m", f"probe {path.name}"], check=True)
    return real_run(g + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


shells = [s for s in (posix_sh(), posix_bash()) if s]
if not shells or not (os.path.isfile(git) or shutil.which(git)):
    check(False, "no POSIX sh or git to run the probe with: this check cannot run here")
else:
    home = pathlib.Path(tempfile.mkdtemp(prefix="cv-home-"))
    sha_claude = make_repo(home / ".claude")
    # A second repo outside ~/.claude, so the walk after the ~/.claude fast path runs
    # too. Its trailing `exit 1` was the bug: discovery review of 4235a5d3 showed a test
    # with only ~/.claude never reached it.
    sha_other = make_repo(home / "code" / "proj")
    env = dict(os.environ, HOME=home.as_posix())

    # The probe also walks the Mini's real drives. On the Mini, 12/12/2026, the walk of
    # /Volumes/Storage Unit (USB) alone took 163 s, past the 120 s limit below, so this
    # test failed for a reason outside the probe's logic. Point those roots at an empty
    # folder: the test checks the probe's logic, not the speed of one machine's drives.
    # The slow walk itself is tracked on its own card.
    # The folder name holds "$x" on purpose: the path must reach the shell as data, never as
    # shell syntax (PR 390 review). shlex.quote gives the shell the path as one literal word.
    empty_root = pathlib.Path(tempfile.mkdtemp(prefix="cv-no-volumes-$x-")).as_posix()
    empty_word = shlex.quote(empty_root)
    for sh in shells:
        said = real_run([sh, "-c", "printf %s " + empty_word], capture_output=True, timeout=30)
        check(said.stdout.decode("utf-8", "replace") == empty_root,
              f"{os.path.basename(sh)} reads the test folder path literally")
    volume_roots = ('"/Volumes/Mini Mini 2T Storage/code"',
                    '"/Volumes/Mini Mini 2T Storage/worktrees"', '"/Volumes/Storage Unit"')
    probe_text = cv.FLEET_SHA_PROBE
    for root in volume_roots:
        check(probe_text.count(root) == 1, f"the probe walks {root} (so the test can replace it)")
        probe_text = probe_text.replace(root, empty_word)
    check("/Volumes/" not in probe_text, "the test probe walks no real drive")
    if "/Volumes/" in probe_text:
        # A probe that still names a real drive is not run: walking it can outlast the
        # 120 s limit and hide every check after it (PR 390 review).
        print(f"FAIL: fleet probe and home scan ({len(failures)} failing; probe not run)")
        sys.exit(1)

    for sh in shells:
        name = os.path.basename(sh)
        # The probe runs on a POSIX node, where `find` is POSIX find. The shell's own tool
        # folder goes first so Windows' unrelated System32\find.exe never answers for it
        # (it did under donectl's system PATH, 11/12/2026, and the walk found nothing).
        sh_env = dict(env, PATH=os.path.dirname(sh) + os.pathsep + env.get("PATH", ""))

        def probe(s):
            return real_run([sh, "-s", "--", s], input=probe_text.encode(),
                            capture_output=True, env=sh_env, timeout=120)

        for sha, where in ((sha_claude, ".claude"), (sha_other, "proj")):
            hit = probe(sha[:8])
            out = hit.stdout.decode("utf-8", "replace")
            check(hit.returncode == 0 and out.startswith("FOUND ") and where in out,
                  f"{name}: a commit in $HOME/.../{where} is FOUND "
                  f"(exit {hit.returncode}, out {out.strip()!r})")
        miss = probe("0000000deadbeef1")
        check(miss.returncode != 0 and not miss.stdout.startswith(b"FOUND "),
              f"{name}: a made-up commit is not found (exit {miss.returncode})")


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


# --- 4. end to end on Windows: a commit in a repo directly under home resolves ------------
# Through discovered_roots() and sha_resolves(), not just the parent list: discovery review
# of 4235a5d3 dropped home inside discovered_roots() and every earlier check stayed green.
# The platform is simulated (os.name "nt", home a temporary folder, drive roots hidden) so
# this runs the same on every machine and reads nothing real.
if not (os.path.isfile(git) or shutil.which(git)):
    check(False, "no git to build the home fixture with: this check cannot run here")
else:
    fake_home = pathlib.Path(tempfile.mkdtemp(prefix="cv-winhome-"))
    sha_home = make_repo(fake_home / "Pi-CEO")
    real_expand, real_isdir, real_index = cv.os.path.expanduser, cv.os.path.isdir, cv._INDEX
    saved = cv.os.name
    cv.os.name = "nt"
    cv.os.path.expanduser = lambda p: str(fake_home) if p == "~" else real_expand(p)
    cv.os.path.isdir = lambda p: (False if len(p) == 3 and p[1:] == ":\\" else real_isdir(p))
    cv._INDEX = str(fake_home / "index.json")
    try:
        roots = cv.discovered_roots()
        resolved = cv.sha_resolves(sha_home, roots, _widen=False)
    finally:
        cv.os.name = saved
        cv.os.path.expanduser, cv.os.path.isdir, cv._INDEX = real_expand, real_isdir, real_index
    check(resolved, f"Windows: a commit in <home>/Pi-CEO resolves through discovered_roots() "
                    f"({len(roots)} roots found)")


# --- 5. the scan budget still reaches home after a drive as large as the PC's ------------
# Measured 11/12/2026 on the PC: drive roots used 5,509 entries and home 2,972, over the old
# 8,000 budget together. A drive of 8,600 entries is scanned first, as in discovered_roots(),
# and the home repo after it must still be found. The control proves the fixture is large
# enough that 8,000 would miss it.
if not (os.path.isfile(git) or shutil.which(git)):
    check(False, "no git to build the budget fixture with: this check cannot run here")
else:
    big = pathlib.Path(tempfile.mkdtemp(prefix="cv-drive-"))
    for i in range(8600):
        (big / f"d{i:05d}").mkdir()
    home2 = pathlib.Path(tempfile.mkdtemp(prefix="cv-home2-"))
    make_repo(home2 / "repo")

    def reaches_home(budget):
        b = [budget]
        list(cv._repo_candidates(str(big), b))
        return str(home2 / "repo") in list(cv._repo_candidates(str(home2), b))

    check(not reaches_home(8000), "[control] with the old 8,000 budget the home repo is not reached")
    check(reaches_home(cv._SCAN_BUDGET),
          f"with _SCAN_BUDGET={cv._SCAN_BUDGET} the home repo after an 8,600-entry drive is reached")

print(f"{'PASS' if not failures else 'FAIL'}: fleet probe and home scan ({len(failures)} failing)")
sys.exit(1 if failures else 0)
