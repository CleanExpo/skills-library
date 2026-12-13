#!/usr/bin/env python3
"""Standalone Codex updater, on planted fake layouts and a fake install.sh (UNI-3934).

The updater no longer installs anything itself: it fetches Codex's own install.sh at the release tag
and runs it. Every case builds its own install folder and bin link in a temporary directory and uses a
fake Runner (gh, install.sh, `codex --version`). Nothing here reads the real install, ~/.local/bin,
~/.codex or the network. A "binary" in the fake layout is a text file with a VERSION line.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().with_name("update-codex-standalone.py")
spec = importlib.util.spec_from_file_location("updater", SCRIPT)
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)

TRIPLE = "aarch64-apple-darwin"
INSTALL_SH = "#!/bin/sh\n# pretend upstream installer\n"


def package_json(version, target=TRIPLE):
    return ('{"layoutVersion": 1, "version": "%s", "target": "%s", "variant": "codex", "entrypoint": "bin/codex"}'
            % (version, target)).encode()


class FakeRunner:
    """gh and the installer, in memory. `installer` is called as installer(version) to mutate the layout."""

    def __init__(self, fixture, latest=None, installer=None, rc=0, output="", gh_ok=True, fetch_error=None):
        self.fixture, self.latest, self.installer = fixture, latest, installer
        self.rc, self.output, self.gh_ok, self.fetch_error = rc, output, gh_ok, fetch_error
        self.calls, self.fetched_tags, self.runs = [], [], []

    def require_tools(self):
        if not self.gh_ok:
            raise updater.Refusal("gh is not installed or not on PATH")

    def latest_release(self):
        self.calls.append("latest")
        return self.latest

    def fetch_installer(self, tag):
        self.calls.append("fetch")
        self.fetched_tags.append(tag)
        if self.fetch_error:
            raise updater.Refusal(self.fetch_error)
        return INSTALL_SH

    def run_installer(self, script_path, version, env):
        self.calls.append("run")
        self.runs.append({"argv": ["sh", str(script_path), "--release", version], "env": dict(env),
                          "script": Path(script_path).read_text()})
        if self.installer:
            self.installer(version)
        return self.rc, self.output

    def binary_version(self, path):
        for line in Path(path).read_text().splitlines():
            if line.startswith("VERSION "):
                return line.split(" ", 1)[1]
        return ""


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(os.path.realpath(self.tmp.name))
        self.home = self.base / "codexhome"
        self.root = self.home / "packages" / "standalone"
        self.bin_link = self.base / "bin" / "codex"
        self.make_release("0.177.0")
        self.make_release("0.177.3")
        self.point_current("0.177.3")
        self.bin_link.parent.mkdir()
        os.symlink(self.root / "current" / "bin" / "codex", self.bin_link)
        self.out, self.err = [], []

    def make_release(self, version, target=TRIPLE):
        rel = self.root / "releases" / ("%s-%s" % (version, target))
        (rel / "bin").mkdir(parents=True)
        (rel / "codex-package.json").write_bytes(package_json(version, target))
        exe = rel / "bin" / "codex"
        exe.write_text("VERSION %s\n" % version)
        exe.chmod(0o755)
        os.symlink("bin/codex", rel / "codex")
        return rel

    def point_current(self, version):
        cur = self.root / "current"
        if cur.is_symlink():
            cur.unlink()
        os.symlink(self.root / "releases" / ("%s-%s" % (version, TRIPLE)), cur)

    def good_installer(self, version):
        """What the real install.sh does on success: new release folder, `current` repointed."""
        self.make_release(version)
        self.point_current(version)

    def run_main(self, runner, *flags, system="darwin", machine="arm64", home=True):
        argv = list(flags) + ["--root", str(self.root), "--bin-link", str(self.bin_link)]
        if home:
            argv += ["--codex-home", str(self.home)]
        return updater.main(argv, runner=runner, system=system, machine=machine,
                            out=self.out.append, err=self.err.append)

    def runner(self, latest="0.178.0", **kw):
        rel = {"tag_name": "rust-v%s" % latest, "draft": False, "prerelease": False} if latest else None
        kw.setdefault("installer", self.good_installer)
        return FakeRunner(self, latest=rel, **kw)

    def snapshot(self):
        items = {}
        for dirpath, dirs, files in os.walk(self.root):
            for name in dirs + files:
                p = os.path.join(dirpath, name)
                items[p] = (os.readlink(p) if os.path.islink(p) else None, os.lstat(p).st_mtime_ns)
        return items

    def current_name(self):
        return os.path.basename(os.readlink(self.root / "current"))


class CheckMode(Fixture):
    def test_newer_release_is_reported_and_nothing_is_written(self):
        runner, before = self.runner(), self.snapshot()
        self.assertEqual(self.run_main(runner, "--check"), 0)
        self.assertIn("0.178.0 is available", self.out[0])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(runner.calls, ["latest"])  # no installer fetched, none run

    def test_up_to_date(self):
        self.assertEqual(self.run_main(self.runner("0.177.3"), "--check"), 0)
        self.assertIn("up to date", self.out[0])

    def test_unsupported_platform_is_a_skip_not_a_failure(self):
        # bootstrap treats exit 3 as "declined on purpose", so a skip never fails bootstrap.
        runner = self.runner()
        self.assertEqual(self.run_main(runner, "--check", system="win32", machine="AMD64"), 3)
        self.assertIn("skipped", self.out[0])
        self.assertEqual(runner.calls, [])

    def test_real_cli_skips_cleanly_on_a_machine_without_the_layout(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "--check", "--root", str(self.base / "nope"),
                               "--bin-link", str(self.base / "nolink")], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("skipped", proc.stdout)

    def test_cli_runs_and_skips_when_fcntl_does_not_exist(self):
        # Native Windows Python has no fcntl. The module must import and --check must exit 3 there.
        code = ("import sys, runpy; sys.modules['fcntl'] = None; "
                "sys.argv = [%r, '--check', '--root', %r, '--bin-link', %r]; "
                "runpy.run_path(%r, run_name='__main__')" % (str(SCRIPT), str(self.base / "nope"),
                                                             str(self.base / "nolink"), str(SCRIPT)))
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_odd_github_replies_are_a_skip_never_a_traceback(self):
        for reply in (None, [], {}, "text", {"tag_name": None}, {"tag_name": "rust-v1.2"}, {"draft": True}):
            self.out.clear()
            runner = FakeRunner(self, latest=reply)
            self.assertEqual(self.run_main(runner, "--check"), 3, reply)
            self.assertIn("skipped", self.out[0])

    def test_odd_github_reply_refuses_an_update(self):
        for reply in (None, []):
            self.assertEqual(self.run_main(FakeRunner(self, latest=reply), home=True), 1)
        self.assertEqual(self.current_name(), "0.177.3-" + TRIPLE)

    def test_missing_gh_is_a_skip_in_check(self):
        self.assertEqual(self.run_main(self.runner(gh_ok=False), "--check"), 3)


class UpdateMode(Fixture):
    def test_runs_the_installer_from_the_release_tag_with_exact_arguments_and_environment(self):
        runner = self.runner()
        with mock.patch.dict(os.environ, {"CODEX_RELEASE": "9.9.9", "CODEX_INSTALL_DEFER_SELECTION": "1"}):
            self.assertEqual(self.run_main(runner), 0, self.err)
        self.assertEqual(runner.fetched_tags, ["rust-v0.178.0"])
        run = runner.runs[0]
        self.assertEqual(run["argv"][0:1] + run["argv"][2:], ["sh", "--release", "0.178.0"])
        self.assertEqual(run["script"], INSTALL_SH)  # the file that is run holds what was fetched
        env = run["env"]
        self.assertEqual(env["CODEX_NON_INTERACTIVE"], "1")
        self.assertEqual(env["CODEX_INSTALLER_USE_RELEASES_OPENAI_COM"], "0")
        self.assertEqual(env["CODEX_HOME"], str(self.home))
        self.assertEqual(env["CODEX_INSTALL_DIR"], str(self.bin_link.parent))
        self.assertNotIn("CODEX_RELEASE", env)  # --release is the only source of the version
        self.assertNotIn("CODEX_INSTALL_DEFER_SELECTION", env)
        self.assertEqual(self.current_name(), "0.178.0-" + TRIPLE)
        self.assertIn("updated codex 0.177.3 -> 0.178.0", self.out[0])

    def test_the_script_file_is_not_left_inside_the_install(self):
        before = sorted(os.listdir(self.root))
        self.run_main(self.runner())
        self.assertEqual(sorted(os.listdir(self.root)), before)  # no private lock, state or staging files

    def test_installer_failure_is_reported_with_its_message(self):
        runner = self.runner(installer=None, rc=2, output="checksum mismatch for archive")
        self.assertEqual(self.run_main(runner), 1)
        self.assertIn("exit 2", self.err[0])
        self.assertIn("checksum mismatch for archive", self.err[0])
        self.assertEqual(self.current_name(), "0.177.3-" + TRIPLE)

    def test_installer_that_exits_zero_but_did_not_switch_is_a_failure(self):
        self.assertEqual(self.run_main(self.runner(installer=None)), 1)
        self.assertIn("did not switch", self.err[0])

    def test_installer_that_switches_to_a_binary_with_the_wrong_version_is_a_failure(self):
        def wrong(version):
            self.good_installer(version)
            (self.root / "releases" / ("%s-%s" % (version, TRIPLE)) / "bin" / "codex").write_text("VERSION 0.177.9\n")
        self.assertEqual(self.run_main(self.runner(installer=wrong)), 1)
        self.assertIn("reports version", self.err[0])

    def test_failed_installer_fetch_never_runs_anything(self):
        runner = self.runner(fetch_error="could not fetch install.sh at rust-v0.178.0")
        self.assertEqual(self.run_main(runner), 1)
        self.assertEqual(runner.runs, [])
        self.assertIn("could not fetch", self.err[0])

    def test_prerelease_tag_is_not_installed(self):
        runner = FakeRunner(self, latest={"tag_name": "rust-v0.179.0-alpha.1", "prerelease": False})
        self.assertEqual(self.run_main(runner), 1)
        self.assertEqual(runner.calls, ["latest"])

    def test_equal_release_is_a_no_op(self):
        runner = self.runner("0.177.3")
        self.assertEqual(self.run_main(runner), 0)
        self.assertEqual(runner.calls, ["latest"])

    def test_older_release_is_a_no_op(self):
        runner = self.runner("0.177.1")
        self.assertEqual(self.run_main(runner), 0)
        self.assertEqual(runner.calls, ["latest"])
        self.assertEqual(self.current_name(), "0.177.3-" + TRIPLE)

    def test_missing_gh_refuses_without_changes(self):
        runner = self.runner(gh_ok=False)
        self.assertEqual(self.run_main(runner), 1)
        self.assertEqual(runner.calls, [])

    def test_codex_home_is_taken_from_the_layout_when_not_given(self):
        runner = self.runner()
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "nohome")}, clear=False):
            os.environ.pop("CODEX_HOME", None)
            self.assertEqual(self.run_main(runner, home=False), 0, self.err)
        self.assertEqual(runner.runs[0]["env"]["CODEX_HOME"], str(self.home))

    def test_codex_home_that_does_not_lead_to_the_root_is_refused(self):
        runner = self.runner()
        argv = ["--root", str(self.root), "--bin-link", str(self.bin_link), "--codex-home", str(self.base / "other")]
        code = updater.main(argv, runner=runner, system="darwin", machine="arm64", out=self.out.append, err=self.err.append)
        self.assertEqual(code, 1)
        self.assertEqual(runner.runs, [])

    def test_root_not_named_packages_standalone_is_refused(self):
        odd = self.base / "odd"
        os.rename(self.root, odd)
        self.bin_link.unlink()
        os.symlink(odd / "current" / "bin" / "codex", self.bin_link)
        runner = self.runner()
        code = updater.main(["--root", str(odd), "--bin-link", str(self.bin_link)], runner=runner, system="darwin",
                            machine="arm64", out=self.out.append, err=self.err.append)
        self.assertEqual(code, 1)
        self.assertEqual(runner.runs, [])


class InstalledVersionIsWhatTheBinaryReports(Fixture):
    def test_manifest_and_executable_disagreeing_is_reported_and_not_up_to_date(self):
        (self.root / "releases" / ("0.177.3-" + TRIPLE) / "bin" / "codex").write_text("VERSION 0.177.0\n")
        runner = self.runner("0.177.3")
        self.assertEqual(self.run_main(runner, "--check"), 0)
        self.assertIn("0.177.0", self.out[0])
        self.assertIn("disagree", self.out[0])
        self.assertIn("0.177.3 is available", self.out[0])

    def test_update_proceeds_when_the_executable_is_older_than_its_manifest(self):
        (self.root / "releases" / ("0.177.3-" + TRIPLE) / "bin" / "codex").write_text("VERSION 0.177.0\n")
        runner = self.runner("0.177.3", installer=lambda v: (self.make_release("0.177.4"), self.point_current("0.177.4")))
        # the installer runs for the latest even though the manifest already says 0.177.3
        self.assertEqual(runner.latest["tag_name"], "rust-v0.177.3")
        code = self.run_main(runner)
        self.assertEqual(runner.runs[0]["argv"][2:], ["--release", "0.177.3"])
        self.assertEqual(code, 1)  # the fake installer put 0.177.4 there, so the post-check refuses

    def test_executable_that_reports_nothing_is_not_up_to_date(self):
        (self.root / "releases" / ("0.177.3-" + TRIPLE) / "bin" / "codex").write_text("garbage\n")
        self.assertEqual(self.run_main(self.runner("0.177.3"), "--check"), 0)
        self.assertIn("available", self.out[0])


class InstallerEnvironmentIsAnAllowList(Fixture):
    def test_no_inherited_codex_variable_reaches_the_installer(self):
        parent = {"CODEX_INSTALL_IF_LATEST": "1", "CODEX_UPDATE_FROM_RELEASE": "0.177.3",
                  "CODEX_ANYTHING": "x", "PATH": os.environ.get("PATH", "")}
        runner = self.runner()
        with mock.patch.dict(os.environ, parent):
            self.assertEqual(self.run_main(runner), 0, self.err)
        codex = {k for k in runner.runs[0]["env"] if k.startswith("CODEX_")}
        self.assertEqual(codex, {"CODEX_NON_INTERACTIVE", "CODEX_INSTALLER_USE_RELEASES_OPENAI_COM",
                                 "CODEX_HOME", "CODEX_INSTALL_DIR"})
        self.assertEqual(runner.runs[0]["env"]["PATH"], parent["PATH"])


class VersionsAreBounded(Fixture):
    HUGE = "9" * 5000

    def test_oversized_tag_is_a_skip_in_check_and_a_refusal_in_update(self):
        reply = {"tag_name": "rust-v%s.0.0" % self.HUGE}
        self.assertEqual(self.run_main(FakeRunner(self, latest=reply), "--check"), 3)
        self.assertEqual(self.run_main(FakeRunner(self, latest=reply)), 1)

    def test_oversized_rollback_argument_is_a_refusal(self):
        runner = FakeRunner(self)
        self.assertEqual(self.run_main(runner, "--rollback", "%s.0.0" % self.HUGE), 1)
        self.assertEqual(runner.calls, [])

    def test_seven_digit_part_is_refused_everywhere_a_version_is_read(self):
        self.assertEqual(self.run_main(FakeRunner(self, latest={"tag_name": "rust-v1234567.0.0"}), "--check"), 3)
        self.assertEqual(self.run_main(FakeRunner(self), "--rollback", "1234567.0.0"), 1)

    def test_oversized_manifest_version_is_a_skip(self):
        (self.root / "releases" / ("0.177.3-" + TRIPLE) / "codex-package.json").write_bytes(
            package_json("%s.0.0" % self.HUGE))
        self.assertEqual(self.run_main(self.runner(), "--check"), 3)

    def test_oversized_version_output_is_not_a_version(self):
        reply = subprocess.CompletedProcess([], 0, "codex-cli %s.0.0\n" % self.HUGE, "")
        with mock.patch.object(updater.subprocess, "run", return_value=reply):
            self.assertEqual(updater.Runner().binary_version("/x/codex"), "")


class LayoutRefusals(Fixture):
    def refuse_layout(self, **kw):
        runner = self.runner()
        before = self.snapshot()
        self.assertEqual(self.run_main(runner, **kw), 1)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(runner.calls, [])  # the installer is never fetched or run on an unknown layout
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
    def test_rollback_runs_the_installer_for_an_older_release_that_has_a_folder(self):
        runner = FakeRunner(self, installer=lambda v: self.point_current(v))
        self.assertEqual(self.run_main(runner, "--rollback", "0.177.0"), 0, self.err)
        self.assertEqual(runner.fetched_tags, ["rust-v0.177.0"])
        self.assertEqual(runner.runs[0]["argv"][2:], ["--release", "0.177.0"])
        self.assertEqual(runner.runs[0]["env"]["CODEX_INSTALLER_USE_RELEASES_OPENAI_COM"], "0")
        self.assertNotIn("latest", runner.calls)  # the latest release is irrelevant to a rollback
        self.assertIn("rolled back codex 0.177.3 -> 0.177.0", self.out[0])

    def test_rollback_switches_current_through_the_installer(self):
        runner = FakeRunner(self, installer=lambda v: self.point_current(v))
        self.assertEqual(self.run_main(runner, "--rollback", "0.177.0"), 0, self.err)
        self.assertEqual(self.current_name(), "0.177.0-" + TRIPLE)

    def test_rollback_to_a_version_with_no_folder_refuses(self):
        runner = FakeRunner(self)
        self.assertEqual(self.run_main(runner, "--rollback", "0.176.0"), 1)
        self.assertEqual(runner.calls, [])

    def test_rollback_to_a_newer_or_current_version_refuses(self):
        self.make_release("0.178.0")
        for version in ("0.178.0", "0.177.3"):
            runner = FakeRunner(self)
            self.assertEqual(self.run_main(runner, "--rollback", version), 1, version)
            self.assertEqual(runner.calls, [])

    def test_rollback_with_a_bad_version_string_refuses(self):
        for version in ("../0.177.0", "0.177", "latest", "0.177.0; rm x"):
            runner = FakeRunner(self)
            self.assertEqual(self.run_main(runner, "--rollback", version), 1, version)
            self.assertEqual(runner.calls, [])

    def test_rollback_to_a_folder_with_bad_metadata_refuses(self):
        (self.root / "releases" / ("0.177.0-" + TRIPLE) / "codex-package.json").write_bytes(package_json("0.176.9"))
        runner = FakeRunner(self)
        self.assertEqual(self.run_main(runner, "--rollback", "0.177.0"), 1)
        self.assertEqual(runner.calls, [])

    def test_installer_failure_during_rollback_is_reported(self):
        runner = FakeRunner(self, rc=1, output="lock busy")
        self.assertEqual(self.run_main(runner, "--rollback", "0.177.0"), 1)
        self.assertIn("lock busy", self.err[0])
        self.assertEqual(self.current_name(), "0.177.3-" + TRIPLE)

    def test_rollback_that_leaves_current_unchanged_is_a_failure(self):
        runner = FakeRunner(self)
        self.assertEqual(self.run_main(runner, "--rollback", "0.177.0"), 1)
        self.assertIn("did not switch", self.err[0])


class RealRunner(unittest.TestCase):
    """The real Runner, with subprocess replaced: the exact commands it would run."""

    def completed(self, rc=0, out="", err=""):
        return subprocess.CompletedProcess([], rc, out, err)

    def test_fetch_installer_asks_github_for_the_raw_file_at_the_tag(self):
        with mock.patch.object(updater.subprocess, "run", return_value=self.completed(out=INSTALL_SH)) as run:
            self.assertEqual(updater.Runner().fetch_installer("rust-v0.178.0"), INSTALL_SH)
        argv = run.call_args[0][0]
        self.assertEqual(argv[:2], ["gh", "api"])
        self.assertIn("repos/openai/codex/contents/scripts/install/install.sh?ref=rust-v0.178.0", argv)
        self.assertIn("Accept: application/vnd.github.raw", argv)

    def test_fetch_installer_refuses_on_failure_or_an_empty_reply(self):
        for reply in (self.completed(rc=1, err="HTTP 404"), self.completed(out="")):
            with mock.patch.object(updater.subprocess, "run", return_value=reply):
                with self.assertRaises(updater.Refusal):
                    updater.Runner().fetch_installer("rust-v0.178.0")

    def test_run_installer_passes_the_arguments_and_environment_unchanged(self):
        with mock.patch.object(updater.subprocess, "run", return_value=self.completed(out="ok", err="note")) as run:
            rc, output = updater.Runner().run_installer("/x/install.sh", "0.178.0", {"A": "1"})
        self.assertEqual(run.call_args[0][0], ["sh", "/x/install.sh", "--release", "0.178.0"])
        self.assertEqual(run.call_args[1]["env"], {"A": "1"})
        self.assertEqual(rc, 0)
        self.assertIn("note", output)

    def test_binary_version_accepts_only_the_exact_stable_form(self):
        ok = self.completed(out="codex-cli 0.177.3\n")
        with mock.patch.object(updater.subprocess, "run", return_value=ok):
            self.assertEqual(updater.Runner().binary_version("/x/codex"), "0.177.3")
        for text in ("codex-cli 0.177.3-alpha.1\n", "codex-cli 0.177.3-rc.1\n", "codex-cli 0.177.3+local\n",
                     "codex-cli 0.177.3 (0.176.0)\n", "0.177.3\n", "codex-cli 0.177.3\nextra 0.1.2\n"):
            with self.subTest(text=text):
                reply = self.completed(out=text)
                with mock.patch.object(updater.subprocess, "run", return_value=reply):
                    self.assertEqual(updater.Runner().binary_version("/x/codex"), "")

    def test_latest_release_with_non_json_is_a_refusal(self):
        with mock.patch.object(updater.subprocess, "run", return_value=self.completed(out="<html>")):
            with self.assertRaises(updater.Refusal):
                updater.Runner().latest_release()

    def test_missing_gh_is_a_refusal(self):
        with mock.patch.object(updater.shutil, "which", return_value=None):
            with self.assertRaises(updater.Refusal) as ctx:
                updater.Runner().require_tools()
        self.assertIn("not installed", ctx.exception.reason)


if __name__ == "__main__":
    unittest.main()
