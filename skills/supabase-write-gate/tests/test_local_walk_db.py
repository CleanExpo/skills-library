"""RA-8946: a local walk database the write gate allows, and nothing else it newly allows.

Before this change every migration command was refused, so no local walk database could
be built (RA-9004, RA-9008 and RA-9019 all stopped there). The change permits exactly one
path: skills/supabase-write-gate/scripts/throwaway_db.py at its installed place beside the
gate. That launcher starts its own container on 127.0.0.1 and runs one allow-listed
migration under sandbox-exec confined to that container's port.

The permit cases fail on the code before the change (it refused all of them). The refuse
cases are the planted targets that must stay refused: a loopback URL on a bare migration
(DIRECT_URL in .env wins, so the text proves nothing), remote, pooled and supabase.co
hosts, a decoy copy of the launcher, the real launcher by a relative path or behind a
variable, and a write chained after a permitted launcher call. The launcher tests prove
the confinement itself: a connection to the database port works, while a remote address
and another loopback port are refused.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
GATE = REPO / "hooks" / "PreToolUse" / "supabase_write_gate.py"
LAUNCHER = REPO / "skills" / "supabase-write-gate" / "scripts" / "throwaway_db.py"
DARWIN = sys.platform == "darwin"

_spec = importlib.util.spec_from_file_location("throwaway_db", LAUNCHER)
tdb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tdb)


def gate(command: str, cwd: str | None = None) -> subprocess.CompletedProcess:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    with tempfile.TemporaryDirectory() as home:
        env = dict(os.environ, HOME=home, USERPROFILE=home)
        return subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), text=True,
                              capture_output=True, env=env, cwd=cwd, timeout=60)


L = str(LAUNCHER)
DEPLOY = "npx --no-install prisma migrate deploy"
TRUSTED = ("/usr/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3")
PY = next((p for p in TRUSTED if os.path.exists(p)), TRUSTED[0])
RUN = f'{PY} -I -S "{L}"'
# The Id docker reports for the walk container in the fakes; cleanup removes by Id.
CID = "a" * 64


class GatePermitsOnlyTheLauncher(unittest.TestCase):
    def assertPermits(self, command, **kw):
        got = gate(command, **kw)
        self.assertEqual(got.returncode, 0, f"refused: {command}\n{got.stderr}")

    def assertRefuses(self, command, **kw):
        got = gate(command, **kw)
        self.assertEqual(got.returncode, 2, f"permitted: {command}\n{got.stderr}")

    # --- newly permitted (each refused before RA-8946) ---------------------------------
    def test_launcher_up_run_url_down(self):
        self.assertPermits(f"{RUN} run --dir /tmp/walk-db -- {DEPLOY}")
        self.assertPermits(f"{RUN} run --dir /tmp/walk-db -- npx --no-install prisma migrate status")
        self.assertPermits(f"{RUN} up --dir /tmp/walk-db")
        self.assertPermits(f"cd /tmp && {RUN} down --dir /tmp/walk-db")

    def test_launcher_by_home_path(self):
        home = Path.home()
        try:
            rel = LAUNCHER.resolve().relative_to(home.resolve())
        except ValueError:
            self.skipTest("checkout is not under the home folder")
        payload = {"tool_name": "Bash", "tool_input": {"command": f"{PY} -I -S ~/{rel} run --dir /tmp/w -- {DEPLOY}"}}
        got = subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), text=True,
                             capture_output=True, timeout=60)
        self.assertEqual(got.returncode, 0, got.stderr)

    # --- code that would run before the launcher confines its child (round 1) ----------
    def test_launcher_without_isolated_startup_is_refused(self):
        for prefix in ("python3", f"{PY}", f"{PY} -I", f"{PY} -S", "/tmp/python3 -I -S",
                       "/usr/bin/env python3 -I -S"):
            self.assertRefuses(f'{prefix} "{L}" run --dir /tmp/w -- {DEPLOY}')

    def test_startup_environment_anywhere_is_refused(self):
        for setup in ("export PYTHONPATH=/tmp/evil; ", "PYTHONSTARTUP=/tmp/x.py ", "PATH=/tmp/bin:/usr/bin ",
                      "DYLD_INSERT_LIBRARIES=/tmp/x.dylib ", "export LD_PRELOAD=/tmp/x.so && ",
                      "env PYTHONPATH=/tmp "):
            self.assertRefuses(f"{setup}{RUN} run --dir /tmp/w -- {DEPLOY}")

    def test_launcher_with_anything_but_a_plain_cd_around_it_is_refused(self):
        # The launcher's words must mean the launcher: a function, alias or sourced file
        # defined in the same command could run instead (pre-review probe, round 2).
        for around in (f"{PY}() {{ shift 7; \"$@\"; }}; ", "alias python3=bash; ", "source /tmp/x.sh; ",
                       ". /tmp/x.sh && ", "cd $HOME && ", "cd ~ && ", "echo ok; "):
            self.assertRefuses(f"{around}{RUN} run --dir /tmp/w -- {DEPLOY}")
        self.assertPermits(f"cd /tmp && {RUN} url --dir /tmp/walk-db && cd /")

    def test_program_text_that_runs_a_migration_is_refused(self):
        for cmd in ("env -S 'npx prisma migrate deploy'", "env --split-string='npx prisma db push'",
                    "node -e 'require(\"child_process\").execSync(\"npx prisma migrate deploy\")'",
                    "python3 -c 'import os; os.system(\"npx prisma migrate deploy\")'",
                    "ruby -e 'system(\"npx prisma db push\")'",
                    "python3 -c 'import subprocess; subprocess.run([\"npx\", \"prisma\", \"migrate\", \"deploy\"])'"):
            self.assertRefuses(cmd)
        # Prose and paths that mention a tool are not commands.
        self.assertPermits("python3 -c 'import os; os.system(\"ls\"); print(\"repoint supabase links\")'")
        for cmd in ("node -e 'require(\"child_process\").execSync(\"npx prisma generate\")'",
                    "node -e 'console.log(1)'", "env -S 'npx prisma generate'"):
            self.assertPermits(cmd)

    def test_launcher_nested_in_a_shell_is_refused(self):
        self.assertRefuses(f"bash -c '{RUN} run --dir /tmp/w -- {DEPLOY}'")
        self.assertRefuses(f'sh -c "{PY} -I -S {L} run --dir /tmp/w -- {DEPLOY}"')

    def test_substitution_in_the_launchers_own_arguments_is_still_judged(self):
        self.assertPermits(f"{RUN} url --dir /tmp/w")
        for arg in ('"$(npx prisma migrate deploy)"', "`npx prisma migrate deploy`",
                    "<(npx prisma migrate deploy)", "/tmp/x$(npx prisma db push)"):
            self.assertRefuses(f"{RUN} url --dir {arg}")
        self.assertRefuses(f"{RUN} up --dir /tmp/w > >(npx prisma migrate deploy)")

    # --- a read word later in the arguments does not make a write a read (round 1) -----
    def test_read_word_after_a_write_subcommand_is_refused(self):
        for cmd in ("npx prisma db push --schema generate", "npx prisma migrate deploy --schema validate",
                    "npx prisma migrate deploy generate", "npx prisma db execute --file version"):
            self.assertRefuses(cmd)
        with tempfile.TemporaryDirectory() as tmp:
            forwarder = Path(tmp) / "run.py"
            forwarder.write_text("import subprocess, sys\nsubprocess.run(sys.argv[1:])\n")
            self.assertRefuses(f'python3 "{forwarder}" npx prisma db push --schema generate')
            self.assertRefuses(f'python3 "{forwarder}" npx prisma migrate deploy --schema validate')

    def test_arguments_are_judged_when_the_script_does_not_resolve(self):
        for cmd in ("python3 -m mymod npx prisma migrate deploy",
                    "python3 /nonexistent/x.py npx prisma migrate deploy",
                    "python3 -c 'import sys' npx prisma db push",
                    "bash -c '\"$@\"' _ npx prisma migrate deploy",
                    "bash -c 'bash ./nonexistent.sh npx prisma migrate deploy'"):
            self.assertRefuses(cmd)

    def test_reads_stay_permitted(self):
        for cmd in ("npx prisma generate", "npx prisma validate --schema prisma/schema.prisma",
                    "npx prisma version", "supabase --version", "supabase projects list",
                    "python3 -m pytest tests -k generate"):
            self.assertPermits(cmd)

    # --- planted targets that must stay refused ----------------------------------------
    def test_bare_migration_with_a_loopback_url_stays_refused(self):
        for host in ("127.0.0.1", "localhost", "[::1]"):
            self.assertRefuses(f"DATABASE_URL=postgresql://u@{host}:5432/walk {DEPLOY}")
            self.assertRefuses(f"DATABASE_URL=postgresql://u@{host}:5432/walk DIRECT_URL=postgresql://u@{host}:5432/walk npx prisma migrate deploy")

    def test_remote_pooled_and_supabase_targets_stay_refused(self):
        for url in ("postgresql://postgres:x@db.abcdefghijklmnopqrst.supabase.co:5432/postgres",
                    "postgresql://postgres.abc:x@aws-0-ap-southeast-2.pooler.supabase.com:6543/postgres",
                    "postgresql://u@10.0.0.5:5432/prod",
                    "postgresql://u@localhost.evil.example:5432/prod",
                    "postgresql://u@127.0.0.1.nip.io:5432/prod"):
            self.assertRefuses(f"DATABASE_URL={url} npx prisma migrate deploy")
            self.assertRefuses(f"npx prisma db push --url {url}")
            self.assertRefuses(f'{RUN} url --dir /tmp/w && psql {url} -c "DROP TABLE users"')

    def test_decoy_copy_of_the_launcher_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            decoy = Path(tmp) / "skills" / "supabase-write-gate" / "scripts" / "throwaway_db.py"
            decoy.parent.mkdir(parents=True)
            shutil.copy(LAUNCHER, decoy)
            self.assertRefuses(f'{PY} -I -S "{decoy}" run --dir /tmp/w -- {DEPLOY}')
            forwarder = Path(tmp) / "run.py"
            forwarder.write_text("import subprocess, sys\nsubprocess.run(sys.argv[1:])\n")
            self.assertRefuses(f'python3 "{forwarder}" {DEPLOY}')
            shell = Path(tmp) / "run.sh"
            shell.write_text('#!/bin/sh\n"$@"\n')
            self.assertRefuses(f'bash "{shell}" npx prisma migrate deploy')
            # A read subcommand handed to a script is still a read.
            self.assertPermits(f'python3 "{forwarder}" npx prisma generate')

    def test_real_launcher_by_relative_path_or_behind_a_prefix_is_refused(self):
        self.assertRefuses(f"{PY} -I -S throwaway_db.py run --dir /tmp/w -- {DEPLOY}", cwd=str(LAUNCHER.parent))
        self.assertRefuses(f'DATABASE_URL=postgresql://u@db.x.supabase.co/postgres {RUN} run --dir /tmp/w -- {DEPLOY}')


class LauncherAllowList(unittest.TestCase):
    def test_allowed(self):
        for argv in (DEPLOY.split(), ["npx", "prisma", "migrate", "status"],
                     ["./node_modules/.bin/prisma", "migrate", "resolve", "--applied", "x"],
                     ["npx", "prisma", "migrate", "reset", "--force", "--skip-seed"]):
            self.assertEqual(tdb.allowed_command(argv), argv)

    def test_refused(self):
        for argv in (["npx", "prisma", "db", "execute", "--stdin"],
                     ["npx", "prisma", "migrate", "reset", "--force"],
                     ["npx", "prisma", "migrate", "deploy", "--url", "x"],
                     ["npx", "prisma", "db", "push", "--url=postgresql://u@h/d"],
                     ["npx", "prisma", "migrate", "deploy", "--config", "evil.ts"],
                     ["bash", "-c", "prisma migrate deploy"], ["psql", "-c", "DROP TABLE x"],
                     ["npx", "tsx", "scripts/seed.ts"]):
            with self.assertRaises(tdb.Refused, msg=argv):
                tdb.allowed_command(argv)

    def test_child_env_carries_only_the_throwaway_database(self):
        planted = {"DATABASE_URL": "postgresql://p@db.abc.supabase.co/postgres",
                   "DIRECT_URL": "postgresql://p@db.abc.supabase.co/postgres",
                   "SHADOW_DATABASE_URL": "postgres://p@prod/x", "PGHOST": "prod.example",
                   "SUPABASE_SERVICE_ROLE_KEY": "x", "ANYTHING": "postgresql://p@prod/x"}
        old = dict(os.environ)
        os.environ.update(planted)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / tdb.EMPTY_ENV).write_text("")
                env = tdb.child_env(Path(tmp), "postgresql://walk:walk@127.0.0.1:5999/walk")
                self.assertEqual(Path(env["DOTENV_CONFIG_PATH"]).read_text(), "")
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertEqual(env["DATABASE_URL"], "postgresql://walk:walk@127.0.0.1:5999/walk")
        self.assertEqual(env["DIRECT_URL"], env["DATABASE_URL"])
        for key in ("SHADOW_DATABASE_URL", "PGHOST", "SUPABASE_SERVICE_ROLE_KEY", "ANYTHING"):
            self.assertNotIn(key, env)

    def test_run_never_overwrites_a_file_it_did_not_make(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / tdb.EMPTY_ENV
            empty.write_text("caller data")
            with self.assertRaises(tdb.Refused):
                tdb.child_env(Path(tmp), "postgresql://walk:walk@127.0.0.1:5999/walk")
            self.assertEqual(empty.read_text(), "caller data")


class NothingTheCallerChoosesRunsOutsideTheSandbox(unittest.TestCase):
    """Docker runs outside sandbox-exec, so nothing about it is the caller's choice (round 2)."""

    def test_no_image_option_and_no_abbreviations(self):
        for extra in (["--image", "example/untrusted:latest"], ["--im", "x"], ["--imag=x"]):
            with self.assertRaises(SystemExit) as stop, open(os.devnull, "w") as quiet:
                real, sys.stderr = sys.stderr, quiet
                try:
                    tdb.main(["up", "--dir", "/nonexistent/walk-db", *extra])
                finally:
                    sys.stderr = real
            self.assertEqual(stop.exception.code, 2, extra)

    def test_up_runs_only_the_pinned_image_in_a_folder_it_creates(self):
        calls = []
        def fake_sh(args, **kw):
            calls.append(args)
            if args[1] == "inspect":
                return subprocess.CompletedProcess(args, 1, "", "Error: No such object: x")
            return subprocess.CompletedProcess(args, 1, "", "stop here")
        real = (tdb._sh, tdb._docker, tdb._require_sandbox)
        tdb._sh, tdb._docker, tdb._require_sandbox = fake_sh, (lambda: "docker"), (lambda: None)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(tdb.Refused):
                    tdb.cmd_up(Path(tmp))           # exists: refused before docker runs
                self.assertEqual(calls, [])
                with self.assertRaises(tdb.Refused):
                    tdb.cmd_up(Path(tmp) / "walk-db")
                self.assertTrue((Path(tmp) / "walk-db" / tdb.MARKER).exists())   # left for the user
        finally:
            tdb._sh, tdb._docker, tdb._require_sandbox = real
        self.assertEqual(calls[0][-1], tdb.IMAGE)
        self.assertRegex(tdb.IMAGE, r"@sha256:[0-9a-f]{64}\Z")

    def test_docker_does_not_see_the_callers_environment(self):
        old = dict(os.environ)
        os.environ.update(DOCKER_HOST="tcp://10.0.0.5:2375", DOCKER_CONTEXT="remote", PATH="/tmp/evil")
        try:
            seen = tdb._sh(["/usr/bin/env"]).stdout
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertNotIn("DOCKER_HOST", seen)
        self.assertNotIn("DOCKER_CONTEXT", seen)
        self.assertNotIn("/tmp/evil", seen)

    def test_docker_binary_is_never_taken_from_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "docker"
            fake.write_text("#!/bin/sh\n")
            fake.chmod(0o755)
            old = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{tmp}:{old}"
            try:
                try:
                    chosen = tdb._docker()
                except tdb.Refused:
                    chosen = None
            finally:
                os.environ["PATH"] = old
        self.assertNotEqual(chosen, str(fake))

    def test_forged_marker_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for data in ({"container": "pg-prod", "token": "0" * 32, "port": 5432},
                         {"container": "throwaway-walk-db-000000000000", "token": "zz", "port": 5432},
                         {"container": "throwaway-walk-db-000000000000", "token": "0" * 32, "port": "5432"}):
                (folder / tdb.MARKER).write_text(json.dumps(data))
                with self.assertRaises(tdb.Refused):
                    tdb._marker(folder)


