"""RA-8946, the two tests that need a real container confined by macOS sandbox-exec.

Split out of test_local_walk_db.py (UNI-3845). They need macOS (sandbox-exec) AND Docker at
one of the fixed Mac paths. No GitHub-hosted runner has both: macos-latest has no Docker, and
ubuntu-latest has no sandbox-exec, where these classes skip themselves. So scripts/test-manifest.txt
declares this file `hosted-skip`: scripts/run-estate-checks.py leaves it out on a GitHub-hosted
runner (RUNNER_ENVIRONMENT == github-hosted) and runs it everywhere else, including the local CI
mirror that gates the release receipt. The helpers live in test_local_walk_db.py, the one owner.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_walk_db import DARWIN, LAUNCHER, _listener, _write_fake_prisma, tdb  # noqa: E402,F401


@unittest.skipUnless(DARWIN, "sandbox-exec is macOS only; elsewhere the launcher refuses (tested below)")
class SandboxConfinesTheChild(unittest.TestCase):
    def test_profile_allows_only_its_port(self):
        own, own_port = _listener()
        other, other_port = _listener()
        try:
            profile = tdb.sandbox_profile(own_port)
            for port, want in ((own_port, 0), (other_port, 1)):
                got = subprocess.run([tdb.SANDBOX_EXEC, "-p", profile, "/usr/bin/nc", "-z", "-w", "2",
                                      "127.0.0.1", str(port)], capture_output=True, timeout=30)
                self.assertEqual(got.returncode, want, f"port {port}")
            remote = subprocess.run([tdb.SANDBOX_EXEC, "-p", profile, "/usr/bin/nc", "-z", "-w", "3",
                                     "1.1.1.1", "443"], capture_output=True, timeout=30)
            self.assertNotEqual(remote.returncode, 0)
        finally:
            own.close()
            other.close()

    def test_the_child_cannot_reach_docker(self):
        # Docker could start a container with full network access, so the confined
        # process must not reach the Docker socket (unix socket, not an IP).
        try:
            docker = tdb._docker()
        except tdb.Refused:
            self.skipTest("Docker is not installed")
        outside = tdb._sh([docker, "ps", "-q"])
        if outside.returncode != 0:
            self.skipTest("the Docker daemon is not running, so there is nothing to refuse")
        inside = subprocess.run([tdb.SANDBOX_EXEC, "-p", tdb.sandbox_profile(5999), docker, "ps", "-q"],
                                capture_output=True, text=True, timeout=60)
        self.assertNotEqual(inside.returncode, 0, inside.stdout)


@unittest.skipUnless(DARWIN, "the end-to-end run needs sandbox-exec")
class EndToEnd(unittest.TestCase):
    """A real container, a real run: the child sees only the throwaway database."""

    def test_up_run_tamper_down(self):
        self.assertIsNotNone(shutil.which("docker") or os.path.exists("/usr/local/bin/docker"),
                             "Docker is required on this Mac for the walk database")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "walk-db"
            up = subprocess.run([sys.executable, str(LAUNCHER), "up", "--dir", str(folder)],
                                capture_output=True, text=True, timeout=300)
            self.assertEqual(up.returncode, 0, up.stderr)
            try:
                dsn = up.stdout.strip()
                self.assertRegex(dsn, r"\Apostgresql://walk:walk@127\.0\.0\.1:\d+/walk\Z")
                fake = Path(tmp) / "proj" / "node_modules" / ".bin" / "prisma"
                _write_fake_prisma(fake)
                other, other_port = _listener()
                env = dict(os.environ, OTHER_PORT=str(other_port),
                           SUPABASE_DB_URL="postgresql://p@db.abc.supabase.co/postgres",
                           DATABASE_URL="postgresql://p@db.abc.supabase.co/postgres")
                run = subprocess.run([sys.executable, str(LAUNCHER), "run", "--dir", str(folder), "--",
                                      str(fake), "migrate", "deploy"],
                                     capture_output=True, text=True, timeout=120, env=env)
                other.close()
                self.assertEqual(run.returncode, 0, run.stderr)
                seen = json.loads(run.stdout.strip().splitlines()[-1])
                self.assertEqual(seen["url"], dsn)
                self.assertEqual(seen["direct"], dsn)
                self.assertIsNone(seen["planted"])
                self.assertEqual(seen["own"], "open")
                self.assertEqual(seen["own6"], "open")
                self.assertEqual(seen["other"], "refused")
                self.assertEqual(seen["remote"], "refused")
                # A marker pointed at another port (a tunnel, Supabase local) is refused.
                marker = folder / tdb.MARKER
                original = marker.read_bytes()
                data = json.loads(original)
                marker.write_text(json.dumps(dict(data, port=54322)))
                tampered = subprocess.run([sys.executable, str(LAUNCHER), "url", "--dir", str(folder)],
                                          capture_output=True, text=True, timeout=60)
                self.assertEqual(tampered.returncode, 3, tampered.stdout)
                marker.write_bytes(original)
            finally:
                down = subprocess.run([sys.executable, str(LAUNCHER), "down", "--dir", str(folder)],
                                      capture_output=True, text=True, timeout=120)
            self.assertEqual(down.returncode, 0, down.stderr)
            self.assertIn("left in place", down.stderr)
            self.assertTrue((folder / tdb.MARKER).exists())   # down never deletes a file
            gone = subprocess.run([tdb._docker(), "inspect", json.loads(original)["container"]],
                                  capture_output=True, text=True, timeout=60)
            self.assertNotEqual(gone.returncode, 0, "down left the container running")

    def test_a_foreign_server_on_ipv6_loopback_never_receives_the_migration(self):
        """Codex final round: a server planted on [::1] at the walk port. On eaa322ff the
        container held only 127.0.0.1, the plant bound, `run` started and the child's
        connection to [::1]:<port> reached the planted server. Now the container holds
        [::1] too, so the plant cannot bind, and if it ever did, `run` would refuse."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "walk-db"
            up = subprocess.run([sys.executable, str(LAUNCHER), "up", "--dir", str(folder)],
                                capture_output=True, text=True, timeout=300)
            self.assertEqual(up.returncode, 0, up.stderr)
            accepted = []
            planted = None
            try:
                port = tdb._marker(folder.resolve())["port"]
                try:
                    planted = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
                    planted.bind(("::1", port))
                    planted.listen(8)
                    def serve():
                        while True:
                            try:
                                conn = planted.accept()[0]
                            except OSError:
                                return
                            accepted.append(1)
                            conn.close()
                    threading.Thread(target=serve, daemon=True).start()
                except OSError:
                    planted.close()
                    planted = None      # the walk container holds [::1]: the plant cannot bind
                fake = Path(tmp) / "proj" / "node_modules" / ".bin" / "prisma"
                _write_fake_prisma(fake)
                other, other_port = _listener()
                run = subprocess.run([sys.executable, str(LAUNCHER), "run", "--dir", str(folder), "--",
                                      str(fake), "migrate", "deploy"], capture_output=True, text=True,
                                     timeout=120, env=dict(os.environ, OTHER_PORT=str(other_port)))
                other.close()
                time.sleep(0.5)
                self.assertEqual(accepted, [], "the confined child reached the planted [::1] server")
                if planted is not None:
                    self.assertNotEqual(run.returncode, 0, "run started beside a foreign [::1] server")
                else:
                    # Not vacuous: the confined child must actually have run and reached
                    # [::1] at the walk port, which only our container can be holding.
                    self.assertEqual(run.returncode, 0, run.stderr)
                    seen = json.loads(run.stdout.strip().splitlines()[-1])
                    self.assertEqual(seen["own6"], "open")
            finally:
                if planted is not None:
                    planted.close()
                subprocess.run([sys.executable, str(LAUNCHER), "down", "--dir", str(folder)],
                               capture_output=True, text=True, timeout=120)


if __name__ == "__main__":
    unittest.main(verbosity=2)
