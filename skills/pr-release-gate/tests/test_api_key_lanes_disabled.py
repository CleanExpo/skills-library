"""Review lanes run on subscription accounts only, never API keys (founder, 26/10/2026),
with one named exception: OpenRouter for code reviews (founder, 19/11/2026, $5/day cap).

Founder: "We are using Accounts not API calls." The release gate's step 4 had named the
OpenRouter swarm as lane 1, and the registry kept minimax, gemini and openrouter live, so
sessions kept reaching for API keys. These tests pin the rule where the routing lives:
no routed lane authenticates with an API-key secret unless it is on the founder's
allow-list, and naming any other API-key lane with --lane is refused.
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

# Still off. OpenRouter left this list on 19/11/2026 by founder ruling.
API_KEY_LANES = ("minimax", "gemini", "deepseek")


def _run(*args):
    env = {"HOME": os.environ.get("HOME", "/tmp"), "PATH": os.environ.get("PATH", ""), "TERM": "dumb"}
    return subprocess.run([sys.executable, str(SCRIPTS / "independent_review.py"), *args],
                          capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)


class ApiKeyLanesDisabledTests(unittest.TestCase):
    def test_no_routed_lane_uses_an_api_key_secret_unless_excepted(self):
        routed = lane_registry.ordered()
        self.assertIn("codex", [l["id"] for l in routed])  # positive control: the list is real
        for row in routed:
            if lane_registry.uses_api_key(row):
                self.assertIn(row["id"], lane_registry.API_KEY_EXCEPTIONS,
                              f"lane {row['id']!r} is routed but authenticates with an API key")

    def test_exception_list_is_exactly_openrouter(self):
        # Widening this list is a founder decision; a test change here must cite one.
        self.assertEqual(set(lane_registry.API_KEY_EXCEPTIONS), {"openrouter"})

    def test_an_unlisted_api_key_lane_would_be_refused(self):
        # Negative control: the allow-list check must reject a secret lane not on it.
        fake = {"id": "newvendor", "credential": {"kind": "secret", "env": "X"}}
        self.assertFalse(lane_registry.api_key_route_allowed(fake))
        self.assertTrue(lane_registry.api_key_route_allowed(lane_registry.lane("openrouter")))

    def test_openrouter_is_routed_free_only_corroboration_with_cap(self):
        row = lane_registry.lane("openrouter")
        self.assertIn("openrouter", {l["id"] for l in lane_registry.ordered()})
        self.assertEqual(row["capabilities"], [lane_registry.CORROBORATION])
        self.assertTrue(row["usage_policy"]["free_models_only"])
        self.assertEqual(row["usage_policy"]["daily_cap_usd"], 5)
        self.assertIsNotNone(lane_registry.refuse_route("openrouter", [lane_registry.MUTATION]))

    def test_other_api_key_lanes_are_registered_but_not_routed(self):
        routed = {l["id"] for l in lane_registry.ordered()}
        registered = {l["id"] for l in lane_registry.ordered(enabled_only=False)}
        for lane_id in API_KEY_LANES:
            self.assertIn(lane_id, registered)
            self.assertNotIn(lane_id, routed)

    def test_selecting_an_unexcepted_api_key_lane_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            brief = Path(d) / "brief.md"
            brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief")
            out = Path(d) / "report.json"
            r = _run("--lane", "gemini", "--brief", str(brief), "--base", "a" * 40,
                     "--head", "b" * 40, "--repo", d, "--out", str(out))
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("registered but not routed: gemini", r.stderr)
            self.assertFalse(out.exists())

    def test_openrouter_paid_model_is_refused_without_a_request(self):
        # Routing the lane must not open the paid path: the lane itself refuses any
        # model without ':free' before it builds a diff or makes a request.
        import independent_review as ir
        from unittest import mock

        def no_network(*a, **k):
            raise AssertionError("a request was made for a paid model")

        env = {"PR_GATE_OPENROUTER_MODEL": "openai/gpt-5.6-sol",
               "OPENROUTER_API_KEY": "test-placeholder-not-a-key"}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, env), \
                mock.patch.object(ir, "_http_json", no_network), \
                mock.patch.object(ir, "_diff_block", no_network):
            ok, msg = ir.lane_openrouter("brief", Path(d), Path(d) / "out.json", "a" * 40, "b" * 40)
        self.assertFalse(ok)
        self.assertIn("refused paid OpenRouter model", msg)


if __name__ == "__main__":
    unittest.main()
