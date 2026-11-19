"""Each mirrored job gets its own free ports for the app server its E2E tests start (19/11/2026).

On GitHub each job has a whole machine, so a Playwright webServer on localhost:3000 always
binds. On the Mini, another session's `next dev` held :3000, and the CARSI W0b receipt failed
twice on ci.yml e2e-tests ("http://localhost:3000 is already used") about 20 minutes into the
run. Waiting for the port is a race: the Claude desktop app restarts its preview server.

The mirror cannot move a port a repository hard-codes, so it hands every job three free ports,
E2E_PORT, E2E_PORT_2 and E2E_PORT_3, and a repository's Playwright config reads them with its
own defaults (3000, ...). GitHub never sets them, so GitHub's runs are unchanged. A value the
workflow or job sets itself wins.
"""
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

NAMES = ("E2E_PORT", "E2E_PORT_2", "E2E_PORT_3")
# The `test` line first: a step made only of `echo` lines counts as setup and is skipped.
STEP = {"id": "s", "name": "Report the E2E ports",
        "run": 'test -n "$E2E_PORT"\n'
               'echo p1="$E2E_PORT" >> "$GITHUB_OUTPUT"\n'
               'echo p2="$E2E_PORT_2" >> "$GITHUB_OUTPUT"\n'
               'echo p3="$E2E_PORT_3" >> "$GITHUB_OUTPUT"\n'}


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

    def tearDown(self):
        shutil.rmtree(mirror.STATE, ignore_errors=True)
        shutil.rmtree(self.root, ignore_errors=True)
        mirror.STATE = self.keep

    def _run(self, job_env=None, wf_env=None):
        ctx = mirror.Ctx(self.root, "b", "h", "br", "main")
        results: list[dict] = []
        job = {"steps": [STEP]}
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


if __name__ == "__main__":
    unittest.main()
