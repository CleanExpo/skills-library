"""Review lanes run on subscription accounts only, never API keys (founder, 26/10/2026),
with one named exception: OpenRouter for code reviews (founder, 19/11/2026, $5/day cap).

Founder: "We are using Accounts not API calls." The release gate's step 4 had named the
OpenRouter swarm as lane 1, and the registry kept minimax, gemini and openrouter live, so
sessions kept reaching for API keys. These tests pin the rule where the routing lives:
no routed lane authenticates with an API-key secret unless it is on the founder's
allow-list, and naming any other API-key lane with --lane is refused.
"""
import json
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

    def test_enabling_an_unlisted_api_key_lane_does_not_route_it(self):
        from unittest import mock
        flipped = [dict(l, enabled=True) if l["id"] == "gemini" else l for l in lane_registry.LANES]
        with mock.patch.object(lane_registry, "LANES", flipped):
            routed = {l["id"] for l in lane_registry.ordered()}
        self.assertNotIn("gemini", routed)
        self.assertIn("openrouter", routed)  # positive control: the excepted lane still routes

    def test_openrouter_is_routed_on_the_two_named_models_with_cap(self):
        row = lane_registry.lane("openrouter")
        self.assertIn("openrouter", {l["id"] for l in lane_registry.ordered()})
        self.assertEqual(row["capabilities"], [lane_registry.CORROBORATION])
        self.assertEqual(row["usage_policy"]["allowed_models"],
                         ["moonshotai/kimi-k3.1-pro", "deepseek/deepseek-v4.1-flash-1017"])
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

    def _lane(self, model, cap_refusal=None, spent_check=None):
        import independent_review as ir
        from unittest import mock

        def no_network(*a, **k):
            raise AssertionError("a model request was made")

        env = {"PR_GATE_OPENROUTER_MODEL": model, "OPENROUTER_API_KEY": "test-placeholder-not-a-key"}
        patches = [mock.patch.dict(os.environ, env),
                   mock.patch.object(ir, "_http_json", no_network),
                   mock.patch.object(ir, "_diff_block", lambda *a: ("DIFF", "note", {})),
                   mock.patch.object(ir, "_openrouter_scope_refusal", lambda *a: None)]
        if cap_refusal is not None:
            patches.append(mock.patch.object(ir, "_openrouter_cap_refusal", lambda *a: cap_refusal))
        with tempfile.TemporaryDirectory() as d:
            for p in patches:
                p.start()
            try:
                return ir.lane_openrouter("brief", Path(d), Path(d) / "out.json", "a" * 40, "b" * 40)
            finally:
                for p in reversed(patches):
                    p.stop()

    def test_unnamed_model_is_refused_without_a_request(self):
        for model in ("openai/gpt-5.6-sol", "nvidia/nemotron-3-ultra-550b-a55b:free"):
            ok, msg = self._lane(model)
            self.assertFalse(ok)
            self.assertIn("only the founder-named review models are allowed", msg)

    def test_named_model_over_the_cap_is_refused_without_a_request(self):
        ok, msg = self._lane("moonshotai/kimi-k3.1-pro", cap_refusal="daily cap: refused")
        self.assertFalse(ok)
        self.assertEqual(msg, "daily cap: refused")

    def test_reasoning_is_capped_below_the_output_allowance(self):
        # DeepSeek once spent the whole allowance reasoning and wrote no report.
        import independent_review as ir
        from unittest import mock
        sent = {}

        def capture(url, payload, headers, timeout=900):
            sent.update(payload)
            return {"choices": [{"message": {"content": "no report"}, "finish_reason": "stop"}]}

        env = {"PR_GATE_OPENROUTER_MODEL": "deepseek/deepseek-v4.1-flash-1017",
               "OPENROUTER_API_KEY": "test-placeholder-not-a-key"}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, env), \
                mock.patch.object(ir, "_http_json", capture), \
                mock.patch.object(ir, "_diff_block", lambda *a: ("DIFF", "note", {})), \
                mock.patch.object(ir, "_openrouter_scope_refusal", lambda *a: None), \
                mock.patch.object(ir, "_openrouter_cap_refusal", lambda *a: None):
            ok, msg = ir.lane_openrouter("brief", Path(d), Path(d) / "out.json", "a" * 40, "b" * 40)
        self.assertFalse(ok)
        self.assertIn("finish_reason=stop", msg)
        self.assertLess(sent["reasoning"]["max_tokens"], sent["max_tokens"])

    def test_cap_check_fails_closed_and_counts_worst_case(self):
        import independent_review as ir
        from unittest import mock

        class Resp:
            def __init__(self, body):
                self.body = body

            def read(self):
                return json.dumps(self.body).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(spent):
            def _open(req, timeout=30):
                url = req if isinstance(req, str) else req.full_url
                if url.endswith("/key"):
                    return Resp({"data": {"usage_daily": spent}})
                return Resp({"data": [{"id": "m", "pricing": {"prompt": "0.001", "completion": "0.0001"}}]})
            return _open

        # 1000 chars * 0.001 + 1000 tokens * 0.0001 = 1.10 worst case.
        with mock.patch.object(ir.urllib.request, "urlopen", fake_urlopen(3.80)):
            self.assertIsNone(ir._openrouter_cap_refusal("k", "m", "x" * 1000, 5.0, 1000))
        with mock.patch.object(ir.urllib.request, "urlopen", fake_urlopen(3.95)):
            self.assertIn("would exceed $5.00", ir._openrouter_cap_refusal("k", "m", "x" * 1000, 5.0, 1000))

        def broken(*a, **k):
            raise OSError("meter down")
        with mock.patch.object(ir.urllib.request, "urlopen", broken):
            self.assertIn("refusing to spend", ir._openrouter_cap_refusal("k", "m", "x", 5.0, 10))


if __name__ == "__main__":
    unittest.main()
