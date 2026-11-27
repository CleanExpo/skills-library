#!/usr/bin/env python3
"""bin/enable-artlist.py removes exactly one server id from disabledMcpServers lists, nothing else.

The 15/10/2026 version matched the substring "rtlist", so a config disabling "artlist",
"cartlist" and "unrelated" came back as ["unrelated"]: it re-enabled a server nobody asked
about (review finding, 28/11/2026). These tests plant that input and others, run the script as
a process on a copy, and compare the whole file afterwards.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(os.environ.get("SKILLS_LIBRARY_ROOT", Path(__file__).resolve().parents[1]))
SCRIPT = Path(os.environ.get("ENABLE_ARTLIST_SCRIPT", ROOT / "bin/enable-artlist.py"))


def run(path, *extra):
    return subprocess.run([sys.executable, str(SCRIPT), str(path), *extra], capture_output=True, text=True, timeout=30)


class EnableArtlist(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="enable-artlist-"))
        self.cfg = self.tmp / "claude.json"

    def write(self, data, mode=0o600):
        self.cfg.write_text(json.dumps(data, indent=2))
        self.cfg.chmod(mode)
        return json.loads(self.cfg.read_text())

    def read(self):
        return json.loads(self.cfg.read_text())

    def test_only_the_exact_id_is_removed(self):
        self.write({"disabledMcpServers": ["artlist", "cartlist", "unrelated"],
                    "projects": {"/p": {"disabledMcpServers": ["artlist", "artlist-old", "x"]},
                                 "/q": {"allowedTools": []}}})
        cp = run(self.cfg)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        after = self.read()
        self.assertEqual(after["disabledMcpServers"], ["cartlist", "unrelated"])
        self.assertEqual(after["projects"]["/p"]["disabledMcpServers"], ["artlist-old", "x"])
        self.assertEqual(after["projects"]["/q"], {"allowedTools": []}, "untouched scopes stay byte-for-byte")
        self.assertIn("switched back on in 2 place(s)", cp.stdout)

    def test_backup_holds_the_previous_content(self):
        before = self.write({"disabledMcpServers": ["artlist"]})
        run(self.cfg)
        self.assertEqual(json.loads((self.tmp / "claude.json.bak-artlist").read_text()), before)

    def test_lookalike_only_changes_nothing_and_fails(self):
        before = self.write({"disabledMcpServers": ["cartlist", "plugin:x:artlist"]})
        cp = run(self.cfg)
        self.assertEqual(cp.returncode, 1, cp.stdout + cp.stderr)
        self.assertIn("look-alikes", cp.stderr)
        self.assertIn("plugin:x:artlist", cp.stderr)
        self.assertEqual(self.read(), before, "a refused run must leave the file as it was")
        self.assertFalse((self.tmp / "claude.json.bak-artlist").exists(), "no backup for a run that changed nothing")

    def test_explicit_id_argument_is_honoured_exactly(self):
        self.write({"disabledMcpServers": ["cartlist", "plugin:x:artlist"]})
        cp = run(self.cfg, "plugin:x:artlist")
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertEqual(self.read()["disabledMcpServers"], ["cartlist"])

    def test_nothing_disabled_is_a_clean_no_op(self):
        before = self.write({"disabledMcpServers": ["other"], "projects": {}})
        cp = run(self.cfg)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("nothing to change", cp.stdout)
        self.assertEqual(self.read(), before)

    def test_file_mode_is_preserved_and_no_temp_file_is_left(self):
        self.write({"disabledMcpServers": ["artlist"]}, mode=0o600)
        run(self.cfg)
        self.assertEqual(stat.S_IMODE(self.cfg.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.tmp.glob(".enable-artlist.*")], [])

    def test_missing_argument_prints_usage(self):
        cp = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, timeout=30)
        self.assertEqual(cp.returncode, 2)
        self.assertIn("Usage", cp.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
