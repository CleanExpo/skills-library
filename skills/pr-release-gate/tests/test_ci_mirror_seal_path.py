#!/usr/bin/env python3
"""UNI-4100. What the account seal hides from reading, it must also refuse to run.

On 18/12/2026 the estate-watch receipt failed test_nexus_scientific_refresh twice, only
under the mirror, with "/bin/sh: ~/.claude/rm-guard/<hash>/rm: No such file or directory".
The Claude session puts its rm-guard folder first on PATH. The seal hid the `rm` script in
it from reads but still let it be executed. A shell's own PATH lookup checks the file first
and skips it, but `find -exec rm`, `env rm` and Python's subprocess call execve on each
PATH entry in turn: the kernel started the script, and /bin/sh then could not read it.
refresh.sh removes files with `find ... -exec rm -f {} +`. A GitHub runner has no such
folder, so there `rm` is /bin/rm.

The "account home" is a planted folder, so nothing real is read or written. The session's
own rm-guard is never relied on: Done recipes run with a system PATH."""
import os
import shlex
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE))
import ci_mirror as mirror  # noqa: E402
from test_ci_mirror_runtime import _repo_with_workflow  # noqa: E402

# The three ways a step reaches `rm` by execve rather than by the shell's own lookup.
BY_EXEC = ("find", "env", "subprocess")
# The rest of PATH, fixed: after the sealed shim is refused, execve walks on, so whatever
# this machine's own PATH holds next (another shim, a session folder) must not decide a step.
SYSTEM_PATH = os.pathsep.join(("/usr/bin", "/bin", "/usr/sbin", "/sbin"))


@unittest.skipUnless(sys.platform == "darwin", "the seal is macOS sandbox-exec; elsewhere the "
                                               "mirror says not-sealed and only GitHub proves it")
