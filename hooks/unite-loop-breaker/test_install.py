"""install-unite-loop-breaker.py syncs the reviewed plugin into a directory marketplace only.

Each case builds a fake home with known_marketplaces.json and a marketplace folder, then
calls the installer's main() with HOME pointed there. No real marketplace is touched.
"""
from __future__ import annotations

import importlib.util
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
# UNITE_INSTALLER_PY selects another installer: positive_control.py runs these tests on planted mutants.
INSTALLER = Path(os.environ.get("UNITE_INSTALLER_PY") or HERE / "install" / "install-unite-loop-breaker.py")
spec = importlib.util.spec_from_file_location("install_ulb", INSTALLER)
inst = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(inst)
PLUGIN = HERE / "plugin"
ORIGINAL = "ORIGINAL CACHE"
VERSION = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]


class InstallerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.market = self.home / "market"
        (self.market / ".claude-plugin").mkdir(parents=True)
        (self.market / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
            {"name": "unite-group", "plugins": [{"name": "unite-loop-breaker", "source": "./unite-loop-breaker",
                                                 "version": "1.0.1"}]}), encoding="utf-8")
        old = self.market / "unite-loop-breaker" / "scripts"
        old.mkdir(parents=True)
        (old / "guard.py").write_text("# old guard\n", encoding="utf-8")
        self.register({"source": "directory", "path": str(self.market)})

    def tearDown(self):
        self.tmp.cleanup()

    def register(self, source):
        known = self.home / ".claude" / "plugins"
        known.mkdir(parents=True, exist_ok=True)
        (known / "known_marketplaces.json").write_text(json.dumps(
            {"unite-group": {"source": source, "installLocation": str(self.market)}}), encoding="utf-8")

    def run_installer(self, platform="win32", args=("--go-live",)):
        out, err = io.StringIO(), io.StringIO()
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        argv = mock.patch.object(sys, "argv", ["installer", *args])
        with mock.patch.dict(os.environ, env), argv, redirect_stdout(out), redirect_stderr(err):
            code = inst.main(platform=platform)
        return code, out.getvalue(), err.getvalue()

    def snapshot(self):
        return {p: (p.read_bytes() if p.is_file() and not p.is_symlink() else None)
                for p in self.home.rglob("*")}


