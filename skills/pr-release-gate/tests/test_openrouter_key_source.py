"""The OpenRouter review key is read from the Keychain first, and a rejected key names its store.

20/11/2026: both OpenRouter review lanes failed with "spend cap could not be checked
(HTTPError: HTTP Error 401: Unauthorized)". The founder-approved key lives in the macOS
Keychain (generic password, service `openrouter-api-key`), but the resolver read the files
first and the first file held a retired key. The message named neither the key's store nor
the cause, so the diagnosis took a full investigation.

The discovery sweep on 5af94e04 then found the Keychain read and the cap-check messages
leaking in several directions. The tests are grouped by defect class, one owner each:
  - KeychainReader: _read_keychain owns timeout, decoding, quoting and absent-vs-failed.
  - SourceOrder: the REAL CREDENTIAL_SOURCES order decides, env first.
  - CapCheckMessages: _cap_check_failure owns the text; only the key request can reject a key,
    and no exception text or response body reaches the message.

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
REFERENCES = Path(__file__).resolve().parents[1] / "references"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402

KEYCHAIN_VALUE = "inert-keychain-value"
FILE_VALUE = "inert-file-value"
MARKER = "inert-diagnostic-marker"


def _security(returncode: int = 0, stdout: bytes = KEYCHAIN_VALUE.encode() + b"\n", raises=None):
    """A stand-in for the `security` CLI that behaves like subprocess.run: with text=True it
    decodes stdout and can raise UnicodeDecodeError, exactly as the real call would."""
    def fake_run(argv, **kwargs):
        assert argv[:2] == ["security", "find-generic-password"], argv
        assert KEYCHAIN_VALUE not in " ".join(argv)  # the value is never on argv
        fake_run.kwargs = kwargs
        if raises is not None:
            raise raises
        out = stdout
        if kwargs.get("text"):
            out = stdout.decode("utf-8")  # may raise, as the real decode does
        return subprocess.CompletedProcess(argv, returncode, stdout=out,
                                           stderr="" if kwargs.get("text") else b"")
    return fake_run


class _Isolated(unittest.TestCase):
    """The real source order, with every FILE entry swapped in place for one temp file that
    holds a retired key, so no real store is read and the production order still decides."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env_file = Path(self.tmp.name) / "retired.env"
        self.env_file.write_text(f"OPENROUTER_API_KEY={FILE_VALUE}\n")
        keychain_type = getattr(runner, "KeychainItem", ())
        sources = [s if isinstance(s, keychain_type) else self.env_file
                   for s in runner.CREDENTIAL_SOURCES["OPENROUTER_API_KEY"]]
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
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

    def resolve(self, fake):
        with mock.patch.object(runner.subprocess, "run", side_effect=fake) as run:
            return runner.resolve_secret_source("OPENROUTER_API_KEY"), run


class SourceOrder(_Isolated):
    def test_keychain_wins_over_a_file_in_the_real_order(self):
        (value, source), run = self.resolve(_security())
        self.assertEqual(value, KEYCHAIN_VALUE)
        self.assertEqual(source, "Keychain item openrouter-api-key")
        self.assertEqual(run.call_args.args[0],
                         ["security", "find-generic-password", "-s", "openrouter-api-key", "-w"])

    def test_falls_back_to_the_file_only_when_the_item_is_absent(self):
        (value, source), _ = self.resolve(_security(returncode=44, stdout=b""))
        self.assertEqual((value, source), (FILE_VALUE, runner._source_label(self.env_file)))

    def test_environment_wins_and_the_keychain_is_not_read(self):
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "inert-env-value"}):
            (value, source), run = self.resolve(_security())
        self.assertEqual((value, source),
                         ("inert-env-value", "environment variable OPENROUTER_API_KEY"))
        run.assert_not_called()

    def test_keychain_is_not_consulted_off_macos(self):
        with mock.patch.object(runner.sys, "platform", "linux"):
            (value, _), run = self.resolve(_security())
        self.assertEqual(value, FILE_VALUE)
        run.assert_not_called()