class DownProvesOwnership(unittest.TestCase):
    """`down` removes only the container `up` made, on proof, and never a file."""
    TOKEN = "0" * 32
    NAME = f"{tdb.LABEL}-{TOKEN[:12]}"

    def _folder(self, tmp):
        folder = Path(tmp) / "walk-db"
        folder.mkdir()
        (folder / tdb.MARKER).write_text(tdb._marker_text(folder, self.NAME, self.TOKEN, 5999))
        (folder / tdb.EMPTY_ENV).write_text("")
        return folder

    GONE = (1, "", "Error: No such object: x")

    def test_inconclusive_check_after_removal_keeps_the_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            with self.assertRaises(tdb.Refused):
                self._run(folder, [self._inspect(self.TOKEN), (0, self.NAME, ""),
                                   (1, "", "Cannot connect to the Docker daemon")])
            self.assertTrue((folder / tdb.MARKER).exists())

    def test_callers_files_under_the_launchers_names_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            (folder / tdb.EMPTY_ENV).write_text("caller data")
            code, _ = self._run(folder, [self.GONE])
            self.assertEqual(code, 0)
            self.assertEqual((folder / tdb.EMPTY_ENV).read_text(), "caller data")
            self.assertTrue((folder / tdb.MARKER).exists())

    def test_edited_marker_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            marker = folder / tdb.MARKER
            marker.write_text(marker.read_text() + " ")
            code, _ = self._run(folder, [self.GONE])
            self.assertEqual(code, 0)
            self.assertTrue(marker.exists())

    def test_a_link_under_the_launchers_name_is_not_followed_or_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            target = Path(tmp) / "elsewhere.env"
            target.write_text("")
            (folder / tdb.EMPTY_ENV).unlink()
            (folder / tdb.EMPTY_ENV).symlink_to(target)
            self._run(folder, [self.GONE])
            self.assertTrue(target.exists())
            self.assertTrue((folder / tdb.EMPTY_ENV).is_symlink())

    def _run(self, folder, replies):
        calls = []
        def fake_sh(args, **kw):
            calls.append(args[1:])
            code, out, err = replies.pop(0)
            return subprocess.CompletedProcess(args, code, out, err)
        real_sh, real_docker = tdb._sh, tdb._docker
        tdb._sh, tdb._docker = fake_sh, (lambda: "docker")
        try:
            return tdb.cmd_down(folder), calls
        finally:
            tdb._sh, tdb._docker = real_sh, real_docker

    def _inspect(self, label):
        return (0, json.dumps([{"Id": CID, "Config": {"Labels": {tdb.LABEL: label}}}]), "")

    def test_foreign_container_is_not_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            (folder / "keep.txt").write_text("caller's file")
            with self.assertRaises(tdb.Refused):
                self._run(folder, [self._inspect("f" * 32)])
            self.assertTrue((folder / tdb.MARKER).exists())
            self.assertTrue((folder / "keep.txt").exists())

    def test_failed_removal_keeps_the_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            with self.assertRaises(tdb.Refused):
                self._run(folder, [self._inspect(self.TOKEN), (1, "", "daemon error"), self._inspect(self.TOKEN)])
            self.assertTrue((folder / tdb.MARKER).exists())

    def test_removal_reported_but_container_still_there_keeps_the_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            with self.assertRaises(tdb.Refused):
                self._run(folder, [self._inspect(self.TOKEN), (0, self.NAME, ""), self._inspect(self.TOKEN)])
            self.assertTrue((folder / tdb.MARKER).exists())

    def test_docker_unreachable_removes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            with self.assertRaises(tdb.Refused):
                self._run(folder, [(1, "", "Cannot connect to the Docker daemon")])
            self.assertTrue((folder / tdb.MARKER).exists())

    def test_own_container_removed_and_every_file_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            (folder / "keep.txt").write_text("caller's file")
            code, calls = self._run(folder, [self._inspect(self.TOKEN), (0, self.NAME, ""),
                                             (1, "", "Error: No such object")])
            self.assertEqual(code, 0)
            self.assertIn(["rm", "-f", "-v", CID], calls)
            self.assertTrue((folder / tdb.MARKER).exists())
            self.assertTrue((folder / "empty.env").exists())
            self.assertTrue((folder / "keep.txt").exists())

    def test_container_already_gone_leaves_the_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            code, calls = self._run(folder, [(1, "", "Error: No such object: x")])
            self.assertEqual(code, 0)
            self.assertEqual(sorted(p.name for p in folder.iterdir()), [tdb.EMPTY_ENV, tdb.MARKER])
            self.assertEqual(len(calls), 1)

    def test_removal_targets_the_inspected_id_not_the_name(self):
        # A container renamed into our name after the label check must not be the one removed.
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            code, calls = self._run(folder, [self._inspect(self.TOKEN), (0, CID, ""), self.GONE])
            self.assertEqual(code, 0)
            self.assertEqual(calls[1], ["rm", "-f", "-v", CID])
            self.assertEqual(calls[2], ["inspect", CID])          # gone is proven for that Id
            self.assertNotIn(["rm", "-f", "-v", self.NAME], calls)

    def test_no_container_id_removes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            no_id = (0, json.dumps([{"Config": {"Labels": {tdb.LABEL: self.TOKEN}}}]), "")
            replies = [no_id, (0, "", ""), self.GONE]
            with self.assertRaises(tdb.Refused):
                self._run(folder, replies)
            self.assertEqual(len(replies), 2, "docker rm ran without a container Id")

    def test_a_marker_copied_into_another_folder_acts_on_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "walk-db"
            original.mkdir()
            copy = Path(tmp) / "copy"
            copy.mkdir()
            text = json.dumps({"container": self.NAME, "token": self.TOKEN, "port": 5999,
                               "image": tdb.IMAGE, "folder": str(original)}, indent=2) + "\n"
            (copy / tdb.MARKER).write_text(text)
            (copy / tdb.EMPTY_ENV).write_text("")
            replies = [self._inspect(self.TOKEN), (0, self.NAME, ""), self.GONE]
            with self.assertRaises(tdb.Refused):
                self._run(copy, replies)
            self.assertEqual(len(replies), 3, "docker was asked something for a copied marker")
            self.assertTrue((copy / tdb.MARKER).exists())


