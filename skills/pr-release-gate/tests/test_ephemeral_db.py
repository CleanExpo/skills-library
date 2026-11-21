"""UNI-3506: ephemeral_db.py gives the visual check a throwaway Postgres and nothing else.

The visual check could not capture a page whose tables only exist after a new migration
(RA-8495), and the host Postgres on 5432 is shared. ephemeral_db.py starts its OWN
container, migrates ONLY that container, runs the caller's command against it and always
removes it. These tests use a fake docker and a fake process runner: no container starts.
"""
import signal
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ephemeral_db as edb  # noqa: E402

CID = "c0ffee" + "0" * 58
PORT = 55001


class Done:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class FakeDocker:
    """Answers the docker commands ephemeral_db issues; records every call."""

    def __init__(self, run_rc=0, port=PORT, inspect_id=CID, ready_after=0, survives_rm=False):
        self.calls, self.removed = [], False
        self.run_rc, self.port, self.inspect_id = run_rc, port, inspect_id
        self.ready_after, self.ready_calls, self.survives_rm = ready_after, 0, survives_rm
        self.name = None

    def __call__(self, argv, env=None):
        self.calls.append(list(argv))
        verb = argv[1]
        if verb == "version":
            return Done(0, "29.0.0")
        if verb == "run":
            self.name = argv[argv.index("--name") + 1]
            self.run_env = dict(env or {})
            return Done(self.run_rc, CID + "\n" if self.run_rc == 0 else "", "boom" if self.run_rc else "")
        if verb == "port":
            return Done(0, f"127.0.0.1:{self.port}\n")
        if verb == "inspect":
            return Done(0, self.inspect_id + "\n")
        if verb == "exec":
            self.ready_calls += 1
            return Done(0 if self.ready_calls > self.ready_after else 2)
        if verb == "rm":
            self.removed = not self.survives_rm
            return Done(0)
        if verb == "ps":
            return Done(0, "" if self.removed else CID[:12] + "\n")
        raise AssertionError(f"unexpected docker call {argv}")


class FakeProcs:
    def __init__(self, fail_on=None, rc=1, raise_on=None):
        self.calls, self.fail_on, self.rc, self.raise_on = [], fail_on, rc, raise_on

    def __call__(self, argv, cwd=None, env=None):
        self.calls.append((list(argv), dict(env or {}), cwd))
        joined = " ".join(argv)
        if self.raise_on and self.raise_on in joined:
            raise self.raise_on_exc
        if self.fail_on and self.fail_on in joined:
            return self.rc
        return 0


def main(docker, procs, extra=(), cmd=("bash", "start-and-capture.sh")):
    argv = ["--repo", "/tmp/repo", "--ready-timeout", "2", *extra, "--", *cmd]
    return edb.main(argv, docker_run=docker, proc_run=procs, sleep=lambda _s: None)


def own_url(port=PORT, host="127.0.0.1"):
    return f"postgresql://vh@{host}:{port}/vh"


