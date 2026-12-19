#!/usr/bin/env python3
"""bootstrap.sh must say what it did not install (UNI-3639).

On 29/11/2026 two guard installers crashed on the Windows PC. bootstrap.sh printed a note in the
middle of its output and exited 0, so a machine without a guard looked like a machine with it. On a
branch with no upstream it stopped at `git pull` with git's own error, and installed nothing.

Every test runs the real script in a throwaway HOME, against a throwaway Library whose installers
are stubs. The stubs are made from the steps bootstrap.sh itself names, so a new step is covered
without a change here.
"""
import collections
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOTSTRAP = os.path.join(ROOT, "bootstrap.sh")
STEP = re.compile(r'"\$DEST/([^"$*]+\.(?:py|sh))"')


def shell():
    """`sh`, and on Windows Git's own, never WSL's."""
    if os.name != "nt":
        return shutil.which("sh")
    folder = os.path.dirname(os.path.abspath(shutil.which("git")))
    # bin/ beside cmd/ is Git's own root. ucrt64/bin also holds a git.exe, and no shell that works.
    while not (os.path.isfile(os.path.join(folder, "bin", "sh.exe")) and
               os.path.isfile(os.path.join(folder, "cmd", "git.exe"))):
        assert folder != os.path.dirname(folder), "no Git for Windows around git.exe"
        folder = os.path.dirname(folder)
    return os.path.join(folder, "bin", "sh.exe")


def calls():
    """The installer of every step, in order. One installer can be two steps, with different options."""
    with open(BOOTSTRAP, encoding="utf-8") as f:
        code = [line for line in f if not line.lstrip().startswith("#")]
    return STEP.findall("".join(code))


def steps():
    """The installers, each once."""
    return list(dict.fromkeys(calls()))


