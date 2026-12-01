"""The SessionStart notice for handoffs another session left behind.

Runs the hook as a process with HOME and USERPROFILE in a temporary folder, so the real
~/.claude/handoffs is never read. Run: python hooks/SessionStart/test_20_context_handoff_resume.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent / "20_context_handoff_resume.py"
DAY = 86400


class Handoffs(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="handoff-"))
        self.addCleanup(shutil.rmtree, str(self.home), True)
        self.dir = self.home / ".claude" / "handoffs"

    def put(self, name, age_s=0, text="cwd: /work/x\ngoal: finish the job\n"):
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self.dir / name
        p.write_text(text, encoding="utf-8")
        t = time.time() - age_s
        os.utime(p, (t, t))
        return p

    def notice(self, stdin='{"source": "startup"}'):
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        r = subprocess.run([sys.executable, str(HOOK)], input=stdin, env=env, capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        if not r.stdout.strip():
            return ""
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "SessionStart")
        return out["additionalContext"]

    def test_silent_with_no_folder_and_with_an_empty_one(self):
        self.assertEqual(self.notice(), "")
        self.dir.mkdir(parents=True)
        self.assertEqual(self.notice(), "")

    def test_a_pending_handoff_is_named_with_its_folder_goal_and_age(self):
        p = self.put("abc.md", age_s=2 * 3600 + 60, text="# Handoff\nCWD: /work/x: y\nGoal: finish the job\n")
        n = self.notice()
        self.assertIn(f"- {p} (written 2h ago; cwd: /work/x: y) Goal: finish the job", n)
        self.assertIn("rename it to <name>.resumed.md", n)

    def test_a_handoff_with_no_headers_is_still_named(self):
        p = self.put("bare.md", text="just words\n")
        self.assertIn(f"- {p} (written 0h ago; cwd: unknown)", self.notice())

    def test_headers_past_line_15_are_not_read(self):
        self.put("a.md", text="x\n" * 14 + "cwd: /on-line-15\n")
        self.put("b.md", text="x\n" * 15 + "cwd: /on-line-16\n")
        n = self.notice()
        self.assertIn("/on-line-15", n)
        self.assertNotIn("/on-line-16", n)

    def test_a_resumed_handoff_is_not_pending(self):
        self.put("abc.resumed.md")
        self.assertEqual(self.notice(), "")

    def test_14_days_is_the_limit(self):
        self.put("old.md", age_s=14 * DAY + 600)
        self.assertEqual(self.notice(), "")
        self.put("new.md", age_s=14 * DAY - 600)
        n = self.notice()
        self.assertIn("new.md", n)
        self.assertNotIn("old.md", n)

    def test_the_five_newest_are_listed_newest_first_and_the_rest_counted(self):
        for i in range(7):
            self.put(f"s{i}.md", age_s=i * 3600 + 60)
        rows = [x for x in self.notice().splitlines() if x.startswith("- ")]
        self.assertEqual([Path(x[2:].split(" (written")[0]).name for x in rows[:5]],
                         [f"s{i}.md" for i in range(5)])
        self.assertEqual(rows[5:], [f"- and 2 older in {self.dir}"])

    def test_input_that_is_not_json_does_not_hide_a_handoff(self):
        self.put("abc.md")
        for stdin in ("", "not json", "[]"):
            with self.subTest(stdin=stdin):
                self.assertIn("abc.md", self.notice(stdin))

    def test_one_unreadable_entry_does_not_hide_the_others(self):
        self.put("good.md")
        (self.dir / "folder.md").mkdir()
        n = self.notice()
        self.assertIn("good.md", n)
        self.assertNotIn("folder.md", n)

    def test_the_notice_states_no_limit_of_its_own(self):
        self.put("abc.md")
        n = self.notice()
        for k in ("350k", "400k", "450k", "500k"):
            self.assertNotIn(k, n)


if __name__ == "__main__":
    unittest.main()