class Lifecycle(unittest.TestCase):
    def test_success_migrates_its_own_container_runs_the_command_and_removes_it(self):
        d, p = FakeDocker(), FakeProcs()
        self.assertEqual(main(d, p), 0)
        argvs = [c[0] for c in p.calls]
        self.assertEqual(argvs[-2][-3:], ["prisma", "migrate", "deploy"])
        self.assertEqual(argvs[-1], ["bash", "start-and-capture.sh"])
        for _, env, _ in p.calls:
            self.assertIn(f"@127.0.0.1:{PORT}/", env["DATABASE_URL"])
            self.assertEqual(env["DATABASE_URL"], env["DIRECT_URL"])
            self.assertEqual(env["EPHEMERAL_DB_CONTAINER"], d.name)
        self.assertTrue(d.removed)

    def test_container_is_published_on_loopback_only_with_a_docker_chosen_port(self):
        d = FakeDocker()
        main(d, FakeProcs())
        run = next(c for c in d.calls if c[1] == "run")
        self.assertIn("127.0.0.1::5432", run)
        self.assertIn("--rm", run)
        self.assertTrue(d.name.startswith("vh-ephemeral-db-"))
        self.assertIn(edb.IMAGE, run)
        self.assertTrue(edb.IMAGE.startswith("pgvector/pgvector@sha256:"))

    def test_password_is_generated_and_never_on_the_docker_command_line(self):
        d = FakeDocker()
        main(d, FakeProcs())
        run = next(c for c in d.calls if c[1] == "run")
        pw = d.run_env["POSTGRES_PASSWORD"]
        self.assertGreaterEqual(len(pw), 24)
        self.assertFalse(any(pw in a for a in run))
        self.assertIn("POSTGRES_PASSWORD", run)  # bare -e NAME: value comes from env

    def test_resolve_applied_runs_before_deploy_in_order(self):
        p = FakeProcs()
        main(FakeDocker(), p, ["--resolve-applied", "m1", "--resolve-applied", "m2"])
        argvs = [c[0] for c in p.calls]
        self.assertEqual(argvs[0][-4:], ["migrate", "resolve", "--applied", "m1"])
        self.assertEqual(argvs[1][-4:], ["migrate", "resolve", "--applied", "m2"])
        self.assertEqual(argvs[2][-2:], ["migrate", "deploy"])

    def test_after_migrate_runs_after_deploy_and_before_the_command(self):
        p = FakeProcs()
        main(FakeDocker(), p, ["--after-migrate", "npx --no-install tsx scripts/seed.ts"])
        argvs = [c[0] for c in p.calls]
        self.assertEqual(argvs[1], ["npx", "--no-install", "tsx", "scripts/seed.ts"])
        self.assertEqual(argvs[2], ["bash", "start-and-capture.sh"])

    def test_migration_failure_skips_the_command_and_still_removes_the_container(self):
        d, p = FakeDocker(), FakeProcs(fail_on="migrate deploy")
        self.assertNotEqual(main(d, p), 0)
        self.assertFalse(any(c[0][0] == "bash" for c in p.calls))
        self.assertTrue(d.removed)

    def test_command_failure_returns_its_code_and_removes_the_container(self):
        d, p = FakeDocker(), FakeProcs(fail_on="start-and-capture", rc=7)
        self.assertEqual(main(d, p), 7)
        self.assertTrue(d.removed)

    def test_docker_run_failure_still_removes_by_name(self):
        d = FakeDocker(run_rc=125)
        self.assertNotEqual(main(d, FakeProcs()), 0)
        self.assertTrue(any(c[1] == "rm" and d.name in c for c in d.calls))

    def test_never_ready_times_out_and_removes(self):
        d, p = FakeDocker(ready_after=10 ** 6), FakeProcs()
        clock = iter(range(0, 10 ** 6))
        rc = edb.main(["--repo", "/tmp/r", "--ready-timeout", "3", "--", "true"],
                      docker_run=d, proc_run=p, sleep=lambda _s: None, now=lambda: next(clock))
        self.assertNotEqual(rc, 0)
        self.assertEqual(p.calls, [])
        self.assertTrue(d.removed)

    def test_interrupt_mid_run_removes_the_container(self):
        for exc in (KeyboardInterrupt(), edb.Terminated(signal.SIGTERM)):
            with self.subTest(exc=type(exc).__name__):
                d, p = FakeDocker(), FakeProcs(raise_on="start-and-capture")
                p.raise_on_exc = exc
                self.assertNotEqual(main(d, p), 0)
                self.assertTrue(d.removed)

    def test_sigterm_and_sighup_become_an_exception_that_unwinds_cleanup(self):
        with self.assertRaises(edb.Terminated):
            edb._on_signal(signal.SIGTERM, None)

    def test_a_container_that_survives_removal_is_reported_as_failure(self):
        d = FakeDocker(survives_rm=True)
        self.assertNotEqual(main(d, FakeProcs()), 0)

    def test_no_docker_means_no_command_and_a_failure(self):
        p = FakeProcs()
        rc = edb.main(["--repo", "/tmp/r", "--", "true"],
                      docker_run=lambda argv, env=None: Done(1, "", "Cannot connect"),
                      proc_run=p, sleep=lambda _s: None)
        self.assertNotEqual(rc, 0)
        self.assertEqual(p.calls, [])

    def test_a_command_is_required(self):
        with self.assertRaises(SystemExit):
            edb.main(["--repo", "/tmp/r"], docker_run=FakeDocker(), proc_run=FakeProcs())


