"""Regression control for the macOS/POSIX repo scan in 05_claim_verifier.py.

THE DEFECT THIS EXISTS TO CATCH (06/09/2026): `discovered_roots()` set
`drives = ["/"]` on POSIX and listed only the immediate children of `/`, so the
closest it ever came to a checkout was `is_repo("/Users")`. It returned an EMPTY
LIST on every Mac, the `git worktree list` expansion below it had nothing to
expand, and a real commit -- present locally AND on origin -- was reported as
resolving nowhere. That false positive blocked a Stop hook on CI-green work.

WHY IT IS HERMETIC. It builds a throwaway repo and a linked worktree under a
temporary HOME, so it asserts the SCAN's reach rather than this machine's
current directory layout. `_scan_parents()` reads `~` through `expanduser`,
which honours $HOME, so the temp tree is what gets scanned.

WHY THE WORKTREE IS PARKED ONE LEVEL DOWN. Worktrees live in a holder directory
by convention (`~/ra-worktrees/<branch>`). The holder is NOT itself a repo, so a
depth-1 scan stops one level above every worktree in the estate. Depth 2 is the
whole fix; `holder/` here reproduces that shape exactly.

Run: python3 hooks/Stop/test_05_worktree_scan.py
"""
import importlib.util
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE = os.path.join(HERE, "05_claim_verifier.py")


def load_verifier(index_path):
    spec = importlib.util.spec_from_file_location("cv_under_test", MODULE)
    cv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cv)
    cv._INDEX = index_path          # never share the real 6-hour cache
    cv._INDEX_TTL = 0               # and never read a stale one
    return cv


def git(*args, **kw):
    return subprocess.run(["git"] + list(args), check=True,
                          capture_output=True, text=True, **kw)


def build_fixture(home):
    """A repo at $HOME/project plus a linked worktree at $HOME/holder/wt."""
    project = os.path.join(home, "project")
    os.makedirs(project)
    git("init", "-q", "-b", "main", cwd=project)
    git("config", "user.email", "t@t.local", cwd=project)
    git("config", "user.name", "T", cwd=project)
    open(os.path.join(project, "f.txt"), "w").write("hello\n")
    git("add", "f.txt", cwd=project)
    git("commit", "-qm", "seed", cwd=project)

    holder = os.path.join(home, "holder")
    os.makedirs(holder)
    wt = os.path.join(holder, "wt")
    git("worktree", "add", "-q", "-b", "side", wt, cwd=project)
    open(os.path.join(wt, "g.txt"), "w").write("world\n")
    git("add", "g.txt", cwd=wt)
    git("commit", "-qm", "only-in-the-worktree", cwd=wt)

    sha = git("rev-parse", "HEAD", cwd=wt).stdout.strip()
    return project, wt, sha


def main():
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        home = os.path.join(tmp, "home")
        os.makedirs(home)
        project, wt, sha = build_fixture(home)

        real_home = os.environ.get("HOME")
        os.environ["HOME"] = home
        try:
            cv = load_verifier(os.path.join(tmp, "index.json"))
            roots = cv.discovered_roots()

            results.append((
                "repo at depth 1 is discovered",
                any(os.path.realpath(r) == os.path.realpath(project) for r in roots),
                True))
            results.append((
                "linked worktree parked at depth 2 is discovered",
                any(os.path.realpath(r) == os.path.realpath(wt) for r in roots),
                True))
            results.append((
                "scan is not empty (the macOS bug returned 0 roots)",
                len(roots) > 0, True))

            # The claim the hook actually makes: does this SHA resolve anywhere?
            results.append((
                "a commit that exists ONLY in the worktree resolves",
                cv.sha_resolves(sha[:9], []), True))

            # NEGATIVE CONTROL. Without this, a scan that returned every path on
            # disk would pass every assertion above while proving nothing.
            results.append((
                "a SHA that exists nowhere still does NOT resolve",
                cv.sha_resolves("deadbee1f", []), False))
            results.append((
                "a second absent SHA still does NOT resolve",
                cv.sha_resolves("abc1234de", []), False))
        finally:
            if real_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = real_home
            # Release the worktree lock before TemporaryDirectory unlinks it.
            subprocess.run(["git", "-C", project, "worktree", "prune"],
                           capture_output=True, text=True)

    ok = True
    for name, got, want in results:
        good = (got == want)
        ok &= good
        print("%-52s got=%-5s want=%-5s %s"
              % (name, got, want, "PASS" if good else "FAIL"))
    print("\n%d/%d PASS" % (sum(1 for n, g, w in results if g == w), len(results)))
    print("ALL PASS" if ok else "FAILURES REMAIN")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
