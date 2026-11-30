"""A step can redirect to $GITHUB_OUTPUT unquoted, as GitHub's docs show (17/10/2026).

GitHub's runners never put whitespace in the GITHUB_ENV / GITHUB_OUTPUT / GITHUB_PATH /
GITHUB_STEP_SUMMARY paths, so workflows write `echo k=v >> $GITHUB_OUTPUT`, and bash
refuses an unquoted redirect to a path with a space ("ambiguous redirect"). The mirror made
those files with tempfile, which follows the gate shell's TMPDIR; on the Mini that is a
volume whose name has spaces, and 4 Synthex steps failed that way in a run of 117
(agent-pr-checks.yml, dependency-check.yml).
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401

# Unquoted, as GitHub's docs show it. The `test` line first: a step made only of `echo`
# lines counts as setup and is skipped, and the steps that failed were not echo-only.
STEP = {"id": "s", "name": "Write an output",
        "run": 'test -n "$GITHUB_OUTPUT"\necho k=v >> $GITHUB_OUTPUT\n'}
LINE = "echo k=v >> $GITHUB_OUTPUT"


def _repo(d: str) -> Path:
    subprocess.run(["git", "init", "-q", d], check=True)
    return Path(d)


class SpacedTempDirTests(unittest.TestCase):
    """tempfile's directory has a space, as the Mini's TMPDIR does."""

    def setUp(self):
        self.keep = (tempfile.tempdir, mirror.STATE)
        self.spaced = tempfile.mkdtemp(prefix="ci mirror ")
        tempfile.tempdir = self.spaced  # what tempfile caches from TMPDIR
        mirror.STATE = Path(tempfile.mkdtemp(prefix="ci-mirror-state-", dir="/tmp"))

    def tearDown(self):
        shutil.rmtree(mirror.STATE, ignore_errors=True)
        shutil.rmtree(self.spaced, ignore_errors=True)
        tempfile.tempdir, mirror.STATE = self.keep

    def test_a_step_appends_to_github_output_unquoted(self):
        root = _repo(tempfile.mkdtemp())
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        results: list[dict] = []
        mirror.run_job("w.yml", {}, "j", {"steps": [STEP]}, root, ctx, [], results)
        self.assertEqual([r["status"] for r in results], ["PASS"], results)
        self.assertEqual(ctx.outputs["s"], {"k": "v"})

    def test_the_old_shape_is_refused_by_bash_so_this_suite_can_tell(self):
        # GITHUB_OUTPUT inside the spaced directory, as the mirror handed it out before
        out = Path(self.spaced) / "GITHUB_OUTPUT"
        out.write_text("")
        r = subprocess.run(["bash", "-c", LINE], capture_output=True, text=True,
                           env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(out)})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ambiguous redirect", r.stderr)
        self.assertEqual(out.read_text(), "")


class PlainTempDirTests(unittest.TestCase):
    def test_command_files_stay_under_the_default_temp_dir_when_it_has_no_whitespace(self):
        plain = tempfile.mkdtemp(prefix="ci-mirror-plain-", dir="/tmp")
        keep = tempfile.tempdir
        tempfile.tempdir = plain
        try:
            d = mirror.command_files_dir()
        finally:
            tempfile.tempdir = keep
        self.assertEqual(d.parent, Path(plain))
        self.assertTrue(d.is_dir())
        shutil.rmtree(plain, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
