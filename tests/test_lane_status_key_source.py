"""bin/lane-status finds the review lane's key where the review lane finds it (UNI-3837).

lane-status read only the environment and ~/.hermes/.env, while independent_review.py also
reads the macOS Keychain. A key held only in the Keychain showed `NO KEY` on a lane that
worked. The resolver has one owner now; these tests fail if lane-status stops calling it.

Every key value here is an obvious placeholder, and HOME is a scratch folder.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "pr-release-gate" / "scripts"))

import independent_review  # noqa: E402 - the checkout's copy, not the installed one
import lane_registry  # noqa: E402,F401 - cached so lane-status reuses the checkout's copy

NAME = "OPENROUTER_API_KEY"
FAKE = "fake-value-for-lane-status-test"


def load_lane_status():
    path = ROOT / "bin" / "lane-status"
    mod = types.ModuleType("lane_status")
    mod.__file__ = str(path)
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), mod.__dict__)
    return mod


class LaneStatusKeyTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(NAME, None)
        self.keychain = independent_review.KeychainRead("absent", detail="item not found")
        sources = {NAME: [independent_review.KeychainItem("openrouter-api-key"),
                          self.home / ".hermes" / ".env"]}
        for patch in (mock.patch.dict(independent_review.CREDENTIAL_SOURCES, sources),
                      mock.patch.object(independent_review, "_read_keychain",
                                        lambda service: self.keychain)):
            patch.start()
            self.addCleanup(patch.stop)
        self.sent = []
        patch = mock.patch("urllib.request.urlopen", self.fake_urlopen)
        patch.start()
        self.addCleanup(patch.stop)
        self.mod = load_lane_status()

    def fake_urlopen(self, request, timeout=None):
        self.sent.append(request.get_header("Authorization"))
        return io.BytesIO(json.dumps({"data": {"total_credits": 5, "total_usage": 1}}).encode())

    def state(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            state, detail = self.mod.openrouter_state()
        for text in (state, detail, out.getvalue(), err.getvalue()):
            self.assertNotIn(FAKE, text, "the key value was shown")
        return state, detail

    def test_keychain_only_key_is_found(self):
        self.keychain = independent_review.KeychainRead("found", value=FAKE)
        state, _ = self.state()
        self.assertNotIn(state, ("NO KEY", "KEY UNREADABLE"))
        self.assertIn("$4.00", self.mod._openrouter_credit())
        self.assertEqual(self.sent[-1], f"Bearer {FAKE}")

    def test_the_review_lanes_resolver_is_the_one_called(self):
        seen = []

        def resolver(name):
            seen.append(name)
            return FAKE, "a stand-in store"

        with mock.patch.object(independent_review, "resolve_secret_source", resolver):
            state, _ = self.state()
        self.assertNotEqual(state, "NO KEY")
        self.assertIn(NAME, seen)

    def test_unreadable_keychain_is_not_reported_as_no_key(self):
        self.keychain = independent_review.KeychainRead("failed", detail="security exit 36")
        (self.home / ".hermes").mkdir()
        (self.home / ".hermes" / ".env").write_text(f"{NAME}={FAKE}\n", encoding="utf-8")
        state, detail = self.state()
        self.assertEqual(state, "KEY UNREADABLE")
        self.assertIn("could not be read", detail)
        self.assertEqual(self.sent, [], "a key from behind the unreadable store was used")

    def test_no_key_anywhere(self):
        state, detail = self.state()
        self.assertEqual(state, "NO KEY")
        self.assertIn("find-cred", detail)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
