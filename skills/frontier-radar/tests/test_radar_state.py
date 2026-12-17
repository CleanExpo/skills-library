"""frontier-radar state guards. Run: python3 skills/frontier-radar/tests/test_radar_state.py

Each test drives one guard to its refusal. Proved able to fail on 18/12/2026 by sabotaging
radar_state.py (expiry ignored, told-log not checked, claim not required): each sabotage
turned the matching test red.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "radar_state.py"


class RadarState(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, FRONTIER_RADAR_HOME=self.tmp.name,
                        FRONTIER_RADAR_NOW="2026-12-18T00:00:00+00:00")
        self.run_("init")

    def tearDown(self):
        self.tmp.cleanup()

    def run_(self, *args, now=None):
        env = dict(self.env)
        if now:
            env["FRONTIER_RADAR_NOW"] = now
        p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env)
        return p.returncode, json.loads(p.stdout) if p.stdout.strip() else {}

    def seed(self, key="v.release", run="r1", score=80):
        self.run_("enqueue", "--source", "s", "--key", key, "--title", "t", "--url", "https://example.com")
        self.run_("drain")
        self.run_("claim", "--key", key, "--run", run)
        return self.run_("item", "--key", key, "--run", run, "--score", str(score), "--verdict", "v",
                         "--use", "u", "--effort", "S", "--source-url", "https://example.com",
                         "--status", "proposed")

    def test_selftest_passes(self):
        rc, out = self.run_("selftest")
        self.assertEqual(rc, 0, out)

    def test_expired_claim_can_be_taken_over(self):
        self.run_("enqueue", "--source", "s", "--key", "k.one", "--title", "t", "--url", "https://x")
        self.run_("drain")
        self.assertEqual(self.run_("claim", "--key", "k.one", "--run", "r1", "--ttl-min", "10")[0], 0)
        self.assertEqual(self.run_("claim", "--key", "k.one", "--run", "r2")[0], 2)
        self.assertEqual(self.run_("claim", "--key", "k.one", "--run", "r2",
                                   now="2026-12-18T00:11:00+00:00")[0], 0)

    def test_item_write_needs_claim(self):
        self.run_("enqueue", "--source", "s", "--key", "k.two", "--title", "t", "--url", "https://x")
        self.run_("drain")
        rc, _ = self.run_("item", "--key", "k.two", "--run", "r1", "--score", "10", "--verdict", "v",
                          "--use", "u", "--effort", "S")
        self.assertEqual(rc, 2)

    def test_never_tells_twice(self):
        self.seed()
        self.assertTrue(self.run_("outbox", "--bar", "70")[1]["send"])
        self.assertEqual(self.run_("mark-told", "--key", "v.release", "--line", "x")[0], 0)
        self.assertEqual(self.run_("mark-told", "--key", "v.release", "--line", "x")[0], 2)
        self.assertFalse(self.run_("outbox", "--bar", "70")[1]["send"])

    def test_starts_quiet_below_bar(self):
        self.seed(score=65)
        self.assertFalse(self.run_("outbox", "--bar", "70")[1]["send"])

    def test_feedback_needs_phills_words(self):
        self.seed()
        self.assertEqual(self.run_("feedback", "--key", "v.release", "--reply", "yes", "--note", "")[0], 2)
        self.assertEqual(self.run_("feedback", "--key", "v.release", "--reply", "yes",
                                   "--note", "use this in Colosseum")[0], 0)
        learned = (Path(self.tmp.name) / "learned.md").read_text()
        self.assertIn("use this in Colosseum", learned)


if __name__ == "__main__":
    unittest.main(verbosity=2)
