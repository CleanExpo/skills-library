"""control-block-report.py groups a window by hook and rule and never hides what it could not read."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cbr", ROOT / "scripts" / "control-block-report.py")
cbr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cbr)
NOW = "2026-11-07T12:00:00Z"


def line(ts, hook="pr_release_gate", rule="malformed hook payload", digest="d1", program="git"):
    return json.dumps({"ts": ts, "hook": hook, "rule": rule, "tool": "Bash", "program": program,
                       "digest": digest, "length": 10, "session": "s"})


class Report(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="report-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.log = self.dir / "blocks.jsonl"

    def run_report(self, *args):
        out = self.dir / "out.json"
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cbr.main(["--log", str(self.log), "--now", NOW, "--json", *args])
        return rc, (json.loads(buf.getvalue()) if rc == 0 else None)

    def test_groups_by_hook_and_rule_inside_the_window(self):
        self.log.write_text("\n".join([
            line("2026-11-06T10:00:00Z", digest="a"),
            line("2026-11-06T11:00:00Z", digest="a"),
            line("2026-11-05T11:00:00Z", digest="b"),
            line("2026-11-05T11:00:00Z", hook="supabase_write_gate", rule="r2"),
            line("2026-10-01T11:00:00Z"),          # outside 7 days
            "not json",
        ]) + "\n", encoding="utf-8")
        rc, out = self.run_report()
        self.assertEqual(rc, 0)
        self.assertEqual(out["blocks_in_window"], 4)
        top = out["rules"][0]
        self.assertEqual((top["hook"], top["blocks"], top["distinct_commands"]), ("pr_release_gate", 3, 2))
        self.assertIn("1 unreadable", " ".join(out["sources"]))

    def test_programs_are_counted_and_no_command_text_is_printed(self):
        """Grill 18 round 6: a rule shows which programs it refused, never words of a command. A
        line in the older format (a `head` field) is still counted, and its head is not printed."""
        old = json.dumps({"ts": "2026-11-06T09:00:00Z", "hook": "pr_release_gate",
                          "rule": "malformed hook payload", "tool": "Bash", "digest": "d9",
                          "head": "git push origin OLDHEADTEXT", "session": "s"})
        self.log.write_text("\n".join([
            line("2026-11-06T10:00:00Z", digest="a"),
            line("2026-11-06T11:00:00Z", digest="b"),
            line("2026-11-06T12:00:00Z", digest="c", program="psql"),
            old,
        ]) + "\n", encoding="utf-8")
        rc, out = self.run_report()
        self.assertEqual(rc, 0)
        (row,) = out["rules"]
        self.assertEqual(row["blocks"], 4)
        self.assertEqual(row["programs"], {"git": 2, "psql": 1, "(not recorded)": 1})
        self.assertNotIn("heads", row)
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cbr.main(["--log", str(self.log), "--now", NOW]), 0)
        self.assertNotIn("OLDHEADTEXT", buf.getvalue())
        self.assertIn("git 2", buf.getvalue())

    def test_a_line_with_no_time_is_counted_as_undated_not_recent(self):
        self.log.write_text(line("") + "\n" + line("2026-11-07T01:00:00Z") + "\n", encoding="utf-8")
        rc, out = self.run_report()
        self.assertEqual((out["blocks_in_window"], out["undated_by_hook"]), (1, {"pr_release_gate": 1}))

    def test_no_log_is_unknown_not_zero(self):
        rc, out = self.run_report()
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
