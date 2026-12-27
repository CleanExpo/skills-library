"""Codex reviews first and Cursor is its backup, with no end date (founder, 26/12/2026).

Phill was asked "Keep Cursor as the backup reviewer once Codex is back tomorrow?" and chose
"Yes, Codex first, Cursor backup". This replaces the 28/11/2026 removal of Cursor (UNI-3617)
and the later rulings that put Cursor first. The order test fails on main a68d8478, where Cursor
was off, and on b46dc58b, where Cursor came first.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "skills" / "pr-release-gate"
SCRIPTS = GATE / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review  # noqa: E402
import lane_registry  # noqa: E402
import pr_release_gate  # noqa: E402


def _run_review(lane, tmp):
    brief = Path(tmp) / "brief.md"
    brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief")
    env = {"HOME": os.environ.get("HOME", "/tmp"), "PATH": os.environ.get("PATH", ""), "TERM": "dumb"}
    return subprocess.run([sys.executable, str(SCRIPTS / "independent_review.py"), "--lane", lane,
                           "--brief", str(brief), "--base", "a" * 40, "--head", "b" * 40,
                           "--repo", tmp, "--out", str(Path(tmp) / "r.json")],
                          capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL,
                          timeout=60)


class CursorBackupLaneTests(unittest.TestCase):
    def test_the_review_chain_tries_codex_then_cursor(self):
        self.assertEqual([name for name, _ in independent_review.LANES][:2], ["codex", "cursor"])

    def test_cursor_is_on_in_its_own_row_with_the_ruling_and_no_removal_text(self):
        row = lane_registry.lane("cursor")
        self.assertIs(row["enabled"], True)
        self.assertNotIn("removed", row)
        self.assertIn("26/12/2026", row["note"])
        self.assertNotIn("claude", lane_registry.CURSOR_MODEL.lower())
        # Cursor stands in for Codex on Codex-built work too, so its model may be neither family.
        self.assertRegex(lane_registry.CURSOR_MODEL, r"^grok-")

    def test_the_command_line_knows_cursor_and_still_refuses_a_disabled_lane(self):
        # The fixture commits do not exist, so neither call can reach a reviewer.
        with tempfile.TemporaryDirectory() as tmp:
            cursor, gemini = _run_review("cursor", tmp), _run_review("gemini", tmp)
        self.assertNotIn("unknown lane", cursor.stderr)
        self.assertNotEqual(cursor.returncode, 0)
        self.assertEqual(gemini.returncode, 2, gemini.stderr)
        self.assertIn("unknown lane(s): gemini", gemini.stderr)

    def test_skill_lists_codex_then_cursor_then_claude(self):
        text = (GATE / "SKILL.md").read_text(encoding="utf-8")
        lanes = text[text.index("Pick in this order:"):
                     text.index("Never reach for or probe an API-key lane")]
        self.assertEqual(re.findall(r"^\s*\d\. \*\*(Codex|Cursor|A fresh Claude)", lanes, re.M),
                         ["Codex", "Cursor", "A fresh Claude"])
        self.assertIn("--lane cursor", lanes)

    def test_shared_rules_carry_the_dated_ruling_in_the_founders_words(self):
        text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn('Review order (founder, 26/12/2026): "Yes, Codex first, Cursor backup"', text)
        self.assertIn("Cursor receipts count, with no end date", text)

    def test_no_guide_still_says_cursor_is_off_or_first(self):
        stale = re.compile(r"Cursor is not a (?:review )?lane|Disabled Cursor|"
                           r"Cursor is (?:lane 1|the current reviewer|opportunistic only)|"
                           r"Cursor first\b", re.I)
        for text in ("- Cursor is not a review lane (UNI-3617).", "Cursor first, Codex backup."):
            self.assertRegex(text, stale)  # positive control
        guides = [ROOT / "CLAUDE.md", *(ROOT / "skills").rglob("*.md")]
        self.assertGreater(len(guides), 100)
        hits = [str(p.relative_to(ROOT)) for p in guides
                if stale.search(p.read_text(encoding="utf-8", errors="replace"))]
        self.assertEqual(hits, [])

    def test_cursor_only_helper_scripts_stay_gone(self):
        self.assertFalse((SCRIPTS / "cursor-review.sh").exists())
        self.assertFalse((SCRIPTS / "rereview.sh").exists())
        text = (ROOT / "skills" / "shipyard" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Codex reviews first; Cursor is the backup", text)  # right file
        self.assertNotIn("rereview.sh", text)


class CursorNeverReviewsItsOwnBuildTests(unittest.TestCase):
    """The ruling makes Cursor a backup reviewer; it does not let Cursor clear its own work.

    --primary-agent can only say claude or codex, so the name check alone accepts a Cursor
    review of commits Cursor wrote. The commits are read instead."""

    def _load(self, reviewer, *commits):
        """load_review on a branch of `commits`, each (author name, author email, message)."""
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args, who="Test"):
                return subprocess.run(["git", "-c", f"user.name={who}", "-c", "user.email=t@example.com",
                                       "-c", "commit.gpgsign=false", *args], cwd=tmp, check=True,
                                      capture_output=True, text=True).stdout.strip()
            git("init", "-q", "-b", "main")
            git("commit", "-q", "--allow-empty", "-m", "base")
            base = git("rev-parse", "HEAD")
            for i, (name, email, message, *committer) in enumerate(commits):
                (Path(tmp) / f"f{i}.py").write_text(f"x = {i}\n")
                git("add", ".")
                git("commit", "-q", f"--author={name} <{email}>", "-m", message,
                    who=(committer or ["Test"])[0])
            head = git("rev-parse", "HEAD")
            files = [f"f{i}.py" for i in range(len(commits))]
            checklist = [{"id": item, "verdict": "PASS", "evidence": "read " + files[0]}
                         for item in pr_release_gate.REVIEW_CHECKLIST]
            for item in checklist:
                if item["id"] == "mutation-control":
                    item.update(verdict="N/A", reason="fixture: no mutant run")
            report = Path(tmp) / "report.json"
            report.write_text(json.dumps({
                "schema": pr_release_gate.REVIEW_SCHEMA, "implementation_agent": "claude",
                "reviewer_agent": reviewer, "reviewer_session_id": "s", "base_sha": base,
                "head_sha": head, "verdict": "PASS", "blocking_findings": [],
                "reviewed_at": datetime.now(timezone.utc).isoformat(),
                "checklist": checklist, "coverage": {"reviewed": files, "not_reviewed": []}}))
            return pr_release_gate.load_review(report, "claude", base, head, Path(tmp))

    CLAUDE_BUILT = ("Phill", "p@example.com",
                    "a\n\nCo-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>")

    def test_cursor_review_of_a_claude_built_change_is_accepted(self):
        # Positive control, then text and names that contain "cursor" but do not make it the builder.
        for other in (("Phill", "p@example.com", "fix the cursor lane\n\nCursor is the backup."),
                      ("Phill", "p@example.com",
                       "a\n\nExample:\n    Co-authored-by: Cursor <x@y>\n\nEnd of example."),
                      ("Precursor", "ben@precursor.example", "a")):
            with self.subTest(other=other):
                self.assertEqual(self._load("cursor", self.CLAUDE_BUILT, other)["verdict"], "PASS")

    def test_cursor_review_of_a_cursor_built_commit_is_refused(self):
        for built in (("Phill", "p@example.com", "b\n\nCo-authored-by: Cursor <cursoragent@cursor.com>"),
                      ("Phill", "p@example.com", "b\n\nco-authored-by: Cursor Agent <x@example.com>"),
                      # git accepts a space before the colon and a value folded onto the next line.
                      ("Phill", "p@example.com", "b\n\nCo-authored-by : Cursor <x@example.com>"),
                      ("Phill", "p@example.com", "b\n\nCo-authored-by:\n Cursor <x@example.com>"),
                      # A later paragraph must not hide it: git alone reads only the last one.
                      ("Phill", "p@example.com", "b\n\nCo-authored-by: Cursor <x@example.com>\n\n"
                       "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"),
                      ("Phill", "p@example.com", "b\n\nMade-with: Cursor"),
                      ("Cursor Agent", "cursoragent@cursor.com", "b"),
                      ("cursor[bot]", "x@example.com", "b"),
                      ("Phill", "p@example.com", "b", "Cursor Agent")):
            # The Cursor commit sits below a Claude one: every commit is read, not only the head.
            with self.subTest(built=built), self.assertRaisesRegex(ValueError, "built by Cursor"):
                self._load("cursor", built, self.CLAUDE_BUILT)

    def test_codex_may_review_a_cursor_built_commit(self):
        built = ("Cursor Agent", "cursoragent@cursor.com", "b")
        self.assertEqual(self._load("codex", built)["verdict"], "PASS")


if __name__ == "__main__":
    unittest.main()