class SealedPathProgramTests(unittest.TestCase):

    def setUp(self):
        base = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, base, True)
        self.base = base
        self.home = base / "account-home"
        (self.home / "Library" / "LaunchAgents").mkdir(parents=True)
        # The session's shim folder, as Claude Code makes it: one `rm` script that is this
        # account's own. If it ever runs it leaves a mark and fails, so "the shim ran" and
        # "the shim could not be read" are both red.
        self.ran = base / "shim-ran"
        self.guard = self.home / ".claude" / "rm-guard" / "0123abcd"
        self.guard.mkdir(parents=True)
        shim = self.guard / "rm"
        shim.write_text(f"#!/bin/sh\necho ran >> {shlex.quote(str(self.ran))}\nexit 7\n")
        shim.chmod(0o700)
        patch = mock.patch.object(mirror, "account_home", return_value=self.home)
        patch.start()
        self.addCleanup(patch.stop)

    def _mirror(self, run: str, path_prefix: str):
        """The whole mirror, as the gate runs it, with `path_prefix` first on PATH."""
        import contextlib
        import io
        import json
        root = _repo_with_workflow(self.base / "repo", run)
        out = self.base / "report.json"
        args = mirror._parser().parse_args(["--repo", str(root), "--base", "main",
                                            "--json", str(out)])
        env = {"PATH": f"{path_prefix}{os.pathsep}{SYSTEM_PATH}"}
        printed = io.StringIO()
        with mock.patch.object(mirror, "STATE", self.base / "state"), \
                mock.patch.dict(os.environ, env), contextlib.redirect_stdout(printed):
            code = mirror._mirror(args, root, mirror.git(root, "rev-parse", "HEAD"), out)
        return code, json.loads(out.read_text()), printed.getvalue()

    def _rm_step(self, how: str) -> str:
        """A step that removes a file it made, reaching `rm` the way `how` does."""
        work = self.base / "work"  # not the base: find must not walk into the sealed home
        work.mkdir(exist_ok=True)
        made = shlex.quote(str(work / f"gone-{how}"))
        call = {"find": f"find {shlex.quote(str(work))} -name gone-find -exec rm -f {{}} +",
                "env": f"env rm {made}",
                "subprocess": shlex.quote(sys.executable) + " -c 'import subprocess,sys; "
                              "sys.exit(subprocess.run([\"rm\", sys.argv[1]]).returncode)' "
                              + made}[how]
        return f"touch {made} && {call} && test ! -e {made}"

    def _step(self, report) -> dict:
        return [r for r in report["results"] if r["step"] == "s"][0]

    def test_rm_reached_by_execve_is_the_system_rm_not_the_sealed_shim(self):
        for how in BY_EXEC:
            with self.subTest(how=how):
                shutil.rmtree(self.base / "repo", ignore_errors=True)
                code, report, printed = self._mirror(self._rm_step(how), str(self.guard))
                step = self._step(report)
                self.assertEqual(report["account_files"]["status"], "sealed")
                self.assertEqual((step["status"], code), ("PASS", 0), step["detail"] + printed)
                self.assertFalse(self.ran.exists(), "the sealed account's shim ran in a step")

    def test_the_shim_does_run_when_the_seal_is_off(self):
        # the control: with nothing sealed, execve finds the planted shim first, so the pass
        # above is the seal's doing and not a step that never reached `rm`
        off = mirror.AccountSeal([], "not-sealed", "test", [])
        with mock.patch.object(mirror, "account_seal", return_value=off):
            code, report, printed = self._mirror(self._rm_step("env"), str(self.guard))
        self.assertTrue(self.ran.exists(), printed)
        self.assertEqual((code, report["verdict"]), (1, "FAIL"), printed)

    def test_a_seal_that_still_runs_a_hidden_program_is_never_a_pass(self):
        # the probe proves execution is shut too: with the exec rule lost, reads alone still
        # fail every read canary, so a probe of reads alone would call the seal held
        root = _repo_with_workflow(self.base / "repo", "true")
        ctx = SimpleNamespace(values={}, artifact_store=None)
        self.assertEqual(mirror.account_seal(root, ctx).status, "sealed")
        with mock.patch.object(mirror, "SEAL_EXEC_DENY", ""):
            seal = mirror.account_seal(root, ctx)
        self.assertEqual(seal.status, "failed", seal.detail)
        self.assertIn("still runnable", seal.detail)

    def test_the_canary_is_never_written_through_a_link(self):
        # Cursor review of 2f0fae35 (19/12/2026), reproduced: the canary has a fixed name, and
        # opening it for writing followed a link left there, so the seal emptied the link's
        # target, wrote the canary's text in it and made it executable
        victim = self.base / "victim.txt"
        canary = self.home.joinpath(*mirror.SEAL_EXEC_CANARY)
        canary.parent.mkdir(parents=True)
        root = _repo_with_workflow(self.base / "repo", "true")
        ctx = SimpleNamespace(values={}, artifact_store=None)
        for kind, plant in (("symlink", canary.symlink_to), ("hard link", canary.hardlink_to)):
            with self.subTest(kind=kind):
                canary.unlink(missing_ok=True)
                victim.write_text("valuable\n")
                victim.chmod(0o640)
                plant(victim)
                seal = mirror.account_seal(root, ctx)
                self.assertEqual(victim.read_text(), "valuable\n")
                self.assertEqual(victim.stat().st_mode & 0o777, 0o640)
                self.assertEqual(seal.status, "sealed", seal.detail)
                self.assertFalse(canary.is_symlink())
                self.assertEqual(os.listdir(canary.parent), [canary.name])  # nothing left behind

    def test_a_link_into_an_open_toolchain_still_runs_by_execve(self):
        # execution follows the read rules, so what the seal opens still runs
        tools = self.home / ".local" / "bin"
        tools.mkdir(parents=True)
        linked = self.home / ".local" / "opt" / "tool"
        linked.mkdir(parents=True)
        (linked / "run").write_text("#!/bin/sh\necho toolchain\n")
        (linked / "run").chmod(0o755)
        (tools / "tool").symlink_to(linked / "run")
        code, report, printed = self._mirror("env tool", f"{tools}{os.pathsep}{self.guard}")
        step = self._step(report)
        self.assertEqual((step["status"], code), ("PASS", 0), step["detail"] + printed)


if __name__ == "__main__":
    unittest.main()
