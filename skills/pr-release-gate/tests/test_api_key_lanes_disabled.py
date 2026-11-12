"""Review lanes run on subscription accounts only, never API keys (founder, 26/10/2026).

Founder: "We are using Accounts not API calls." The release gate's step 4 had named the
OpenRouter swarm as lane 1, and the registry kept minimax, gemini and openrouter live, so
sessions kept reaching for API keys. These tests pin the rule where the routing lives:
no routed lane authenticates with an API-key secret, and naming one with --lane is refused.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import lane_registry  # noqa: E402

API_KEY_LANES = ("minimax", "gemini", "openrouter", "deepseek")


def _run(*args):
    env = {"HOME": os.environ.get("HOME", "/tmp"), "PATH": os.environ.get("PATH", ""), "TERM": "dumb"}
    return subprocess.run([sys.executable, str(SCRIPTS / "independent_review.py"), *args],
                          capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)


class ApiKeyLanesDisabledTests(unittest.TestCase):
    def test_no_routed_lane_uses_an_api_key_secret(self):
        routed = lane_registry.ordered()
        self.assertIn("codex", [l["id"] for l in routed])  # positive control: the list is real
        for row in routed:
            self.assertNotEqual(row["credential"].get("kind"), "secret",
                                f"lane {row['id']!r} is routed but authenticates with an API key")

    def test_api_key_lanes_are_registered_but_not_routed(self):
        routed = {l["id"] for l in lane_registry.ordered()}
        registered = {l["id"] for l in lane_registry.ordered(enabled_only=False)}
        for lane_id in API_KEY_LANES:
            self.assertIn(lane_id, registered)
            self.assertNotIn(lane_id, routed)

    def test_selecting_an_api_key_lane_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            brief = Path(d) / "brief.md"
            brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief")
            out = Path(d) / "report.json"
            r = _run("--lane", "openrouter", "--brief", str(brief), "--base", "a" * 40,
                     "--head", "b" * 40, "--repo", d, "--out", str(out))
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("registered but not routed: openrouter", r.stderr)
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
