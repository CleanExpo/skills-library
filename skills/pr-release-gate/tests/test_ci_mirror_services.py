"""Service teardown removes the container's anonymous volumes (02/10/2026).

`docker rm -f` without `-v` skips the `--rm` auto-cleanup, so every postgres
service left its ~86 MB data volume behind: 584 orphans, ~50 GB, on the MacBook.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402


class StopServicesTests(unittest.TestCase):
    def test_teardown_removes_anonymous_volumes(self):
        with mock.patch.object(mirror.subprocess, "run") as run:
            mirror.stop_services(["ci-mirror-unit-tests-postgres-1"])
        args = run.call_args.args[0]
        self.assertEqual(args[:2], ["docker", "rm"])
        self.assertIn("-v", args)
        self.assertEqual(args[-1], "ci-mirror-unit-tests-postgres-1")

    def test_no_services_runs_nothing(self):
        with mock.patch.object(mirror.subprocess, "run") as run:
            mirror.stop_services([])
        run.assert_not_called()


class BusyHostPortTests(unittest.TestCase):
    """15/10/2026: Homebrew postgres held 127.0.0.1:5432, so `localhost:5432` steps reached it."""

    def _start(self, busy):
        ctx = mock.Mock(port_map={}, sub=lambda v: v)
        job = {"services": {"postgres": {"image": "postgres:16", "ports": ["5432:5432"]}}}
        ok = mock.Mock(returncode=0, stdout="healthy")
        with mock.patch.object(mirror, "loopback_port_free", return_value=not busy), \
             mock.patch.object(mirror, "free_port", return_value=55432), \
             mock.patch.object(mirror.subprocess, "run", return_value=ok) as run:
            mirror.start_services("e2e", job, ctx)
        return ctx, run.call_args_list[0].args[0]

    def test_busy_port_moves_service_and_rewrites_urls(self):
        ctx, args = self._start(busy=True)
        self.assertIn("55432:5432", args)
        self.assertEqual(ctx.port_map, {5432: 55432})
        url = "postgresql://e2e:e2e@localhost:5432/nrpg_e2e"
        self.assertEqual(mirror.remap_ports(url, ctx.port_map), "postgresql://e2e:e2e@localhost:55432/nrpg_e2e")
        self.assertEqual(mirror.remap_ports("localhost:54321", ctx.port_map), "localhost:54321")

    def test_busy_port_rewrites_bare_port_env(self):
        ctx, _ = self._start(busy=True)
        env = {"PGHOST": "localhost", "PGPORT": "5432", "DB_PORT": "5433", "RETRIES": "5432"}
        out = mirror.remap_env(env, ctx.port_map)
        self.assertEqual(out["PGPORT"], "55432")
        self.assertEqual(out["DB_PORT"], "5433")
        self.assertEqual(out["RETRIES"], "5432")
        self.assertEqual(out["PGHOST"], "localhost")

    def test_free_port_is_published_as_written(self):
        ctx, args = self._start(busy=False)
        self.assertIn("5432:5432", args)
        self.assertEqual(ctx.port_map, {})


class ArtifactPairTests(unittest.TestCase):
    """15/10/2026: upload/download-artifact were skipped as setup, so DR-NRPG's smoke-tests job
    ran `next start` with no build. The pair is emulated through a per-run store."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="artifact-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        store = Path(tempfile.mkdtemp(prefix="artifact-store-"))
        self.addCleanup(shutil.rmtree, store, True)
        self.ctx = SimpleNamespace(artifact_store=store, sub=lambda v: v, condition=lambda c: True,
                                   job_failed=False)

    def _step(self, action, **with_):
        return {"uses": f"actions/{action}@v4", "with": with_}

    def _upload_next(self):
        (self.root / "apps/web/.next/server").mkdir(parents=True)
        (self.root / "apps/web/.next/BUILD_ID").write_text("abc")
        (self.root / "apps/web/.next/server/page.js").write_text("js")
        return mirror.emulate_artifact_step(
            self._step("upload-artifact", name="build", path="apps/web/.next"), "ci.yml", self.root, self.ctx)

    def test_download_restores_what_an_earlier_job_uploaded(self):
        self.assertEqual(self._upload_next()[0], "PASS")
        shutil.rmtree(self.root / "apps/web/.next")
        status, _ = mirror.emulate_artifact_step(
            self._step("download-artifact", name="build", path="apps/web/.next"), "ci.yml", self.root, self.ctx)
        self.assertEqual(status, "PASS")
        self.assertEqual((self.root / "apps/web/.next/BUILD_ID").read_text(), "abc")
        self.assertEqual((self.root / "apps/web/.next/server/page.js").read_text(), "js")

    def test_download_of_an_artifact_nobody_uploaded_fails(self):
        self._upload_next()
        with self.assertRaises(mirror.Unrunnable) as cm:
            mirror.emulate_artifact_step(
                self._step("download-artifact", name="other", path="x"), "ci.yml", self.root, self.ctx)
        self.assertIn("other", str(cm.exception))

    def test_artifact_steps_in_a_job_are_run_not_skipped_as_setup(self):
        results = []
        record = lambda name, status, detail="", secs=0.0: results.append((name, status))
        job = {"steps": [self._step("upload-artifact", name="build", path="apps/web/.next"),
                         self._step("download-artifact", name="missing", path="y")]}
        (self.root / "apps/web/.next").mkdir(parents=True)
        (self.root / "apps/web/.next/BUILD_ID").write_text("abc")
        mirror.run_steps("ci.yml", {}, "build", job, self.root, self.ctx, [], {}, {}, 60, record)
        self.assertEqual([s for _, s in results], ["PASS", "FAIL"])


