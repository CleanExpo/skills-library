"""UNI-3539: the discovery sweep must never lose or leak a lane worktree.

On 23/11/2026 test_discovery_first failed once on the self-hosted runner with
"a lane worktree was left behind" (2 != 1), and a rerun passed. The test counts the worktrees of
its OWN temporary repository, so a neighbouring CI job was not the cause. The cause is inside the
sweep: it runs every lane in a thread, and each thread ran `git worktree add` and
`git worktree remove` on the ONE repository at the same time. Git reads every sibling's admin
folder (`.git/worktrees/<name>/commondir`) during those commands, so a command that meets a
sibling being created or removed fails with "failed to read .git/worktrees/<name>/commondir".
Two failures followed:

1. a failed `remove` was ignored, and `worktree prune` ran BEFORE the scratch folder was deleted,
   so the half-removed entry survived it (the leaked worktree);
2. a failed `add` reported a lane as unavailable although the lane never ran.

Reproduced outside the test: 300 rounds of four threads doing add then remove gave 2 failures
(one of each kind) and 2 leftover entries. The fix is one owner for the rule: every git worktree
operation of the sweep goes through one lock, a failed remove is cleaned up by hand, and the
scratch folder is deleted before the prune.

No network, no real lanes: the sweep's launcher is replaced.
"""
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import discovery_sweep as sweep  # noqa: E402
import independent_review as runner  # noqa: E402

_REAL_RUN = subprocess.run


def _is_worktree_add_or_remove(cmd) -> bool:
    return (isinstance(cmd, list) and "worktree" in cmd
            and ("add" in cmd or "remove" in cmd))


def _git_repo(root: Path) -> tuple[Path, str]:
    repo = root / "repo"
    repo.mkdir()

    def run(*a):
        return _REAL_RUN(["git", *a], cwd=repo, check=True, capture_output=True,
                         text=True).stdout.strip()

    run("init", "-q")
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "t")
    (repo / "one.py").write_text("x = 1\n")
    run("add", "one.py")
    run("commit", "-qm", "base")
    return repo, run("rev-parse", "HEAD")


def _entries(repo: Path) -> int:
    out = _REAL_RUN(["git", "-C", str(repo), "worktree", "list"],
                    capture_output=True, text=True).stdout
    return out.count("\n")


class SweepWorktreeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, self.head = _git_repo(self.root)
        self.out_dir = self.root / "sweep"
        self.out_dir.mkdir()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        launch = patch.object(sweep, "_launch", lambda *a, **k: (2, "stub lane did not run"))
        launch.start()
        self.addCleanup(launch.stop)

    def _args(self):
        # lane_static_skip is read by newer sweeps; harmless to the older ones
        return Namespace(head=self.head, base=self.head, brief=str(self.root / "b.md"),
                         timeout=7, lane_static_skip="test", lane_test_skip="test")

    def _jobs(self, n):
        return [{"id": f"lane{i}", "lane": "codex", "env": {}} for i in range(n)]

    def test_worktree_add_and_remove_never_overlap_between_lanes(self):
        """The sweep's own lanes must not run git worktree add/remove at the same time."""
        state = {"now": 0, "max": 0}
        lock = threading.Lock()

        def watched(cmd, *a, **k):
            if not _is_worktree_add_or_remove(cmd):
                return _REAL_RUN(cmd, *a, **k)
            with lock:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            try:
                time.sleep(0.05)  # widen the window a real, loaded machine opens by chance
                return _REAL_RUN(cmd, *a, **k)
            finally:
                with lock:
                    state["now"] -= 1

        args = self._args()
        with patch.object(sweep.subprocess, "run", watched), ThreadPoolExecutor(6) as pool:
            results = list(pool.map(
                lambda j: sweep.run_job(j, args, self.repo, self.out_dir, self.scratch),
                self._jobs(6)))
        self.assertEqual(state["max"], 1,
                         "two git worktree add/remove commands ran on one repo at once")
        # every lane got its worktree: none was reported unavailable for a git failure
        self.assertEqual([r for r in results if "worktree add failed" in r.get("reason", "")], [])
        self.assertEqual(_entries(self.repo), 1, "a lane worktree was left behind")

    def test_a_failed_remove_does_not_leave_a_worktree_behind(self):
        """git worktree remove can fail under load. The sweep must clean up by hand."""
        def remove_always_fails(cmd, *a, **k):
            if isinstance(cmd, list) and "worktree" in cmd and "remove" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 128, "", "fatal: failed to read .git/worktrees/x/commondir")
            return _REAL_RUN(cmd, *a, **k)

        brief = self.root / "brief.md"
        brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture")
        argv = ["--brief", str(brief), "--base", self.head, "--head", self.head,
                "--repo", str(self.repo), "--out-dir", str(self.out_dir / "m"),
                "--timeout", "7", "--skip-tests", "test fixture: the test step has its own suite (test_review_tests_first)"]
        with patch.object(runner, "LANES", [("codex", None), ("cursor", None)]), \
                patch.dict(os.environ, {"PR_GATE_DISCOVERY_DIR": str(self.root / "state")}), \
                patch.object(sweep.subprocess, "run", remove_always_fails), \
                contextlib.redirect_stdout(io.StringIO()):
            sweep.main(argv)
        self.assertEqual(_entries(self.repo), 1, "a lane worktree was left behind")

    def test_a_failed_add_leaves_no_half_made_worktree(self):
        """A git failure while adding must not leave an admin folder or a scratch folder."""
        calls = {"n": 0}

        def add_fails_after_starting(cmd, *a, **k):
            if isinstance(cmd, list) and "worktree" in cmd and "add" in cmd:
                calls["n"] += 1
                _REAL_RUN(cmd, *a, **k)  # the worktree really is created ...
                return subprocess.CompletedProcess(  # ... but git reports a failure
                    cmd, 128, "", "fatal: failed to read .git/worktrees/x/commondir")
            return _REAL_RUN(cmd, *a, **k)

        with patch.object(sweep.subprocess, "run", add_fails_after_starting):
            result = sweep.run_job(self._jobs(1)[0], self._args(), self.repo,
                                   self.out_dir, self.scratch)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(_entries(self.repo), 1, "a half-made worktree was left behind")


if __name__ == "__main__":
    unittest.main()
