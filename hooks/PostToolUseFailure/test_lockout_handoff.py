"""10_lockout_handoff writes Live Desk text for the next session: that file is private to the
account. Codex review of 840624ac (28/11/2026): under umask 022 the handoff was created 0644
in a 0755 folder, readable by every other account in group staff on this machine. These tests
run the hook as a process with a throwaway HOME and a synthetic desk, and watch the mode.
Run: python3 hooks/PostToolUseFailure/test_lockout_handoff.py"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().with_name("10_lockout_handoff.py")
sys.path.insert(0, str(HOOK.parents[1] / "lib"))
from user_home import home_env  # noqa: E402

LOCKOUT = "Claude Code could not evaluate this action and is blocking it"
MARKER = "DESK-PRIVATE-7f3a"


class LockoutHandoff(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="lockout-"))
        (self.home / ".claude" / "state").mkdir(parents=True)
        (self.home / ".claude" / "state" / "live-desk.json").write_text(json.dumps(
            {"queue": [{"title": "T1", "detail": MARKER}], "ask": [{"text": "ask " + MARKER}]}), encoding="utf-8")
        self.env = dict(os.environ, **home_env(self.home))
        self.handoffs = self.home / ".claude" / "handoffs"

    def run_hook(self, event):
        return subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(event), capture_output=True,
                              text=True, env=self.env, timeout=60,
                              preexec_fn=lambda: os.umask(0o022))  # the mode an interactive shell gives

    @staticmethod
    def mode(p):
        return stat.S_IMODE(os.stat(p).st_mode)

    def lockout(self, session="probe1"):
        return {"session_id": session, "tool_name": "Bash", "error": LOCKOUT, "transcript_path": "/t.jsonl", "cwd": "/w"}

    def test_handoff_is_private_to_the_owner_under_umask_022(self):
        r = self.run_hook(self.lockout())
        self.assertEqual(r.returncode, 0, r.stderr)
        f = self.handoffs / "handoff-lockout-probe1.md"
        self.assertTrue(f.is_file(), list(self.handoffs.iterdir()) if self.handoffs.exists() else "no folder")
        self.assertEqual(self.mode(f), 0o600, oct(self.mode(f)))
        self.assertEqual(self.mode(self.handoffs), 0o700, oct(self.mode(self.handoffs)))
        self.assertIn(MARKER, f.read_text(encoding="utf-8"))  # the content still reaches the next session
        self.assertIn("handoff-lockout-probe1.md", r.stdout)

    def test_a_rewrite_of_an_exposed_file_ends_private_and_leaves_no_temp(self):
        self.handoffs.mkdir(parents=True)
        f = self.handoffs / "handoff-lockout-probe1.md"
        f.write_text("STALE-PREVIOUS-COPY\n", encoding="utf-8")
        os.chmod(f, 0o644)
        r = self.run_hook(self.lockout())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.mode(f), 0o600, oct(self.mode(f)))
        self.assertNotIn("STALE-PREVIOUS-COPY", f.read_text(encoding="utf-8"))
        self.assertEqual(sorted(p.name for p in self.handoffs.iterdir()), ["handoff-lockout-probe1.md"])

    def test_a_failure_that_is_not_a_lockout_writes_nothing(self):
        r = self.run_hook({"session_id": "probe2", "tool_name": "Bash", "error": "exit 1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.handoffs.exists())
        self.assertEqual(r.stdout, "")

    def test_session_id_cannot_escape_the_folder(self):
        r = self.run_hook(self.lockout(session="../../escape"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(p.name for p in self.handoffs.iterdir()), ["handoff-lockout-escape.md"])
        self.assertFalse((self.home / "escape.md").exists())


if __name__ == "__main__":
    unittest.main()
