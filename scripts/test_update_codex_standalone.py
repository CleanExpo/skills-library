#!/usr/bin/env python3
"""Standalone Codex updater, on planted fake layouts (UNI-3934).

Every case builds its own install folder, bin link, fake GitHub release and fake codesign output
in a temporary directory. Nothing here reads the real install, ~/.local/bin or the network.
A "binary" in the fake layout is a small text file: VERSION, TEAM and SIG lines the fake runner reads.
"""
import fcntl
import hashlib
import importlib.util
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().with_name("update-codex-standalone.py")
spec = importlib.util.spec_from_file_location("updater", SCRIPT)
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)

TRIPLE = "aarch64-apple-darwin"
TEAM = "2DC432GLL2"


def package_json(version, target=TRIPLE):
    return ('{"layoutVersion": 1, "version": "%s", "target": "%s", "variant": "codex", "entrypoint": "bin/codex"}'
            % (version, target)).encode()


def fake_binary(version, team=TEAM, sig="ok"):
    return ("VERSION %s\nTEAM %s\nSIG %s\n" % (version, team, sig)).encode()


def make_archive(version, binary=None, extra=None, meta_version=None):
    """gzip tar of a release package. `extra` is a list of ready-made TarInfo/bytes pairs."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add(name, data, mode=0o644):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
        add("codex-package.json", package_json(meta_version or version))
        add("bin/codex", binary if binary is not None else fake_binary(version), 0o755)
        for info, data in extra or []:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


def link_info(name, target, kind=tarfile.SYMTYPE):
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, target
    return info


def file_info(name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


class FakeRunner:
    def __init__(self, latest=None, archive=None, digest="auto", tools_ok=True):
        self.archive = archive
        self.calls = []
        self.tools_ok = tools_ok
        if latest is not None:
            digest = "sha256:" + hashlib.sha256(archive or b"").hexdigest() if digest == "auto" else digest
            asset = {"name": "codex-package-%s.tar.gz" % TRIPLE}
            if digest is not None:
                asset["digest"] = digest
            self.release = {"tag_name": "rust-v%s" % latest if not latest.startswith("rust") else latest,
                            "draft": False, "prerelease": False, "assets": [asset]}

    def require_tools(self):
        if not self.tools_ok:
            raise updater.Refusal("gh is not installed or not on PATH")

    def latest_release(self):
        self.calls.append("latest")
        return self.release

    def download(self, tag, asset, dest_dir):
        self.calls.append("download")
        path = os.path.join(dest_dir, asset)
        with open(path, "wb") as fh:
            fh.write(self.archive)
        return path

    def _field(self, path, key):
        for line in Path(path).read_text().splitlines():
            if line.startswith(key + " "):
                return line.split(" ", 1)[1]
        return ""

    def codesign_verify(self, path):
        self.calls.append("verify")
        if self._field(path, "SIG") != "ok":
            raise updater.Refusal("signature check failed for %s" % path)

    def codesign_team(self, path):
        return self._field(path, "TEAM")

    def binary_version(self, path):
        return self._field(path, "VERSION")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(os.path.realpath(self.tmp.name))
        self.root = self.base / "standalone"
        self.bin_link = self.base / "bin" / "codex"
        self.make_release("0.177.0")
        self.make_release("0.177.3")
        self.point_current("0.177.3")
        self.bin_link.parent.mkdir()
        os.symlink(self.root / "current" / "bin" / "codex", self.bin_link)
        self.out, self.err = [], []

    def make_release(self, version, binary=None):
        rel = self.root / "releases" / ("%s-%s" % (version, TRIPLE))
        (rel / "bin").mkdir(parents=True)
        (rel / "codex-package.json").write_bytes(package_json(version))
        exe = rel / "bin" / "codex"
        exe.write_bytes(binary or fake_binary(version))
        exe.chmod(0o755)
        os.symlink("bin/codex", rel / "codex")
        return rel

    def point_current(self, version):
        cur = self.root / "current"
        if cur.is_symlink():
            cur.unlink()
        os.symlink(self.root / "releases" / ("%s-%s" % (version, TRIPLE)), cur)

    def run_main(self, runner, *flags, system="darwin", machine="arm64"):
        argv = list(flags) + ["--root", str(self.root), "--bin-link", str(self.bin_link)]
        code = updater.main(argv, runner=runner, system=system, machine=machine,
                            out=self.out.append, err=self.err.append)
        return code

    def snapshot(self):
        items = {}
        for dirpath, dirs, files in os.walk(self.root):
            for name in dirs + files:
                p = os.path.join(dirpath, name)
                items[p] = (os.readlink(p) if os.path.islink(p) else None, os.lstat(p).st_mtime_ns)
        return items

    def current_name(self):
        return os.path.basename(os.readlink(self.root / "current"))

    def releases(self):
        return sorted(os.listdir(self.root / "releases"))

    def refused_untouched(self, code):
        self.assertEqual(code, 1)
        self.assertEqual(self.current_name(), "0.177.3-" + TRIPLE)
        self.assertEqual(self.releases(), ["0.177.0-" + TRIPLE, "0.177.3-" + TRIPLE])


class CheckMode(Fixture):
    def test_newer_release_is_reported_and_nothing_is_written(self):
        archive = make_archive("0.178.0")
        runner = FakeRunner("0.178.0", archive)
        before = self.snapshot()
        self.assertEqual(self.run_main(runner, "--check"), 0)
        self.assertIn("0.178.0 is available", self.out[0])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(runner.calls, ["latest"])  # no download, no signature work

    def test_up_to_date(self):
        self.assertEqual(self.run_main(FakeRunner("0.177.3", make_archive("0.177.3")), "--check"), 0)
        self.assertIn("up to date", self.out[0])

    def test_unsupported_layout_is_a_skip_not_a_failure(self):
        # bootstrap treats exit 3 as "declined on purpose", so a skip never fails bootstrap.
        self.assertEqual(self.run_main(FakeRunner("0.178.0", b""), "--check", system="win32"), 3)
        self.assertIn("skipped", self.out[0])

    def test_real_cli_skips_cleanly_on_a_machine_without_the_layout(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "--check", "--root", str(self.base / "nope"),
                               "--bin-link", str(self.base / "nolink")], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("skipped", proc.stdout)


class UpdateMode(Fixture):
    def test_valid_package_switches_atomically_and_keeps_the_old_release(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0"))
        self.assertEqual(self.run_main(runner), 0, self.err)
        self.assertEqual(self.current_name(), "0.178.0-" + TRIPLE)
        self.assertEqual(self.releases(), ["0.177.0-" + TRIPLE, "0.177.3-" + TRIPLE, "0.178.0-" + TRIPLE])
        new = self.root / "releases" / ("0.178.0-" + TRIPLE)
        self.assertEqual(os.readlink(new / "codex"), "bin/codex")
        self.assertTrue(os.access(new / "bin" / "codex", os.X_OK))
        self.assertEqual(os.path.realpath(self.bin_link), str(new / "bin" / "codex"))
        self.assertIn("Previous release kept: 0.177.3-" + TRIPLE, self.out[0])

    def test_wrong_sha256_refuses_before_extraction(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0"), digest="sha256:" + "0" * 64)
        with mock.patch.object(updater.tarfile, "open", side_effect=AssertionError("extracted")):
            self.refused_untouched(self.run_main(runner))
        self.assertIn("sha256", self.err[0])

    def test_missing_digest_refuses(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0"), digest=None)
        self.refused_untouched(self.run_main(runner))
        self.assertIn("digest", self.err[0])

    def test_different_signing_team_refuses_before_switching(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0", binary=fake_binary("0.178.0", team="EVIL000000")))
        self.refused_untouched(self.run_main(runner))
        self.assertIn("signing team", self.err[0])

    def test_invalid_signature_refuses(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0", binary=fake_binary("0.178.0", sig="bad")))
        self.refused_untouched(self.run_main(runner))
        self.assertIn("signature", self.err[0])

    def test_missing_team_identifier_refuses(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0", binary=fake_binary("0.178.0", team="")))
        self.refused_untouched(self.run_main(runner))

    def test_wrong_reported_version_keeps_the_original_release(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0", binary=fake_binary("0.177.9")))
        self.refused_untouched(self.run_main(runner))
        self.assertIn("reports version", self.err[0])

    def test_package_metadata_for_another_version_refuses(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0", meta_version="0.177.1"))
        self.refused_untouched(self.run_main(runner))

    def test_prerelease_tag_is_not_installed(self):
        runner = FakeRunner("rust-v0.179.0-alpha.1", make_archive("0.179.0"))
        self.refused_untouched(self.run_main(runner))

    def test_older_or_equal_release_is_a_no_op(self):
        runner = FakeRunner("0.177.3", make_archive("0.177.3"))
        self.assertEqual(self.run_main(runner), 0)
        self.assertNotIn("download", runner.calls)

    def test_missing_tool_refuses_without_changes(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0"), tools_ok=False)
        self.refused_untouched(self.run_main(runner))
        self.assertEqual(runner.calls, [])

    def test_real_runner_refuses_when_gh_or_codesign_is_missing(self):
        with mock.patch.object(updater.shutil, "which", return_value=None):
            with self.assertRaises(updater.Refusal) as ctx:
                updater.Runner().require_tools()
        self.assertIn("not installed", ctx.exception.reason)

    def test_second_update_running_at_once_is_refused(self):
        runner = FakeRunner("0.178.0", make_archive("0.178.0"))
        fd = os.open(self.root / updater.LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.refused_untouched(self.run_main(runner))
        self.assertIn("another update", self.err[0])
        self.assertNotIn("download", runner.calls)


class UnsafeArchives(Fixture):
    def refuse_with(self, extra):
        outside = self.base / "outside-marker"
        runner = FakeRunner("0.178.0", make_archive("0.178.0", extra=extra))
        self.refused_untouched(self.run_main(runner))
        self.assertFalse(outside.exists())
        self.assertIn("unsafe", self.err[0])

    def test_absolute_path_member(self):
        self.refuse_with([file_info(str(self.base / "outside-marker"), b"x")])

    def test_parent_directory_member(self):
        self.refuse_with([file_info("../outside-marker", b"x")])

    def test_symlink_leaving_the_folder(self):
        self.refuse_with([(link_info("escape", "../../outside-marker"), None)])

    def test_absolute_symlink(self):
        self.refuse_with([(link_info("escape", str(self.base / "outside-marker")), None)])

    def test_hardlink_member(self):
        self.refuse_with([(link_info("hard", "bin/codex", tarfile.LNKTYPE), None)])

    def test_device_member(self):
        info = tarfile.TarInfo("dev")
        info.type = tarfile.CHRTYPE
        self.refuse_with([(info, None)])


class LayoutRefusals(Fixture):
    def refuse_layout(self, **kw):
        runner = FakeRunner("0.178.0", make_archive("0.178.0"))
        before = self.snapshot()
        code = self.run_main(runner, **kw)
        self.assertEqual(code, 1)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(runner.calls, [])
        return self.err[0]

    def test_windows(self):
        self.assertIn("unsupported platform", self.refuse_layout(system="win32", machine="AMD64"))

    def test_linux(self):
        self.assertIn("unsupported platform", self.refuse_layout(system="linux", machine="x86_64"))

    def test_homebrew_style_bin_link(self):
        self.bin_link.unlink()
        os.symlink("/opt/homebrew/Caskroom/codex/bin/codex", self.bin_link)
        self.assertIn("unexpected link", self.refuse_layout())

    def test_bin_link_is_a_plain_file(self):
        self.bin_link.unlink()
        self.bin_link.write_text("#!/bin/sh\n")
        self.assertIn("not a symlink", self.refuse_layout())

    def test_current_escaping_the_releases_folder(self):
        elsewhere = self.base / "elsewhere" / ("0.177.9-" + TRIPLE)
        (self.base / "elsewhere").mkdir()
        os.rename(self.make_release("0.177.9"), elsewhere)  # a valid release, but outside releases/
        (self.root / "current").unlink()
        os.symlink(elsewhere, self.root / "current")
        self.assertIn("outside", self.refuse_layout())

    def test_broken_current_link(self):
        (self.root / "current").unlink()
        os.symlink(self.root / "releases" / ("0.0.1-" + TRIPLE), self.root / "current")
        self.assertIn("broken", self.refuse_layout())

    def test_package_for_another_architecture(self):
        meta = self.root / "releases" / ("0.177.3-" + TRIPLE) / "codex-package.json"
        meta.write_bytes(package_json("0.177.3", target="x86_64-apple-darwin"))
        self.assertIn("supported codex package", self.refuse_layout())

    def test_release_folder_name_does_not_match_metadata(self):
        meta = self.root / "releases" / ("0.177.3-" + TRIPLE) / "codex-package.json"
        meta.write_bytes(package_json("0.177.4"))
        self.assertIn("does not match", self.refuse_layout())


class RollbackMode(Fixture):
    def update(self):
        self.assertEqual(self.run_main(FakeRunner("0.178.0", make_archive("0.178.0"))), 0, self.err)

    def offline_runner(self):
        runner = FakeRunner()
        runner.latest_release = mock.Mock(side_effect=AssertionError("network used"))
        runner.download = mock.Mock(side_effect=AssertionError("network used"))
        return runner

    def test_rollback_restores_the_recorded_release_offline(self):
        self.update()
        self.assertEqual(self.run_main(self.offline_runner(), "--rollback"), 0, self.err)
        self.assertEqual(self.current_name(), "0.177.3-" + TRIPLE)
        self.assertIn("0.178.0-" + TRIPLE, self.releases())  # the release rolled back from is kept

    def test_rollback_without_a_record_refuses(self):
        self.assertEqual(self.run_main(self.offline_runner(), "--rollback"), 1)
        self.assertIn("nothing to roll back", self.err[0])
        self.assertEqual(self.current_name(), "0.177.3-" + TRIPLE)

    def test_rollback_to_a_missing_release_refuses(self):
        self.update()
        os.rename(self.root / "releases" / ("0.177.3-" + TRIPLE), self.base / "moved-away")
        self.assertEqual(self.run_main(self.offline_runner(), "--rollback"), 1)
        self.assertEqual(self.current_name(), "0.178.0-" + TRIPLE)

    def test_rollback_to_a_release_that_no_longer_verifies_refuses(self):
        self.update()
        exe = self.root / "releases" / ("0.177.3-" + TRIPLE) / "bin" / "codex"
        exe.write_bytes(fake_binary("0.177.3", sig="bad"))
        self.assertEqual(self.run_main(self.offline_runner(), "--rollback"), 1)
        self.assertEqual(self.current_name(), "0.178.0-" + TRIPLE)

    def test_rollback_when_current_was_changed_by_someone_else_refuses(self):
        self.update()
        self.point_current("0.177.0")
        self.assertEqual(self.run_main(self.offline_runner(), "--rollback"), 1)
        self.assertEqual(self.current_name(), "0.177.0-" + TRIPLE)

    def test_a_tampered_record_naming_a_path_refuses(self):
        self.update()
        (self.root / updater.STATE_FILE).write_text('{"previous": "../../etc", "next": "0.178.0-%s"}' % TRIPLE)
        self.assertEqual(self.run_main(self.offline_runner(), "--rollback"), 1)
        self.assertEqual(self.current_name(), "0.178.0-" + TRIPLE)


if __name__ == "__main__":
    unittest.main()
