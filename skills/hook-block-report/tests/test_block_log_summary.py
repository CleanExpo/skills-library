"""block_log_summary counts events per hook and reason, in the window, and says what it could not read."""
from __future__ import annotations

import datetime as dt
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import block_log_summary as summary  # noqa: E402
import block_event_golden as golden  # noqa: E402

NOW = dt.datetime(2026, 12, 6, 12, 0, 0, tzinfo=dt.timezone.utc)


def event(days_ago: float, hook: str, reason: str) -> str:
    when = (NOW - dt.timedelta(days=days_ago)).strftime(summary.TS)
    return json.dumps({"ts": when, "hook": hook, "reason": reason, "session": None, "host": "h"})


class Summary(unittest.TestCase):
    def setUp(self):
        self.tmp = golden.tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, month: str, *lines: str):
        (self.dir / f"{month}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_counts_per_hook_and_reason_inside_the_window_across_a_month_boundary(self):
        self.write("2026-12", event(1, "pr-release-gate", "multiline-git"),
                   event(2, "pr-release-gate", "multiline-git"), event(3, "supabase-write-gate", "untokenisable"),
                   event(20, "pr-release-gate", "multiline-git"))
        self.write("2026-11", event(8, "pr-release-gate", "no-verify-flag"), event(40, "x", "y"))
        result = summary.summarise(self.dir, 10, NOW)
        got = {(r["hook"], r["reason"]): r["count"] for r in result["counts"]}
        self.assertEqual(got, {("pr-release-gate", "multiline-git"): 2,
                               ("supabase-write-gate", "untokenisable"): 1,
                               ("pr-release-gate", "no-verify-flag"): 1})
        self.assertEqual((result["total"], result["unreadable_lines"], result["files_read"]), (4, 0, 2))

    def test_bad_lines_are_counted_not_guessed(self):
        self.write("2026-12", "not json", json.dumps({"ts": "2026-12-05T00:00:00Z", "hook": "git push x",
                                                      "reason": "r"}), event(1, "a", "b"), "")
        result = summary.summarise(self.dir, 7, NOW)
        self.assertEqual((result["total"], result["unreadable_lines"]), (1, 2))

    def test_a_missing_log_is_not_reported_as_no_blocks(self):
        result = summary.summarise(self.dir / "nowhere", 7, NOW)
        text = summary.render(result)
        self.assertEqual(result["files_read"], 0)
        self.assertIn("NOT proof of no blocks", text)
        # Review of a97c929c (P2): the JSON said complete=True for a folder that does not exist.
        self.assertFalse(result["complete"])
        self.assertIn("no-log-file", result["gaps"])

    def _unreadable(self, suffix: str):
        """A log file that exists but cannot be read (read_bytes raises, as for a file the
        user may not open)."""
        target = self.dir / f"2026-12{suffix}"
        target.write_bytes(b".\n" if suffix == ".errors" else (event(1, "a", "b") + "\n").encode())
        real = Path.read_bytes

        def deny(path, *a, **k):
            if path == target:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *a, **k)
        Path.read_bytes = deny
        self.addCleanup(setattr, Path, "read_bytes", real)
        return target

    def test_an_unreadable_errors_file_is_incomplete_not_a_crash(self):
        """Review of a97c929c (P2): an unreadable .errors file raised out of summarise()."""
        self.write("2026-12", event(1, "a", "b"))
        target = self._unreadable(".errors")
        result = summary.summarise(self.dir, 7, NOW)
        self.assertFalse(result["complete"])
        self.assertTrue(any(str(target) in u for u in result["unreadable_files"]))
        self.assertIn("INCOMPLETE", summary.render(result))

    def test_an_unreadable_event_file_is_incomplete_not_a_crash(self):
        """Review of a97c929c (P2): an unreadable .jsonl file raised out of summarise()."""
        target = self._unreadable(".jsonl")
        result = summary.summarise(self.dir, 7, NOW)
        self.assertFalse(result["complete"])
        self.assertTrue(any(str(target) in u for u in result["unreadable_files"]))
        text = summary.render(result)
        self.assertIn("INCOMPLETE", text)
        self.assertNotIn("NOT proof of no blocks", text)

    def test_the_report_holds_only_constants_and_counts(self):
        self.write("2026-12", event(1, "pr-release-gate", "multiline-git"))
        text = summary.render(summary.summarise(self.dir, 7, NOW))
        self.assertIn("pr-release-gate", text)
        self.assertIn("multiline-git", text)
        self.assertEqual(summary.main(["--days", "7", "--dir", str(self.dir), "--json"]), 0)


    def test_recorded_append_failures_make_the_total_incomplete(self):
        self.write("2026-12", event(1, "a", "b"))
        (self.dir / "2026-12.errors").write_bytes(b".\n.\n")
        result = summary.summarise(self.dir, 7, NOW)
        self.assertEqual((result["total"], result["append_failures"], result["complete"]), (1, 2, False))
        self.assertIn("INCOMPLETE", summary.render(result))

    def test_errors_alone_are_not_reported_as_no_blocks(self):
        (self.dir / "2026-12.errors").write_bytes(b".\n")
        result = summary.summarise(self.dir, 7, NOW)
        self.assertEqual((result["total"], result["files_read"], result["append_failures"]), (0, 0, 1))
        text = summary.render(result)
        self.assertIn("INCOMPLETE", text)
        self.assertNotIn("NOT proof of no blocks", text)

    def test_a_clean_window_is_complete(self):
        self.write("2026-12", event(1, "a", "b"))
        self.assertTrue(summary.summarise(self.dir, 7, NOW)["complete"])


if __name__ == "__main__":
    unittest.main()
