"""The codex lane can write its report outside the worktree and keeps its last message (01/11/2026)."""
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402


class CodexCmdTests(unittest.TestCase):
    def test_report_dir_is_writable_and_last_message_is_saved(self):
        out = Path(tempfile.mkdtemp()) / "reports" / "report.json"
        cmd, last = runner._codex_cmd("/bin/codex", out, protect=Path(tempfile.mkdtemp()))
        self.assertEqual(cmd[:4], ["/bin/codex", "exec", "--sandbox", "workspace-write"])
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], str(out.parent.resolve()))
        self.assertEqual(cmd[cmd.index("--output-last-message") + 1], str(last))
        self.assertEqual(last.parent, out.parent.resolve())
        self.assertTrue(out.parent.is_dir())
        self.assertEqual(cmd[-1], "-")

    def test_failure_reason_reads_last_message(self):
        f = Path(tempfile.mkdtemp()) / "m.txt"
        f.write_text("pre-tool hook timed out")
        self.assertEqual(runner._read_tail(f), "pre-tool hook timed out")
        self.assertEqual(runner._read_tail(f.with_name("missing")), "")


if __name__ == "__main__":
    unittest.main()
