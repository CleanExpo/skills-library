"""Regression control for the POSIX repo scan in 05_claim_verifier.py.

THE DEFECT THIS EXISTS TO CATCH (06/09/2026): `discovered_roots()` set
`drives = ["/"]` on POSIX and listed only the immediate children of `/`, so the
closest it ever came to a checkout was `is_repo("/Users")`. It returned an EMPTY
LIST on every Mac, the `git worktree list` expansion below it had nothing to
expand, and a real commit -- present locally AND on origin -- was reported as
resolving nowhere. That false positive blocked a Stop hook on CI-green work.

WHY IT IS HERMETIC. It builds throwaway repos under a temporary HOME, so it
asserts the SCAN's reach rather than this machine's directory layout.
`_scan_parents()` reads `~` through `expanduser`, which honours $HOME.

WHY THERE IS A STANDALONE REPO AT DEPTH 2. The first version of this file tested
depth 2 with a linked worktree in a holder directory -- and independent review
showed the assertion SURVIVED deleting depth-2 traversal, because the worktree's
parent repo sits at depth 1 and `git worktree list` recovers the worktree from
it. The control was aimed beside the target. `holder/deep` is a repo that
NOTHING else references: no depth-1 repo knows about it, so it is discoverable
only by descending two levels. Mutating the scan to depth 1 must turn this file
red -- that is the property being protected.

Run: python3 hooks/Stop/test_05_worktree_scan.py     (exit 0 = pass, 1 = fail)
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


def make_repo(path, marker):
    """`marker` MUST differ per repo.

    Without it every repo here got identical content, identical author and a
    commit message of "seed" -- and two created inside the same second produced
    the IDENTICAL commit SHA. The "commit only in the depth-2 repo" assertion
    then passed by finding that SHA in the depth-1 repo, surviving a mutant that
    removed depth-2 traversal entirely. Caught 06/09/2026 by running that mutant.
    """
    os.makedirs(path)
    git("init", "-q", "-b", "main", cwd=path)
    git("config", "user.email", "t@t.local", cwd=path)
    git("config", "user.name", "T", cwd=path)
    open(os.path.join(path, "f.txt"), "w").write("content-" + marker + "\n")
    git("add", "f.txt", cwd=path)
    git("commit", "-qm", "seed-" + marker, cwd=path)
    return git("rev-parse", "HEAD", cwd=path).stdout.strip()


def build_fixture(home):
    """$HOME/solo          repo at depth 1
       $HOME/holder/deep   repo at depth 2, referenced by nothing
       $HOME/holder/wt     linked worktree of solo, parked in the holder
    """
    solo = os.path.join(home, "solo")
    solo_sha = make_repo(solo, "solo")

    holder = os.path.join(home, "holder")
    os.makedirs(holder)

    deep = os.path.join(holder, "deep")
    deep_sha = make_repo(deep, "deep")

    wt = os.path.join(holder, "wt")
    git("worktree", "add", "-q", "-b", "side", wt, cwd=solo)
    open(os.path.join(wt, "g.txt"), "w").write("world\n")
    git("add", "g.txt", cwd=wt)
    git("commit", "-qm", "only-in-the-worktree", cwd=wt)
    wt_sha = git("rev-parse", "HEAD", cwd=wt).stdout.strip()

    # A checkout whose directory name collides with the descent denylist.
    library = os.path.join(home, "Library")
    make_repo(library, "library")

    # A directory of plain files, to prove they are charged to the budget.
    noise = os.path.join(home, "noise")
    os.makedirs(noise)
    for i in range(200):
        open(os.path.join(noise, "f%03d.txt" % i), "w").write("x")

    assert deep_sha != solo_sha, "fixture repos must not share a commit SHA"
    return {"solo": solo, "deep": deep, "deep_sha": deep_sha,
            "wt": wt, "wt_sha": wt_sha, "library": library, "noise": noise}


def main():
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        home = os.path.join(tmp, "home")
        os.makedirs(home)
        fx = build_fixture(home)

        real_home = os.environ.get("HOME")
        os.environ["HOME"] = home
        try:
            cv = load_verifier(os.path.join(tmp, "index.json"))
            roots = [os.path.realpath(r) for r in cv.discovered_roots()]

            def found(p):
                return os.path.realpath(p) in roots

            results.append(("scan is not empty (the bug returned 0 roots)",
                            len(roots) > 0, True))
            results.append(("repo at depth 1 is discovered",
                            found(fx["solo"]), True))

            # THE depth-2 assertion. Nothing references holder/deep, so only a
            # two-level descent can reach it.
            results.append(("standalone repo at depth 2 is discovered",
                            found(fx["deep"]), True))
            results.append(("a commit only in that depth-2 repo resolves",
                            cv.sha_resolves(fx["deep_sha"][:9], []), True))

            results.append(("linked worktree in a holder dir is discovered",
                            found(fx["wt"]), True))
            results.append(("a commit only in that worktree resolves",
                            cv.sha_resolves(fx["wt_sha"][:9], []), True))

            # A checkout whose NAME is on the descent denylist must still be
            # detected. The denylist gates descent, never detection. Getting
            # this backwards deleted `D:\\Library` -- a real Windows root, since
            # repos there sit at a drive root -- from the scan entirely.
            results.append(("repo named like a denylisted dir is still found",
                            found(fx["library"]), True))

            # The budget must count EVERY entry looked at, not only those that
            # survived the isdir filter. `noise/` holds exactly 200 plain files
            # and NO directories, so the charge is attributable: 200, or zero if
            # plain files are free. An earlier version of this assertion pointed
            # at $HOME, where the directory entries alone drained a small budget
            # -- so it passed against a mutant that charged nothing for files.
            plain = [500]
            list(cv._repo_candidates(fx["noise"], plain))
            results.append(("200 plain files cost exactly 200 of the budget",
                            500 - plain[0], 200))

            # And an exhausted budget must actually stop the walk.
            tiny = [2]
            results.append(("an exhausted budget stops the scan",
                            len(list(cv._repo_candidates(home, tiny))) < len(roots),
                            True))

            # NEGATIVE CONTROLS. Without these, a scan that returned every path
            # on disk would satisfy every assertion above while proving nothing.
            results.append(("a SHA that exists nowhere does NOT resolve",
                            cv.sha_resolves("deadbee1f", []), False))
            results.append(("a second absent SHA does NOT resolve",
                            cv.sha_resolves("abc1234de", []), False))
        finally:
            if real_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = real_home
            # Release the worktree lock before TemporaryDirectory unlinks it.
            subprocess.run(["git", "-C", fx["solo"], "worktree", "prune"],
                           capture_output=True, text=True)

    ok = True
    for name, got, want in results:
        good = (got == want)
        ok &= good
        print("%-52s got=%-5s want=%-5s %s"
              % (name, got, want, "PASS" if good else "FAIL"))
    passed = sum(1 for n, g, w in results if g == w)
    print("\n%d/%d PASS" % (passed, len(results)))
    print("ALL PASS" if ok else "FAILURES REMAIN")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
