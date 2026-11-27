"""prod-lockout-check against a real Postgres wire server (PGlite over a socket, driven by psql).

Planted defects: the superuser `postgres` and `writer` (INSERT on lms_users) must be REFUSED
before the lockout query is ever sent; `reader` (SELECT only) runs it. A psql wrapper records
every SQL script sent, so "never ran the lockout query" is observed, not assumed.

Needs node, psql and @electric-sql/pglite(-socket) (resolved from ~/CARSI/node_modules). If any is
missing the tests FAIL loudly; a missing fixture is not a pass.
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("CONVEYOR_SCRIPTS", HERE.parent / "scripts"))
sys.path.insert(0, str(SCRIPTS))
import prod_lockout as P  # noqa: E402

NODE_MODULES = Path(os.environ.get("CONVEYOR_NODE_MODULES", str(Path.home() / "CARSI/node_modules")))
PASSWORD = "s3cret-fixture-pw"
STAFF_OK = ["phill.m@carsi.com.au", "support@carsi.com.au"]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Server:
    def __init__(self, user):
        self.dir = tempfile.mkdtemp(prefix="conveyor-pglite-")
        self.port = free_port()
        link = Path(self.dir) / "node_modules"
        link.symlink_to(NODE_MODULES)
        shutil.copy(HERE / "fixture_pglite.mjs", Path(self.dir) / "fixture.mjs")
        self.log = open(Path(self.dir) / "server.log", "w")
        self.proc = subprocess.Popen(["node", str(Path(self.dir) / "fixture.mjs"), str(Path(self.dir) / "db"), user, str(self.port)],
                                     cwd=self.dir, stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.time() + 90
        while time.time() < deadline:
            if "READY" in (Path(self.dir) / "server.log").read_text():
                return
            if self.proc.poll() is not None:
                break
            time.sleep(0.3)
        raise RuntimeError("PGlite fixture did not start: " + (Path(self.dir) / "server.log").read_text()[-500:])

    def url(self, user):
        return f"postgresql://{user}:{PASSWORD}@127.0.0.1:{self.port}/postgres?sslmode=disable"

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)


class LockoutHold(unittest.TestCase):
    servers = {}

    @classmethod
    def setUpClass(cls):
        for tool in ("node", "psql"):
            if not shutil.which(tool):
                raise RuntimeError(f"{tool} not on PATH: the read-only enforcement test cannot run (UNPROVEN, not passed)")
        if not (NODE_MODULES / "@electric-sql/pglite-socket").is_dir():
            raise RuntimeError(f"@electric-sql/pglite-socket missing under {NODE_MODULES}")
        cls.tmp = tempfile.mkdtemp(prefix="conveyor-psql-")
        cls.sqllog = Path(cls.tmp) / "sql.log"
        wrapper = Path(cls.tmp) / "psql"
        wrapper.write_text(f"#!/bin/bash\nIN=$(cat)\nprintf '%s\\n-----\\n' \"$IN\" >> {cls.sqllog}\n"
                           f"printf '%s' \"$IN\" | exec {shutil.which('psql')} \"$@\"\n")
        wrapper.chmod(0o755)
        P.PSQL = str(wrapper)
        for user in ("postgres", "writer", "reader"):
            cls.servers[user] = Server(user)

    @classmethod
    def tearDownClass(cls):
        for s in cls.servers.values():
            s.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.sqllog.write_text("")
        os.environ["CONVEYOR_NO_SECRET_RESOLVER"] = "1"
        os.environ["CONVEYOR_STATE"] = self.tmp  # no .env here unless a test writes one
        os.environ.pop(P.ENV_NAME, None)

    def tearDown(self):
        os.environ.pop(P.ENV_NAME, None)
        env_file = Path(self.tmp) / ".env"
        if env_file.exists():
            env_file.unlink()

    def check(self, user, staff):
        os.environ[P.ENV_NAME] = self.servers[user].url(user)
        st, detail = P.check(staff)
        self.assertNotIn(PASSWORD, detail)
        return st, detail

    def sent(self):
        return self.sqllog.read_text()

    def test_superuser_is_refused_before_any_lockout_query(self):
        st, detail = self.check("postgres", STAFF_OK)
        self.assertEqual(st, "REFUSED", detail)
        self.assertIn("superuser", detail)
        self.assertNotIn("WITH staff", self.sent())
        self.assertIn("rolsuper", self.sent())

    def test_insert_capable_role_is_refused(self):
        st, detail = self.check("writer", STAFF_OK)
        self.assertEqual(st, "REFUSED", detail)
        self.assertIn("table_write", detail)
        self.assertNotIn("superuser", detail)
        self.assertNotIn("WITH staff", self.sent())

    def test_read_only_role_passes_when_every_staff_address_is_admin(self):
        st, detail = self.check("reader", STAFF_OK)
        self.assertEqual(st, "PASS", detail)
        self.assertIn("phill.m@carsi.com.au PASS", detail)
        self.assertIn("support@carsi.com.au PASS", detail)
        self.assertIn("WITH staff", self.sent())
        self.assertIn("default_transaction_read_only = on", self.sent())
        self.assertIn("BEGIN TRANSACTION READ ONLY", self.sent())

    def test_student_role_row_outranks_admin_column(self):
        st, detail = self.check("reader", STAFF_OK + ["staff.student@carsi.com.au"])
        self.assertEqual(st, "FAIL", detail)
        self.assertIn("staff.student@carsi.com.au FAIL (effective_role=student", detail)

    def test_inactive_admin_and_missing_account_fail(self):
        st, detail = self.check("reader", ["inactive@carsi.com.au", "nobody@carsi.com.au"])
        self.assertEqual(st, "FAIL", detail)
        self.assertIn("inactive@carsi.com.au FAIL", detail)
        self.assertIn("nobody@carsi.com.au FAIL (effective_role=NO ACCOUNT", detail)

    def test_inactive_admin_alone_fails(self):
        st, detail = self.check("reader", ["inactive@carsi.com.au"])
        self.assertEqual(st, "FAIL", detail)

    def test_connection_failure_is_blocked_without_leaking_the_password(self):
        os.environ[P.ENV_NAME] = f"postgresql://reader:{PASSWORD}@127.0.0.1:{free_port()}/postgres?sslmode=disable"
        st, detail = P.check(STAFF_OK)
        self.assertEqual(st, "BLOCKED", detail)
        self.assertIn("psql exit", detail)
        self.assertNotIn(PASSWORD, detail)

    def test_secret_loaded_from_state_env_file(self):
        (Path(self.tmp) / ".env").write_text(f"{P.ENV_NAME}='{self.servers['reader'].url('reader')}'\n")
        st, detail = P.check(STAFF_OK)
        self.assertEqual(st, "PASS", detail)
        self.assertNotIn(PASSWORD, detail)

    def test_password_only_secret_is_blocked_as_malformed(self):
        (Path(self.tmp) / ".env").write_text(f"{P.ENV_NAME}='abcdefghijklmnopqrstuvwx'\n")
        st, detail = P.check(STAFF_OK)
        self.assertEqual(st, "BLOCKED")
        self.assertIn("secret malformed: expected postgresql://user:pass@host:port/db?sslmode=require", detail)
        self.assertNotIn("abcdefghijklmnopqrstuvwx", detail)
        self.assertEqual(self.sent(), "")

    def test_url_without_host_is_blocked_as_malformed(self):
        os.environ[P.ENV_NAME] = "postgresql:///postgres"
        st, detail = P.check(STAFF_OK)
        self.assertEqual(st, "BLOCKED")
        self.assertIn("secret malformed", detail)
        self.assertEqual(self.sent(), "")

    def test_missing_secret_is_blocked_not_passed(self):
        st, detail = P.check(STAFF_OK)
        self.assertEqual(st, "BLOCKED")
        self.assertIn(P.ENV_NAME, detail)
        self.assertEqual(self.sent(), "")

    def test_quote_in_staff_address_is_refused(self):
        os.environ[P.ENV_NAME] = self.servers["reader"].url("reader")
        st, _ = P.check(["x'); DROP TABLE lms_users; --@carsi.com.au"])
        self.assertEqual(st, "BLOCKED")
        self.assertEqual(self.sent(), "")

    def test_empty_staff_list_is_blocked(self):
        os.environ[P.ENV_NAME] = self.servers["reader"].url("reader")
        os.environ.pop("CARSI_STAFF_EMAILS", None)
        self.assertEqual(P.check(None)[0], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
