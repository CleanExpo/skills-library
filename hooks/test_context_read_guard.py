"""The Read guard: every size and type rule, on both sides of its limit.

Runs the hook as a process, with HOME and the block log in a temporary folder.
Run: python hooks/test_context_read_guard.py
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HOOK = Path(__file__).resolve().parent / "context_read_guard.py"
SMALL, LARGE = 128 * 1024, 1024 * 1024


class ReadGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="read-guard-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.log = self.tmp / "blocks.jsonl"

    def file(self, name, size):
        p = self.tmp / name
        p.write_bytes(b"x" * size)
        return str(p)

    def run_raw(self, data, hook=HOOK, cwd=None):
        env = {**os.environ, "HOME": str(self.tmp), "USERPROFILE": str(self.tmp),
               "CONTROL_BLOCK_LOG": str(self.log), "READ_GUARD_DIR": str(self.tmp)}
        r = subprocess.run([sys.executable, str(hook)], input=data, env=env, capture_output=True,
                           cwd=cwd or str(self.tmp), timeout=60)
        err = r.stderr.decode("utf-8", "replace")
        # A refusal always says why; an allowed call says nothing, so a crash cannot look like either.
        self.assertEqual(err.startswith("[context guard] "), r.returncode == 2, err)
        if r.returncode != 2:
            self.assertEqual((r.returncode, err), (0, ""))
        return r.returncode, err

    def read(self, path, tool="Read", key="file_path", cwd=None, **inp):
        event = {"tool_name": tool, "tool_input": {key: path, **inp}}
        if cwd:
            event["cwd"] = str(cwd)
        return self.run_raw(json.dumps(event, ensure_ascii=False).encode("utf-8"))

    def refused(self, says, *a, **k):
        code, err = self.read(*a, **k)
        self.assertEqual(code, 2)
        self.assertIn(says, err)

    def allowed(self, *a, **k):
        self.assertEqual(self.read(*a, **k)[0], 0)

    def test_text_at_128_kib_is_allowed_and_one_byte_more_needs_a_limit(self):
        self.allowed(self.file("a.md", SMALL))
        self.refused("limit=120", self.file("b.md", SMALL + 1))

    def test_the_limit_must_be_1_to_120(self):
        p = self.file("a.md", SMALL + 1)
        for limit in (1, 120, "120"):
            with self.subTest(allowed=limit):
                self.allowed(p, limit=limit)
        for limit in (0, -1, 121, 2000, None, "many", [], {}, float("inf")):
            with self.subTest(refused=limit):
                self.refused("limit=120", p, limit=limit)

    def test_text_over_1_mib_is_refused_even_with_a_limit(self):
        self.allowed(self.file("a.md", LARGE), limit=10)
        self.refused(">1 MiB", self.file("b.md", LARGE + 1), limit=10)

    def test_data_files_over_128_kib_are_refused_even_with_a_limit(self):
        for ext in ("jsonl", "ndjson", "log", "csv", "JSONL"):
            with self.subTest(ext=ext):
                self.allowed(self.file("a." + ext, SMALL))
                self.refused("log/data", self.file("b." + ext, SMALL + 1), limit=10)

    def test_images_and_pdf_are_never_refused(self):
        # A made-up .pdf in a temporary folder could not be deleted again on one Windows machine,
        # so most of the list is compared, not written to disk.
        spec = importlib.util.spec_from_file_location("guard", HOOK)
        guard = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "path", list(sys.path)):
            spec.loader.exec_module(guard)
        self.assertEqual(guard.NOT_TEXT, {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".heic",
                                          ".svg", ".ico", ".bmp"})
        for ext in ("bmp", "BMP", "ico"):
            with self.subTest(ext=ext):
                self.allowed(self.file("a." + ext, LARGE + 1))

    def test_the_other_input_key_and_an_absent_tool_name_are_checked_too(self):
        p = self.file("a.md", LARGE + 1)
        self.refused(">1 MiB", p, key="path")
        code, _ = self.run_raw(json.dumps({"tool_input": {"file_path": p}}).encode())
        self.assertEqual(code, 2)

    def test_relative_home_variable_and_non_ascii_names_find_the_file(self):
        self.file("a.md", LARGE + 1)
        self.file("café — 日.md", LARGE + 1)
        (self.tmp / "other").mkdir()
        self.refused(">1 MiB", "a.md")
        self.refused(">1 MiB", "../a.md", cwd=self.tmp / "other")
        self.refused(">1 MiB", "~/a.md")
        self.refused(">1 MiB", "$READ_GUARD_DIR/a.md")
        self.refused(">1 MiB", str(self.tmp / "café — 日.md"))

    def test_another_tool_a_folder_and_a_missing_file_are_allowed(self):
        p = self.file("a.md", LARGE + 1)
        self.allowed(p, tool="Edit")
        self.allowed(str(self.tmp))
        self.allowed(str(self.tmp / "no-such.md"))

    def test_input_it_cannot_use_is_allowed(self):
        for data in (b"", b"not json", b"\xff\xfe\xff", b"[]", b"null", b'"x"', b"{}",
                     b'{"tool_name":"Read","tool_input":[1]}',
                     b'{"tool_name":"Read","tool_input":"x"}',
                     b'{"tool_name":"Read","tool_input":{"file_path":7}}',
                     b'{"tool_name":"Read","tool_input":{"file_path":"rel.md"},"cwd":7}'):
            with self.subTest(data=data):
                self.assertEqual(self.run_raw(data)[0], 0)

    def test_it_decides_the_same_without_the_block_log_beside_it(self):
        alone = self.tmp / "alone"
        alone.mkdir()
        hook = alone / HOOK.name
        shutil.copyfile(str(HOOK), str(hook))
        p = self.file("a.md", LARGE + 1)
        data = json.dumps({"tool_name": "Read", "tool_input": {"file_path": p}}).encode()
        self.assertEqual(self.run_raw(data, hook)[0], 2)
        self.assertFalse(self.log.exists(), "the copy had no block log to write to")
        self.assertEqual(self.run_raw(data)[0], 2)
        self.assertTrue(self.log.exists(), "the real hook writes the shared block log")


if __name__ == "__main__":
    unittest.main()