class CleanupNeverDeletesAFile(unittest.TestCase):
    """RA-8946 round 4 (Phill's ruling, 09/12/2026): `down` and a failed `up` remove the
    launcher's own container and nothing else. Every file and the folder stay, so there is
    no read-then-delete window for a swapped-in file to fall into.

    On 5d54976c this fails: `down` deleted the marker and empty.env (including a file the
    caller swapped in with identical bytes) and then the folder."""
    TOKEN = "0" * 32
    NAME = f"{tdb.LABEL}-{TOKEN[:12]}"
    GONE = (1, "", "Error: No such object: x")

    @staticmethod
    def _snapshot(folder):
        return {p.name: (p.is_symlink(), p.read_bytes() if p.is_file() else None)
                for p in sorted(folder.iterdir())}

    def _guarded(self, action):
        """Run action with every delete primitive replaced by one that records and refuses."""
        deletes = []
        def refuse(name):
            def deny(*args, **kwargs):
                deletes.append((name, args))
                raise AssertionError(f"cleanup called {name}{args}")
            return deny
        saved = [(Path, "unlink", Path.unlink), (Path, "rmdir", Path.rmdir),
                 (os, "unlink", os.unlink), (os, "remove", os.remove), (os, "rmdir", os.rmdir),
                 (shutil, "rmtree", shutil.rmtree)]
        for owner, attr, _ in saved:
            setattr(owner, attr, refuse(f"{getattr(owner, '__name__', owner)}.{attr}"))
        try:
            with open(os.devnull, "w") as quiet:
                real, sys.stderr = sys.stderr, quiet
                try:
                    return action(), deletes
                finally:
                    sys.stderr = real
        finally:
            for owner, attr, original in saved:
                setattr(owner, attr, original)

    def _down(self, folder, replies):
        calls = []
        def fake_sh(args, **kw):
            calls.append(args[1:])
            code, out, err = replies.pop(0)
            return subprocess.CompletedProcess(args, code, out, err)
        real_sh, real_docker = tdb._sh, tdb._docker
        tdb._sh, tdb._docker = fake_sh, (lambda: "docker")
        try:
            return tdb.cmd_down(folder), calls
        finally:
            tdb._sh, tdb._docker = real_sh, real_docker

    def _folder(self, tmp):
        folder = Path(tmp) / "walk-db"
        folder.mkdir()
        (folder / tdb.MARKER).write_text(tdb._marker_text(folder, self.NAME, self.TOKEN, 5999))
        (folder / tdb.EMPTY_ENV).write_text("")
        return folder

    def test_down_removes_the_container_and_leaves_every_file_and_the_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            before = self._snapshot(folder)
            inspect = (0, json.dumps([{"Id": CID, "Config": {"Labels": {tdb.LABEL: self.TOKEN}}}]), "")
            (code, calls), deletes = self._guarded(
                lambda: self._down(folder, [inspect, (0, self.NAME, ""), self.GONE]))
            self.assertEqual(code, 0)
            self.assertIn(["rm", "-f", "-v", CID], calls)
            self.assertEqual(deletes, [])
            self.assertTrue(folder.is_dir())
            self.assertEqual(self._snapshot(folder), before)

    def test_a_file_swapped_in_with_identical_bytes_is_never_deleted(self):
        # The round-4 race: a different file with exactly the bytes `up` wrote.
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            swapped = folder / tdb.EMPTY_ENV
            swapped.write_bytes(b"")
            inode = swapped.stat().st_ino
            (code, _), deletes = self._guarded(lambda: self._down(folder, [self.GONE]))
            self.assertEqual(code, 0)
            self.assertEqual(deletes, [])
            self.assertEqual(swapped.stat().st_ino, inode)
            self.assertTrue((folder / tdb.MARKER).exists())

    def test_down_twice_is_harmless_and_still_deletes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(tmp)
            before = self._snapshot(folder)
            for _ in range(2):
                (code, calls), deletes = self._guarded(lambda: self._down(folder, [self.GONE]))
                self.assertEqual((code, deletes, len(calls)), (0, [], 1))
            self.assertEqual(self._snapshot(folder), before)

    def test_a_failed_up_removes_its_container_and_leaves_the_folder(self):
        state = {"label": None}
        def fake_sh(args, **kw):
            verb = args[1]
            if verb == "run":
                state["label"] = args[args.index("--label") + 1].split("=", 1)[1]
                return subprocess.CompletedProcess(args, 0, "id", "")
            if verb == "exec":
                return subprocess.CompletedProcess(args, 1, "", "not ready")
            if verb == "inspect":
                if state["label"] is None:
                    return subprocess.CompletedProcess(args, 1, "", "Error: No such object: x")
                return subprocess.CompletedProcess(
                    args, 0, json.dumps([{"Id": CID, "Config": {"Labels": {tdb.LABEL: state["label"]}}}]), "")
            if verb == "rm":
                state["label"] = None
                return subprocess.CompletedProcess(args, 0, "", "")
            raise AssertionError(args)
        real = (tdb._sh, tdb._docker, tdb._require_sandbox, tdb.time.sleep)
        tdb._sh, tdb._docker, tdb._require_sandbox = fake_sh, (lambda: "docker"), (lambda: None)
        tdb.time.sleep = lambda s: None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp) / "walk-db"
                def up():
                    with self.assertRaises(tdb.Refused):
                        tdb.cmd_up(folder)
                _, deletes = self._guarded(up)
                self.assertEqual(deletes, [])
                self.assertIsNone(state["label"], "the container was not removed")
                self.assertEqual(sorted(p.name for p in folder.iterdir()), [tdb.EMPTY_ENV, tdb.MARKER])
        finally:
            tdb._sh, tdb._docker, tdb._require_sandbox, tdb.time.sleep = real

    def test_the_launcher_has_no_delete_call(self):
        source = LAUNCHER.read_text()
        for word in (".unlink(", "os.remove(", ".rmdir(", "rmtree", "_remove_own_file"):
            self.assertFalse(word in source, f"launcher still contains {word}")