class RefusesForeignTargets(unittest.TestCase):
    def test_own_target_is_accepted(self):
        for host in ("127.0.0.1", "localhost"):
            edb.assert_own_target(own_url(host=host), edb.Docker(FakeDocker()), CID, PORT)

    def test_foreign_host_port_or_container_is_refused(self):
        cases = {
            "remote host": (own_url(host="db.example.com"), FakeDocker()),
            "lan host": (own_url(host="10.0.0.5"), FakeDocker()),
            "other port": (own_url(port=PORT + 1), FakeDocker()),
            "shared 5432": (own_url(port=5432), FakeDocker()),
            "opaque": ("${DATABASE_URL}", FakeDocker()),
            "not postgres": (f"mysql://vh@127.0.0.1:{PORT}/vh", FakeDocker()),
            "port now mapped elsewhere": (own_url(), FakeDocker(port=PORT + 9)),
            "name now belongs to another container": (own_url(), FakeDocker(inspect_id="f" * 64)),
        }
        for label, (url, docker) in cases.items():
            with self.subTest(label):
                with self.assertRaises(edb.ForeignTarget):
                    edb.assert_own_target(url, edb.Docker(docker), CID, PORT)

    def test_docker_allocating_5432_is_refused_before_any_migration(self):
        d, p = FakeDocker(port=5432), FakeProcs()
        self.assertNotEqual(main(d, p), 0)
        self.assertEqual(p.calls, [])
        self.assertTrue(d.removed)

    def test_every_database_step_rechecks_and_refuses_a_tampered_url(self):
        p = FakeProcs()
        env = {"DATABASE_URL": "postgresql://vh@db.example.com:5432/vh", "DIRECT_URL": own_url()}
        with self.assertRaises(edb.ForeignTarget):
            edb.run_db_step(["npx", "prisma", "migrate", "deploy"], "/tmp/r", env,
                            edb.Docker(FakeDocker()), CID, PORT, p)
        self.assertEqual(p.calls, [])

    def test_inherited_database_variables_never_reach_the_child(self):
        inherited = {"DATABASE_URL": "postgresql://u@prod.example.com:5432/p",
                     "DIRECT_URL": "postgresql://u@prod.example.com:5432/p",
                     "SHADOW_DATABASE_URL": "postgresql://u@prod.example.com/s",
                     "POSTGRES_PRISMA_URL": "x", "SUPABASE_DB_URL": "x",
                     "PGHOST": "prod.example.com", "PGPASSWORD": "x", "HOME": "/home/me"}
        env = edb.db_env(inherited, own_url(), "vh-ephemeral-db-x")
        self.assertEqual(env["DATABASE_URL"], own_url())
        self.assertEqual(env["DIRECT_URL"], own_url())
        for k in ("SHADOW_DATABASE_URL", "POSTGRES_PRISMA_URL", "SUPABASE_DB_URL", "PGHOST", "PGPASSWORD"):
            self.assertNotIn(k, env)
        self.assertEqual(env["HOME"], "/home/me")
        self.assertFalse(any("prod.example.com" in v for v in env.values()))


if __name__ == "__main__":
    unittest.main()
