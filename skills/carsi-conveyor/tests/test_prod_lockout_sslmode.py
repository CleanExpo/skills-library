#!/usr/bin/env python3
"""prod_lockout.pg_env must refuse a production URL that would let libpq talk in clear text.

On 28/11/2026 a review planted CARSI_PROD_DB_READONLY_URL=...?sslmode=disable and check() went on
to run both SQL calls with PGSSLMODE=disable; a URL with no sslmode left libpq on its default,
"prefer", which falls back to plaintext without a word. The read-only credentials and every
staff row would cross the network unencrypted.

Hermetic: no psql, no network. pg_env is pure, and check() is driven to the point where pg_env
refuses, with psql replaced by a recorder that must never be called. The companion
test_prod_lockout.py needs node, psql and PGlite; this file needs nothing.
"""
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("CONVEYOR_SCRIPTS", HERE.parent / "scripts"))
sys.path.insert(0, str(SCRIPTS))
import prod_lockout as P  # noqa: E402

REMOTE = "postgresql://reader:FAKE_pw_1@db.example.internal:25060/carsi"
STAFF = ["phill.m@carsi.com.au"]


class PgEnvSslmode(unittest.TestCase):
    def test_encrypted_modes_are_accepted_and_passed_to_libpq(self):
        for mode in ("require", "verify-ca", "verify-full"):
            env, secret = P.pg_env(f"{REMOTE}?sslmode={mode}")
            self.assertEqual(env["PGSSLMODE"], mode)
            self.assertEqual(env["PGHOST"], "db.example.internal")
            self.assertEqual(secret, "FAKE_pw_1")

    def test_plaintext_capable_modes_are_refused(self):
        for mode in ("disable", "allow", "prefer", "", "bogus"):
            url = f"{REMOTE}?sslmode={mode}" if mode else REMOTE
            with self.assertRaises(ValueError, msg=f"sslmode={mode or '(missing)'} must be refused") as cm:
                P.pg_env(url)
            self.assertIn("secret refused", str(cm.exception))
            self.assertIn("sslmode=require", str(cm.exception))
            self.assertNotIn("FAKE_pw_1", str(cm.exception), "the refusal must not carry the password")

    def test_loopback_fixture_may_skip_encryption(self):
        for host in ("127.0.0.1", "localhost", "[::1]"):
            env, _ = P.pg_env(f"postgresql://reader:pw@{host}:5433/postgres?sslmode=disable")
            self.assertEqual(env["PGSSLMODE"], "disable")

    def test_check_blocks_on_a_plaintext_url_before_any_psql_call(self):
        calls = []
        real = P.run_sql
        P.run_sql = lambda *a, **k: (calls.append(a), (0, "", ""))[1]
        try:
            os.environ[P.ENV_NAME] = f"{REMOTE}?sslmode=disable"
            os.environ["CONVEYOR_NO_SECRET_RESOLVER"] = "1"
            status, detail = P.check(STAFF)
        finally:
            P.run_sql = real
            os.environ.pop(P.ENV_NAME, None)
            os.environ.pop("CONVEYOR_NO_SECRET_RESOLVER", None)
        self.assertEqual(status, "BLOCKED", detail)
        self.assertIn("secret refused", detail)
        self.assertEqual(calls, [], "no SQL may be sent over a connection that could be plaintext")

    def test_check_still_reaches_the_role_probe_on_an_encrypted_url(self):
        """Positive control: the same path with sslmode=require gets as far as the first SQL call."""
        calls = []
        real = P.run_sql
        P.run_sql = lambda env, sql, secret: (calls.append(env["PGSSLMODE"]), (1, "", "fixture: no server"))[1]
        try:
            os.environ[P.ENV_NAME] = f"{REMOTE}?sslmode=require"
            os.environ["CONVEYOR_NO_SECRET_RESOLVER"] = "1"
            status, detail = P.check(STAFF)
        finally:
            P.run_sql = real
            os.environ.pop(P.ENV_NAME, None)
            os.environ.pop("CONVEYOR_NO_SECRET_RESOLVER", None)
        self.assertEqual(calls, ["require"])
        self.assertEqual(status, "BLOCKED")
        self.assertIn("role probe failed", detail)


if __name__ == "__main__":
    unittest.main(verbosity=2)