class InstallTests(InstallerCase):
    def test_copies_plugin_backs_up_and_sets_version(self):
        code, out, err = self.run_installer()
        self.assertEqual(code, 0, err)
        dest = self.market / "unite-loop-breaker"
        for rel in ("scripts/guard.py", "scripts/dod_gate.py", "hooks/hooks.json", ".claude-plugin/plugin.json"):
            self.assertEqual((dest / rel).read_bytes(), (PLUGIN / rel).read_bytes(), rel)
        backups = list((dest / "scripts").glob("guard.py.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "# old guard\n")
        manifest = json.loads((self.market / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["plugins"][0]["version"], VERSION)

    def test_second_run_changes_nothing(self):
        self.run_installer()
        before = {p: p.read_bytes() for p in self.market.rglob("*") if p.is_file()}
        code, out, _ = self.run_installer()
        self.assertEqual(code, 0)
        self.assertIn("0 file(s) written", out)
        self.assertEqual({p: p.read_bytes() for p in self.market.rglob("*") if p.is_file()}, before)

    def test_refuses_a_marketplace_that_is_not_a_directory_source(self):
        # A valid path, so only the source-type check can refuse it (review of dad16c56: with no
        # path here, deleting the source-type check left this test green).
        self.register({"source": "github", "repo": "someone/else", "path": str(self.market)})
        code, _, err = self.run_installer()
        self.assertEqual(code, 1)
        self.assertIn("not registered as a directory source", err)
        self.assertEqual((self.market / "unite-loop-breaker" / "scripts" / "guard.py").read_text(encoding="utf-8"),
                         "# old guard\n")

    def link(self, target: Path, at: Path, directory: bool = False):
        try:
            os.symlink(target, at, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("cannot create a symlink here: %s" % exc)

    def test_refuses_a_destination_file_that_is_a_symlink(self):
        # Review of dad16c56: a symlinked guard.py in the marketplace led the copy into the plugin
        # cache, the one place this installer promises never to write.
        cache = self.home / ".claude" / "plugins" / "cache" / "unite-loop-breaker"
        cache.mkdir(parents=True)
        (cache / "guard.py").write_text(ORIGINAL, encoding="utf-8")
        dest = self.market / "unite-loop-breaker" / "scripts" / "guard.py"
        dest.unlink()
        self.link(cache / "guard.py", dest)
        before = self.snapshot()
        code, _, err = self.run_installer()
        self.assertEqual(code, 1, err)
        self.assertIn("symlink", err)
        self.assertEqual((cache / "guard.py").read_text(encoding="utf-8"), ORIGINAL)
        self.assertEqual(self.snapshot(), before, "a refusal writes nothing")

    def test_refuses_a_backup_path_that_is_a_symlink(self):
        # Review of faa2a09e: backups were written but never checked, so a link named like the
        # next backup sent the old guard into the plugin cache.
        cache = self.home / ".claude" / "plugins" / "cache" / "unite-loop-breaker"
        cache.mkdir(parents=True)
        (cache / "guard.py").write_text(ORIGINAL, encoding="utf-8")
        stamp = "20261114-000000"
        self.link(cache / "guard.py", self.market / "unite-loop-breaker" / "scripts" / ("guard.py.bak-" + stamp))
        before = self.snapshot()
        with mock.patch.object(inst.time, "strftime", return_value=stamp):
            code, _, err = self.run_installer()
        self.assertEqual(code, 1, err)
        self.assertIn("symlink", err)
        self.assertEqual((cache / "guard.py").read_text(encoding="utf-8"), ORIGINAL)
        self.assertEqual(self.snapshot(), before, "a refusal writes nothing")

    def test_refuses_a_destination_folder_that_is_a_symlink(self):
        outside = self.home / "outside"
        outside.mkdir()
        scripts = self.market / "unite-loop-breaker" / "scripts"
        (scripts / "guard.py").unlink()
        scripts.rmdir()
        self.link(outside, scripts, directory=True)
        before = self.snapshot()
        code, _, err = self.run_installer()
        self.assertEqual(code, 1, err)
        self.assertIn("symlink", err)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(self.snapshot(), before, "a refusal writes nothing")

    def test_refuses_a_marketplace_inside_the_plugins_folder(self):
        inside = self.home / ".claude" / "plugins" / "marketplaces" / "unite-group"
        inside.parent.mkdir(parents=True)
        os.replace(self.market, inside)
        self.market = inside
        self.register({"source": "directory", "path": str(inside)})
        before = self.snapshot()
        code, _, err = self.run_installer()
        self.assertEqual(code, 1, err)
        self.assertIn(".claude", err)
        self.assertEqual(self.snapshot(), before, "a refusal writes nothing")

    def test_refuses_off_windows(self):
        code, _, err = self.run_installer(platform="darwin")
        # 3: declined on purpose. bootstrap.sh counts any other code as a failure (UNI-3639), and this
        # refusal is the normal case on a Mac.
        self.assertEqual(code, 3)
        self.assertIn("Windows-only", err)
        self.assertEqual((self.market / "unite-loop-breaker" / "scripts" / "guard.py").read_text(encoding="utf-8"),
                         "# old guard\n")


def flat(text: str) -> str:
    return " ".join(text.replace("#", " ").split())


class GoLiveTests(InstallerCase):
    """UNI-3648. For a directory-source marketplace the app runs that folder itself, so writing it
    changes the live guard at once. Reproduced 30/11/2026 on Claude Code 2.1.330 with a throwaway
    plugin: an edited script ran in a session that was already open, with no claude command run,
    and `claude plugin marketplace update` plus `claude plugin update` changed nothing about it."""

    def test_without_go_live_nothing_is_written(self):
        before = self.snapshot()
        code, out, err = self.run_installer(args=())
        self.assertEqual(self.snapshot(), before, "a preview writes nothing")
        self.assertEqual(code, 3, "nothing was installed, so this must not read as installed")
        self.assertIn("guard.py", out)
        self.assertIn("--go-live", out)

    def test_a_misspelt_flag_writes_nothing(self):
        for args in (("--golive",), ("--go-live", "--verbose"), ("--go-live=no",)):
            with self.subTest(args=args):
                before = self.snapshot()
                code, _, err = self.run_installer(args=args)
                self.assertEqual(self.snapshot(), before, "a refusal writes nothing")
                self.assertEqual(code, 1)
                self.assertIn("--go-live", err)

    def test_without_go_live_the_boundary_is_still_checked(self):
        inside = self.home / ".claude" / "plugins" / "marketplaces" / "unite-group"
        inside.parent.mkdir(parents=True)
        os.replace(self.market, inside)
        self.market = inside
        self.register({"source": "directory", "path": str(inside)})
        code, out, err = self.run_installer(args=())
        self.assertEqual(code, 1, "a write that would be refused is not offered as a next step")
        self.assertNotIn("--go-live", out)

    def test_without_go_live_an_identical_copy_is_current(self):
        self.run_installer()
        before = self.snapshot()
        code, out, _ = self.run_installer(args=())
        self.assertEqual((code, self.snapshot()), (0, before))
        self.assertIn("current", out)

    def test_go_live_says_the_guard_has_changed(self):
        code, out, err = self.run_installer()
        self.assertEqual(code, 0, err)
        self.assertIn("live now", out)
        self.assertIn("already open", out)
        self.assertNotIn("claude plugin update", out)

    def test_a_write_that_fails_part_way_says_the_guard_may_be_mixed(self):
        real, calls = inst.execute, []

        def second_write_fails(kind, source, target):
            if kind == "write":
                calls.append(target)
                if len(calls) == 2:
                    raise OSError("disk full")
            real(kind, source, target)
        with mock.patch.object(inst, "execute", second_write_fails):
            code, _, err = self.run_installer()
        self.assertEqual(code, 1)
        self.assertIn("old and new", err)

    # UNDO, one kind found twice: a promise to undo that missed something the run wrote. First new
    # files, which have no backup (review of d0d9e0f3); then a backup whose write failed (review of
    # fadc244c). So the steps are followed word for word, at every place a run can stop, and the
    # whole folder is compared with nothing filtered out.

    def files(self):
        return {p: b for p, b in self.snapshot().items() if b is not None}

    def run_and_undo(self, stop=None):
        """Run --go-live, then do exactly the printed steps. Returns (exit code or exception, output)."""
        out = io.StringIO()
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["installer", "--go-live"]), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            try:
                with stop or contextlib.nullcontext():
                    result = inst.main(platform="win32")
            except KeyboardInterrupt as exc:
                result = exc
        for line in out.getvalue().splitlines():
            if line.startswith("  delete: "):
                os.remove(line[len("  delete: "):])
            elif line.startswith("  move back: "):
                os.replace(*line[len("  move back: "):].split(" | over: "))
        return result, out.getvalue()

    def stop_at(self, number, exc, where):
        """Stop the run at its `number`th operation: before it starts, in the middle of a file,
        when the file closes, or at the replace."""
        real_execute, real_open, calls = inst.execute, open, []

        class Half:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()
                if where == "close":  # a full disk can say so only when the file closes
                    raise exc

            def write(self, data):
                self.f.write(data[:1])
                if where == "half":
                    raise exc

        def half_open(path, mode="r", **kw):
            f = real_open(path, mode, **kw)
            return Half(f) if "x" in mode and len(calls) == number else f

        def no_replace(src, dst):
            if len(calls) == number:
                raise exc
            real_replace(src, dst)

        real_replace = os.replace

        def execute(*op):
            calls.append(op)
            if where == "before" and len(calls) == number:
                raise exc
            real_execute(*op)
        patches = [mock.patch.object(inst, "execute", execute)]
        if where in ("half", "close"):
            patches.append(mock.patch.object(inst, "open", half_open, create=True))
        if where == "replace":
            patches.append(mock.patch.object(inst.os, "replace", no_replace))

        @contextlib.contextmanager
        def stop():
            with contextlib.ExitStack() as stack:
                for patch in patches:
                    stack.enter_context(patch)
                yield
        return stop(), calls

    def test_the_printed_steps_undo_a_run(self):
        before = self.files()
        code, out = self.run_and_undo()
        self.assertEqual(code, 0)
        self.assertIn("  move back: ", out)
        self.assertIn("  delete: ", out)
        self.assertEqual(self.files(), before)

    def test_the_printed_steps_undo_a_run_that_stops_anywhere(self):
        before = self.files()
        stop, calls = self.stop_at(0, None, "before")
        self.run_and_undo(stop)
        self.assertEqual(self.files(), before)
        total = len(calls)
        self.assertGreater(total, 5)
        for where in ("before", "half", "close", "replace"):
            for exc in (OSError("disk full"), KeyboardInterrupt()):
                for number in range(1, total + 1):
                    with self.subTest(where=where, exc=type(exc).__name__, operation=number):
                        stop, _ = self.stop_at(number, exc, where)
                        result, _ = self.run_and_undo(stop)
                        self.assertEqual({str(p): b for p, b in self.files().items()},
                                         {str(p): b for p, b in before.items()})
                        if where != "replace":  # a backup does not call os.replace, so that run completes
                            self.assertNotEqual(result, 0)
                    if self.files() != before:  # start the next case from the same folder
                        for p in self.files():
                            if p not in before:
                                p.unlink()
                        for p, data in before.items():
                            p.write_bytes(data)

    def test_every_text_says_that_go_live_changes_the_live_guard(self):
        texts = {"docstring": inst.__doc__, "README": (PLUGIN / "README.md").read_text(encoding="utf-8")}
        for name, text in texts.items():
            for needed in ("--go-live", "live guard at once", "already open"):
                with self.subTest(text=name, needed=needed):
                    self.assertIn(needed, flat(text).lower())

    def test_no_text_says_that_a_command_loads_it(self):
        bootstrap = (HERE.parent.parent / "bootstrap.sh").read_text(encoding="utf-8")
        texts = {"docstring": inst.__doc__, "bootstrap": bootstrap,
                 "README": (PLUGIN / "README.md").read_text(encoding="utf-8")}
        for name, text in texts.items():
            for stale in ("into its cache when", "the founder loads it", "prints the plugin commands"):
                with self.subTest(text=name, stale=stale):
                    self.assertNotIn(stale.lower(), flat(text).lower())

    def test_bootstrap_never_goes_live(self):
        # A sync runs bootstrap.sh; a sync must not change the guard that checks the agent running it.
        lines = (HERE.parent.parent / "bootstrap.sh").read_text(encoding="utf-8").splitlines()
        runs = [x for x in lines if "install-unite-loop-breaker.py" in x and "python3" in x]
        self.assertEqual(len(runs), 1)
        self.assertNotIn("--go-live", runs[0])
        before = self.snapshot()
        self.run_installer(args=())
        self.assertEqual(self.snapshot(), before, "what bootstrap runs writes nothing")


if __name__ == "__main__":
    unittest.main()
