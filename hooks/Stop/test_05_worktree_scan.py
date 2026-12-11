"""Regression control for the POSIX repo scan in 05_claim_verifier.py.

THE DEFECT THIS EXISTS TO CATCH (06/09/2026): `discovered_roots()` set
`drives = ["/"]` on POSIX and listed only the immediate children of `/`, so the
closest it ever came to a checkout was `is_repo("/Users")`. It returned an EMPTY
LIST on every Mac, the `git worktree list` expansion below it had nothing to
expand, and a real commit -- present locally AND on origin -- was reported as
resolving nowhere. That false positive blocked a Stop hook on CI-green work.

WHY IT IS HERMETIC. It builds throwaway repos in a temporary directory, so it
asserts the SCAN's reach rather than this machine's directory layout.

WHY IT IS SPLIT IN TWO. The traversal assertions call `_repo_candidates()` with
an EXPLICIT parent, so they run everywhere. Only the end-to-end assertions go
through `discovered_roots()`, and those are POSIX-only: `_scan_parents()` honours
$HOME on POSIX but returns %USERPROFILE% and drive roots on Windows, ignoring a mocked HOME, so a
fixture under %TEMP% sits far below depth 2 and is unreachable by construction.
A first draft ran everything through `discovered_roots()` and was registered
`run` in the estate manifest -- it would have reddened CI on the Windows box for
a reason unrelated to the code. On Windows those cases print SKIP, never PASS.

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

    # Plain files sitting DIRECTLY in the holder, i.e. entries the INNER (depth-2)
    # loop walks. Without these the inner loop's budget accounting is untested:
    # review round 3 showed the whole `budget[0] -= 1 / return` pair could be
    # deleted from the inner loop and the suite still reported 12/12, because
    # every other budget assertion charges only through the outer loop.
    for i in range(300):
        open(os.path.join(holder, "hf%03d.txt" % i), "w").write("x")

    # A parent whose entries are ALL repos, so a scan of it never reaches the
    # inner loop and only the OUTER budget check can stop it.
    onlyrepos = os.path.join(home, "onlyrepos")
    os.makedirs(onlyrepos)
    make_repo(os.path.join(onlyrepos, "r1"), "r1")
    make_repo(os.path.join(onlyrepos, "r2"), "r2")

    # A repo parked in the hidden ~/.claude-worktrees holder (Claude Code's default).
    cwt = os.path.join(home, ".claude-worktrees", "lane")
    make_repo(cwt, "cwt")
    # A repo inside an ordinary dot-dir must stay hidden (descent still denied).
    hidden = os.path.join(home, ".other", "lane")
    make_repo(hidden, "hidden")

    assert deep_sha != solo_sha, "fixture repos must not share a commit SHA"
    return {"solo": solo, "deep": deep, "deep_sha": deep_sha,
            "wt": wt, "wt_sha": wt_sha, "library": library, "noise": noise,
            "onlyrepos": onlyrepos, "cwt": cwt, "hidden": hidden}


def main():
    results = []
    skipped = []
    with tempfile.TemporaryDirectory() as tmp:
        home = os.path.join(tmp, "home")
        os.makedirs(home)
        fx = build_fixture(home)

        real_home = os.environ.get("HOME")
        os.environ["HOME"] = home
        try:
            cv = load_verifier(os.path.join(tmp, "index.json"))

            # ---- platform-neutral: drive the traversal with an EXPLICIT parent.
            # `_scan_parents()` honours $HOME only on POSIX; on Windows it returns
            # %USERPROFILE% and drive roots and ignores the mocked HOME, so a fixture under
            # %TEMP% sits far below depth 2 and could never be reached. Calling
            # `_repo_candidates` directly tests the same traversal on every
            # platform. Independent review, 06/09/2026 -- this file was registered
            # `run` in the manifest and would have reddened CI on the Windows box.
            seen = [os.path.realpath(p)
                    for p in cv._repo_candidates(home, [10 ** 6])]

            def found(p):
                return os.path.realpath(p) in seen

            results.append(("traversal is not empty (the bug returned 0 roots)",
                            len(seen) > 0, True))
            results.append(("repo at depth 1 is discovered",
                            found(fx["solo"]), True))

            # THE depth-2 assertion. Nothing references holder/deep, so only a
            # two-level descent can reach it.
            results.append(("standalone repo at depth 2 is discovered",
                            found(fx["deep"]), True))
            results.append(("linked worktree in a holder dir is discovered",
                            found(fx["wt"]), True))
            results.append(("repo under ~/.claude-worktrees is discovered",
                            found(fx["cwt"]), True))
            results.append(("repo under another dot-dir is still skipped",
                            found(fx["hidden"]), False))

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

            # The INNER (depth-2) loop must charge too. `holder/` holds 300 plain
            # files, and only the inner loop ever walks them -- the outer loop
            # sees `holder` itself as a single entry. Deleting the inner budget
            # pair leaves this at ~4.
            deep_budget = [10 ** 6]
            list(cv._repo_candidates(home, deep_budget))
            results.append(("depth-2 entries are charged to the budget",
                            (10 ** 6 - deep_budget[0]) >= 300, True))

            # And an exhausted budget must actually stop the walk.
            tiny = [2]
            results.append(("an exhausted budget stops the scan",
                            len(list(cv._repo_candidates(home, tiny))) < len(seen),
                            True))

            # THE OUTER loop's own check. Review round 4: deleting
            # `if budget[0] <= 0: return` from the OUTER loop left the suite at
            # 15/15, because the assertion above is satisfied by the inner loop
            # returning instead. With a budget of 1 the outer loop must stop on
            # its first entry, before anything can be yielded -- the inner loop
            # is never reached, so only the outer check can produce this.
            # Scanned against `onlyrepos/`, whose entries are ALL repos, so the
            # generator never enters the inner loop and only the outer check can
            # stop it. Pointing this at $HOME was order-dependent: `os.scandir`
            # returns entries in arbitrary order, and if a non-repo directory
            # came first the INNER loop's check caught the exhausted budget and
            # the assertion passed with the outer check deleted. Review round 5.
            results.append(("a budget of 1 yields nothing at all",
                            len(list(cv._repo_candidates(fx["onlyrepos"], [1]))), 0))

            # ---- _scan_parents() itself. The traversal assertions above call
            # _repo_candidates() with an explicit parent, so they BYPASS the
            # function the shipped defect actually lived in: reintroducing
            # `["/"]` would leave every one of them green. Review round 3.
            if os.name == "nt" or os.environ.get("TEST_05_FORCE_NT") == "1":
                skipped.append("_scan_parents() POSIX contract "
                               "(this branch returns drive roots)")
                if os.name == "nt":
                    # Runs ONLY on a real Windows box, and it is the one place
                    # that branch is exercised at all. Review round 4 called the
                    # Windows path completely unexercised even ON Windows, which
                    # was true: everything was inside the POSIX-only block.
                    # Every drive root, then the home folder LAST (UNI-3824):
                    # repos under C:\Users\<name>\ are one level deeper than a
                    # drive-root scan reaches, and the shared budget is spent in
                    # order, so home last cannot take coverage from a drive.
                    parents = cv._scan_parents()
                    home, drives = parents[-1], parents[:-1]
                    results.append(("_scan_parents() returns drive roots then home on nt",
                                    home == os.path.expanduser("~") and bool(drives) and all(
                                        d.endswith(os.sep) and ":" in d
                                        for d in drives), True))
            else:
                raw = cv._scan_parents()
                parents = [os.path.realpath(p) for p in raw]
                results.append(("_scan_parents() honours $HOME",
                                os.path.realpath(home) in parents, True))
                # THE defect, stated directly: the whole bug was that this
                # returned the filesystem root and nothing else.
                #
                # Assert on the RAW output, never the realpath'd list. Review
                # round 5: a mutant returning ["/"] realpaths to whatever the
                # boot volume presents as -- "/System/Volumes/Data" on some
                # macOS builds -- so `"/" in parents` would be False and the
                # mutant would walk straight past its own assertion.
                results.append(("_scan_parents() does not return the fs root",
                                any(p == os.sep for p in raw), False))

            # ---- POSIX only: the end-to-end path through discovered_roots().
            # This is where the shipped defect lived, and $HOME is only honoured
            # here. On Windows these are reported SKIP, not PASS -- a skip that
            # prints as a pass is the failure mode the estate manifest exists to
            # stop.
            # TEST_05_FORCE_NT=1 exercises THIS FILE's skip path on any OS, so the
            # skip branch does not ship unexecuted and a Windows run can be seen
            # to exit 0 with SKIPs rather than failures.
            #
            # BE PRECISE ABOUT WHAT IT DOES NOT DO. It does not mock `os.name` and
            # therefore does NOT exercise the `os.name == "nt"` branch of the
            # production `_scan_parents()`. That branch -- returning drive roots --
            # is unexercised on POSIX by anything here; its evidence is a run on
            # the Windows box, not this suite. An earlier version of this comment
            # claimed otherwise, which independent review called out as a false
            # assurance. Monkeypatching os.name is not an available workaround:
            # the stdlib imports `nt` from it and dies at import.
            if os.name == "nt" or os.environ.get("TEST_05_FORCE_NT") == "1":
                skipped.append("discovered_roots()/sha_resolves end-to-end "
                               "(POSIX only: _scan_parents ignores $HOME on nt)")
            else:
                roots = [os.path.realpath(r) for r in cv.discovered_roots()]
                results.append(("discovered_roots() reaches the depth-2 repo",
                                os.path.realpath(fx["deep"]) in roots, True))
                results.append(("a commit only in the depth-2 repo resolves",
                                cv.sha_resolves(fx["deep_sha"][:9], []), True))
                results.append(("a commit only in the worktree resolves",
                                cv.sha_resolves(fx["wt_sha"][:9], []), True))

                # NEGATIVE CONTROLS. Without these, a scan that returned every
                # path on disk would satisfy every assertion while proving
                # nothing.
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

    for note in skipped:
        print("%-52s %s" % (note[:52], "SKIP"))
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
