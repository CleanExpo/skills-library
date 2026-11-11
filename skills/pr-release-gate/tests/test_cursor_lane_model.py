"""The Cursor review lane names its model on every call (11/11/2026).

cursor-agent without --model uses ~/.cursor/cli-config.json, which Cursor rewrites with
the last model any session used. On 11/11/2026 it held a model that was out of usage,
and the lane failed three times with "You're out of usage. Switch to Auto" while the
included Auto model answered normally when named. These tests pin the model on both
places that start cursor-agent.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review  # noqa: E402


def _model_of(argv):
    argv = list(argv)
    if "--model" not in argv:
        return None
    i = argv.index("--model")
    return argv[i + 1] if i + 1 < len(argv) else None


class CursorLaneModelTests(unittest.TestCase):
    def test_lane_cursor_passes_model_auto(self):
        seen = []

        def fake_run(argv, **kwargs):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 1, "", "")

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(independent_review, "which", return_value="/bin/cursor-agent"), \
                mock.patch.object(independent_review, "_head_state", return_value=None), \
                mock.patch.object(independent_review, "_restore_head", return_value=None), \
                mock.patch.object(independent_review.subprocess, "run", side_effect=fake_run):
            independent_review.lane_cursor("brief", Path(tmp), Path(tmp) / "out.json", "a" * 40, "b" * 40)
        cursor_calls = [a for a in seen if str(a[0]).endswith("cursor-agent")]
        self.assertEqual(len(cursor_calls), 1, seen)
        self.assertEqual(_model_of(cursor_calls[0]), independent_review.CURSOR_MODEL)
        self.assertEqual(independent_review.CURSOR_MODEL, "auto")

    def test_cursor_review_script_passes_model_auto(self):
        text = (SCRIPTS / "cursor-review.sh").read_text()
        lines = [l for l in text.splitlines() if "cursor-agent" in l and not l.lstrip().startswith("#")]
        self.assertTrue(lines, "cursor-review.sh no longer starts cursor-agent")
        for line in lines:
            self.assertIn("--model auto", line)


if __name__ == "__main__":
    unittest.main()