class FastScratchTests(unittest.TestCase):
    """15/10/2026: per-job HOME and browser copy landed on the slow USB disk; the Mini's
    release work belongs on the SSD when it is mounted."""

    def setUp(self):
        self.vol = Path(tempfile.mkdtemp(prefix="fake-ssd-"))
        self.addCleanup(shutil.rmtree, self.vol, True)

    def _macos_reports(self, table):
        """Stands in for macOS's answer about which volume is mounted at a path."""
        return mock.patch.object(mirror, "volume_uuid", side_effect=table.get)

    def _ssd_mounted(self):
        return self._macos_reports({self.vol: mirror.FAST_VOLUME_UUID})

    def test_scratch_is_on_the_ssd_when_mounted(self):
        with mock.patch.object(mirror, "FAST_VOLUME", self.vol), self._ssd_mounted():
            got = mirror.fast_scratch_root()
        self.assertEqual(got, str(self.vol / "hot" / "ci-mirror-tmp"))
        self.assertTrue(Path(got).is_dir())

    def test_scratch_falls_back_when_the_ssd_is_absent(self):
        with mock.patch.object(mirror, "FAST_VOLUME", self.vol), self._macos_reports({}):
            self.assertIsNone(mirror.fast_scratch_root())

    def test_scratch_falls_back_when_the_ssd_is_not_writable(self):
        # The Mini's GitHub runner account sees the SSD but gets EPERM creating in it.
        (self.vol / "hot" / "ci-mirror-tmp").mkdir(parents=True)
        real_mkdtemp = tempfile.mkdtemp

        def refuse(*a, **kw):
            if "ci-mirror-tmp" in str(kw.get("dir", "")):
                raise PermissionError(1, "Operation not permitted")
            return real_mkdtemp(*a, **kw)

        with mock.patch.object(mirror, "FAST_VOLUME", self.vol), self._ssd_mounted(), \
             mock.patch.object(mirror.tempfile, "mkdtemp", side_effect=refuse):
            self.assertIsNone(mirror.fast_scratch_root())

    def test_the_mini_runner_uses_its_temp_dir_when_both_volumes_refuse_it(self):
        # GitHub's runner account on the Mini (22/10/2026): both external volumes are
        # mounted, neither lets it create a directory. scratch_dir must still work.
        unit = Path(tempfile.mkdtemp(prefix="fake-unit-"))
        self.addCleanup(shutil.rmtree, unit, True)
        (unit / ".migration").mkdir()
        (unit / ".migration" / "VOLUME-UUID").write_text("x")
        real_mkdtemp = tempfile.mkdtemp
        closed = (str(self.vol), str(unit))

        def refuse(*a, **kw):
            if str(kw.get("dir", "")).startswith(closed):
                raise PermissionError(1, "Operation not permitted")
            return real_mkdtemp(*a, **kw)

        self.addCleanup(mirror.discard_scratch)
        with mock.patch.object(mirror, "FAST_VOLUME", self.vol), \
             mock.patch.object(mirror, "STORAGE_UNIT", unit), \
             self._macos_reports({self.vol: mirror.FAST_VOLUME_UUID, unit: mirror.MINI_VOLUME_UUID}), \
             mock.patch.object(mirror.tempfile, "mkdtemp", side_effect=refuse):
            self.assertIsNone(mirror.scratch_root({}, hostname="Phills-Mac-mini"))
            with mock.patch.object(mirror, "is_mac_mini", return_value=True):
                path = mirror.scratch_dir("ci-mirror-runner-temp-")
        self.assertTrue(Path(path).is_dir())
        self.assertFalse(path.startswith(closed))

    def test_the_mini_runner_uses_its_temp_dir_when_it_cannot_look_inside_the_unit(self):
        # On GitHub's Mini runner even stat() below the Storage Unit is EACCES (22/10/2026).
        # A mode-000 directory refuses the same way, for any account but root.
        unit = Path(tempfile.mkdtemp(prefix="fake-unit-"))
        (unit / ".migration").mkdir()
        (unit / ".migration" / "VOLUME-UUID").write_text("x")
        unit.chmod(0)
        self.addCleanup(shutil.rmtree, unit, True)
        self.addCleanup(unit.chmod, 0o700)
        with mock.patch.object(mirror, "STORAGE_UNIT", unit), \
             self._macos_reports({unit: mirror.MINI_VOLUME_UUID}), \
             mock.patch.object(mirror, "fast_scratch_root", return_value=None):
            self.assertIsNone(mirror.scratch_root({}, hostname="Phills-Mac-mini"))

    def test_the_mini_still_refuses_when_neither_drive_is_mounted(self):
        # FAST_VOLUME is patched too: left alone, this would ask the real Mini about its
        # real SSD. The SSD-mounted cases are in test_ci_mirror_mini_scratch_root.py.
        with mock.patch.object(mirror, "STORAGE_UNIT", self.vol / "absent"), \
             mock.patch.object(mirror, "FAST_VOLUME", self.vol / "no-ssd"), \
             mock.patch.object(mirror, "volume_uuid", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "neither approved external drive is mounted"):
                mirror.scratch_root({}, hostname="Phills-Mac-mini")

    def test_the_mini_prefers_the_ssd_to_the_storage_unit(self):
        with mock.patch.object(mirror, "FAST_VOLUME", self.vol), self._ssd_mounted(), \
             mock.patch.object(mirror, "is_mac_mini", return_value=True):
            self.assertEqual(mirror.scratch_root({"TMPDIR": "/Volumes/Storage Unit/ccw-agent/tmp"}),
                             str(self.vol / "hot" / "ci-mirror-tmp"))

    def test_job_home_lives_on_the_ssd(self):
        ctx = SimpleNamespace(values={"github.sha": "a" * 40, "github.base_ref": "main",
                                      "github.head_ref": "b", "runner.temp": "/tmp", "runner.os": "macOS",
                                      "github.repository": "o/r", "github.actor": "x",
                                      "github.ref": "refs/pull/0/merge"})
        self.addCleanup(mirror.discard_scratch)
        with mock.patch.object(mirror, "FAST_VOLUME", self.vol), self._ssd_mounted(), \
             mock.patch.object(mirror, "is_mac_mini", return_value=True):
            env = mirror.base_env(self.vol, ctx, {})
        self.assertEqual(Path(env["HOME"]).parent, self.vol / "hot" / "ci-mirror-tmp")


