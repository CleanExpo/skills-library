"""runner_skip_alarm exits non-zero when the receipt runner's last runs were all skipped.

UNI-3575, 28/11/2026: the MacBook's receipt runner logged "skipped" 59 times in a row over
about 20 hours while macOS would not let it read its drive. Each run exited 0, so nothing
told anyone that no PR was getting a receipt.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "runner_skip_alarm.py"

SKIP = "=== 2026-11-28T0{h}:{m}:10Z skipped: /Volumes/MacBook SSD EXT not responding (ls timed out or failed)"
GATING = "=== 2026-11-28T06:30:20Z gating: CleanExpo/RestoreAssist#2728@b032b7c6ab08 CleanExpo/Unite-Group#1442@83efeb4e6fd3"
ENDED = "=== 2026-11-28T06:58:02Z run ended (exit 0)"
NOISE = ["BOT_RECEIPT skipped: another bot lane run holds the lock",
         "  3 passed, 1 skipped in 2.1s",
         "RECEIPT_AUTOPUBLISH published 0 of 2"]


def skips(n: int) -> list[str]:
    return [SKIP.format(h=1 + i // 3, m=("13", "33", "53")[i % 3]) for i in range(n)]


def alarm(lines: list[str] | None, *extra: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "runner.log"
        if lines is not None:
            log.write_text("\n".join(lines) + "\n")
        return subprocess.run([sys.executable, str(SCRIPT), "--log", str(log), *extra],
                              capture_output=True, text=True, timeout=60)


class RunnerSkipAlarm(unittest.TestCase):
    def test_three_skipped_runs_in_a_row_exit_non_zero_and_name_the_reason(self):
        r = alarm([GATING, *NOISE, ENDED, *skips(3)])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("RUNNER_SKIP_ALARM", r.stdout)
        self.assertIn("3 in a row", r.stdout)
        self.assertIn("MacBook SSD EXT not responding", r.stdout)
        self.assertIn("2026-11-28T01:13:10Z", r.stdout)  # the first skip of the streak

    def test_the_streak_count_covers_every_skip_since_the_last_working_run(self):
        r = alarm([GATING, ENDED, *skips(7)])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("7 in a row", r.stdout)

    def test_a_run_that_did_work_inside_the_last_three_clears_the_alarm(self):
        for lines in ([*skips(5), GATING, *NOISE, ENDED],
                      [*skips(5), GATING, ENDED, *skips(2)],
                      [*skips(1), GATING, *skips(1)]):
            r = alarm(lines)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("RUNNER_SKIP_OK", r.stdout)

    def test_fewer_runs_than_the_limit_is_not_an_alarm(self):
        self.assertEqual(alarm(skips(2)).returncode, 0)
        self.assertEqual(alarm([]).returncode, 0)

    def test_only_run_marker_lines_count_as_runs(self):
        # Gate output that merely contains the word must never be read as a skipped run,
        # and a "run ended" line is the end of a run already counted, not another run.
        r = alarm([GATING, *NOISE, *NOISE, *NOISE, ENDED, ENDED, ENDED])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = alarm([*skips(2), ENDED, *NOISE, *skips(1)])
        self.assertEqual(r.returncode, 1, "end and noise lines do not break a streak of skips")

    def test_limit_is_adjustable(self):
        self.assertEqual(alarm(skips(4), "--limit", "5").returncode, 0)
        self.assertEqual(alarm(skips(5), "--limit", "5").returncode, 1)
        self.assertEqual(alarm(skips(3), "--limit", "0").returncode, 2)

    def test_a_log_that_cannot_be_read_is_not_a_pass(self):
        r = alarm(None)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("RUNNER_SKIP_UNKNOWN", r.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([sys.executable, str(SCRIPT), "--log", tmp],
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("RUNNER_SKIP_UNKNOWN", r.stdout)

    def test_a_log_that_is_not_text_is_not_a_pass(self):
        # Bytes that do not decode are not evidence that the last runs did work, with or
        # without readable run lines around them.
        for raw in (b"\xff\xfe\x00\x00",
                    (GATING + "\n").encode() + b"\xff\xfe\x00\x00\n",
                    ("\n".join(skips(3)) + "\n").encode() + b"\xff\xfe\n"):
            with tempfile.TemporaryDirectory() as tmp:
                log = Path(tmp) / "runner.log"
                log.write_bytes(raw)
                r = subprocess.run([sys.executable, str(SCRIPT), "--log", str(log)],
                                   capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, (raw, r.stdout + r.stderr))
            self.assertIn("RUNNER_SKIP_UNKNOWN", r.stdout)


if __name__ == "__main__":
    unittest.main()