class Bootstrap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = os.path.join(self.tmp, "home")
        self.lib = os.path.join(self.home, ".claude")
        self.ran = os.path.join(self.tmp, "ran")
        os.makedirs(self.ran)
        self.env = dict(os.environ, HOME=self.home, USERPROFILE=self.home,
                        GIT_CONFIG_GLOBAL=os.path.join(self.tmp, "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                        RAN=self.ran.replace("\\", "/"))
        for key in [k for k in self.env if k.startswith("GIT_") and k not in
                    ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")]:
            del self.env[key]
        with open(self.env["GIT_CONFIG_GLOBAL"], "w") as f:
            f.write("[user]\n\tname = t\n\temail = t@example.invalid\n[init]\n\tdefaultBranch = main\n")
        # bootstrap.sh calls python3. Run the interpreter that runs this suite under that name.
        bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "python3"), "w", newline="\n") as f:
            f.write('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable.replace("\\", "/"))
        os.chmod(os.path.join(bin_dir, "python3"), 0o755)
        self.env["PATH"] = bin_dir + os.pathsep + self.env["PATH"]
        self.make_library()

    def git(self, *args, cwd=None):
        r = subprocess.run(["git", *args], cwd=cwd or self.lib, env=self.env, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(r.returncode, 0, r.stdout)

    def make_library(self):
        seed = os.path.join(self.tmp, "seed")
        for path in steps():
            full = os.path.join(seed, *path.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            self.stub(full, 0)
        shutil.copyfile(BOOTSTRAP, os.path.join(seed, "bootstrap.sh"))
        self.git("init", "-q", "-b", "main", cwd=seed)
        self.git("add", "-A", cwd=seed)
        self.git("commit", "-q", "-m", "seed", cwd=seed)
        self.origin = os.path.join(self.tmp, "origin.git")
        self.git("clone", "-q", "--bare", seed, self.origin, cwd=self.tmp)
        os.makedirs(self.home)
        self.git("clone", "-q", self.origin, self.lib, cwd=self.tmp)

    def stub(self, full, code):
        name = os.path.basename(full)
        if full.endswith(".py"):
            text = ("import os, sys\nopen(os.path.join(os.environ['RAN'], %r), 'a').write('x')\n"
                    "sys.exit(%d)\n" % (name, code))
        else:
            text = '#!/bin/sh\nprintf x >> "$RAN/%s"\nexit %d\n' % (name, code)
        with open(full, "w", newline="\n") as f:
            f.write(text)

    def set_code(self, path, code):
        self.stub(os.path.join(self.lib, *path.split("/")), code)

    def boot(self):
        # The copy under test is the one in the Library, as on a machine.
        script = os.path.join(self.tmp, "bootstrap-under-test.sh")
        shutil.copyfile(BOOTSTRAP, script)
        # To a file: on Windows a shell that outlives its killed parent holds a pipe open, and then the
        # timeout waits for it forever (seen on 30/11/2026).
        with tempfile.TemporaryFile() as f:
            r = subprocess.run([shell(), script.replace("\\", "/")], cwd=self.tmp, env=self.env,
                               stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, timeout=120)
            f.seek(0)
            out = f.read().decode("utf-8", "replace")
        lines = [x for x in out.splitlines() if x.strip()]
        return r.returncode, lines[-1] if lines else "", out

    def did_run(self):
        return sorted(os.listdir(self.ran))

    def names(self):
        return sorted(os.path.basename(p) for p in steps())

    def test_the_step_list_is_not_empty(self):
        self.assertGreaterEqual(len(steps()), 15)

    def test_a_clean_run_runs_every_step_and_says_so(self):
        code, last, out = self.boot()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.did_run(), self.names())
        # Each stub adds one byte to its own file per run.
        self.assertEqual({name: os.path.getsize(os.path.join(self.ran, name)) for name in self.did_run()},
                         dict(collections.Counter(os.path.basename(p) for p in calls())))
        self.assertIn("bootstrap: all %d steps ran" % len(calls()), last)

    def test_a_failed_installer_shows_in_the_exit_code_and_the_last_line(self):
        # One at a time, for every step: a step whose failure is not counted is the same fault again.
        quiet = []
        for path in steps():
            self.set_code(path, 1)
            code, last, _ = self.boot()
            self.set_code(path, 0)
            if code == 0 or "FAILED" not in last or os.path.basename(path) not in last:
                quiet.append((path, code, last))
        self.assertEqual(quiet, [], "a failed installer left no mark in the exit code and the last line")

    def test_a_failed_installer_does_not_stop_the_others(self):
        for path in steps():
            self.set_code(path, 1)
        code, last, out = self.boot()
        self.assertEqual(self.did_run(), self.names(), out)
        self.assertEqual(code, 1, out)
        for name in self.names():
            self.assertIn(name, last)

    def test_a_missing_installer_is_not_silent(self):
        path = steps()[0]
        os.unlink(os.path.join(self.lib, *path.split("/")))
        code, last, out = self.boot()
        self.assertEqual(code, 1, out)
        self.assertIn(os.path.basename(path), last)

    def test_an_installer_that_declines_is_named_but_is_not_a_failure(self):
        # 3 is the code of an installer that chose not to act: a machine it is not for, or a person's
        # own uninstall. Counting it as a failure would make every run on that machine red.
        path = "skills/orchestrator/install/install_orchestrator.py"
        self.assertIn(path, steps())
        self.set_code(path, 3)
        code, last, out = self.boot()
        self.assertEqual(code, 0, out)
        self.assertIn("declined", last)
        self.assertIn("install_orchestrator.py", last)

    def assert_stopped(self, code, last, out, reason):
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.did_run(), [], out)
        self.assertIn(reason, out)
        self.assertIn("STOPPED", last, out)
        for name in self.names():
            self.assertIn(name, last)

    def test_a_branch_with_no_upstream_says_what_was_not_installed(self):
        self.git("switch", "-q", "--no-track", "-c", "local-work")
        code, last, out = self.boot()
        self.assert_stopped(code, last, out, "branch local-work has no upstream")

    def test_a_detached_head_says_so(self):
        self.git("checkout", "-q", "--detach")
        code, last, out = self.boot()
        self.assert_stopped(code, last, out, "not on a branch")

    def test_a_pull_that_fails_for_another_reason_says_what_was_not_installed(self):
        self.git("remote", "set-url", "origin", os.path.join(self.tmp, "nowhere.git"))
        code, last, out = self.boot()
        self.assert_stopped(code, last, out, "git pull failed")

    def test_a_failed_clone_says_what_was_not_installed(self):
        shutil.rmtree(self.lib, onerror=lambda f, p, _: (os.chmod(p, 0o700), f(p)))
        with open(self.env["GIT_CONFIG_GLOBAL"], "a") as f:      # never the network
            f.write('[url "%s/nowhere/"]\n\tinsteadOf = https://github.com/\n' % self.tmp.replace("\\", "/"))
        code, last, out = self.boot()
        self.assert_stopped(code, last, out, "git clone failed")

    def test_a_failed_adopt_says_what_was_not_installed(self):
        shutil.rmtree(self.lib, onerror=lambda f, p, _: (os.chmod(p, 0o700), f(p)))
        os.makedirs(self.lib)
        with open(self.env["GIT_CONFIG_GLOBAL"], "a") as f:
            f.write('[url "%s/nowhere/"]\n\tinsteadOf = https://github.com/\n' % self.tmp.replace("\\", "/"))
        code, last, out = self.boot()
        self.assert_stopped(code, last, out, "could not be adopted")

    def test_a_fresh_clone_and_an_adopted_folder_install_everything(self):
        with open(self.env["GIT_CONFIG_GLOBAL"], "a") as f:
            f.write('[url "%s"]\n\tinsteadOf = https://github.com/CleanExpo/skills-library.git\n'
                    % self.origin.replace("\\", "/"))
        for adopt in (False, True):
            with self.subTest(adopt=adopt):
                shutil.rmtree(self.lib, onerror=lambda f, p, _: (os.chmod(p, 0o700), f(p)))
                shutil.rmtree(self.ran)
                os.makedirs(self.ran)
                if adopt:
                    os.makedirs(self.lib)
                code, last, out = self.boot()
                self.assertEqual(code, 0, out)
                self.assertEqual(self.did_run(), self.names())


if __name__ == "__main__":
    unittest.main()
