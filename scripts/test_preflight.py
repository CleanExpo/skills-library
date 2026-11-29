"""scripts/preflight.py catches, before review, the mistakes that used to cost whole rounds.

20/11/2026, three in one day, each found late (at review start or at receipt time):
  1. a review brief every lane refused, so a discovery sweep produced zero reviews;
  2. a new test file missing from scripts/test-manifest.txt, found by the CI mirror at
     `pr_release_gate.py issue`, after the Codex review;
  3. a skill reference file naming another reference file (nested-reference), also found
     only at receipt time.
Each is planted in a throwaway copy of this checkout and must turn preflight red; the
untouched copy must pass. The copy is a separate git repository, so nothing here touches
the real tree.
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
GOOD_BRIEF = ("Review this.\n\n## Failure-path inventory\n- exit: a -> test_a\n"
              "- race: b -> test_b\n- reader: c -> test_c\n")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *GIT_ID, *args],
                          capture_output=True, text=True, check=True)


class PreflightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="preflight-test-"))
        cls.repo = cls.tmp / "repo"
        files = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--cached",
                                "--others", "--exclude-standard"],
                               capture_output=True, text=True, check=True).stdout.split("\0")
        for rel in filter(None, files):
            src, dst = ROOT / rel, cls.repo / rel
            if not (src.is_symlink() or src.is_file()):
                continue  # deleted in the working tree
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst, follow_symlinks=False)
        _git(cls.repo, "init", "-q")
        _git(cls.repo, "add", "-f", ".")  # every copied file was tracked or unignored here
        _git(cls.repo, "commit", "-qm", "fixture")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def tearDown(self):
        _git(self.repo, "checkout", "-q", "--", ".")
        _git(self.repo, "clean", "-fdq")

    def preflight(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.repo / "scripts" / "preflight.py"), *args],
                              capture_output=True, text=True, timeout=120)

    def test_clean_copy_passes(self):
        r = self.preflight()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PREFLIGHT PASS", r.stdout)

    def test_undeclared_new_test_file_fails(self):
        planted = "skills/pr-release-gate/tests/test_zz_planted.py"
        (self.repo / planted).write_text("def test_x():\n    pass\n")
        r = self.preflight()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(planted, r.stdout)
        self.assertIn("scripts/test-manifest.txt", r.stdout)

    def test_reference_naming_another_reference_fails(self):
        refs = self.repo / "skills" / "pr-release-gate" / "references"
        (refs / "zz-planted.md").write_text("# Planted\n\nA reference file.\n")
        with (refs / "ci-wait.md").open("a") as fh:
            fh.write("\nSee [planted](zz-planted.md).\n")
        r = self.preflight()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("nested-reference", r.stdout)
        self.assertIn("link it directly from SKILL.md", r.stdout)

    def test_brief_without_inventory_fails_with_the_fix(self):
        brief = self.tmp / "bad-brief.md"
        brief.write_text("Review this.\n## Failure paths\n- a\n- b\n- c\n")
        r = self.preflight("--brief", str(brief))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("Fix: add a heading line", r.stdout)

    def test_brief_with_mixed_case_inventory_passes(self):
        brief = self.tmp / "good-brief.md"
        brief.write_text(GOOD_BRIEF)
        r = self.preflight("--brief", str(brief))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_check_dropped_from_the_workflow_is_reported_not_skipped(self):
        wf = self.repo / ".github" / "workflows" / "estate-checks.yml"
        wf.write_text(wf.read_text().replace("run: python3 scripts/check-skill-fork.py\n",
                                             "run: echo dropped\n"))
        r = self.preflight()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("check-skill-fork.py", r.stdout)


if __name__ == "__main__":
    unittest.main()