# 30/10/2026: both of the Mini's external volumes stopped answering open() and stat().
# Every release gate run on the Mini's GitHub runner then hung in scratch_root() until the
# estate runner killed it at 900 s: eight pr-release-gate suites failed that way on
# 02c17f27. A FIFO reproduces a volume whose open() never returns; the patched stat blocks
# on it the way the dead volume's mount point did.
HUNG_CHILD = r"""
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import ci_mirror as mirror
fifo = sys.argv[2]
real_stat = os.stat
def stat(p, *a, **kw):
    if str(p).startswith(fifo):
        open(fifo).close()  # blocks: nothing ever writes to the FIFO
    return real_stat(p, *a, **kw)
os.stat = stat
mirror.approved_drive = lambda volume, uuid: True  # identity is not what hangs here
mirror.VOLUME_PROBE_S = 2
mirror.FAST_VOLUME = Path(fifo)
mirror.STORAGE_UNIT = Path(fifo)
print(sys.argv[3], repr(getattr(mirror, sys.argv[3])(*([{}] if sys.argv[3] == "scratch_root" else []),
      **({"hostname": "Phills-Mac-mini"} if sys.argv[3] == "scratch_root" else {}))))
"""


class HungVolumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hung-vol-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fifo = self.tmp / "vol"
        os.mkfifo(self.fifo)

    def _run(self, fn: str) -> str:
        # No clock decides anything here. The FIFO never yields, so a child that exits at all
        # was stopped by the probe's own limit (VOLUME_PROBE_S in the child); 120 s is a HANG
        # limit that only a child still blocked on the volume reaches, never a speed bound.
        p = subprocess.Popen([sys.executable, "-c", HUNG_CHILD, str(SCRIPTS), str(self.fifo), fn],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True)
        try:
            out, err = p.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            self.fail(f"{fn} is still blocked on a hung volume: nothing stopped the wait")
        self.assertEqual(p.returncode, 0, err)
        return out.strip()

    def test_a_hung_ssd_is_skipped_not_waited_on(self):
        out = self._run("fast_scratch_root")
        self.assertEqual(out, "fast_scratch_root None")

    def test_the_mini_uses_its_temp_dir_when_both_volumes_are_hung(self):
        out = self._run("scratch_root")
        self.assertEqual(out, "scratch_root None")

    def test_a_volume_that_answers_is_still_used(self):
        self.assertTrue(mirror.volume_answers(self.tmp))
        self.assertTrue(mirror.volume_answers(self.tmp / "absent"))  # absent answers fast


if __name__ == "__main__":
    unittest.main()
