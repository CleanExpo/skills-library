"""Session start and Stop ask one rule which blockers bind this session (UNI-3636).

Session start used to list every open record: a single failure, a blocker from another repository
weeks old, a parked one. The installed copy was corrected by hand on 28/11/2026 and this copy was
not, so releasing it would have brought the noise back. binding_blockers() is the one owner.

Every case runs guard.py as a process on a throwaway ledger. UNITE_GUARD_PY selects another copy.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = Path(os.environ.get("UNITE_GUARD_PY") or HERE / "plugin" / "scripts" / "guard.py")
DAY = 86400


class BindingBlockers(unittest.TestCase):
    def run_hook(self, mode, **over):
        """One record in the ledger, then one hook run in /work/repo. Returns (exit code, stdout)."""
        now = int(time.time())
        rec = {"repo": "repo", "cmd": "git push origin main", "norm": "git push origin main",
               "cls": "auth", "fails": 2, "first_ts": now, "last_ts": now, "seq": 5, "errors": ["x"]}
        rec.update({k: (now + v if k in ("first_ts", "last_ts", "reassess_on") else v)
                    for k, v in over.items()})
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / ".claude" / "plugins" / "data" / "unite-loop-breaker-unite-group"
            folder.mkdir(parents=True)
            (folder / "unite-loop-ledger.json").write_text(json.dumps(
                {"attempts": {"%s::k::auth" % rec["repo"]: rec}, "hypotheses": [], "sessions": {}, "seq": 5}),
                encoding="utf-8")
            env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, CLAUDE_PLUGIN_DATA=str(folder))
            p = subprocess.run([sys.executable, "-B", str(GUARD), mode], env=env, capture_output=True, text=True,
                               timeout=60, input=json.dumps({"session_id": "s", "cwd": "/work/repo"}))
        return p.returncode, p.stdout

    def binds(self, **over):
        """(session start lists it, Stop blocks on it)."""
        rc1, listed = self.run_hook("session-start", **over)
        rc2, stopped = self.run_hook("stop", **over)
        self.assertEqual(rc1, 0, "session start never fails")
        return "git push origin main" in listed, (rc2 == 2 and '"decision": "block"' in stopped)

    def test_a_repeated_blocker_in_this_repo_binds_both(self):
        self.assertEqual(self.binds(), (True, True))

    def test_an_old_blocker_in_this_repo_still_binds_both(self):
        self.assertEqual(self.binds(first_ts=-32 * DAY, last_ts=-32 * DAY), (True, True))

    def test_a_recent_foreign_blocker_binds_both(self):
        self.assertEqual(self.binds(repo="elsewhere", last_ts=-DAY), (True, True))

    def test_session_start_is_silent_about_a_foreign_old_blocker(self):
        self.assertEqual(self.binds(repo="elsewhere", first_ts=-32 * DAY, last_ts=-32 * DAY), (False, False))

    def test_session_start_is_silent_about_a_single_failure(self):
        self.assertEqual(self.binds(fails=1), (False, False))

    def test_session_start_is_silent_about_a_parked_blocker_until_its_date(self):
        self.assertEqual(self.binds(reassess_on=DAY), (False, False))
        self.assertEqual(self.binds(reassess_on=-DAY), (True, True))


if __name__ == "__main__":
    unittest.main()
