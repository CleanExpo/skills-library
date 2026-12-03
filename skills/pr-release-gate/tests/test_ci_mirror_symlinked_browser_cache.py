"""A browser cache that is a symlink must be cloned as real files (01/12/2026).

On the Mac mini ~/Library/Caches/ms-playwright is a symlink onto the SSD. `cp -cR` of a
symlink copies the link, so the "clone" pointed back at /Volumes and the guard refused it
("cloned browser path ... resolved under /Volumes"), which blocked every PR whose mirror
ran a browser job. The clone must follow the source link once and copy the files.
"""
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

INTERNAL_TMP = "/private/tmp" if mirror.under_volumes(tempfile.gettempdir()) else None


def tearDownModule():
    mirror.discard_scratch()


class SymlinkedBrowserCacheTests(unittest.TestCase):
    def test_a_symlinked_cache_is_cloned_as_real_files(self):
        with tempfile.TemporaryDirectory() as real_parent, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as cache_home, \
                tempfile.TemporaryDirectory() as job_home, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as exec_root:
            real = Path(real_parent) / "ms-playwright-home"
            (real / "chromium-1").mkdir(parents=True)
            (real / "chromium-1" / "chrome").write_text("bin")
            link = Path(cache_home) / "ms-playwright"
            link.symlink_to(real)
            env = {mirror.EXEC_MIN_FREE_ENV: "0"}
            if sys.platform == "darwin":
                env[mirror.EXEC_ROOT_ENV] = exec_root
            copy = mirror.clone_browsers(str(link), job_home, sys.platform, environ=env)
            self.assertIsNotNone(copy)
            self.addCleanup(mirror.drop_copy, copy)
            self.assertFalse(Path(copy).is_symlink())
            self.assertFalse(mirror.under_volumes(copy))
            self.assertEqual((Path(copy) / "chromium-1" / "chrome").read_text(), "bin")

    def test_a_link_inside_the_cache_that_escapes_is_still_refused(self):
        with tempfile.TemporaryDirectory() as real_parent, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as cache_home, \
                tempfile.TemporaryDirectory() as job_home, \
                tempfile.TemporaryDirectory(dir=INTERNAL_TMP) as exec_root:
            real = Path(real_parent) / "ms-playwright-home"
            real.mkdir()
            (real / "escape").symlink_to("/etc")
            link = Path(cache_home) / "ms-playwright"
            link.symlink_to(real)
            env = {mirror.EXEC_MIN_FREE_ENV: "0"}
            if sys.platform == "darwin":
                env[mirror.EXEC_ROOT_ENV] = exec_root
            self.assertIsNone(
                mirror.clone_browsers(str(link), job_home, sys.platform, environ=env))


if __name__ == "__main__":
    unittest.main()
