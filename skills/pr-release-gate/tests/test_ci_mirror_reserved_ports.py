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
import mirror_state  # noqa: E402,F401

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


def capped(values, cap=500):
    """free_port stand-in: the given draws, then the last one for ever, failing loudly after
    `cap` calls so an unbounded loop fails the test instead of hanging it."""
    seq = list(values)

    def draw():
        draw.calls += 1
        if draw.calls > cap:
            raise AssertionError(f"free_port called more than {cap} times: unbounded redraw")
        return seq[min(draw.calls - 1, len(seq) - 1)]
    draw.calls = 0
    return draw


class CrossServiceCollisionTests(unittest.TestCase):
    """Review of 94449682 (codex discovery, P1): a redraw for one service took the host port
    another service declares, and the chained rewrite sent localhost:5432 to the second one."""

    def _two_services(self, docker, draws, busy=()):
        ctx = mock.Mock(port_map={}, sub=lambda v: mirror.remap_ports(v, ctx.port_map))
        job = {"services": {"pg": {"image": "postgres:16", "ports": ["5432:5432"]},
                            "pg2": {"image": "postgres:16", "ports": ["5433:5433"]}}}
        with mock.patch.object(mirror, "loopback_port_free", side_effect=lambda p: p not in busy), \
             mock.patch.object(mirror, "free_port", side_effect=capped(draws)), \
             mock.patch.object(mirror.subprocess, "run", side_effect=docker):
            mirror.start_services("e2e", job, ctx)
        return ctx

    def test_a_redraw_never_takes_a_port_another_service_declares(self):
        docker = FakeDocker([refused(5432), OK, OK])
        ctx = self._two_services(docker, draws=[5433, 31234])
        self.assertEqual(ctx.port_map, {5432: 31234})
        runs = docker.runs()
        self.assertIn("31234:5432", runs[1])
        self.assertIn("5433:5433", runs[2])
        self.assertEqual(mirror.remap_ports("localhost:5432", ctx.port_map), "localhost:31234")

    def test_the_first_move_of_a_busy_port_never_takes_a_declared_port(self):
        # Same class on the path that existed before the retry: busy 5432, first draw 5433.
        docker = FakeDocker([OK, OK])
        ctx = self._two_services(docker, draws=[5433, 31234], busy={5432})
        self.assertEqual(ctx.port_map, {5432: 31234})
        self.assertIn("31234:5432", docker.runs()[0])

    def test_rewriting_does_not_chain(self):
        self.assertEqual(mirror.remap_ports("localhost:5432", {5432: 5433, 5433: 60000}),
                         "localhost:5433")
        self.assertEqual(mirror.remap_ports("127.0.0.1:5433/x localhost:5432", {5432: 5433, 5433: 60000}),
                         "127.0.0.1:60000/x localhost:5433")


class BoundedDrawTests(unittest.TestCase):
    """Review of 94449682 (codex discovery, P1): `while new in taken: new = free_port()` never
    ended when the OS kept answering an excluded port. draw_port is the one owner of drawing."""

    def test_a_service_redraw_that_keeps_getting_a_refused_port_fails_with_the_ports(self):
        draw = capped([5432])
        docker = FakeDocker([refused(5432)])
        ctx = mock.Mock(port_map={}, sub=lambda v: v)
        job = {"services": {"postgres": {"image": "postgres:16", "ports": ["5432:5432"]}}}
        with mock.patch.object(mirror, "loopback_port_free", return_value=True), \
             mock.patch.object(mirror, "free_port", side_effect=draw), \
             mock.patch.object(mirror.subprocess, "run", side_effect=docker):
            with self.assertRaises(mirror.Unrunnable) as cm:
                mirror.start_services("e2e", job, ctx)
        self.assertLessEqual(draw.calls, mirror.PORT_DRAW_LIMIT)
        self.assertIn("5432", str(cm.exception))
        self.assertIn("postgres", str(cm.exception))

    def test_e2e_ports_stop_drawing_when_the_os_keeps_answering_a_taken_port(self):
        draw = capped([40000])
        with mock.patch.object(mirror, "free_port", side_effect=draw):
            with self.assertRaises(mirror.Unrunnable):
                mirror.e2e_port_env({"APP_URL": "http://localhost:40000"})
        self.assertLessEqual(draw.calls, mirror.PORT_DRAW_LIMIT)

    def test_draw_port_skips_excluded_ports(self):
        with mock.patch.object(mirror, "free_port", side_effect=capped([5432, 5433, 31234])):
            self.assertEqual(mirror.draw_port({5432, 5433}), 31234)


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
