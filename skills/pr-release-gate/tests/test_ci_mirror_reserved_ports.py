"""A service host port that Docker refuses is drawn again, not reported as "cannot run locally".

On 28-29/11/2026 two RestoreAssist receipt runs (RA-8665) on the PC failed the same way.
5432 was busy inside WSL, so start_services moved the service to free_port(). That port
came from WSL's ephemeral range (32768-60999), which overlaps Windows' dynamic range, where
Hyper-V reserves blocks. Docker Desktop then refused to publish it:

    ports are not available: exposing port TCP 0.0.0.0:55865 -> 127.0.0.1:0:
    /forwards/expose returned unexpected status: 500

55865 and 55803 both sat in the reserved block 55766-55865. A bind test inside WSL cannot
see a Windows reservation, so the only authority on whether a host port can be published is
Docker's own answer. These tests plant that answer.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

# The exact wording Docker Desktop 29.9.3 printed on the PC on 29/11/2026 for a host port
# inside a Windows excluded range (`docker run -p 49700:5432`, exit 125).
DESKTOP_REFUSAL = ("docker: Error response from daemon: ports are not available: exposing port "
                   "TCP 0.0.0.0:{port} -> 127.0.0.1:0: /forwards/expose returned unexpected "
                   "status: 500\n\nRun 'docker run --help' for more information")


class FakeDocker:
    """Answers `docker run` from a script of results; inspect says healthy, rm succeeds."""

    def __init__(self, run_results):
        self.run_results = list(run_results)
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        verb = cmd[1]
        if verb == "run":
            rc, err = self.run_results.pop(0)
            return mock.Mock(returncode=rc, stdout="" if rc else "cid\n", stderr=err)
        if verb == "inspect":
            return mock.Mock(returncode=0, stdout="healthy\n", stderr="")
        return mock.Mock(returncode=0, stdout="", stderr="")

    def runs(self):
        return [c for c in self.calls if c[1] == "run"]


def refused(port):
    return (125, DESKTOP_REFUSAL.format(port=port))


OK = (0, "")


class RefusedPortTests(unittest.TestCase):
    def _start(self, docker, *, busy, draws, ports=("5432:5432",)):
        ctx = mock.Mock(port_map={}, sub=lambda v: v)
        job = {"services": {"postgres": {"image": "postgres:16", "ports": list(ports)}}}
        with mock.patch.object(mirror, "loopback_port_free", return_value=not busy), \
             mock.patch.object(mirror, "free_port", side_effect=list(draws)), \
             mock.patch.object(mirror.subprocess, "run", side_effect=docker):
            names = mirror.start_services("e2e", job, ctx)
        return ctx, names

    def test_a_remapped_port_docker_refuses_is_drawn_again(self):
        # The RA-8665 failure: 5432 busy, the first draw is Windows-reserved.
        docker = FakeDocker([refused(55865), OK])
        ctx, names = self._start(docker, busy=True, draws=[55865, 31234])
        self.assertEqual(len(names), 1)
        self.assertEqual(ctx.port_map, {5432: 31234})
        runs = docker.runs()
        self.assertEqual(len(runs), 2)
        self.assertIn("55865:5432", runs[0])
        self.assertIn("31234:5432", runs[1])
        self.assertNotIn("55865:5432", runs[1])

    def test_the_workflows_own_port_docker_refuses_is_moved(self):
        # Free inside WSL, refused on the Windows side (a Windows process or a reservation).
        docker = FakeDocker([refused(5432), OK])
        ctx, _ = self._start(docker, busy=False, draws=[31234])
        self.assertEqual(ctx.port_map, {5432: 31234})
        self.assertIn("5432:5432", docker.runs()[0])
        self.assertIn("31234:5432", docker.runs()[1])

    def test_a_refused_port_is_never_offered_again(self):
        docker = FakeDocker([refused(55865), OK])
        ctx, _ = self._start(docker, busy=True, draws=[55865, 55865, 31234])
        self.assertEqual(ctx.port_map, {5432: 31234})
        self.assertIn("31234:5432", docker.runs()[1])

    def test_the_named_container_is_cleared_before_the_next_attempt(self):
        # The retry reuses the container name; a leftover would fail it as a name conflict.
        docker = FakeDocker([refused(55865), OK])
        self._start(docker, busy=True, draws=[55865, 31234])
        verbs = [c[1] for c in docker.calls]
        first, second = [i for i, v in enumerate(verbs) if v == "run"]
        between = docker.calls[first + 1:second]
        self.assertTrue(any(c[1] == "rm" for c in between), verbs)

    def test_retries_are_bounded_and_every_port_tried_is_reported(self):
        n = mirror.REFUSED_PORT_ATTEMPTS
        draws = [40000 + i for i in range(n + 1)]
        docker = FakeDocker([refused(p) for p in draws])
        with self.assertRaises(mirror.Unrunnable) as cm:
            self._start(docker, busy=True, draws=draws)
        self.assertEqual(len(docker.runs()), n)
        msg = str(cm.exception)
        for p in draws[:n]:
            self.assertIn(str(p), msg)
        self.assertIn("postgres", msg)

    def test_a_failure_that_is_not_a_port_refusal_is_not_retried(self):
        docker = FakeDocker([(125, "Error response from daemon: pull access denied for x")])
        with self.assertRaises(mirror.Unrunnable) as cm:
            self._start(docker, busy=True, draws=[31234, 31235])
        self.assertEqual(len(docker.runs()), 1)
        self.assertIn("pull access denied", str(cm.exception))

    def test_a_docker_run_that_does_not_finish_is_not_retried(self):
        # docker_call turns a timeout into Unrunnable; that is not a port refusal.
        def hang(cmd, **kw):
            hang.runs += 1
            raise mirror.subprocess.TimeoutExpired(cmd, 900)
        hang.runs = 0
        ctx = mock.Mock(port_map={}, sub=lambda v: v)
        job = {"services": {"postgres": {"image": "postgres:16", "ports": ["5432:5432"]}}}
        with mock.patch.object(mirror, "loopback_port_free", return_value=False), \
             mock.patch.object(mirror, "free_port", side_effect=[55865, 31234]), \
             mock.patch.object(mirror.subprocess, "run", side_effect=hang):
            with self.assertRaises(mirror.Unrunnable) as cm:
                mirror.start_services("e2e", job, ctx)
        # one `run`, then the teardown `rm` of the names started so far (none)
        self.assertEqual(hang.runs, 1)
        self.assertIn("did not finish", str(cm.exception))

    def test_a_refused_port_the_mirror_did_not_choose_and_cannot_move_is_not_retried(self):
        # An address-bound spec is published as written; the mirror never rewrites it.
        docker = FakeDocker([refused(5432)])
        with self.assertRaises(mirror.Unrunnable) as cm:
            self._start(docker, busy=False, draws=[31234], ports=("127.0.0.1:5432:5432",))
        self.assertEqual(len(docker.runs()), 1)
        self.assertIn("ports are not available", str(cm.exception))


class RefusalWordingTests(unittest.TestCase):
    def test_docker_desktop_forwarder(self):
        self.assertEqual(mirror.refused_host_port(DESKTOP_REFUSAL.format(port=55803)), 55803)

    def test_docker_desktop_forwarder_ipv6(self):
        text = "ports are not available: exposing port TCP [::]:55803 -> [::]:0: listen tcp6"
        self.assertEqual(mirror.refused_host_port(text), 55803)

    def test_linux_dockerd_allocator(self):
        text = ("docker: Error response from daemon: driver failed programming external "
                "connectivity on endpoint x: Bind for 0.0.0.0:5432 failed: port is already allocated.")
        self.assertEqual(mirror.refused_host_port(text), 5432)

    def test_linux_bind_in_use(self):
        text = ("Error starting userland proxy: listen tcp4 0.0.0.0:5432: bind: "
                "address already in use.")
        self.assertEqual(mirror.refused_host_port(text), 5432)

    def test_other_failures_name_no_port(self):
        self.assertIsNone(mirror.refused_host_port("pull access denied for postgres:99"))
        self.assertIsNone(mirror.refused_host_port(""))


if __name__ == "__main__":
    unittest.main()
