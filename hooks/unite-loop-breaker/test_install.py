"""install-unite-loop-breaker.py syncs the reviewed plugin into a directory marketplace only.

Each case builds a fake home with known_marketplaces.json and a marketplace folder, then
calls the installer's main() with HOME pointed there. No real marketplace is touched.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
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


class InstallTests(unittest.TestCase):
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

    def run_installer(self, platform="win32"):
        out, err = io.StringIO(), io.StringIO()
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        with mock.patch.dict(os.environ, env), redirect_stdout(out), redirect_stderr(err):
            code = inst.main(platform=platform)
        return code, out.getvalue(), err.getvalue()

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
        self.assertIn("claude plugin update unite-loop-breaker@unite-group", out)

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

    def snapshot(self):
        return {p: (p.read_bytes() if p.is_file() and not p.is_symlink() else None)
                for p in self.home.rglob("*")}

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


if __name__ == "__main__":
    unittest.main()