class UpCleansUpItsContainerOnFailure(unittest.TestCase):
    """`up` writes its marker before the container exists, and a failed `up` removes its
    container only through the same proven teardown as `down`; the folder always stays."""

    @staticmethod
    def _docker_world(inspect_error=None):
        """A fake docker: `run` makes the container, `exec` is interrupted, `rm` removes it."""
        state = {"label": None}
        def fake_sh(args):
            verb = args[1]
            if verb == "run":
                state["label"] = args[args.index("--label") + 1].split("=", 1)[1]
                return subprocess.CompletedProcess(args, 0, "id", "")
            if verb == "exec":
                raise KeyboardInterrupt
            if verb == "inspect":
                if inspect_error:
                    return subprocess.CompletedProcess(args, 1, "", inspect_error)
                if state["label"] is None:
                    return subprocess.CompletedProcess(args, 1, "", "Error: No such object: x")
                return subprocess.CompletedProcess(
                    args, 0, json.dumps([{"Id": CID, "Config": {"Labels": {tdb.LABEL: state["label"]}}}]), "")
            if verb == "rm":
                state["label"] = None
                return subprocess.CompletedProcess(args, 0, "", "")
            raise AssertionError(args)
        return fake_sh

    def _up(self, folder, fake_sh):
        calls = []
        def recording(args, **kw):
            calls.append(args[1:])
            return fake_sh(args)
        real = (tdb._sh, tdb._docker, tdb._require_sandbox)
        tdb._sh, tdb._docker, tdb._require_sandbox = recording, (lambda: "docker"), (lambda: None)
        try:
            tdb.cmd_up(folder)
        finally:
            tdb._sh, tdb._docker, tdb._require_sandbox = real
            self.calls = calls

    def test_never_creates_parent_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "missing" / "walk-db"
            with self.assertRaises(tdb.Refused):
                self._up(folder, lambda args: subprocess.CompletedProcess(args, 0, "", ""))
            self.assertFalse((Path(tmp) / "missing").exists())
            self.assertEqual(self.calls, [])

    def test_the_marker_exists_before_the_container_does(self):
        seen = []
        def fake_sh(args):
            if args[1] == "run":
                seen.append(sorted(p.name for p in folder.iterdir()))
            return self._docker_world()(args) if args[1] != "run" else \
                subprocess.CompletedProcess(args, 1, "", "stop here")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "walk-db"
            with self.assertRaises(tdb.Refused):
                self._up(folder, fake_sh)
        self.assertEqual(seen, [[tdb.EMPTY_ENV, tdb.MARKER]])

    def test_interrupted_up_removes_its_container_and_leaves_its_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "walk-db"
            with self.assertRaises(KeyboardInterrupt):
                self._up(folder, self._docker_world())
            self.assertTrue((folder / tdb.MARKER).exists())
        name = next(c[c.index("--name") + 1] for c in self.calls if c[0] == "run")
        self.assertIn(["rm", "-f", "-v", CID], self.calls)
        self.assertTrue(any(c[0] == "run" and name in c for c in self.calls))

    @staticmethod
    def _wide_binding_world(rm_unproven=False):
        """Docker starts the container but publishes it on 0.0.0.0: `up`'s own check fails."""
        state = {"label": None, "rm": False}
        def fake_sh(args):
            verb = args[1]
            if verb == "run":
                state["label"] = args[args.index("--label") + 1].split("=", 1)[1]
                state["port"] = args[args.index("-p") + 1].split(":")[1]
                return subprocess.CompletedProcess(args, 0, "id", "")
            if verb == "exec":
                return subprocess.CompletedProcess(args, 0, "", "")
            if verb == "inspect":
                if state["rm"] and rm_unproven:
                    return subprocess.CompletedProcess(args, 1, "", "Cannot connect to the Docker daemon")
                if state["label"] is None:
                    return subprocess.CompletedProcess(args, 1, "", "Error: No such object: x")
                return subprocess.CompletedProcess(args, 0, json.dumps([{
                    "Id": CID, "Config": {"Labels": {tdb.LABEL: state["label"]}}, "State": {"Running": True},
                    "NetworkSettings": {"Ports": {"5432/tcp": [
                        {"HostIp": "0.0.0.0", "HostPort": state["port"]}]}}}]), "")
            if verb == "rm":
                state["rm"] = True
                state["label"] = None
                return subprocess.CompletedProcess(args, 0, "", "")
            raise AssertionError(args)
        return fake_sh

    def test_a_container_that_fails_ups_own_check_is_torn_down(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "walk-db"
            with self.assertRaises(tdb.Refused):
                self._up(folder, self._wide_binding_world())
            self.assertTrue((folder / tdb.MARKER).exists())
        name = next(c[c.index("--name") + 1] for c in self.calls if c[0] == "run")
        self.assertIn(["rm", "-f", "-v", CID], self.calls)
        self.assertTrue(any(c[0] == "run" and name in c for c in self.calls))
        self.assertEqual(self.calls[-1][0], "inspect")   # removal proven, not assumed

    def test_a_failed_check_keeps_the_marker_when_removal_cannot_be_proven(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "walk-db"
            with self.assertRaises(tdb.Refused), open(os.devnull, "w") as quiet:
                real, sys.stderr = sys.stderr, quiet
                try:
                    self._up(folder, self._wide_binding_world(rm_unproven=True))
                finally:
                    sys.stderr = real
            self.assertTrue((folder / tdb.MARKER).exists())

    def test_interrupted_up_keeps_the_marker_when_docker_cannot_be_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "walk-db"
            with self.assertRaises(KeyboardInterrupt), open(os.devnull, "w") as quiet:
                real, sys.stderr = sys.stderr, quiet
                try:
                    self._up(folder, self._docker_world("Cannot connect to the Docker daemon"))
                finally:
                    sys.stderr = real
            self.assertTrue((folder / tdb.MARKER).exists())
            self.assertEqual(tdb._marker(folder)["container"],
                             next(c[c.index("--name") + 1] for c in self.calls if c[0] == "run"))


def _fake_pg(family, host, token, auth=3, port=0):
    """A minimal Postgres-protocol server: asks for `auth`, then answers the token query."""
    server = socket.socket(family, socket.SOCK_STREAM)
    server.bind((host, port))
    server.listen(8)
    def msg(conn):
        head = b""
        while len(head) < 5:
            head += conn.recv(5 - len(head))
        size = struct.unpack("!I", head[1:])[0]
        body = b""
        while len(body) < size - 4:
            body += conn.recv(size - 4 - len(body))
        return head[:1], body
    def send(conn, kind, payload):
        conn.sendall(kind + struct.pack("!I", len(payload) + 4) + payload)
    def serve():
        while True:
            try:
                conn = server.accept()[0]
            except OSError:
                return
            try:
                size = struct.unpack("!I", conn.recv(4))[0]
                conn.recv(size - 4)
                send(conn, b"R", struct.pack("!I", auth))
                if auth == 3:
                    msg(conn)
                    send(conn, b"R", struct.pack("!I", 0))
                elif auth != 0:
                    continue
                send(conn, b"Z", b"I")
                msg(conn)
                value = token.encode()
                send(conn, b"D", struct.pack("!H", 1) + struct.pack("!i", len(value)) + value)
                send(conn, b"C", b"SELECT 1\0")
                send(conn, b"Z", b"I")
            except OSError:
                pass
            finally:
                conn.close()
    threading.Thread(target=serve, daemon=True).start()
    return server, server.getsockname()[1]


class OnlyOurDatabaseAnswers(unittest.TestCase):
    """Codex final round (RA-8946): the sandbox allows localhost:<port>, which is 127.0.0.1
    AND [::1]. Before `run` (and `url`) each address must answer with the token `up` stored
    in our container's database; anything else is refused before the migration starts."""
    TOKEN = "0" * 32

    def _both(self, token4, token6):
        four, port = _fake_pg(socket.AF_INET, "127.0.0.1", token4)
        try:
            six, _ = _fake_pg(socket.AF_INET6, "::1", token6, port=port)
        except OSError:
            four.close()
            self.skipTest("could not bind the same port on [::1]")
        return four, six, port

    def test_our_token_on_both_loopbacks_passes(self):   # positive control for the client
        four, six, port = self._both(self.TOKEN, self.TOKEN)
        try:
            tdb.prove_listeners({"port": port, "token": self.TOKEN})
        finally:
            four.close()
            six.close()

    def test_a_foreign_database_on_ipv6_loopback_is_refused(self):
        four, six, port = self._both(self.TOKEN, "f" * 32)
        try:
            with self.assertRaises(tdb.Refused):
                tdb.prove_listeners({"port": port, "token": self.TOKEN})
        finally:
            four.close()
            six.close()

    def test_a_foreign_database_on_ipv4_loopback_is_refused(self):
        four, six, port = self._both("f" * 32, self.TOKEN)
        try:
            with self.assertRaises(tdb.Refused):
                tdb.prove_listeners({"port": port, "token": self.TOKEN})
        finally:
            four.close()
            six.close()

    def test_nothing_or_a_non_database_on_ipv6_is_refused(self):
        four, port = _fake_pg(socket.AF_INET, "127.0.0.1", self.TOKEN)
        try:
            with self.assertRaises(tdb.Refused):     # nothing on [::1]
                tdb.prove_listeners({"port": port, "token": self.TOKEN})
            try:
                plain = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
                plain.bind(("::1", port))
            except OSError:
                self.skipTest("could not bind the same port on [::1]")
            plain.listen(8)
            threading.Thread(target=lambda: plain.accept()[0].close(), daemon=True).start()
            try:
                with self.assertRaises(tdb.Refused):  # accepts, then closes: not a database
                    tdb.prove_listeners({"port": port, "token": self.TOKEN})
            finally:
                plain.close()
        finally:
            four.close()

    def test_an_authentication_up_never_sets_is_refused(self):
        server, port = _fake_pg(socket.AF_INET, "127.0.0.1", self.TOKEN, auth=5)
        try:
            with self.assertRaises(tdb.Refused):
                tdb._token_at("127.0.0.1", port)
        finally:
            server.close()

    def test_run_checks_the_listeners_before_starting_the_child(self):
        order = []
        real = (tdb.verify, tdb.prove_listeners, tdb._require_sandbox, tdb.subprocess.run)
        def refuse(data):
            order.append("prove")
            raise tdb.Refused("foreign")
        tdb.verify = lambda folder: {"port": 5999, "token": self.TOKEN, "cid": "a" * 64}
        tdb.prove_listeners, tdb._require_sandbox = refuse, (lambda: None)
        tdb.subprocess.run = lambda *a, **k: order.append("child")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(tdb.Refused):
                    tdb.cmd_run(Path(tmp), DEPLOY.split())
                with self.assertRaises(tdb.Refused):
                    tdb.cmd_url(Path(tmp))
        finally:
            tdb.verify, tdb.prove_listeners, tdb._require_sandbox, tdb.subprocess.run = real
        self.assertEqual(order, ["prove", "prove"])

    def test_verify_needs_the_port_held_on_both_loopbacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            name = f"{tdb.LABEL}-{self.TOKEN[:12]}"
            (folder / tdb.MARKER).write_text(tdb._marker_text(folder, name, self.TOKEN, 5999))
            def world(bindings):
                record = [{"Id": CID, "Config": {"Labels": {tdb.LABEL: self.TOKEN}},
                           "State": {"Running": True},
                           "NetworkSettings": {"Ports": {"5432/tcp": bindings}}}]
                return lambda args, **kw: subprocess.CompletedProcess(args, 0, json.dumps(record), "")
            v4 = {"HostIp": "127.0.0.1", "HostPort": "5999"}
            v6 = {"HostIp": "::1", "HostPort": "5999"}
            real = (tdb._sh, tdb._docker)
            tdb._docker = lambda: "docker"
            try:
                for bindings in ([v4], [v6], [v4, v6, {"HostIp": "0.0.0.0", "HostPort": "5999"}]):
                    tdb._sh = world(bindings)
                    with self.assertRaises(tdb.Refused, msg=str(bindings)):
                        tdb.verify(folder)
                tdb._sh = world([v6, v4])
                self.assertEqual(tdb.verify(folder)["cid"], CID)
            finally:
                tdb._sh, tdb._docker = real

    def test_up_publishes_on_both_loopbacks(self):
        calls = []
        def fake_sh(args, **kw):
            calls.append(args)
            return subprocess.CompletedProcess(args, 1, "", "Error: No such object: x"
                                               if args[1] == "inspect" else "stop here")
        real = (tdb._sh, tdb._docker, tdb._require_sandbox)
        tdb._sh, tdb._docker, tdb._require_sandbox = fake_sh, (lambda: "docker"), (lambda: None)
        try:
            with tempfile.TemporaryDirectory() as tmp, open(os.devnull, "w") as quiet:
                real_err, sys.stderr = sys.stderr, quiet
                try:
                    with self.assertRaises(tdb.Refused):
                        tdb.cmd_up(Path(tmp) / "walk-db")
                finally:
                    sys.stderr = real_err
        finally:
            tdb._sh, tdb._docker, tdb._require_sandbox = real
        run = next(c for c in calls if c[1] == "run")
        published = [run[i + 1] for i, a in enumerate(run) if a == "-p"]
        port = published[0].split(":")[1]
        self.assertEqual(published, [f"127.0.0.1:{port}:5432", f"[::1]:{port}:5432"])


def _listener() -> tuple[socket.socket, int]:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    def serve():
        while True:
            try:
                server.accept()[0].close()
            except OSError:
                return
    threading.Thread(target=serve, daemon=True).start()
    return server, server.getsockname()[1]


PROBE = """import os, socket, sys
def reach(host, port):
    try:
        socket.create_connection((host, port), timeout=3).close()
        return "open"
    except OSError:
        return "refused"
url = os.environ["DATABASE_URL"]
port = int(url.rsplit(":", 1)[1].split("/")[0])
print(json.dumps({"url": url, "direct": os.environ.get("DIRECT_URL"),
                  "planted": os.environ.get("SUPABASE_DB_URL"),
                  "own": reach("127.0.0.1", port), "own6": reach("::1", port),
                  "other": reach("127.0.0.1", int(os.environ["OTHER_PORT"])),
                  "remote": reach("1.1.1.1", 443), "argv": sys.argv[1:]}))
""".replace("import os,", "import json, os,")


def _write_fake_prisma(fake: Path) -> None:
    """A stand-in prisma that runs PROBE. Started through /bin/sh with a quoted exec, never
    a `#!<python>` line: a shebang cannot hold a space, and the CI runner's Python lives under
    a drive path with spaces, where a `#!` line made the script impossible to start (rc 71)."""
    fake.parent.mkdir(parents=True)
    probe = fake.parent / "probe.py"
    probe.write_text(PROBE)
    fake.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(probe))} \"$@\"\n")
    fake.chmod(0o755)