class KeychainReader(_Isolated):
    def assertKeychainFailure(self, result, detail):
        value, source = result
        self.assertIsNone(value, "an unreadable Keychain item must not fall back to a retired file")
        self.assertIn("Keychain item openrouter-api-key could not be read", source or "")
        self.assertIn(detail, source)
        self.assertNotIn(KEYCHAIN_VALUE, source)

    def test_locked_item_is_a_failure_not_an_absent_item(self):
        result, _ = self.resolve(_security(returncode=36, stdout=b""))
        self.assertKeychainFailure(result, "security exit 36")

    def test_timeout_and_missing_binary_fail_closed_with_a_bounded_timeout(self):
        fake = _security(raises=subprocess.TimeoutExpired(["security"], 15))
        result, _ = self.resolve(fake)
        self.assertKeychainFailure(result, "timed out")
        self.assertLessEqual(fake.kwargs.get("timeout") or 10**6, 30)
        result, _ = self.resolve(_security(raises=FileNotFoundError("security")))
        self.assertKeychainFailure(result, "FileNotFoundError")

    def test_undecodable_value_never_raises_and_never_carries_the_bytes(self):
        try:
            result, _ = self.resolve(_security(stdout=KEYCHAIN_VALUE.encode() + b"\xff\xfe"))
        except UnicodeDecodeError as exc:  # 5af94e04: the exception object held the value
            self.fail(f"resolver raised {type(exc).__name__} carrying the item bytes")
        self.assertKeychainFailure(result, "not UTF-8")
        with mock.patch.object(runner.subprocess, "run",
                               side_effect=_security(stdout=b"inert\xff")):
            read = runner._read_keychain("openrouter-api-key")
        self.assertNotIn("inert", repr(read))

    def test_quoted_item_value_is_unquoted_like_a_file_value(self):
        (value, _), _ = self.resolve(_security(stdout=b'"' + KEYCHAIN_VALUE.encode() + b'"\n'))
        self.assertEqual(value, KEYCHAIN_VALUE)


class CapCheckMessages(unittest.TestCase):
    SOURCE = "~/.hermes/.env"

    @staticmethod
    def _urlopen(key_error=None, models_error=None):
        """Fake urlopen: the key request and the models request can fail independently."""
        def fake(req, timeout=None):
            url = req if isinstance(req, str) else req.full_url
            err = key_error if url.endswith("/api/v1/key") else models_error
            if err is not None:
                raise err
            body = (b'{"data": {"usage_daily": 0}}' if url.endswith("/api/v1/key")
                    else b'{"data": []}')
            return io.BytesIO(body)
        return fake

    @staticmethod
    def _http(code, url="https://openrouter.ai/api/v1/key"):
        return urllib.error.HTTPError(url, code, MARKER, {}, io.BytesIO(MARKER.encode()))

    def refusal(self, fake):
        with mock.patch.object(runner.urllib.request, "urlopen", side_effect=fake):
            return runner._openrouter_cap_refusal(FILE_VALUE, "m", "prompt", 5.0, 10, self.SOURCE)

    def test_key_request_401_names_the_source_not_the_value(self):
        msg = self.refusal(self._urlopen(key_error=self._http(401)))
        self.assertIn(f"key from {self.SOURCE} rejected (401)", msg)
        self.assertNotIn(FILE_VALUE, msg)

    def test_models_403_is_not_blamed_on_the_key(self):
        msg = self.refusal(self._urlopen(
            models_error=self._http(403, "https://openrouter.ai/api/v1/models")))
        self.assertNotIn("rejected", msg)
        self.assertIn("GET /api/v1/models: HTTP 403", msg)
        self.assertIn("refusing to spend", msg)

    def test_no_exception_text_or_body_reaches_the_refusal(self):
        for err in (self._http(500), RuntimeError(MARKER)):
            msg = self.refusal(self._urlopen(key_error=err))
            self.assertIn("refusing to spend", msg)
            self.assertNotIn(MARKER, msg)

    def test_lane_reports_the_store_that_supplied_the_rejected_key(self):
        with mock.patch.object(runner, "resolve_secret_source",
                               return_value=(FILE_VALUE, self.SOURCE)), \
                mock.patch.object(runner, "_diff_block", return_value=("diff", "note", {})), \
                mock.patch.object(runner, "_openrouter_scope_refusal", return_value=None), \
                mock.patch.object(runner, "_report_instruction", return_value=""), \
                mock.patch.object(runner.urllib.request, "urlopen",
                                  side_effect=self._urlopen(key_error=self._http(401))):
            ok, msg = runner.lane_openrouter("brief", Path("."), Path("out.json"), "a", "b")
        self.assertFalse(ok)
        self.assertIn(f"key from {self.SOURCE} rejected (401)", msg)
        self.assertNotIn(FILE_VALUE, msg)


class LaneReference(unittest.TestCase):
    def test_reference_states_the_resolution_order(self):
        text = (REFERENCES / "openrouter-lane.md").read_text()
        self.assertIn("Keychain item `openrouter-api-key`", text)
        self.assertNotIn("read from env at run time", text)


if __name__ == "__main__":
    unittest.main()
