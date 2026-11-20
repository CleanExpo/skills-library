"""The OpenRouter review key is read from the Keychain first, and a rejected key names its store.

20/11/2026: both OpenRouter review lanes failed with "spend cap could not be checked
(HTTPError: HTTP Error 401: Unauthorized)". The founder-approved key lives in the macOS
Keychain (generic password, service `openrouter-api-key`), but the resolver read the files
first and the first file held a retired key. The message named neither the key's store nor
the cause, so the diagnosis took a full investigation.

The values below are inert labels, not secret-shaped strings (skills/credential-custody).
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402

KEYCHAIN_VALUE = "inert-keychain-value"
FILE_VALUE = "inert-file-value"


def _security(found: bool):
    """A stand-in for the `security` CLI: the item exists, or exits 44 (item not found)."""
    def fake_run(argv, **kwargs):
        assert argv[:2] == ["security", "find-generic-password"], argv
        assert KEYCHAIN_VALUE not in argv  # the value is never on argv
        if found:
            return subprocess.CompletedProcess(argv, 0, stdout=KEYCHAIN_VALUE + "\n", stderr="")
        return subprocess.CompletedProcess(argv, 44, stdout="", stderr="item not found")
    return fake_run


class KeySourceOrder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env_file = Path(self.tmp.name) / "retired.env"
        self.env_file.write_text(f"OPENROUTER_API_KEY={FILE_VALUE}\n")
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
        # The real order with every file swapped for one temp file holding a retired key,
        # so the test reads no real store. Old code has no Keychain entries at all.
        keychain_type = getattr(runner, "KeychainItem", ())
        sources = [s for s in runner.CREDENTIAL_SOURCES["OPENROUTER_API_KEY"]
                   if isinstance(s, keychain_type)] + [self.env_file]
        self.patches = [
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(runner, "CREDENTIAL_SOURCES", {"OPENROUTER_API_KEY": sources}),
            mock.patch.object(runner.sys, "platform", "darwin"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_keychain_item_is_first_in_the_real_order(self):
        first = self.patches[1].temp_original["OPENROUTER_API_KEY"][0]
        self.assertEqual(getattr(first, "service", None), "openrouter-api-key")

    def test_keychain_wins_over_a_file(self):
        with mock.patch.object(runner.subprocess, "run", side_effect=_security(True)) as run:
            self.assertEqual(runner.resolve_secret("OPENROUTER_API_KEY"), KEYCHAIN_VALUE)
        argv = run.call_args.args[0]
        self.assertEqual(argv, ["security", "find-generic-password", "-s",
                                "openrouter-api-key", "-w"])

    def test_falls_back_to_the_file_when_the_item_is_missing(self):
        with mock.patch.object(runner.subprocess, "run", side_effect=_security(False)):
            value, source = runner.resolve_secret_source("OPENROUTER_API_KEY")
        self.assertEqual(value, FILE_VALUE)
        self.assertEqual(source, str(self.env_file))

    def test_keychain_is_not_consulted_off_macos(self):
        with mock.patch.object(runner.sys, "platform", "linux"), \
                mock.patch.object(runner.subprocess, "run") as run:
            self.assertEqual(runner.resolve_secret("OPENROUTER_API_KEY"), FILE_VALUE)
        run.assert_not_called()


class RejectedKeyNamesItsSource(unittest.TestCase):
    @staticmethod
    def _http_401(*args, **kwargs):
        raise urllib.error.HTTPError("https://openrouter.ai/api/v1/key", 401,
                                     "Unauthorized", {}, io.BytesIO(b"{}"))

    def test_cap_check_401_names_the_source_not_the_value(self):
        with mock.patch.object(runner.urllib.request, "urlopen", side_effect=self._http_401):
            msg = runner._openrouter_cap_refusal(FILE_VALUE, "m", "prompt", 5.0, 10,
                                                 "~/.hermes/.env")
        self.assertIn("key from ~/.hermes/.env rejected (401)", msg)
        self.assertNotIn(FILE_VALUE, msg)

    def test_lane_reports_the_store_that_supplied_the_rejected_key(self):
        with mock.patch.object(runner, "resolve_secret_source",
                               return_value=(FILE_VALUE, "~/.hermes/.env")), \
                mock.patch.object(runner, "_diff_block", return_value=("diff", "note", {})), \
                mock.patch.object(runner, "_report_instruction", return_value=""), \
                mock.patch.object(runner.urllib.request, "urlopen", side_effect=self._http_401):
            ok, msg = runner.lane_openrouter("brief", Path("."), Path("out.json"), "a", "b")
        self.assertFalse(ok)
        self.assertIn("key from ~/.hermes/.env rejected (401)", msg)
        self.assertNotIn(FILE_VALUE, msg)


if __name__ == "__main__":
    unittest.main()
