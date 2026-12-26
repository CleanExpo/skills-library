"""A job declared under `linux_container` runs in a linux/amd64 container (UNI-4119).

19/12/2026: Restoration-World's CI downloads the Linux x86_64 Godot. The mirror ran its steps
on macOS, so the first use ended "cannot execute binary file", exit 126, and no change to that
repo could earn a receipt.

Every test drives the mirror's own entry point (`_mirror`), so this file also runs against an
older mirror. Most use a stand-in `docker` that records what it was asked, because a CI job
has no daemon. RealDocker uses the real one: set CI_MIRROR_REAL_DOCKER=1.
"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

REASON = "the job runs a Linux x86_64 program"
CHECKOUT = "actions/checkout@v4"


def tearDownModule():
    mirror.discard_scratch()


# Answers each call from FAKE_DOCKER's folder: `down` = no daemon, `<rc> <stdout>` in `step` for
# a workflow step, `env` = what the step wrote to GITHUB_ENV, `machine` = what uname says.
FAKE = '''#!{python}
import json, pathlib, shutil, subprocess, sys, time
here = pathlib.Path({state!r})
args = sys.argv[1:]
stdin = sys.stdin.read() if args[:2] == ["exec", "-i"] and any("cat >" in a for a in args) else ""
with open(here / "calls", "a") as fh:
    fh.write(json.dumps([args, stdin]) + "\\n")
def said(name, default=""):
    p = here / name
    return p.read_text() if p.exists() else default
if (here / "down").exists():
    sys.exit("Cannot connect to the Docker daemon at unix:///x. Is the docker daemon running?")
if args[0] == "cp":
    shutil.copy(args[-2], here / "head.pack")
elif args[0] == "version":
    print("29.0.0")
elif args[0] == "exec" and "sh" in args and "-ec" in args:
    script = args[args.index("-ec") + 1]
    if script.startswith("uname"):
        print(said("machine", "Linux x86_64"))
    elif script.startswith("printenv"):
        print("/image/bin")
    elif "index-pack" in script:  # the checkout is really done, in a folder of its own
        work = here / "work"
        work.mkdir()
        script = script.replace("sudo ", "").replace("/tmp/head.pack", "../head.pack")
        sys.exit(subprocess.run(["sh", "-ec", script, "sh", *args[-2:]], cwd=work).returncode)
    elif script.startswith("cat ") and args[-1].endswith("GITHUB_ENV"):
        print(said("env"))
elif args[0] == "exec":
    time.sleep(float(said("sleep", "0")))
    rc, _, out = said("step", "0 from the container").partition(" ")
    print(out)
    sys.exit(int(rc))
'''


def workflow(*steps, **job):
    return json.dumps({"on": "pull_request", "jobs": {"game": {
        "runs-on": "ubuntu-latest", **job, "steps": list(steps)}}})


def step(run, name="play", **more):
    return {"name": name, "run": run, **more}


class MirrorCase(unittest.TestCase):
    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                              check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        patch = mock.patch.object(mirror, "STATE", self.tmp / "state")
        patch.start()
        self.addCleanup(patch.stop)
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", "https://github.com/CleanExpo/No-Such-Game.git")
        (self.repo / "a.txt").write_text("1")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "feat/x")

    def mirror(self, body, declared=({"workflow": "ci.yml", "job": "game", "reason": REASON},), **files):
        wf = self.repo / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "ci.yml").write_text(body)
        if declared is not None:
            (self.repo / ".github" / "ci-mirror.exempt.json").write_text(
                json.dumps({"linux_container": list(declared)}))
        for name, data in files.items():
            (self.repo / name).write_bytes(data)
            (self.repo / name).chmod(0o755)
        self.git("add", ".")
        self.git("commit", "-qm", "change")
        out = self.tmp / "report.json"
        mirror._mirror(SimpleNamespace(base="main", only=None), self.repo, self.git("rev-parse", "HEAD"), out)
        return json.loads(out.read_text())

    def forget(self, blob):
        (self.repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    def partial_clone(self):
        """Main moves on and the first a.txt is gone from the repository: a partial clone
        (`blob:none`, which Restoration-World's checkout is) holds only what it checked out."""
        old = self.git("rev-parse", "HEAD:a.txt")
        (self.repo / "a.txt").write_text("2")
        self.git("commit", "-qam", "newer")
        self.git("branch", "-f", "main", "HEAD")
        self.forget(old)

    def rows(self, report):
        return [(r["step"], r["status"]) for r in report["results"]]


class DeclaredJobs(MirrorCase):
    def setUp(self):
        super().setUp()
        self.docker = self.tmp / "docker-state"
        self.docker.mkdir()
        exe = self.tmp / "bin" / "docker"
        exe.parent.mkdir()
        exe.write_text(FAKE.format(python=sys.executable, state=str(self.docker)))
        exe.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"PATH": f"{exe.parent}{os.pathsep}{os.environ['PATH']}"})
        patch.start()
        self.addCleanup(patch.stop)

    def calls(self, verb=None):
        path = self.docker / "calls"
        got = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
        return [c for c in got if verb in (None, c[0][0])]

    def step_calls(self):
        return [a for a, _ in self.calls("exec") if "-ec" not in a]

    def test_a_declared_job_runs_in_the_container(self):
        """`exit 126` is what the Linux program gives on macOS. On this machine the step can
        only fail; in the (stand-in) container it passes."""
        r = self.mirror(workflow({"uses": CHECKOUT}, step("exit 126", "Import assets")))
        self.assertEqual(self.rows(r), [(CHECKOUT, "SKIP-setup"), ("Import assets", "PASS")],
                         "the step ran on this machine, not in the container")
        self.assertEqual(r["verdict"], "PASS")
        self.assertIn("from the container", r["results"][1]["detail"])
        self.assertIn("exit 126", [text for _, text in self.calls("exec")])
        self.assertEqual(r["linux_container"], {"image": mirror.LINUX_IMAGE, "jobs": ["ci.yml :: game"]})

    def test_the_container_gets_nothing_of_this_machine(self):
        with mock.patch.dict(os.environ, {"SOME_HOST_VALUE": "must-stay-here"}):
            self.mirror(workflow({"uses": CHECKOUT}, step("true", env={"A": "b"})))
        (run, _), = self.calls("run")
        self.assertIn("linux/amd64", run)
        self.assertRegex(run[-3], r"^ghcr\.io/actions/actions-runner@sha256:[0-9a-f]{64}$")
        self.assertFalse({"-v", "--volume", "--mount", "--privileged", "--network", "-e", "--env-file"} & set(run))
        (args,) = self.step_calls()
        env = dict(args[i + 1].split("=", 1) for i, a in enumerate(args[:args.index("-w")]) if a == "-e")
        self.assertEqual(env["GITHUB_WORKSPACE"], "/home/runner/work/No-Such-Game/No-Such-Game")
        self.assertEqual((env["A"], env["RUNNER_OS"], env["HOME"], env["PATH"]),
                         ("b", "Linux", "/home/runner", "/image/bin"))
        text = json.dumps(args)
        for mine in ("must-stay-here", str(Path.home()), str(self.repo)):
            self.assertNotIn(mine, text)

    def test_a_failing_step_fails_and_the_container_is_removed(self):
        (self.docker / "step").write_text("3 broken")
        r = self.mirror(workflow({"uses": CHECKOUT}, step("x", "one"), step("y", "two")))
        self.assertEqual(self.rows(r)[1:], [("one", "FAIL"), ("two", "SKIP-filter")])
        self.assertEqual(r["verdict"], "FAIL")
        name = self.calls("run")[0][0]
        self.assertEqual(self.calls()[-1][0], ["rm", "-f", "-v", name[name.index("--name") + 1]])

    def test_a_partial_clone_can_be_checked_out(self):
        """26/12/2026: the first real run stopped at "unable to read" an old file version."""
        self.partial_clone()
        r = self.mirror(workflow({"uses": CHECKOUT}, step("true")))
        self.assertEqual(self.rows(r), [(CHECKOUT, "SKIP-setup"), ("play", "PASS")])
        there = ["git", "-C", str(self.docker / "work")]
        log = subprocess.run([*there, "log", "--format=%H"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(log.split(), [r["head_sha"]], "one commit, the one under test, and no history")
        self.assertEqual((self.docker / "work" / "a.txt").read_text(), "2")
        self.assertFalse((self.docker / "head.pack").exists())

    def test_a_commit_that_cannot_be_read_fails_with_the_reason(self):
        def forget_then_start(*args):
            self.forget(self.git("rev-parse", "HEAD:a.txt"))
            return start(*args)

        start = mirror.LinuxJob.start
        with mock.patch.object(mirror.LinuxJob, "start", forget_then_start):
            r = self.mirror(workflow({"uses": CHECKOUT}, step("true")))
        self.assertEqual(self.rows(r), [(CHECKOUT, "FAIL"), ("play", "SKIP-filter")])
        self.assertIn("could not read the commit under test", r["results"][0]["detail"])
        self.assertEqual(self.step_calls(), [])

    def test_a_step_over_its_limit_fails_and_ends_the_container(self):
        (self.docker / "sleep").write_text("60")
        with mock.patch.object(mirror, "step_limit_s", return_value=(1, True)):
            r = self.mirror(workflow({"uses": CHECKOUT}, step("sleep 60"), step("true", "after", **{"if": "always()"})))
        self.assertEqual(self.rows(r)[1], ("play", "FAIL"))
        self.assertIn("timed out after 1s", r["results"][1]["detail"])
        # Before the next step, not only at the end of the job: the timed-out one still runs in there.
        after = next(i for i, (a, text) in enumerate(self.calls()) if text == "true")
        self.assertIn("rm", [a[0] for a, _ in self.calls()[:after]])

    def test_no_docker_is_unknown_never_a_pass(self):
        (self.docker / "down").touch()
        r = self.mirror(workflow({"uses": CHECKOUT}, step("true")))
        self.assertEqual(self.rows(r), [("*", "UNAVAILABLE-host")])
        self.assertEqual(r["verdict"], "UNPROVEN-HOST")

    def test_another_kind_of_machine_is_refused(self):
        (self.docker / "machine").write_text("Linux aarch64")
        r = self.mirror(workflow({"uses": CHECKOUT}, step("true")))
        self.assertEqual(self.rows(r), [("*", "FAIL")])
        self.assertIn("aarch64", r["results"][0]["detail"])

    def test_what_the_container_cannot_do_is_refused_not_skipped(self):
        for what, steps, job in (
                ("runner", [step("true")], {"runs-on": "windows-latest"}),
                ("own runner", [step("true")], {"runs-on": ["self-hosted", "linux"]}),
                ("services", [step("true")], {"services": {"db": {"image": "postgres:16"}}}),
                ("action", [{"uses": "actions/setup-node@v4"}, step("true")], {}),
                ("artifact", [{"uses": "actions/upload-artifact@v4", "with": {"name": "a", "path": "a.txt"}}], {}),
                ("checkout inputs", [{"uses": CHECKOUT, "with": {"fetch-depth": 0}}, step("true")], {}),
                ("unknown checkout", [{"uses": "actions/checkout@mine"}, step("true")], {}),
                ("shell", [{"uses": CHECKOUT}, step("true", shell="pwsh")], {})):
            with self.subTest(what):
                self.setUp()
                r = self.mirror(workflow(*steps, **job))
                self.assertIn("FAIL", [s for _, s in self.rows(r)])
                self.assertEqual(r["verdict"], "FAIL")
                self.assertEqual(self.step_calls(), [])

    def test_a_setup_command_runs_there(self):
        """On this machine a plain install is skipped as setup; a fresh machine needs it."""
        self.mirror(workflow({"uses": CHECKOUT}, step("pip install PyYAML", "deps")))
        self.assertIn("pip install PyYAML", [text for _, text in self.calls("exec")])

    def test_values_a_step_exports_reach_the_next_one(self):
        (self.docker / "env").write_text("GODOT=/there/godot")
        self.mirror(workflow({"uses": CHECKOUT}, step("one", "one"), step("two", "two")))
        first, second = self.step_calls()
        self.assertNotIn("GODOT=/there/godot", first)
        self.assertIn("GODOT=/there/godot", second)

    def test_the_next_job_is_back_on_this_machine(self):
        body = json.loads(workflow({"uses": CHECKOUT}, step("true")))
        body["jobs"]["z-host"] = {"runs-on": "ubuntu-latest", "steps": [
            step('test "$RUNNER_OS|$GITHUB_WORKSPACE" = "${{ runner.os }}|${{ github.workspace }}" && test -f a.txt'
                 ' && test "$RUNNER_OS" = ' + {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, "Linux")
                 + ' && test "$GITHUB_WORKSPACE" != /home/runner/work/No-Such-Game/No-Such-Game', "host")]}
        r = self.mirror(json.dumps(body))
        self.assertEqual(self.rows(r)[-1], ("host", "PASS"), r["results"][-1]["detail"])
        self.assertEqual(len(self.step_calls()), 1)

    def test_a_repo_that_declares_nothing_never_reaches_docker(self):
        r = self.mirror(workflow(step("exit 0")), declared=None)
        self.assertEqual(self.rows(r), [("play", "PASS")])
        self.assertEqual(self.calls(), [])
        self.assertNotIn("linux_container", r)

    def test_an_unclear_declaration_is_refused(self):
        good = {"workflow": "ci.yml", "job": "game", "reason": REASON}
        for bad in ({**good, "job": "*"}, {**good, "image": "mine:latest"}, {**good, "step": "play"},
                    {**good, "reason": " "}, {"workflow": "ci.yml", "job": "game"}, "game",
                    {**good, "workflow": "ci.yml "}, {**good, "job": " game"}):
            with self.subTest(bad):
                self.setUp()
                with self.assertRaises(SystemExit):
                    self.mirror(workflow(step("true")), declared=[bad])
        for bad in ('null', '{"workflow": "ci.yml"}', '"game"'):
            with self.subTest(bad):
                self.setUp()
                with self.assertRaises(SystemExit):
                    self.mirror(workflow(step("true")), declared=None,
                                **{".github/ci-mirror.exempt.json": b'{"linux_container": %s}' % bad.encode()})


def linux_x86_64_program() -> bytes:
    """A complete static ELF that prints one line and exits 0, so nothing is downloaded."""
    line = b"linux x86_64 program ran\n"
    code = (b"\xb8\x01\x00\x00\x00\xbf\x01\x00\x00\x00\x48\x8d\x35\x10\x00\x00\x00"
            b"\xba" + struct.pack("<I", len(line)) + b"\x0f\x05\xb8\x3c\x00\x00\x00\x31\xff\x0f\x05")
    code = code.replace(b"\x48\x8d\x35\x10", b"\x48\x8d\x35" + bytes([len(code) - 17]))
    size, base = 120 + len(code) + len(line), 0x400000
    return (b"\x7fELF\x02\x01\x01" + bytes(9)
            + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, base + 120, 64, 0, 0, 64, 56, 1, 64, 0, 0)
            + struct.pack("<IIQQQQQQ", 1, 5, 0, base, base, size, size, 4096) + code + line)


@unittest.skipUnless(os.environ.get("CI_MIRROR_REAL_DOCKER"), "needs a Docker daemon: set CI_MIRROR_REAL_DOCKER=1")
class RealDocker(MirrorCase):
    def left_over(self):
        return subprocess.run(["docker", "ps", "-aq", "--filter", f"name=-{os.getpid()}", "--filter",
                               f"label={mirror.LINUX_LABEL}"], check=True, capture_output=True, text=True).stdout

    def test_a_linux_program_runs_and_nothing_is_left(self):
        self.partial_clone()
        checks = textwrap.dedent("""\
            test "$(uname -sm)" = "Linux x86_64"
            test "$PWD" = "$GITHUB_WORKSPACE"
            test "$(git rev-list --count HEAD)" = 1
            test "$(cat a.txt)" = 2
            test ! -e /Users
            test "$TWO_LINES" = "$(printf 'a\\nb')"
            echo "SAID=hello there" >> "$GITHUB_ENV"
            mkdir -p "$RUNNER_TEMP/bin"
            printf '#!/bin/sh\\necho from-path\\n' > "$RUNNER_TEMP/bin/mine"
            chmod +x "$RUNNER_TEMP/bin/mine"
            echo "$RUNNER_TEMP/bin" >> "$GITHUB_PATH"
            echo "n=7" >> "$GITHUB_OUTPUT"
            """)
        r = self.mirror(workflow(
            {"uses": CHECKOUT}, step("./program", "program"), step(checks, "machine", id="m", env={"TWO_LINES": "a\nb"}),
            step('test "$SAID" = "hello there" && test "$(mine)" = from-path && test "${{ steps.m.outputs.n }}" = 7',
                 "carried")), program=linux_x86_64_program())
        self.assertEqual([s for _, s in self.rows(r)], ["SKIP-setup", "PASS", "PASS", "PASS"],
                         json.dumps(r["results"], indent=1))
        self.assertIn("linux x86_64 program ran", r["results"][1]["detail"])
        self.assertEqual(self.left_over(), "")

    def test_a_failure_and_a_timeout_leave_nothing(self):
        r = self.mirror(workflow({"uses": CHECKOUT}, step("exit 9")))
        self.assertEqual(self.rows(r)[1], ("play", "FAIL"))
        self.assertIn("exit 9", r["results"][1]["detail"])
        self.assertEqual(self.left_over(), "")
        self.setUp()
        with mock.patch.object(mirror, "step_limit_s", return_value=(2, True)):
            r = self.mirror(workflow({"uses": CHECKOUT}, step("sleep 300")))
        self.assertEqual(self.rows(r)[1], ("play", "FAIL"))
        self.assertIn("timed out after 2s", r["results"][1]["detail"])
        self.assertEqual(self.left_over(), "")


if __name__ == "__main__":
    unittest.main()
