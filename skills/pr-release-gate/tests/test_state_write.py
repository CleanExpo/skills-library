"""state_write.py is the one owner of every write the PR shepherd makes to its state folder
(UNI-3575 design repair). The kind it removes, seen three times in review: a state write
that can fail is not checked, so a failure reads as success.

Fault method: os.write, os.fsync and os.replace are replaced by a function that raises
OSError(ENOSPC). macOS has no /dev/full, so a real full disk is not available. All paths
are in temp dirs.
"""
from __future__ import annotations

import errno
import io
import os
import re
import shutil
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import state_write  # noqa: E402

WRAPPER = ROOT / "scripts" / "pr_shepherd_all.sh"
REDIRECT = re.compile(r"(?<![<\w])\d*(>>?|&>)\s*(?!&)(\S+)")


def enospc(*a, **k):
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


class StateWriteTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="state-write-"))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.f = self.d / "FAILED.list"

    def run_cli(self, *argv, stdin=b""):
        err = io.StringIO()
        with redirect_stderr(err), mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(stdin))):
            rc = state_write.main(list(argv))
        return rc, err.getvalue()

    def test_replace_and_append_write_content(self):
        self.assertEqual(self.run_cli("replace", str(self.f), stdin=b"a\n")[0], 0)
        self.assertEqual(self.run_cli("append", str(self.f), "b")[0], 0)
        self.assertEqual(self.f.read_text(), "a\nb\n")
        self.assertEqual(list(self.d.glob(".*.tmp")), [])

    def _umask(self, value):
        old = os.umask(value)
        self.addCleanup(os.umask, old)

    def test_private_write_creates_a_0700_folder_and_a_0600_file_under_umask_022(self):
        self._umask(0o022)  # the mode an interactive shell gives
        target = self.d / "cfg" / "deep" / "phill.key"
        self.assertEqual(self.run_cli("private", str(target), stdin=b"SECRET-STAND-IN\n")[0], 0)
        self.assertEqual(target.read_bytes(), b"SECRET-STAND-IN\n")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o700)
        self.assertEqual(list(target.parent.glob(".*.tmp")), [])

    def test_private_write_over_an_exposed_file_ends_0600_with_the_new_bytes(self):
        """The kind seen twice in review (lockout handoff 840624ac, heygen fallback 92606e04): a
        redirection into an existing 0644 file keeps 0644. The owner must not."""
        self._umask(0o022)
        folder = self.d / "cfg"
        folder.mkdir(mode=0o755)
        target = folder / "phill.key"
        target.write_bytes(b"OLD-EXPOSED\n")
        os.chmod(target, 0o644)
        state_write.write_private(target, b"NEW-PRIVATE\n")
        self.assertEqual(target.read_bytes(), b"NEW-PRIVATE\n")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_private_write_replaces_a_symlink_at_the_target_and_never_writes_its_destination(self):
        elsewhere = self.d / "elsewhere.txt"
        elsewhere.write_bytes(b"UNTOUCHED\n")
        folder = self.d / "cfg"
        folder.mkdir()
        target = folder / "phill.key"
        target.symlink_to(elsewhere)
        state_write.write_private(target, b"NEW-PRIVATE\n")
        self.assertFalse(target.is_symlink())
        self.assertEqual(target.read_bytes(), b"NEW-PRIVATE\n")
        self.assertEqual(elsewhere.read_bytes(), b"UNTOUCHED\n")

    def test_private_write_failure_leaves_a_symlink_target_and_its_destination_untouched(self):
        """Codex review of ee4c64ba: the writer unlinked a symlink at the target before writing, so a
        write that then failed left neither link nor file. Nothing at the target may change until
        the new bytes are on disk."""
        elsewhere = self.d / "elsewhere.txt"
        elsewhere.write_bytes(b"UNTOUCHED\n")
        folder = self.d / "cfg"
        folder.mkdir()
        target = folder / "phill.key"
        target.symlink_to(elsewhere)
        with mock.patch.object(os, "fsync", enospc):
            with self.assertRaises(OSError):
                state_write.write_private(target, b"NEW-PRIVATE\n")
        self.assertTrue(target.is_symlink(), "the old link must survive a failed write")
        self.assertEqual(os.readlink(target), str(elsewhere))
        self.assertEqual(elsewhere.read_bytes(), b"UNTOUCHED\n")
        self.assertEqual(list(folder.glob(".*.tmp")), [])

    def test_private_write_failure_keeps_the_old_bytes_and_exits_nonzero(self):
        folder = self.d / "cfg"
        folder.mkdir()
        target = folder / "phill.key"
        target.write_bytes(b"old\n")
        with mock.patch.object(os, "fsync", enospc):
            rc, err = self.run_cli("private", str(target), stdin=b"new\n")
        self.assertNotEqual(rc, 0)
        self.assertEqual(target.read_bytes(), b"old\n")
        self.assertEqual(list(folder.glob(".*.tmp")), [])
        self.assertIn("errno", err)

    def test_each_failing_step_exits_nonzero_names_file_and_errno_and_keeps_old_bytes(self):
        self.f.write_text("old\n")
        for fn in ("write", "fsync", "replace"):
            with self.subTest(step=fn):
                with mock.patch.object(os, fn, enospc):
                    rc, err = self.run_cli("append", str(self.f), "new")
                self.assertNotEqual(rc, 0)
                self.assertEqual(len(err.strip().splitlines()), 1, err)
                self.assertIn(str(self.f), err)
                self.assertIn(str(errno.ENOSPC), err)
                self.assertEqual(self.f.read_text(), "old\n")
                self.assertEqual(list(self.d.glob(".*.tmp")), [])

    def test_read_only_file_is_refused_not_silently_replaced(self):
        self.f.write_text("keep\n")
        self.f.chmod(0o400)
        self.addCleanup(self.f.chmod, 0o600)
        rc, err = self.run_cli("append", str(self.f), "x")
        self.assertNotEqual(rc, 0)
        self.assertIn("FAILED.list", err)
        self.assertEqual(self.f.read_text(), "keep\n")

    def test_directory_in_the_way_is_refused(self):
        self.f.mkdir()
        rc, err = self.run_cli("replace", str(self.f), stdin=b"x")
        self.assertNotEqual(rc, 0)
        self.assertIn("FAILED.list", err)

    def test_probe_creates_dir_and_leaves_nothing(self):
        target = self.d / "sub" / "state"
        self.assertEqual(self.run_cli("probe", str(target))[0], 0)
        self.assertEqual(list(target.iterdir()), [])
        target.chmod(0o500)
        self.addCleanup(target.chmod, 0o700)
        rc, err = self.run_cli("probe", str(target))
        self.assertNotEqual(rc, 0)
        self.assertIn(str(target), err)

    def test_remove_is_checked_and_missing_file_is_fine(self):
        self.assertEqual(self.run_cli("remove", str(self.f))[0], 0)
        self.f.write_text("x")
        self.assertEqual(self.run_cli("remove", str(self.f))[0], 0)
        self.assertFalse(self.f.exists())
        self.f.mkdir()
        (self.f / "child").write_text("x")
        rc, err = self.run_cli("remove", str(self.f))
        self.assertNotEqual(rc, 0)
        self.assertIn("FAILED.list", err)


