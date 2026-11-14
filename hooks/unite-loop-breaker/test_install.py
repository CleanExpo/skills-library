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
spec = importlib.util.spec_from_file_location("install_ulb", HERE / "install" / "install-unite-loop-breaker.py")
inst = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(inst)
PLUGIN = HERE / "plugin"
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
        self.register({"source": "github", "repo": "someone/else"})
        code, _, err = self.run_installer()
        self.assertEqual(code, 1)
        self.assertIn("not registered as a directory source", err)
        self.assertEqual((self.market / "unite-loop-breaker" / "scripts" / "guard.py").read_text(encoding="utf-8"),
                         "# old guard\n")

    def test_refuses_off_windows(self):
        code, _, err = self.run_installer(platform="darwin")
        self.assertEqual(code, 1)
        self.assertIn("Windows-only", err)
        self.assertEqual((self.market / "unite-loop-breaker" / "scripts" / "guard.py").read_text(encoding="utf-8"),
                         "# old guard\n")


if __name__ == "__main__":
    unittest.main()
