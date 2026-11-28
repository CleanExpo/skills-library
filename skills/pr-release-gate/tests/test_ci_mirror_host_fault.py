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
    with stand_in_docker(docker), repo(workflow) as (d, head):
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
