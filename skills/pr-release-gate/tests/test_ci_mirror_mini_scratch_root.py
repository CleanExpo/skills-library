"""The Mini's scratch rule must not hang on one external drive (UNI-3629, 28/11/2026).

At 20:32Z on 28/11/2026 the Mac Mini stopped seeing /Volumes/Storage Unit. The Mini's
other approved drive, the SSD, was still mounted, but GitHub's runner account cannot
create anything on it, so scratch_root() fell through to the Storage Unit branch and
raised "this is the Mac mini but /Volumes/Storage Unit is not mounted". Every suite that
starts the mirror failed, about thirteen minutes into the required `checks` job, on every
pull request, for a reason no pull request caused.

The rule these tests pin (skills/mac-mini-external-storage/SKILL.md):
  - an approved drive is known by its volume UUID, never by its name alone;
  - while either approved drive is mounted the mirror keeps working;
  - with neither mounted it refuses, and the refusal names both drives.

A fake `diskutil` stands in for the operating system, so nothing here touches a real
volume and the same answers come back on the Mini, the MacBook and Linux.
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

SSD_UUID = "76BBC342-8EFB-4758-A917-2884994A95AB"  # the skill's table, hot tier
MINI = "Phills-Mac-mini"
REAL_RUN = subprocess.run
REAL_MKDTEMP = tempfile.mkdtemp


class FakeDiskutil:
    """Answers `diskutil info -plist <path>` from a table of mounted volumes; every other
    command goes to the real subprocess.run."""

    def __init__(self):
        self.mounted: dict[str, str] = {}
        self.asked: list[str] = []
        self.error: BaseException | None = None

    def __call__(self, cmd, *args, **kwargs):
        if list(cmd[:3]) != ["diskutil", "info", "-plist"]:
            return REAL_RUN(cmd, *args, **kwargs)
        path = cmd[3]
        self.asked.append(path)
        if self.error is not None:
            raise self.error
        if path not in self.mounted:
            return subprocess.CompletedProcess(cmd, 1, plistlib.dumps(
                {"Error": True, "ErrorMessage": f"Could not find disk: {path}"}), b"")
        return subprocess.CompletedProcess(cmd, 0, plistlib.dumps(
            {"MountPoint": path, "VolumeUUID": self.mounted[path], "VolumeName": Path(path).name}), b"")


class MiniCase(unittest.TestCase):
    """A Mini whose Storage Unit is absent. Each test says what the SSD is doing."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mini-scratch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ssd = self.tmp / "Mini Mini 2T Storage"
        self.unit = self.tmp / "Storage Unit"  # never created: the 28/11 state
        self.diskutil = FakeDiskutil()
        self.closed: tuple[str, ...] = ()
        self.mount_points: set[str] = set()
        mirror._answers.clear()
        getattr(mirror, "_uuids", {}).clear()  # the cache the fix adds; absent before it
        for target, name, value in (
                (mirror, "FAST_VOLUME", self.ssd),
                (mirror, "STORAGE_UNIT", self.unit),
                (mirror.subprocess, "run", self.diskutil),
                (mirror.os.path, "ismount", lambda p: str(p) in self.mount_points),
                (mirror.tempfile, "mkdtemp", self._mkdtemp)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(mirror._answers.clear)

    def _mkdtemp(self, *args, **kwargs):
        if self.closed and str(kwargs.get("dir", "")).startswith(self.closed):
            raise PermissionError(1, "Operation not permitted")
        return REAL_MKDTEMP(*args, **kwargs)

    def mount_ssd(self, uuid: str = SSD_UUID) -> None:
        self.ssd.mkdir()
        self.mount_points.add(str(self.ssd))
        self.diskutil.mounted[str(self.ssd)] = uuid

    def root(self):
        return mirror.scratch_root({}, hostname=MINI)


class UnitAbsentSsdMountedTests(MiniCase):
    def test_a_writable_ssd_takes_the_scratch(self):
        self.mount_ssd()
        self.assertEqual(self.root(), str(self.ssd / "hot" / "ci-mirror-tmp"))

    def test_the_runner_account_keeps_working_when_the_ssd_is_closed_to_it(self):
        # The 28/11/2026 fault, exactly: GitHub's runner account on the Mini sees the SSD
        # but gets EPERM creating in it, and the Storage Unit is gone.
        self.mount_ssd()
        self.closed = (str(self.ssd),)
        self.assertIsNone(self.root())
        self.assertEqual(self.diskutil.asked, [str(self.ssd)])

    def test_a_job_can_still_make_its_scratch_dir(self):
        self.mount_ssd()
        self.closed = (str(self.ssd),)
        self.addCleanup(mirror.discard_scratch)
        with mock.patch.object(mirror, "is_mac_mini", return_value=True):
            path = mirror.scratch_dir("ci-mirror-runner-temp-")
        self.assertTrue(Path(path).is_dir())
        self.assertFalse(path.startswith(str(self.ssd)))

    def test_a_stalled_ssd_is_still_a_mounted_approved_drive(self):
        # 29/11/2026: reads inside the Mini's SSD returned EINTR and then stalled while
        # `diskutil info` kept answering. Hung is handled like closed, as for the unit.
        self.mount_ssd()
        mirror._answers[str(self.ssd)] = False
        self.assertIsNone(self.root())

    def test_the_sweep_does_not_trip_over_the_missing_unit(self):
        self.mount_ssd()
        self.closed = (str(self.ssd),)
        with mock.patch.object(mirror, "is_mac_mini", return_value=True):
            roots = mirror.sweep_roots()
        self.assertIn(tempfile.gettempdir(), roots)


class NeitherDriveTests(MiniCase):
    def assert_refuses(self):
        with self.assertRaises(RuntimeError) as cm:
            self.root()
        message = str(cm.exception)
        for needed in (str(self.ssd), str(self.unit), "internal disk"):
            self.assertIn(needed, message)
        return message

    def test_it_refuses_and_names_both_drives(self):
        self.assert_refuses()

    def test_a_folder_with_the_ssd_name_is_not_the_ssd(self):
        # A ghost folder left at the mount path on the internal disk when the drive is out.
        self.ssd.mkdir()
        self.closed = (str(self.ssd),)
        self.assert_refuses()

    def test_another_volume_with_the_ssd_name_is_not_approved(self):
        # Identity is the volume UUID. A different disk given the same name does not
        # make the Mini "have its drive".
        self.mount_ssd(uuid="00000000-0000-0000-0000-000000000000")
        self.closed = (str(self.ssd),)
        self.assert_refuses()

    def test_no_answer_from_diskutil_is_not_an_approval(self):
        self.mount_ssd()
        self.closed = (str(self.ssd),)
        for error in (subprocess.TimeoutExpired(["diskutil"], 5), FileNotFoundError("diskutil")):
            with self.subTest(error=type(error).__name__):
                getattr(mirror, "_uuids", {}).clear()
                self.diskutil.error = error
                self.assert_refuses()

    def test_a_mount_point_that_is_not_the_path_asked_about_is_not_approved(self):
        # diskutil describes the volume that CONTAINS a path. A folder on the internal
        # disk must not borrow the identity of the disk it sits on.
        self.ssd.mkdir()
        self.closed = (str(self.ssd),)

        def contains(cmd, *args, **kwargs):
            if list(cmd[:3]) != ["diskutil", "info", "-plist"]:
                return REAL_RUN(cmd, *args, **kwargs)
            return subprocess.CompletedProcess(cmd, 0, plistlib.dumps(
                {"MountPoint": "/", "VolumeUUID": SSD_UUID}), b"")

        with mock.patch.object(mirror.subprocess, "run", contains):
            self.assert_refuses()


class UnchangedRuleTests(MiniCase):
    def test_the_storage_unit_is_still_used_when_only_it_is_mounted(self):
        (self.unit / ".migration").mkdir(parents=True)
        (self.unit / ".migration" / "VOLUME-UUID").write_text(mirror.MINI_VOLUME_UUID)
        self.assertEqual(self.root(), str(self.unit / "ccw-agent" / "tmp"))
        self.assertEqual(self.diskutil.asked, [])

    def test_another_machine_is_never_asked_about_the_minis_drives(self):
        self.assertIsNone(mirror.scratch_root({}, hostname="Phills-MacBook-Pro"))
        self.assertEqual(self.diskutil.asked, [])

    def test_the_drive_is_identified_once_per_process(self):
        self.mount_ssd()
        self.closed = (str(self.ssd),)
        self.assertIsNone(self.root())
        self.assertIsNone(self.root())
        self.assertEqual(self.diskutil.asked, [str(self.ssd)])


if __name__ == "__main__":
    unittest.main()