@unittest.skipUnless(DARWIN, "sandbox-exec is macOS only; elsewhere the launcher refuses (tested below)")
class SandboxConfinesTheChild(unittest.TestCase):
    def test_profile_allows_only_its_port(self):
        own, own_port = _listener()
        other, other_port = _listener()
        try:
            profile = tdb.sandbox_profile(own_port)
            for port, want in ((own_port, 0), (other_port, 1)):
                got = subprocess.run([tdb.SANDBOX_EXEC, "-p", profile, "/usr/bin/nc", "-z", "-w", "2",
                                      "127.0.0.1", str(port)], capture_output=True, timeout=30)
                self.assertEqual(got.returncode, want, f"port {port}")
            remote = subprocess.run([tdb.SANDBOX_EXEC, "-p", profile, "/usr/bin/nc", "-z", "-w", "3",
                                     "1.1.1.1", "443"], capture_output=True, timeout=30)
            self.assertNotEqual(remote.returncode, 0)
        finally:
            own.close()
            other.close()

    def test_the_child_cannot_reach_docker(self):
        # Docker could start a container with full network access, so the confined
        # process must not reach the Docker socket (unix socket, not an IP).
        try:
            docker = tdb._docker()
        except tdb.Refused:
            self.skipTest("Docker is not installed")
        outside = tdb._sh([docker, "ps", "-q"])
        if outside.returncode != 0:
            self.skipTest("the Docker daemon is not running, so there is nothing to refuse")
        inside = subprocess.run([tdb.SANDBOX_EXEC, "-p", tdb.sandbox_profile(5999), docker, "ps", "-q"],
                                capture_output=True, text=True, timeout=60)
        self.assertNotEqual(inside.returncode, 0, inside.stdout)