class WrapperStructureTest(unittest.TestCase):
    """Allow-list, not deny-list: a redirection in the wrapper may only go to /dev/null or a
    file descriptor. Any file target, state path or scratch report alike, is a write that
    nothing checks, which is the kind that came back four times (the last one the scratch
    report, review of 3596c5b7). The report is built in memory; the only file writes are
    state_write.py calls whose status is checked."""

    ALLOWED = ("/dev/null",)

    def code_lines(self):
        for n, line in enumerate(WRAPPER.read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            yield n, re.sub(r"\s#\s.*$", "", line)

    def stray(self, line):
        return [m.group(0) for m in REDIRECT.finditer(line) if m.group(2).rstrip(";") not in self.ALLOWED]

    def test_wrapper_has_no_unchecked_redirection_into_state(self):
        bad = [f"line {n}: {line.strip()}" for n, line in self.code_lines() if self.stray(line)]
        self.assertEqual(bad, [])

    def test_wrapper_has_no_unconditional_true_and_no_state_cp_or_touch(self):
        for n, line in self.code_lines():
            self.assertNotRegex(line, r"^\s*true\b", f"line {n}")
            self.assertNotRegex(line, r"\b(cp|mv|touch|tee|dd)\s", f"line {n}")

    def test_wrapper_routes_state_writes_through_the_helper(self):
        text = WRAPPER.read_text()
        for verb in ("probe", "replace", "append", "remove"):
            self.assertRegex(text, rf"SW {verb}\b")

    def test_structural_guard_catches_planted_raw_writes(self):
        # The guard must be seen to fail: plant the exact line the review found, and a
        # truncating write, and stderr lines that must stay allowed.
        self.assertTrue(self.stray('[ "$rc" -ne 0 ] && echo "$repo" >> "$FAILED_FILE"'))
        self.assertTrue(self.stray(': > "$FAILED_FILE"'))
        self.assertTrue(self.stray('echo x > "$STATE/latest.txt"'))
        self.assertFalse(self.stray('echo x >&2'))
        self.assertFalse(self.stray('rm -f "$P" 2>/dev/null'))
        self.assertTrue(self.stray('"$PY" a >> "$REPORT_TMP" 2>&1'))
        self.assertTrue(self.stray("say() { printf '%s\\n' \"$*\" >> \"$REPORT_TMP\"; }"))

    def test_wrapper_keeps_no_scratch_file(self):
        for n, line in self.code_lines():
            self.assertNotRegex(line, r"\bmktemp\b|REPORT_TMP", f"line {n}")


if __name__ == "__main__":
    unittest.main()
