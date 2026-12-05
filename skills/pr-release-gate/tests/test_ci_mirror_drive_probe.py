"""A drive probe that gives no answer is unknown, never "not mounted" (UNI-3761).

On the Mac Mini under load `diskutil info` can outlast VOLUME_PROBE_S. volume_uuid() read
that silence as "nothing is mounted there", so with the Storage Unit out, one slow answer
about the mounted SSD raised "neither approved external drive is mounted" and failed
required CI jobs (skills-library pull requests 345, 350 and 362).

The rule these tests pin:
  - no answer is unknown: the kernel's mount table is asked before anything is called gone;
  - a mount point never says WHICH drive is there, so no drive path is handed out on it;
  - a drive that is really gone, or answered to be another disk, is still refused;
  - when neither instrument can say, the refusal says so and does not claim "not mounted".

The probe here is a real program that outlasts the limit, asked about `/`, a real mount.
"""
from __future__ import annotations

import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

MINI = "Phills-Mac-mini"
MOUNTED = Path("/")  # a real mount, listed by the kernel of every Mac
GONE = "neither approved external drive is mounted"


@unittest.skipUnless(sys.platform == "darwin", "needs the macOS mount table; only the Mini has this rule")
class SilentProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="drive-probe-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = self.tmp / "Mini Mini 2T Storage"  # a folder, not a mount
        self.folder.mkdir()
        self.missing = self.tmp / "Storage Unit"
        # `exec`: the limit must kill the sleeper itself, not a shell that leaves it behind.
        self.silent = self.script("silent", "exec sleep 60")
        self.patch("DISKUTIL", self.silent)
        self.patch("VOLUME_PROBE_S", 1)
        self.forget()
        self.addCleanup(self.forget)

    def script(self, name: str, body: str) -> str:
        path = self.tmp / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
        return str(path)

    def patch(self, name: str, value) -> None:
        patch = mock.patch.object(mirror, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def forget(self):
        mirror._answers.clear()
        mirror._uuids.clear()

    def drives(self, ssd: Path, unit: Path) -> None:
        self.patch("FAST_VOLUME", ssd)
        self.patch("STORAGE_UNIT", unit)
        # Both paths answer reads here; only the identity question goes unanswered.
        mirror._answers.update({str(ssd): True, str(unit): True})

    def root(self):
        return mirror.scratch_root({}, hostname=MINI)

    def refusal(self) -> str:
        with self.assertRaises(RuntimeError) as cm:
            self.root()
        message = str(cm.exception)
        self.assertIn("internal disk", message)
        return message

    def test_the_stub_really_outlasts_the_limit(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            subprocess.run([self.silent], capture_output=True, timeout=mirror.VOLUME_PROBE_S)

    def test_a_mounted_ssd_whose_probe_times_out_is_not_called_unmounted(self):
        self.drives(MOUNTED, self.missing)
        self.assertIsNone(self.root())

    def test_a_mounted_unit_whose_probe_times_out_is_not_called_unmounted(self):
        self.drives(self.folder, MOUNTED)
        self.assertIsNone(self.root())

    def test_a_mount_point_alone_never_hands_out_the_drive(self):
        self.drives(MOUNTED, self.missing)
        self.assertIsNone(mirror.fast_scratch_root())
        self.assertFalse(mirror.approved_drive(MOUNTED, mirror.FAST_VOLUME_UUID))

    def test_a_drive_that_is_really_gone_is_still_refused(self):
        self.drives(self.folder, self.missing)
        self.assertIn(GONE, self.refusal())

    def test_another_disk_that_answers_is_refused_although_it_is_mounted(self):
        reply = self.tmp / "reply.plist"
        reply.write_bytes(plistlib.dumps({"MountPoint": str(MOUNTED),
                                          "VolumeUUID": "00000000-0000-0000-0000-000000000000"}))
        self.patch("DISKUTIL", self.script("other", f"cat '{reply}'"))
        self.drives(MOUNTED, self.missing)
        self.assertIn(GONE, self.refusal())

    def test_with_no_mount_table_either_the_refusal_says_it_could_not_tell(self):
        self.patch("MOUNT", str(self.tmp / "no-such-program"))
        self.drives(MOUNTED, self.missing)
        message = self.refusal()
        self.assertIn("could not tell", message)
        self.assertNotIn(GONE, message)

    def test_a_reply_that_is_not_a_plist_is_no_answer_either(self):
        self.patch("DISKUTIL", self.script("garbled", "echo not-a-plist"))
        self.drives(MOUNTED, self.missing)
        self.assertIs(mirror.volume_uuid(MOUNTED), mirror.UNANSWERED)
        self.assertIsNone(self.root())

    def test_silence_is_remembered_no_longer_and_no_shorter_than_an_answer(self):
        # One slow diskutil must not be asked again for every call inside the window.
        calls = self.tmp / "calls"
        self.patch("DISKUTIL", self.script("counted", f"echo x >> '{calls}'\nexec sleep 60"))
        now = [1000.0]
        self.patch("_now", lambda: now[0])
        for _ in range(2):
            self.assertIs(mirror.volume_uuid(self.missing), mirror.UNANSWERED)
        self.assertEqual(calls.read_text().count("x"), 1)
        now[0] += mirror.IDENTITY_TTL_S
        mirror.volume_uuid(self.missing)
        self.assertEqual(calls.read_text().count("x"), 2)

    def test_one_drive_nothing_can_speak_for_does_not_refuse_while_the_other_is_listed(self):
        table = {self.folder: None, MOUNTED: True}
        self.patch("mount_table_lists", table.get)
        self.drives(self.folder, MOUNTED)
        self.assertIsNone(self.root())

    def test_the_real_mount_table_lists_the_real_mount_only(self):
        self.assertIs(mirror.mount_table_lists(MOUNTED), True)
        self.assertIs(mirror.mount_table_lists(self.folder), False)


@unittest.skipUnless(sys.platform != "win32", "mount points here are POSIX paths")
class MountTableTests(unittest.TestCase):
    TABLE = (b"/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)\n"
             b"/dev/disk7s1 on /Volumes/Mini Mini 2T Storage (apfs, local, journaled)\n"
             b"/dev/disk8s1 on /Volumes/Copy (old) (apfs, local)\n")

    def lists(self, volume: str, **run):
        reply = mock.Mock(**run) if run else mock.Mock(
            return_value=subprocess.CompletedProcess([], 0, self.TABLE, b""))
        with mock.patch.object(mirror.subprocess, "run", reply):
            return mirror.mount_table_lists(Path(volume))

    def test_only_the_exact_mount_point_is_listed(self):
        for volume in ("/", "/Volumes/Mini Mini 2T Storage", "/Volumes/Copy (old)"):
            with self.subTest(volume=volume):
                self.assertIs(self.lists(volume), True)
        for volume in ("/Volumes", "/Volumes/Mini Mini", "/Volumes/Mini Mini 2T Storage 1",
                       "/Volumes/Copy", "/Volumes/Storage Unit"):
            with self.subTest(volume=volume):
                self.assertIs(self.lists(volume), False)

    def test_a_table_that_cannot_be_read_is_unknown_not_empty(self):
        for name, run in (
                ("timed out", {"side_effect": subprocess.TimeoutExpired(["mount"], 1)}),
                ("no program", {"side_effect": FileNotFoundError("mount")}),
                ("failed", {"return_value": subprocess.CompletedProcess([], 1, self.TABLE, b"")}),
                ("printed nothing", {"return_value": subprocess.CompletedProcess([], 0, b"", b"")})):
            with self.subTest(name):
                self.assertIsNone(self.lists("/", **run))


if __name__ == "__main__":
    unittest.main()