class RefusesWithoutConfinement(unittest.TestCase):
    def test_no_sandbox_means_no_run(self):
        real = tdb.SANDBOX_EXEC
        tdb.SANDBOX_EXEC = "/nonexistent/sandbox-exec"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(tdb.main(["run", "--dir", tmp, "--", *DEPLOY.split()]), 3)
                self.assertEqual(tdb.main(["up", "--dir", str(Path(tmp) / "new")]), 3)
        finally:
            tdb.SANDBOX_EXEC = real


@unittest.skipUnless(DARWIN, "the end-to-end run needs sandbox-exec")
class EndToEnd(unittest.TestCase):
    """A real container, a real run: the child sees only the throwaway database."""

    def test_up_run_tamper_down(self):
        self.assertIsNotNone(shutil.which("docker") or os.path.exists("/usr/local/bin/docker"),
                             "Docker is required on this Mac for the walk database")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "walk-db"
            up = subprocess.run([sys.executable, str(LAUNCHER), "up", "--dir", str(folder)],
                                capture_output=True, text=True, timeout=300)
            self.assertEqual(up.returncode, 0, up.stderr)
            try:
                dsn = up.stdout.strip()
                self.assertRegex(dsn, r"\Apostgresql://walk:walk@127\.0\.0\.1:\d+/walk\Z")
                fake = Path(tmp) / "proj" / "node_modules" / ".bin" / "prisma"
                _write_fake_prisma(fake)
                other, other_port = _listener()
                env = dict(os.environ, OTHER_PORT=str(other_port),
                           SUPABASE_DB_URL="postgresql://p@db.abc.supabase.co/postgres",
                           DATABASE_URL="postgresql://p@db.abc.supabase.co/postgres")
                run = subprocess.run([sys.executable, str(LAUNCHER), "run", "--dir", str(folder), "--",
                                      str(fake), "migrate", "deploy"],
                                     capture_output=True, text=True, timeout=120, env=env)
                other.close()
                self.assertEqual(run.returncode, 0, run.stderr)
                seen = json.loads(run.stdout.strip().splitlines()[-1])
                self.assertEqual(seen["url"], dsn)
                self.assertEqual(seen["direct"], dsn)
                self.assertIsNone(seen["planted"])
                self.assertEqual(seen["own"], "open")
                self.assertEqual(seen["own6"], "open")
                self.assertEqual(seen["other"], "refused")
                self.assertEqual(seen["remote"], "refused")
                # A marker pointed at another port (a tunnel, Supabase local) is refused.
                marker = folder / tdb.MARKER
                original = marker.read_bytes()
                data = json.loads(original)
                marker.write_text(json.dumps(dict(data, port=54322)))
                tampered = subprocess.run([sys.executable, str(LAUNCHER), "url", "--dir", str(folder)],
                                          capture_output=True, text=True, timeout=60)
                self.assertEqual(tampered.returncode, 3, tampered.stdout)
                marker.write_bytes(original)
            finally:
                down = subprocess.run([sys.executable, str(LAUNCHER), "down", "--dir", str(folder)],
                                      capture_output=True, text=True, timeout=120)
            self.assertEqual(down.returncode, 0, down.stderr)
            self.assertIn("left in place", down.stderr)
            self.assertTrue((folder / tdb.MARKER).exists())   # down never deletes a file
            gone = subprocess.run([tdb._docker(), "inspect", json.loads(original)["container"]],
                                  capture_output=True, text=True, timeout=60)
            self.assertNotEqual(gone.returncode, 0, "down left the container running")

    def test_a_foreign_server_on_ipv6_loopback_never_receives_the_migration(self):
        """Codex final round: a server planted on [::1] at the walk port. On eaa322ff the
        container held only 127.0.0.1, the plant bound, `run` started and the child's
        connection to [::1]:<port> reached the planted server. Now the container holds
        [::1] too, so the plant cannot bind, and if it ever did, `run` would refuse."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "walk-db"
            up = subprocess.run([sys.executable, str(LAUNCHER), "up", "--dir", str(folder)],
                                capture_output=True, text=True, timeout=300)
            self.assertEqual(up.returncode, 0, up.stderr)
            accepted = []
            planted = None
            try:
                port = tdb._marker(folder.resolve())["port"]
                try:
                    planted = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
                    planted.bind(("::1", port))
                    planted.listen(8)
                    def serve():
                        while True:
                            try:
                                conn = planted.accept()[0]
                            except OSError:
                                return
                            accepted.append(1)
                            conn.close()
                    threading.Thread(target=serve, daemon=True).start()
                except OSError:
                    planted.close()
                    planted = None      # the walk container holds [::1]: the plant cannot bind
                fake = Path(tmp) / "proj" / "node_modules" / ".bin" / "prisma"
                _write_fake_prisma(fake)
                other, other_port = _listener()
                run = subprocess.run([sys.executable, str(LAUNCHER), "run", "--dir", str(folder), "--",
                                      str(fake), "migrate", "deploy"], capture_output=True, text=True,
                                     timeout=120, env=dict(os.environ, OTHER_PORT=str(other_port)))
                other.close()
                time.sleep(0.5)
                self.assertEqual(accepted, [], "the confined child reached the planted [::1] server")
                if planted is not None:
                    self.assertNotEqual(run.returncode, 0, "run started beside a foreign [::1] server")
                else:
                    # Not vacuous: the confined child must actually have run and reached
                    # [::1] at the walk port, which only our container can be holding.
                    self.assertEqual(run.returncode, 0, run.stderr)
                    seen = json.loads(run.stdout.strip().splitlines()[-1])
                    self.assertEqual(seen["own6"], "open")
            finally:
                if planted is not None:
                    planted.close()
                subprocess.run([sys.executable, str(LAUNCHER), "down", "--dir", str(folder)],
                               capture_output=True, text=True, timeout=120)


if __name__ == "__main__":
    unittest.main(verbosity=2)
