"""Each mirrored job gets its own free ports for the app server its E2E tests start (19/11/2026).

On GitHub each job has a whole machine, so a Playwright webServer on localhost:3000 always
binds. On the Mini, another session's `next dev` held :3000, and the CARSI W0b receipt failed
twice on ci.yml e2e-tests ("http://localhost:3000 is already used") about 20 minutes into the
run. Waiting for the port is a race: the Claude desktop app restarts its preview server.

The mirror cannot move a port a repository hard-codes, so it hands every job three free ports,
E2E_PORT, E2E_PORT_2 and E2E_PORT_3, and a repository's Playwright config reads them with its
own defaults (3000, ...). GitHub never sets them, so GitHub's runs are unchanged. A value the
workflow or job sets itself wins.

Review r1 of 38b21382 (two P1s): ports are handed out only to jobs that run Playwright, so a
host that refuses loopback binds (a review sandbox) no longer breaks every other job; and they
are chosen after services start, never equal to a port a remapped service took.
"""
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401

NAMES = ("E2E_PORT", "E2E_PORT_2", "E2E_PORT_3")
# The `test` line first: a step made only of `echo` lines counts as setup and is skipped.
# The `: playwright` line marks the job as a Playwright job, as `npx playwright test` would.
STEP = {"id": "s", "name": "Report the E2E ports",
        "run": 'test -n "$E2E_PORT"\n'
               ': playwright test\n'
               'echo p1="$E2E_PORT" >> "$GITHUB_OUTPUT"\n'
               'echo p2="$E2E_PORT_2" >> "$GITHUB_OUTPUT"\n'
               'echo p3="$E2E_PORT_3" >> "$GITHUB_OUTPUT"\n'}
# A job with no Playwright step: it must run as before and get no E2E ports.
PLAIN = {"id": "s", "name": "Report whether E2E ports were set",
         "run": 'test -d .\n'
                'echo p1="${E2E_PORT-unset}" >> "$GITHUB_OUTPUT"\n'}


def _bindable(port: int) -> bool:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


