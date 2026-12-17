"""skills-shelf/nexus-scientific/refresh.sh changes library/ only when every step passed (UNI-3837).

It used to delete library/, vendor upstream into place and check afterwards, so a failed
run left unchecked files in the working tree. It now builds and checks a staged copy, then
swaps it in.

The script runs for real in a scratch folder. Its upstream is a local git repository,
reached through git's insteadOf rewrite, so nothing is fetched from the network.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills-shelf" / "nexus-scientific"
UPSTREAM_URL = "https://github.com/K-Dense-AI/scientific-agent-skills.git"
SWAP_MARKER = "# ---- swap"


def git_tools():
    """(sh, extra PATH entries). Git for Windows ships sh and the Unix tools in usr/bin."""
    if os.name != "nt":
        return "/bin/sh", []
    exec_path = Path(subprocess.run(["git", "--exec-path"], capture_output=True, text=True,
                                    check=True).stdout.strip())
    for parent in exec_path.parents:
        if (parent / "usr" / "bin" / "sh.exe").is_file():
            return str(parent / "usr" / "bin" / "sh.exe"), [str(parent / "usr" / "bin")]
    raise unittest.SkipTest("Git for Windows sh.exe not found")


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


class RefreshTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True) \
            if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.sh, self.tool_dirs = git_tools()
        self.skill = self.tmp / "skill"
        self.skill.mkdir()
        for name in ("refresh.sh", "build-index.py"):
            shutil.copyfile(SKILL / name, self.skill / name)
        self.library = self.skill / "library"
        write(self.library / "old-skill" / "SKILL.md", "---\nname: old\ndescription: old\n---\n")
        write(self.library / "UPSTREAM-COMMIT", "0" * 40 + "\n")
        self.before = snapshot(self.library)
        self.upstream = self.tmp / "upstream"
        self.make_upstream({"skills/alpha/SKILL.md": "---\nname: alpha\ndescription: does alpha\n---\n",
                            "LICENSE.md": "licence text\n"})
        # Stand-ins on PATH. /bin/sh wrappers with quoted paths: a Python path can hold spaces.
        self.bin = self.tmp / "stand-ins"
        self.stand_in("python3", f'[ -n "$FAIL_INDEX" ] && exit 1\nexec "{Path(sys.executable).as_posix()}" "$@"\n')
        if not shutil.which("rsync"):
            self.stand_in("rsync", 'exec cp -R "$3." "$4"\n')

    def stand_in(self, name, body):
        path = self.bin / name
        write(path, "#!/bin/sh\n" + body)
        path.chmod(0o755)

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *args], cwd=self.upstream,
                              capture_output=True, text=True, check=True).stdout.strip()

    def make_upstream(self, files):
        for rel, text in files.items():
            write(self.upstream / rel, text)
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "upstream")

    def refresh(self, source=None, **extra):
        env = dict(os.environ,
                   PATH=os.pathsep.join([str(self.bin), *self.tool_dirs, os.environ.get("PATH", "")]),
                   GIT_CONFIG_COUNT="1",
                   GIT_CONFIG_KEY_0=f"url.{(source or self.upstream).as_posix()}.insteadOf",
                   GIT_CONFIG_VALUE_0=UPSTREAM_URL, **extra)
        return subprocess.run([self.sh, (self.skill / "refresh.sh").as_posix()], env=env,
                              capture_output=True, text=True, timeout=120)

    def assert_nothing_left_behind(self):
        self.assertEqual(sorted(p.name for p in self.skill.iterdir()),
                         ["build-index.py", "library", "refresh.sh"])

    def assert_untouched(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(snapshot(self.library), self.before, result.stderr)
        self.assert_nothing_left_behind()

    def assert_replaced(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        files = snapshot(self.library)
        self.assertEqual(sorted(files), ["INDEX.md", "UPSTREAM-COMMIT", "UPSTREAM-LICENSE.md",
                                         "alpha/SKILL.md"])
        self.assertIn(b"`alpha`", files["INDEX.md"])
        self.assertEqual(files["UPSTREAM-COMMIT"].decode().strip(), self.git("rev-parse", "HEAD"))
        self.assert_nothing_left_behind()

    def test_success_replaces_the_library(self):
        self.assert_replaced(self.refresh())

    def test_success_with_no_library_yet(self):
        shutil.rmtree(self.library)
        self.assert_replaced(self.refresh())

    def test_clone_failure_leaves_the_library(self):
        self.assert_untouched(self.refresh(source=self.tmp / "no-such-repository"))

    def test_changed_upstream_layout_leaves_the_library(self):
        self.git("mv", "skills", "elsewhere")
        self.git("commit", "-q", "-m", "moved")
        self.assert_untouched(self.refresh())

    def test_missing_licence_leaves_the_library(self):
        self.git("rm", "-q", "LICENSE.md")
        self.git("commit", "-q", "-m", "no licence")
        self.assert_untouched(self.refresh())

    def test_failed_index_build_leaves_the_library(self):
        self.assert_untouched(self.refresh(FAIL_INDEX="1"))

    def test_failed_swap_puts_the_library_back(self):
        # Fails only the move that installs the staged copy; the other moves are real.
        self.stand_in("mv", 'case "$1" in */.stage.*/library) exit 1 ;; esac\nexec /bin/mv "$@"\n')
        self.assert_untouched(self.refresh())

    def test_failed_first_move_leaves_the_library(self):
        self.stand_in("mv", 'case "$2" in */.stage.*/previous) exit 1 ;; esac\nexec /bin/mv "$@"\n')
        self.assert_untouched(self.refresh())

    def test_interrupt_during_the_swap_puts_the_library_back(self):
        self.stand_in("mv", 'case "$1" in */.stage.*/library) kill -TERM $PPID; exit 1 ;; esac\n'
                            'exec /bin/mv "$@"\n')
        self.assert_untouched(self.refresh())

    def test_failed_restore_keeps_the_previous_library(self):
        # Both moves out of the staging folder fail: the old copy must not be deleted with it.
        self.stand_in("mv", 'case "$1" in */.stage.*) exit 1 ;; esac\nexec /bin/mv "$@"\n')
        result = self.refresh()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not restore library/", result.stderr)
        stages = list(self.skill.glob(".stage.*"))
        self.assertEqual(len(stages), 1, result.stderr)
        self.assertEqual(snapshot(stages[0] / "previous"), self.before)

    def test_no_step_before_the_swap_names_the_committed_library(self):
        # A check added above the swap must read the staged copy: one that read
        # "$HERE/library" would pass on the old snapshot whatever upstream now holds.
        lines = (SKILL / "refresh.sh").read_text(encoding="utf-8").splitlines()
        marker = [i for i, line in enumerate(lines) if line.startswith(SWAP_MARKER)]
        self.assertEqual(len(marker), 1, "swap marker missing")
        start = next(i for i, line in enumerate(lines) if line.startswith("echo \"Fetching"))
        early = [line for line in lines[start:marker[0]] if "$HERE/library" in line]
        self.assertEqual(early, [])


    def test_gateway_items_are_dropped_from_the_new_snapshot(self):
        # UNI-3835: the items that called an API-key gateway must not come back on a refresh.
        self.git("rm", "-q", "-r", "skills")
        for rel in ("skills/alpha/SKILL.md", "skills/generate-image/SKILL.md",
                    "skills/beta/scripts/generate_image.py", "skills/beta/scripts/keep.py"):
            write(self.upstream / rel, "---\nname: x\ndescription: x\n---\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "gateway items")
        result = self.refresh()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        files = snapshot(self.library)
        self.assertIn("beta/scripts/keep.py", files)
        self.assertNotIn("beta/scripts/generate_image.py", files)
        self.assertFalse([f for f in files if f.startswith("generate-image/")], sorted(files))
        self.assert_nothing_left_behind()

    def test_gateway_name_installs_the_snapshot_and_fails(self):
        # SKILL.md says to edit such files by hand, so the new snapshot must be in place,
        # and the non-zero exit stops anyone committing it unedited.
        gateway = "open" + "router"
        write(self.upstream / "skills" / "beta" / "SKILL.md",
              f"---\nname: beta\ndescription: calls {gateway}\n---\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "names the gateway")
        result = self.refresh()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("still names the gateway", result.stderr)
        files = snapshot(self.library)
        self.assertIn("beta/SKILL.md", files)
        self.assertNotIn("old-skill/SKILL.md", files)
        self.assert_nothing_left_behind()

if __name__ == "__main__":
    unittest.main()
