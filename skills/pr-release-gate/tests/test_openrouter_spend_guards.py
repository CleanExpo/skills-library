"""The OpenRouter lane never spends past a cap, even when requests start together.

Founder, 25/12/2026 ("Yes, US$20 a month in total", UNI-4304). No network: the meter and
the completion request are fakes, and the holds file is a temporary one.
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402

DEEPSEEK = "deepseek/deepseek-v4.1-flash-1017"
KIMI = "moonshotai/kimi-k3.1-pro"
PRICE = {"prompt": 0.3, "completion": 1.2, "request": 0}
TOKENS = 250_000  # 250,000 output tokens at $1.20 a million = a $0.30 worst case


def _meter(**data):
    """A fake urlopen that answers only the key's meter. Any other request fails the test."""
    def _open(req, timeout=30):
        assert req.full_url.endswith("/api/v1/key"), req.full_url
        return io.BytesIO(json.dumps({"data": data}).encode())
    return mock.patch.object(runner.urllib.request, "urlopen", _open)


class MonthlyCap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.holds = self.dir / "holds.json"
        patch = mock.patch.object(runner, "OPENROUTER_HOLDS", self.holds)
        patch.start()
        self.addCleanup(patch.stop)

    def check(self, hold="h", monthly_cap=20.0, max_price=PRICE, cap=5.0, prompt=""):
        with redirect_stdout(io.StringIO()):
            return runner._openrouter_cap_refusal("k", max_price, prompt, cap, TOKENS, "test",
                                                  monthly_cap, hold)

    def lane(self, model, reply=None):
        """Run the real lane with the registry's own policy. Returns (message, requests)."""
        sent = []

        def answer(url, payload, headers, timeout=900):
            sent.append(payload)
            self.held_at_send = json.loads(self.holds.read_text())
            if isinstance(reply, Exception):
                raise reply
            return {"choices": [{"message": {"content": ""}}]} if reply is None else reply

        env = {"PR_GATE_OPENROUTER_MODEL": model, "OPENROUTER_API_KEY": "test-placeholder-not-a-key"}
        with mock.patch.dict(os.environ, env), redirect_stdout(io.StringIO()), \
                mock.patch.object(runner, "_http_json", answer), \
                mock.patch.object(runner, "_diff_block", lambda *a: ("DIFF", "note", {})), \
                mock.patch.object(runner, "_openrouter_scope_refusal", lambda *a: None):
            ok, msg = runner.lane_openrouter("brief", self.dir, self.dir / "out.json",
                                             "a" * 40, "b" * 40)
        self.assertFalse(ok, "no reply in this suite holds a valid report")
        self.assertFalse((self.dir / "out.json").exists())
        return msg, sent

    def test_under_the_monthly_cap_is_allowed(self):
        with _meter(usage_daily=0, usage_monthly=19.69):
            self.assertIsNone(self.check())

    def test_over_the_monthly_cap_is_refused_and_holds_nothing(self):
        with _meter(usage_daily=0, usage_monthly=19.71):
            self.assertIn("monthly cap", self.check())
        self.assertEqual(json.loads(self.holds.read_text()), {})

    def test_an_unreadable_month_refuses(self):
        for data in ({}, *({"usage_monthly": bad} for bad in (None, float("nan"), True, "x", []))):
            with self.subTest(data=data), _meter(usage_daily=0, **data):
                self.assertRegex(self.check() or "", "refus(ed|ing)")

    def test_a_negative_or_infinite_reading_is_not_headroom(self):
        good = {"usage_daily": 0, "usage_monthly": 0}
        for name in good:
            for bad in (-0.01, float("-inf"), float("inf")):
                with self.subTest(name=name, bad=bad), _meter(**{**good, name: bad}):
                    self.assertIn("refusing to spend", self.check() or "")

    def test_a_negative_worst_case_refuses(self):
        with _meter(usage_daily=0, usage_monthly=0):
            self.assertIn("refusing to spend",
                          self.check(max_price={**PRICE, "completion": -1.2}) or "")

    def test_an_invalid_hold_refuses(self):
        later = runner.time.time() + 600
        for hold in ({"usd": -100, "until": later}, {"usd": float("-inf"), "until": later},
                     {"usd": True, "until": later}, {"usd": 1, "until": float("nan")}):
            self.holds.write_text(json.dumps({"bad": hold}))
            with self.subTest(hold=hold), _meter(usage_daily=0, usage_monthly=19.9):
                self.assertIn("refusing to spend", self.check() or "")

    def test_an_infinite_cost_leaves_the_worst_case_held(self):
        with _meter(usage_daily=0, usage_monthly=0), redirect_stdout(io.StringIO()):
            self.assertIsNone(self.check("a"))
            runner._settle_openrouter_hold("a", {"usage": {"cost": float("inf")}})
        self.assertAlmostEqual(json.loads(self.holds.read_text())["a"]["usd"], 0.3)

    def test_the_daily_cap_still_binds(self):
        with _meter(usage_daily=4.9, usage_monthly=4.9):
            self.assertIn("daily cap", self.check())

    def test_the_worst_case_uses_the_price_ceiling(self):
        with _meter(usage_daily=0, usage_monthly=19.9):
            self.assertIn("$0.3000 worst case", self.check())

    def test_an_unreadable_holds_file_refuses(self):
        self.holds.write_text("{not json")
        with _meter(usage_daily=0, usage_monthly=0):
            self.assertIn("refusing to spend", self.check())

    def test_six_requests_started_together_cannot_pass_the_cap(self):
        # $1.00 is left and each may cost $0.30, so exactly three of the six may be sent.
        gate, results = threading.Barrier(6), []

        def one(n):
            gate.wait()
            results.append(runner._openrouter_cap_refusal("k", PRICE, "", 5.0, TOKENS, "test",
                                                          20.0, f"request-{n}"))
        with _meter(usage_daily=0, usage_monthly=19.0), redirect_stdout(io.StringIO()):
            threads = [threading.Thread(target=one, args=(n,)) for n in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(results), 6)
        self.assertEqual(results.count(None), 3, results)

    def test_a_hold_becomes_the_real_cost_and_expires(self):
        with _meter(usage_daily=0, usage_monthly=19.5), redirect_stdout(io.StringIO()):
            self.assertIsNone(self.check("a"))
            self.assertIn("monthly cap", self.check("b"))
            runner._settle_openrouter_hold("a", {})  # unknown cost: the worst case stays
            self.assertIn("monthly cap", self.check("b"))
            runner._settle_openrouter_hold("a", {"usage": {"cost": 0.01}})
            self.assertIsNone(self.check("b"))
            later = runner.time.time() + runner.OPENROUTER_HOLD_S + 1
            with mock.patch.object(runner.time, "time", return_value=later):
                self.assertIsNone(self.check("c"))
        self.assertEqual(list(json.loads(self.holds.read_text())), ["c"])

    def test_the_lane_applies_the_registry_cap_to_deepseek_and_not_to_kimi(self):
        with _meter(usage_daily=0, usage_monthly=19.99):
            msg, sent = self.lane(DEEPSEEK)
            self.assertIn("monthly cap", msg)
            self.assertEqual(sent, [])
            msg, sent = self.lane(KIMI)
            self.assertEqual(len(sent), 1, msg)
        with _meter(usage_daily=0):  # Kimi never needs the monthly figure
            self.assertEqual(len(self.lane(KIMI)[1]), 1)

    def test_the_lane_sends_the_price_ceiling_and_settles_the_cost(self):
        with _meter(usage_daily=0, usage_monthly=0):
            _, sent = self.lane(DEEPSEEK, {"choices": [{"message": {"content": ""}}],
                                           "usage": {"cost": 0.02}})
        self.assertEqual(sent[0]["provider"]["max_price"], PRICE)
        self.assertEqual([h["usd"] for h in json.loads(self.holds.read_text()).values()], [0.02])

    def test_the_reserve_covers_the_dearest_host_the_request_allows(self):
        # 25/12/2026: five passes of 64,000 output tokens cost about $0.020 each, three times
        # the listed price, because the host that answered charged more than the listed one.
        with _meter(usage_daily=0, usage_monthly=0):
            _, sent = self.lane(DEEPSEEK)
        ceiling = sent[0]["provider"]["max_price"]
        dearest = sent[0]["max_tokens"] * ceiling["completion"] / 1e6
        held = [h["usd"] for h in json.loads(self.holds.read_text()).values()]
        self.assertEqual(len(held), 1)
        self.assertGreaterEqual(held[0], dearest)
        self.assertGreater(held[0], 0.0203)

    def test_the_log_names_the_host_and_the_tokens(self):
        out = io.StringIO()
        with redirect_stdout(out):
            runner._settle_openrouter_hold("a", {"provider": "SomeHost", "usage": {
                "cost": 0.02, "prompt_tokens": 7, "completion_tokens": 9,
                "completion_tokens_details": {"reasoning_tokens": 5}}})
        for text in ("SomeHost", "7 in", "9 out", "5 reasoning", "$0.020000"):
            self.assertIn(text, out.getvalue())

    def test_spend_exactly_at_a_cap_is_allowed(self):
        half = {"prompt": 0, "completion": 0, "request": 0.5}  # exact in binary, so no rounding
        for data, refused in (({"usage_daily": 4.5, "usage_monthly": 19.5}, False),
                              ({"usage_daily": 4.75, "usage_monthly": 0}, True),
                              ({"usage_daily": 0, "usage_monthly": 19.75}, True)):
            self.holds.unlink(missing_ok=True)
            with self.subTest(data=data), _meter(**data):
                self.assertEqual(self.check(max_price=half) is not None, refused)

    def test_an_unreadable_cap_refuses(self):
        with _meter(usage_daily=0, usage_monthly=0):
            for caps in ({"cap": float("nan")}, {"monthly_cap": float("nan")}, {"cap": True},
                         {"monthly_cap": float("inf")}):
                with self.subTest(caps=caps):
                    self.assertIn("refusing to spend", self.check(**caps) or "")

    def test_a_missing_or_negative_price_refuses(self):
        # A negative input price beside a large output price still sums to a positive figure.
        with _meter(usage_daily=0, usage_monthly=0):
            for price in ({}, {"prompt": 0.3, "completion": 1.2}, {**PRICE, "prompt": -0.1},
                          {**PRICE, "request": -0.1}, {**PRICE, "completion": True}):
                with self.subTest(price=price):
                    self.assertIn("the price ceiling in lane_registry",
                                  self.check(max_price=price, prompt="x" * 1000) or "")

    def test_the_worst_case_counts_the_prompt_and_the_request_fee(self):
        with _meter(usage_daily=0, usage_monthly=19.9):
            msg = self.check(max_price={**PRICE, "request": 0.05}, prompt="x" * 1_000_000)
        self.assertIn("$0.6500 worst case", msg)  # 0.30 in, 0.30 out and the 0.05 fee

    def test_every_allowed_model_sends_a_price_ceiling(self):
        policy = runner.lane_registry.lane("openrouter")["usage_policy"]
        for model in policy["allowed_models"]:
            with self.subTest(model=model), _meter(usage_daily=0, usage_monthly=0):
                _, sent = self.lane(model)
                self.assertEqual(sent[0]["provider"]["max_price"],
                                 policy["provider"][model]["max_price"])

    def test_a_model_without_a_price_ceiling_is_refused_before_a_request(self):
        policy = runner.lane_registry.lane("openrouter")["usage_policy"]
        with mock.patch.dict(policy, {"provider": {}}), _meter(usage_daily=0, usage_monthly=0):
            msg, sent = self.lane(KIMI)
        self.assertIn("refusing to spend", msg)
        self.assertEqual(sent, [])

    def test_the_worst_case_is_held_before_the_request_and_kept_when_it_fails(self):
        for error in (TimeoutError("late"), runner.urllib.error.URLError("reset"),
                      runner.urllib.error.HTTPError("u", 500, "no", {}, io.BytesIO(b"no"))):
            self.holds.unlink(missing_ok=True)
            with self.subTest(error=type(error).__name__), _meter(usage_daily=0, usage_monthly=0):
                self.lane(DEEPSEEK, error)
                (hold,) = self.held_at_send.values()
                self.assertGreater(hold["usd"], 0.07)
                self.assertEqual(json.loads(self.holds.read_text()), self.held_at_send)

    def test_a_paid_reply_of_the_wrong_shape_is_reported_not_raised(self):
        for reply in ([], "text", {}, {"choices": None}, {"choices": [None]}, {"usage": [1]},
                      {"choices": [{"message": {"content": ""}}], "usage": "x"},
                      {"choices": [{"message": {"content": ""}}],
                       "usage": {"cost": True, "completion_tokens_details": [1]}}):
            self.holds.unlink(missing_ok=True)
            with self.subTest(reply=reply), _meter(usage_daily=0, usage_monthly=0):
                self.lane(DEEPSEEK, reply)
                self.assertEqual(json.loads(self.holds.read_text()), self.held_at_send)

    def test_a_held_lock_refuses(self):
        with _meter(usage_daily=0, usage_monthly=0), \
                mock.patch.object(runner, "_try_exclusive_lock", side_effect=OSError("held")), \
                mock.patch.object(runner.time, "monotonic", side_effect=[0, 31]):
            self.assertIn("refusing to spend", self.check() or "")


if __name__ == "__main__":
    unittest.main()