class E2EPortTests(unittest.TestCase):
    def setUp(self):
        self.keep = mirror.STATE
        mirror.STATE = Path(tempfile.mkdtemp(prefix="ci-mirror-state-", dir="/tmp"))
        self.root = Path(tempfile.mkdtemp(prefix="ci-mirror-e2e-", dir="/tmp"))
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        # A Playwright job also gets a private copy of the browser cache; these tests are about
        # ports, so no copy is made (on the Mini the cache resolves under /Volumes, which the
        # mirror refuses to launch from).
        browsers = mock.patch.object(mirror, "playwright_browsers", return_value=None)
        browsers.start()
        self.addCleanup(browsers.stop)

    def tearDown(self):
        shutil.rmtree(mirror.STATE, ignore_errors=True)
        shutil.rmtree(self.root, ignore_errors=True)
        mirror.STATE = self.keep

    def _run(self, job_env=None, wf_env=None, step=STEP):
        ctx = mirror.Ctx(self.root, "b", "h", "br", "main")
        results: list[dict] = []
        job = {"steps": [step]}
        if job_env:
            job["env"] = job_env
        wf = {"env": wf_env} if wf_env else {}
        mirror.run_job("w.yml", wf, "j", job, self.root, ctx, [], results)
        self.assertEqual([r["status"] for r in results], ["PASS"], results)
        return ctx.outputs["s"]

    def test_every_job_gets_three_distinct_free_ports(self):
        out = self._run()
        ports = [int(out[k]) for k in ("p1", "p2", "p3")]
        self.assertEqual(len(set(ports)), 3, ports)
        for p in ports:
            self.assertTrue(1024 < p < 65536, p)
            self.assertTrue(_bindable(p), f"port {p} handed to the job is not free")

    def test_a_held_port_is_never_handed_out(self):
        with socket.socket() as held:
            held.bind(("127.0.0.1", 0))
            held.listen()
            busy = held.getsockname()[1]
            env = mirror.e2e_port_env({})
            self.assertNotIn(str(busy), env.values())
            for name in NAMES:
                self.assertTrue(_bindable(int(env[name])), env)

    def test_a_port_the_job_sets_itself_wins(self):
        out = self._run(job_env={"E2E_PORT": "4100"})
        self.assertEqual(out["p1"], "4100")
        self.assertNotEqual(out["p2"], "")

    def test_a_port_the_workflow_sets_wins(self):
        out = self._run(wf_env={"E2E_PORT_2": "4200"})
        self.assertEqual(out["p2"], "4200")
        self.assertNotEqual(out["p1"], "")

    def test_a_job_without_playwright_gets_no_ports(self):
        out = self._run(step=PLAIN)
        self.assertEqual(out["p1"], "unset")

    def test_a_host_that_refuses_binds_still_runs_every_job(self):
        # r1 P1: a review sandbox refuses bind(127.0.0.1, 0). A job with no Playwright step
        # must not even ask; a Playwright job falls back to the repo's own default ports.
        refuse = mock.patch.object(mirror, "free_port", side_effect=PermissionError(1, "bind refused"))
        with refuse:
            self.assertEqual(self._run(step=PLAIN)["p1"], "unset")
            ctx = mirror.Ctx(self.root, "b", "h", "br", "main")
            results: list[dict] = []
            mirror.run_job("w.yml", {}, "j", {"steps": [STEP]}, self.root, ctx, [], results)
        # `test -n "$E2E_PORT"` fails: no port was set, and the job ran rather than crashed.
        self.assertEqual([r["status"] for r in results], ["FAIL"], results)
        self.assertNotIn("Traceback", results[0]["detail"])

    def test_reserved_ports_are_never_handed_out(self):
        draws = iter([50101, 50102, 50103, 50104])
        with mock.patch.object(mirror, "free_port", side_effect=lambda: next(draws)):
            env = mirror.e2e_port_env({}, reserved={50101})
        self.assertEqual([env[n] for n in NAMES], ["50102", "50103", "50104"])

    def test_a_port_named_anywhere_in_the_job_env_is_never_handed_out(self):
        # Review of b62ebf5a (P1): APP_URL=http://localhost:50102 kept 50102 free to hand out,
        # because only whole values were compared. Every number in any env value is reserved.
        draws = iter([50102, 5433, 50103, 50104, 50105])
        env = {"APP_URL": "http://localhost:50102/app", "DATABASE_URL": "postgresql://u@h:5433/db"}
        with mock.patch.object(mirror, "free_port", side_effect=lambda: next(draws)):
            out = mirror.e2e_port_env(env)
        self.assertEqual([out[n] for n in NAMES], ["50103", "50104", "50105"])

    def test_a_url_port_in_the_workflow_env_reaches_the_reservation(self):
        draws = iter([50102, 50103, 50104, 50105])
        with mock.patch.object(mirror, "free_port", side_effect=lambda: next(draws)):
            out = self._run(wf_env={"APP_URL": "http://localhost:50102"})
        self.assertEqual([out["p1"], out["p2"], out["p3"]], ["50103", "50104", "50105"])

    def test_a_port_a_remapped_service_took_is_never_an_e2e_port(self):
        # r1 P1: start_services moved a busy 5432 to a free port; the E2E ports are chosen after
        # that and must exclude it, even when the OS offers the same number again.
        draws = iter([50101, 50102, 50103, 50104])

        def fake_services(job_id, job, ctx):
            ctx.port_map[5432] = 50101
            return []

        with mock.patch.object(mirror, "start_services", side_effect=fake_services), \
             mock.patch.object(mirror, "free_port", side_effect=lambda: next(draws)):
            out = self._run()
        self.assertEqual([out["p1"], out["p2"], out["p3"]], ["50102", "50103", "50104"])


if __name__ == "__main__":
    unittest.main()
