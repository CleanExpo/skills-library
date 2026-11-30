"""A step this machine could not run is UNKNOWN, never a verdict on the PR (UNI-3575).

On 28/11/2026 Docker Desktop was not running on the MacBook after a restart. The mirror
recorded Unite-Group #1442's container step as FAIL and the gate said "a GitHub PR check
would fail on this head", although GitHub had run that check green on the same head.

The rule under test has two keys, and both must hold before a failed step is reported as
UNAVAILABLE-host: the step's own output says the Docker daemon could not be reached, AND
the daemon does not answer this host when asked directly. Either key alone stays FAIL.

No test here needs Docker: a stand-in `docker` is put first on PATH.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401
import pr_release_gate as gate  # noqa: E402
import test_ci_mirror_unproven_host as unproven  # noqa: E402  (its throwaway-HOME setUp)


def tearDownModule():
    mirror.discard_scratch()


DAEMON_MESSAGE = ("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
                  "Is the docker daemon running?")
# The daemon is not running: every call, the direct question included, gets the client's error.
DOCKER_DOWN = f"#!/bin/sh\necho '{DAEMON_MESSAGE}' >&2\nexit 1\n"
# The daemon answers; `run` fails for a reason of the workflow's own (an image that does not exist).
DOCKER_UP = ("#!/bin/sh\n"
             'if [ "$1" = version ]; then echo 27.3.1; exit 0; fi\n'
             'if [ "$1" = run ]; then echo "Unable to find image nope:latest locally" >&2; exit 125; fi\n'
             'echo "stand-in docker ran: $*"\nexit 0\n')

HEAD = "on: pull_request\njobs:\n  b:\n    runs-on: ubuntu-latest\n"
BUILD_THEN_AFTER = HEAD + ("    steps:\n      - name: build-image\n        run: docker build -t x .\n"
                           "      - name: after\n        run: test -f a.txt\n")
SAYS_DAEMON = HEAD + ("    steps:\n      - name: says-daemon\n        run: |\n"
                      f"          printf '%s\\n' '{DAEMON_MESSAGE}'\n          exit 1\n")
UNRELATED = HEAD + ("    steps:\n      - name: unit\n        run: |\n"
                    "          printf '%s\\n' 'AssertionError: 1 != 2'\n          exit 1\n")
SERVICE = HEAD + ("    services:\n      db:\n        image: nope:latest\n"
                  "    steps:\n      - name: after\n        run: test -f a.txt\n")
# What bash prints, with exit 127, when a step calls docker on a host that has no client.
NO_CLIENT_MESSAGE = "/tmp/step.sh: line 1: docker: command not found"
NO_CLIENT = HEAD + ("    steps:\n      - name: build-image\n        run: |\n"
                    f"          printf '%s\\n' '{NO_CLIENT_MESSAGE}' >&2\n          exit 127\n"
                    "      - name: after\n        run: test -f a.txt\n")
NOT_INSTALLED = "the docker client is not installed on this host"
AFTER = "      - name: after\n        run: test -f a.txt\n"
# Three ways a workflow keeps going after its Docker step did not work. On GitHub, where
# Docker works, the step does its job; here it could not, so the green is not this host's to give.
TOLERATED = HEAD + ("    steps:\n      - name: build-image\n        continue-on-error: true\n"
                    "        run: docker build -t x .\n") + AFTER
SWALLOWED = HEAD + ("    steps:\n      - name: build-image\n"
                    "        run: docker build -t x . || true\n") + AFTER
BRANCHED = HEAD + ("    steps:\n      - name: build-image\n        run: |\n"
                   "          if ! docker info; then echo 'no docker, skipping the image tests'; fi\n") + AFTER
# The same shapes failing for the workflow's own reason while Docker works here.
TOLERATED_OWN_FAILURE = HEAD + ("    steps:\n      - name: build-image\n        continue-on-error: true\n"
                                "        run: docker run nope:latest\n") + AFTER
TOLERATED_SAYS_DAEMON = HEAD + ("    steps:\n      - name: build-image\n        continue-on-error: true\n"
                                "        run: |\n"
                                f"          printf '%s\\n' '{DAEMON_MESSAGE}'\n          exit 1\n") + AFTER
NO_DOCKER_USED = HEAD + "    steps:\n" + AFTER


def docker_launch_raises(exc: BaseException, only: str | None = None):
    """Patch subprocess.run so the mirror's own `docker` calls raise `exc` (every call, or
    just the `only` subcommand); everything else, git included, runs for real."""
    real = subprocess.run

    def run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "docker" and only in (None, cmd[1]):
            raise exc
        return real(cmd, *args, **kwargs)
    return mock.patch.object(mirror.subprocess, "run", side_effect=run)
# `gate` is the usual all-green job: it always runs and fails unless `b` succeeded.
# `last` needs `gate`, so it is two jobs away from the step this host could not run.
NEEDS = BUILD_THEN_AFTER + (
    "  gate:\n    runs-on: ubuntu-latest\n    needs: b\n    if: always()\n"
    "    steps:\n      - name: all-green\n"
    '        run: test "${{ needs.b.result }}" = success\n'
    "  last:\n    runs-on: ubuntu-latest\n    needs: [gate]\n"
    "    steps:\n      - name: tail\n        run: test -f a.txt\n")


@contextlib.contextmanager
def stand_in_docker(script: str):
    with tempfile.TemporaryDirectory() as raw:
        exe = Path(raw) / "docker"
        exe.write_text(script)
        exe.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": raw + os.pathsep + os.environ.get("PATH", "")}):
            yield


@contextlib.contextmanager
def repo(workflow: str):
    with tempfile.TemporaryDirectory() as raw:
        d = Path(raw)
        subprocess.run(["git", "init", "-q", "-b", "main", raw], check=True)
        (d / "a.txt").write_text("1")
        unproven._git(d, "add", ".")
        unproven._git(d, "commit", "-qm", "base")
        unproven._git(d, "update-ref", "refs/remotes/origin/main", "HEAD")
        unproven._git(d, "checkout", "-qb", "feat/x")
        (d / ".github" / "workflows").mkdir(parents=True)
        (d / ".github" / "workflows" / "pr.yml").write_text(workflow)
        unproven._git(d, "add", ".")
        unproven._git(d, "commit", "-qm", "change")
        head = subprocess.run(["git", "-C", raw, "rev-parse", "HEAD"], check=True,
                              capture_output=True, text=True).stdout.strip()
        yield d, head


def run_mirror(workflow: str, docker: str) -> dict:
    # The mirror's state (step logs, measured durations) goes to a throwaway folder, so a
    # test run never writes into this machine's real gate state.
    with stand_in_docker(docker), repo(workflow) as (d, head), \
            tempfile.TemporaryDirectory() as state, \
            mock.patch.object(mirror, "STATE", Path(state) / "ci-mirror"):
        out = d / "report.json"
        with contextlib.redirect_stdout(io.StringIO()):
            code = mirror._mirror(SimpleNamespace(base="main", only=None), d, head, out)
        report = json.loads(out.read_text())
    report["exit"] = code
    return report


def statuses(report: dict) -> dict:
    return {r["step"]: r["status"] for r in report["results"]}


def job_statuses(report: dict) -> dict:
    return {(r["job"], r["step"]): r["status"] for r in report["results"]}


@unittest.skipIf(os.name == "nt", "the stand-in docker is a POSIX shell script")
class HostFaultIsNotAVerdict(unittest.TestCase):
    def test_the_stand_in_lets_a_healthy_run_pass(self):
        # Positive control for the harness: with the daemon answering, the same workflow is
        # green, so the non-green results below come from the fault and not from the fixture.
        r = run_mirror(BUILD_THEN_AFTER, DOCKER_UP)
        self.assertEqual(statuses(r), {"build-image": "PASS", "after": "PASS"}, r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("PASS", 0))

    def test_a_docker_step_the_workflow_tolerates_is_unavailable_not_a_pass(self):
        # The exit code and continue-on-error are not asked: a step whose output shows it
        # could not use Docker, on a host where Docker cannot be used, was not run here.
        for name, workflow in (("continue-on-error", TOLERATED), ("|| true", SWALLOWED),
                               ("if ! docker info", BRANCHED)):
            with self.subTest(name):
                r = run_mirror(workflow, DOCKER_DOWN)
                self.assertEqual(statuses(r), {"build-image": "UNAVAILABLE-host",
                                               "after": "UNAVAILABLE-host"}, r["results"])
                self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1))
                self.assertIn("could not run", r["results"][0]["detail"].splitlines()[0])

    def test_a_tolerated_step_keeps_its_pass_when_docker_works_here(self):
        # Controls: GitHub's continue-on-error still holds for a failure of the workflow's
        # own, the words alone are not enough, and a host without Docker passes a job that
        # never used it.
        for name, workflow, docker in (("own failure", TOLERATED_OWN_FAILURE, DOCKER_UP),
                                       ("says the words", TOLERATED_SAYS_DAEMON, DOCKER_UP),
                                       ("tolerated, docker fine", TOLERATED, DOCKER_UP),
                                       ("swallowed, docker fine", SWALLOWED, DOCKER_UP),
                                       ("branched, docker fine", BRANCHED, DOCKER_UP)):
            with self.subTest(name):
                r = run_mirror(workflow, docker)
                self.assertEqual(statuses(r), {"build-image": "PASS", "after": "PASS"}, r["results"])
                self.assertEqual((r["verdict"], r["exit"]), ("PASS", 0))
        r = run_mirror(NO_DOCKER_USED, DOCKER_DOWN)
        self.assertEqual(statuses(r), {"after": "PASS"}, r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("PASS", 0))

    def test_step_that_could_not_reach_the_daemon_is_unavailable_not_fail(self):
        r = run_mirror(BUILD_THEN_AFTER, DOCKER_DOWN)
        self.assertEqual(statuses(r).get("build-image"), "UNAVAILABLE-host", r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1))
        first_line = r["results"][0]["detail"].splitlines()[0]
        self.assertIn("Docker daemon", first_line)
        self.assertIn("could not run", first_line)

    def test_steps_after_it_are_not_attempted_so_none_can_read_as_a_fail(self):
        r = run_mirror(BUILD_THEN_AFTER, DOCKER_DOWN)
        self.assertEqual(statuses(r).get("after"), "UNAVAILABLE-host", r["results"])
        self.assertIn("build-image", r["results"][1]["detail"])
        self.assertEqual(r["host_unavailable"], 2)
        self.assertNotIn("FAIL", statuses(r).values())

    def test_jobs_that_need_it_pass_when_the_daemon_answers(self):
        # Positive control for the needs fixture: all three jobs are green on a healthy host.
        r = run_mirror(NEEDS, DOCKER_UP)
        self.assertEqual(set(job_statuses(r).values()), {"PASS"}, r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("PASS", 0))

    def test_jobs_that_need_it_are_not_attempted_so_none_can_read_as_a_fail(self):
        # An all-green job that reads `needs.b.result` would fail here, and FAIL outranks
        # UNPROVEN-HOST: the gate would again say a GitHub check would fail on this head.
        r = run_mirror(NEEDS, DOCKER_DOWN)
        got = job_statuses(r)
        self.assertEqual(got.get(("gate", "*")), "UNAVAILABLE-host", r["results"])
        self.assertEqual(got.get(("last", "*")), "UNAVAILABLE-host", r["results"])
        self.assertNotIn("FAIL", got.values())
        self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1))
        detail = {r_["job"]: r_["detail"] for r_ in r["results"] if r_["step"] == "*"}
        self.assertIn("build-image", detail["gate"])
        self.assertIn("build-image", detail["last"])

    def test_daemon_answering_keeps_the_same_message_a_fail(self):
        # Control for key two: the output carries the message but the daemon answers this
        # host, so the fault is the step's own and the verdict on the PR stands.
        r = run_mirror(SAYS_DAEMON, DOCKER_UP)
        self.assertEqual(statuses(r), {"says-daemon": "FAIL"}, r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("FAIL", 1))

    def test_daemon_down_does_not_excuse_an_unrelated_failure(self):
        # Control for key one: the daemon is down, but this step failed for its own reason.
        r = run_mirror(UNRELATED, DOCKER_DOWN)
        self.assertEqual(statuses(r), {"unit": "FAIL"}, r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("FAIL", 1))

    def test_service_that_cannot_start_without_the_daemon_is_unavailable(self):
        r = run_mirror(SERVICE, DOCKER_DOWN)
        self.assertEqual(statuses(r), {"*": "UNAVAILABLE-host"}, r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1))
        self.assertIn("could not run", r["results"][0]["detail"].splitlines()[0])

    def test_service_that_fails_with_the_daemon_answering_stays_a_fail(self):
        r = run_mirror(SERVICE, DOCKER_UP)
        self.assertEqual(statuses(r), {"*": "FAIL"}, r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("FAIL", 1))

    def test_step_on_a_host_with_no_docker_client_is_unavailable_not_fail(self):
        with mock.patch.object(mirror, "docker_daemon_down", return_value=NOT_INSTALLED):
            r = run_mirror(NO_CLIENT, DOCKER_UP)
        self.assertEqual(statuses(r), {"build-image": "UNAVAILABLE-host", "after": "UNAVAILABLE-host"},
                         r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1))
        first_line = r["results"][0]["detail"].splitlines()[0]
        self.assertIn("could not run", first_line)
        self.assertIn("not installed", first_line)

    def test_the_same_message_with_docker_working_here_stays_a_fail(self):
        # Control: this host has a working docker, so a step that could not find one has a
        # fault of its own (its PATH, its image) and the verdict on the PR stands.
        r = run_mirror(NO_CLIENT, DOCKER_UP)
        self.assertEqual(statuses(r).get("build-image"), "FAIL", r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("FAIL", 1))

    def test_service_on_a_host_with_no_docker_client_is_unavailable_not_a_crash(self):
        with docker_launch_raises(FileNotFoundError(2, "No such file or directory", "docker")):
            r = run_mirror(SERVICE, DOCKER_UP)
        self.assertEqual(statuses(r), {"*": "UNAVAILABLE-host"}, r["results"])
        self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1))
        first_line = r["results"][0]["detail"].splitlines()[0]
        self.assertIn("could not run", first_line)
        self.assertIn("not installed", first_line)

    def test_service_start_that_hangs_with_docker_working_here_is_a_fail_not_a_crash(self):
        # Control: the client starts and the daemon answers, so a `docker run` that never
        # returns is not explained by the host. It is a FAIL row, not a traceback.
        with docker_launch_raises(subprocess.TimeoutExpired("docker", 900), only="run"):
            r = run_mirror(SERVICE, DOCKER_UP)
        self.assertEqual(statuses(r), {"*": "FAIL"}, r["results"])
        self.assertIn("did not finish", r["results"][0]["detail"])

    def test_a_service_start_that_did_not_work_without_docker_is_unavailable_whatever_it_said(self):
        # The mirror starts service containers itself, so it knows the work was Docker's and
        # the wording of the failure is not a key (review round 2: a `docker run` that timed
        # out carried no daemon message and read FAIL while Docker was down). The controls
        # with Docker working are the two tests above this one and
        # test_service_that_fails_with_the_daemon_answering_stays_a_fail.
        odd_wording = ("#!/bin/sh\n"
                       f"if [ \"$1\" = version ]; then echo '{DAEMON_MESSAGE}' >&2; exit 1; fi\n"
                       'echo "request returned Internal Server Error for API route and version" >&2\n'
                       "exit 125\n")
        cases = {
            "docker run timed out": (
                docker_launch_raises(subprocess.TimeoutExpired("docker", 900), only="run"), DOCKER_DOWN),
            "docker run failed in words the pattern does not know": (contextlib.nullcontext(), odd_wording),
        }
        for label, (patch, docker) in cases.items():
            with self.subTest(label), patch:
                r = run_mirror(SERVICE, docker)
                self.assertEqual(statuses(r), {"*": "UNAVAILABLE-host"}, r["results"])
                self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1))
                self.assertIn("could not run", r["results"][0]["detail"].splitlines()[0])


class HostToolFaultRule(unittest.TestCase):
    """host_tool_fault is the one owner of "was this the machine, not the change?"."""

    MESSAGES = (
        DAEMON_MESSAGE,
        "ERROR: Cannot connect to the Docker daemon at unix:///Users/x/.docker/run/docker.sock.",
        "failed to connect to the docker API at unix:///var/run/docker.sock; check if the path "
        "is correct and if the daemon is running: dial unix /var/run/docker.sock: connect: "
        "no such file or directory",
        "dial unix /var/run/docker.sock: connect: connection refused",
        'error during connect: Get "http://%2F%2F.%2Fpipe%2FdockerDesktopLinuxEngine/v1.47/info": '
        "open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.",
    )

    def test_both_keys_are_needed(self):
        with mock.patch.object(mirror, "docker_daemon_down", return_value="no answer") as probe:
            for text in self.MESSAGES:
                self.assertIn("Docker daemon", mirror.host_tool_fault(f"step output\n{text}\n") or "", text)
            self.assertIsNone(mirror.host_tool_fault("AssertionError: 1 != 2"))
            self.assertIsNone(mirror.host_tool_fault(""))
            self.assertEqual(probe.call_count, len(self.MESSAGES),
                             "the daemon is asked only when the output carries the message")
        with mock.patch.object(mirror, "docker_daemon_down", return_value=None):
            for text in self.MESSAGES:
                self.assertIsNone(mirror.host_tool_fault(text), text)

    NO_CLIENT_MESSAGES = (
        NO_CLIENT_MESSAGE,
        "sh: 1: docker: not found",
        "/usr/local/bin/docker: No such file or directory",
        "FileNotFoundError: [Errno 2] No such file or directory: 'docker'",
        "Error: spawn docker ENOENT",
        'exec: "docker": executable file not found in $PATH',
        NOT_INSTALLED,
        "the docker client could not be started: [Errno 13] Permission denied: 'docker'",
    )
    NOT_THE_DOCKER_CLIENT = (
        "docker-compose: command not found",
        "mydocker: command not found",
        "npm: command not found",
        "docker: 'frobnicate' is not a docker command.",
        "Error: spawn dockerd ENOENT",
    )

    def test_a_missing_client_is_the_same_rule_with_the_same_two_keys(self):
        with mock.patch.object(mirror, "docker_daemon_down", return_value=NOT_INSTALLED) as probe:
            for text in self.NO_CLIENT_MESSAGES:
                self.assertIn("not installed", mirror.host_tool_fault(f"step output\n{text}\n") or "", text)
            for text in self.NOT_THE_DOCKER_CLIENT:
                self.assertIsNone(mirror.host_tool_fault(text), text)
            self.assertEqual(probe.call_count, len(self.NO_CLIENT_MESSAGES))
        with mock.patch.object(mirror, "docker_daemon_down", return_value=None):
            for text in self.NO_CLIENT_MESSAGES:
                self.assertIsNone(mirror.host_tool_fault(text), text)

    OWN_CALL_FAILURES = (
        "service db did not start: `docker run` did not finish within 900s",
        "service db never became healthy (last: gone)",
        "service db did not start: request returned Internal Server Error for API route",
        "",
    )

    def test_for_the_mirrors_own_docker_calls_the_wording_is_not_a_key(self):
        # Key one is "this work used Docker and did not work". A step's output has to show
        # it; for a Docker call the mirror made itself it is already known, so only the
        # host is asked.
        with mock.patch.object(mirror, "docker_daemon_down", return_value="no answer"):
            for text in self.OWN_CALL_FAILURES:
                self.assertIn("Docker daemon", mirror.host_tool_fault(text, own_docker_call=True) or "", text)
                self.assertIsNone(mirror.host_tool_fault(text), f"a step's output still needs the message: {text!r}")
        with mock.patch.object(mirror, "docker_daemon_down", return_value=None):
            for text in self.OWN_CALL_FAILURES:
                self.assertIsNone(mirror.host_tool_fault(text, own_docker_call=True), text)

    def test_the_direct_question_reads_the_daemon_not_the_client(self):
        with stand_in_docker(DOCKER_UP):
            self.assertIsNone(mirror.docker_daemon_down())
        with stand_in_docker(DOCKER_DOWN):
            self.assertIn("Cannot connect", mirror.docker_daemon_down() or "")
        with mock.patch.object(mirror.subprocess, "run", side_effect=FileNotFoundError("docker")):
            self.assertIn("not installed", mirror.docker_daemon_down() or "")
        with mock.patch.object(mirror.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("docker", 20)):
            self.assertIn("did not answer", mirror.docker_daemon_down() or "")


@unittest.skipIf(os.name == "nt", "the stand-in docker is a POSIX shell script")
class GateSaysTheMachineCouldNotRunIt(unittest.TestCase):
    """The refusal a person reads must say this machine could not run the step."""

    setUp = unproven.GateRefusesUnprovenHostTests.setUp
    tearDown = unproven.GateRefusesUnprovenHostTests.tearDown

    def test_gate_message_is_unknown_not_a_failed_github_check(self):
        with stand_in_docker(DOCKER_DOWN), repo(BUILD_THEN_AFTER) as (d, head):
            with self.assertRaises(ValueError) as caught, \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                gate.run_ci_mirror(d, head)
        message = str(caught.exception)
        self.assertIn("could not attempt", message)
        self.assertIn("UNKNOWN", message)
        self.assertIn("build-image", message)
        self.assertIn("Docker daemon", message)
        self.assertNotIn("GitHub PR check would fail", message)


if __name__ == "__main__":
    unittest.main()
