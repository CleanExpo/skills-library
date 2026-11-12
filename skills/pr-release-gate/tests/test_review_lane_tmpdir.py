"""Shell review lanes get a writable temp folder that cannot dirty the reviewed tree (12/11/2026).

Board card 1PCT-CODEX-REVIEW-TMPDIR-INSIDE-WORKTREE: a Codex review could not make temp folders
(mkdtemp EPERM), so mutation-control, guard-falsification and clean-env came back N/A. Reproduced
against the real sandbox: Codex runs each command through `zsh -lc`, whose profile resets TMPDIR to
a folder outside the sandbox's writable roots. The fix is one helper (lane_environment) both live
lanes call, plus `-c allow_login_shell=false` on the Codex command.

    python3 skills/pr-release-gate/tests/test_review_lane_tmpdir.py     (exit 1 on any failure)

What these tests do NOT prove: that the real Codex sandbox accepts the folder. That was probed by hand
against codex-cli 0.167.1 (see the board card); a unit test that env["TMPDIR"] was passed can pass
while the sandbox still denies.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as review  # noqa: E402

BASE, HEAD = "a" * 40, "b" * 40
REAL_RUN = subprocess.run


def git(cwd, *args):
    return REAL_RUN(["git", *args], cwd=cwd, text=True, capture_output=True, check=True).stdout


def make_repo(root, name="review copy"):
    repo = Path(root) / name          # a space on purpose: every path here must survive one
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "i")
    return repo


class Harness:
    """Runs a real lane with subprocess.run replaced by `on_run(argv, kwargs)`; records what it saw."""

    def __init__(self, lane, repo, out, on_run=None):
        self.lane, self.repo, self.out = lane, repo, out
        self.calls = []
        self.on_run = on_run

    def go(self):
        def fake_run(argv, **kwargs):
            if isinstance(argv, list) and argv and str(argv[0]).startswith("git"):
                return REAL_RUN(argv, **kwargs)
            self.calls.append((argv, kwargs))
            if self.on_run:
                self.on_run(argv, kwargs)
            return subprocess.CompletedProcess(argv, 1, "", "")

        exe = "/bin/codex" if self.lane == "lane_codex" else "/bin/cursor-agent"
        with mock.patch.object(review, "which", return_value=exe), \
                mock.patch.object(review, "_codex_limit_reached", return_value=None), \
                mock.patch.object(review.subprocess, "run", side_effect=fake_run):
            return getattr(review, self.lane)("brief", self.repo, self.out, BASE, HEAD)

    def lane_calls(self):
        return [c for c in self.calls if str(c[0][0]).endswith(("codex", "cursor-agent"))]


LANES = ("lane_codex", "lane_cursor")


class LaneEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name).resolve()
        self.repo = make_repo(self.root)
        self.outdir = self.root / "reports"
        self.outdir.mkdir()
        self.out = self.outdir / "report.json"
        self.addCleanup(self.t.cleanup)

    # one test per live lane: the child gets TMPDIR, TMP and TEMP, all the same writable folder
    def check_lane_env(self, lane):
        seen = {}

        def on_run(argv, kw):
            env = kw.get("env")
            self.assertIsNotNone(env, "the lane launched its reviewer with no env=; the temp folder cannot reach it")
            seen["env"] = dict(env)
            tmp = Path(env["TMPDIR"])
            seen["existed"] = tmp.is_dir()
            seen["writable"] = os.access(tmp, os.W_OK)
            # a real child process, with the lane's own env, makes a real temp folder
            child = REAL_RUN([sys.executable, "-c", "import tempfile;print(tempfile.mkdtemp())"],
                             env=env, capture_output=True, text=True)
            seen["child"] = (child.returncode, child.stdout.strip())

        h = Harness(lane, self.repo, self.out, on_run)
        h.go()
        self.assertEqual(len(h.lane_calls()), 1, h.calls)
        env = seen["env"]
        self.assertEqual(env["TMPDIR"], env["TMP"])
        self.assertEqual(env["TMPDIR"], env["TEMP"])
        tmp = Path(env["TMPDIR"])
        self.assertTrue(seen["existed"] and seen["writable"])
        self.assertEqual(seen["child"][0], 0, seen["child"])
        self.assertTrue(seen["child"][1].startswith(str(tmp)), seen["child"])
        self.assertFalse(review._is_inside(tmp, self.repo), "temp folder is inside the review copy")
        self.assertEqual(tmp.parent, self.outdir, "temp folder should sit next to --out")
        self.assertFalse(tmp.exists(), "the runner must remove the temp folder when the lane returns")
        return h

    def test_codex_lane_gets_a_writable_temp_folder(self):
        h = self.check_lane_env("lane_codex")
        argv, kw = h.lane_calls()[0]
        tmp = Path(kw["env"]["TMPDIR"])
        pairs = [(argv[i], argv[i + 1]) for i in range(len(argv) - 1)]
        self.assertIn(("--add-dir", str(tmp)), pairs, "the sandbox must be told it may write the temp folder")
        self.assertIn(("-c", "allow_login_shell=false"), pairs,
                      "without this the login shell resets TMPDIR outside the sandbox (reproduced 12/11)")
        self.assertIn("Temp folders:", kw["input"])

    def test_cursor_lane_gets_a_writable_temp_folder(self):
        h = self.check_lane_env("lane_cursor")
        argv, kw = h.lane_calls()[0]
        self.assertIn("Temp folders:", argv[-1])

    def test_both_lanes_use_the_one_helper(self):
        for lane in LANES:
            with self.subTest(lane=lane):
                real = review.lane_environment
                spy = mock.MagicMock(side_effect=real)
                with mock.patch.object(review, "lane_environment", spy):
                    Harness(lane, self.repo, self.out).go()
                self.assertEqual(spy.call_count, 1, "%s does not call lane_environment" % lane)

    def test_out_folder_that_does_not_exist_yet_is_created(self):
        # found by the real-Codex run on 12/11: --out's folder is made by _codex_cmd, which now runs after us
        missing = self.root / "not yet" / "reports" / "report.json"
        for lane in LANES:
            with self.subTest(lane=lane):
                seen = []
                h = Harness(lane, self.repo, missing, lambda a, kw: seen.append(kw["env"]["TMPDIR"]))
                ok, why = h.go()
                self.assertEqual(len(seen), 1, (ok, why))
                self.assertNotIn("not launched", why)

    def test_out_inside_the_review_copy_uses_the_runner_temp_area(self):
        # the default --out is `reviewer-report.json` in the cwd, i.e. inside the review copy
        seen = []
        h = Harness("lane_cursor", self.repo, self.repo / "reviewer-report.json",
                    lambda a, kw: seen.append(Path(kw["env"]["TMPDIR"])))
        h.go()
        self.assertEqual(len(seen), 1)
        self.assertFalse(review._is_inside(seen[0], self.repo), seen)
        self.assertEqual(seen[0].parent, Path(tempfile.gettempdir()).resolve())

    # fail closed: do not launch the lane
    def test_temp_folder_inside_the_review_copy_is_refused_and_the_lane_not_launched(self):
        inside = self.repo / "scratch"
        inside.mkdir()
        for lane in LANES:
            with self.subTest(lane=lane):
                with mock.patch.object(review.tempfile, "gettempdir", return_value=str(inside)):
                    h = Harness(lane, self.repo, self.repo / "reviewer-report.json")
                    ok, why = h.go()
                self.assertFalse(ok)
                self.assertIn("not launched", why)
                self.assertEqual(h.lane_calls(), [], "the reviewer was launched anyway")
                self.assertEqual(sorted(p.name for p in inside.iterdir()), [], "a folder was left inside the copy")

    def test_symlink_into_the_review_copy_is_refused(self):
        link = self.root / "link"
        link.symlink_to(self.repo)
        with mock.patch.object(review.tempfile, "gettempdir", return_value=str(link)):
            with self.assertRaises(review.ReviewTempError):
                with review.lane_environment(self.repo, self.repo / "reviewer-report.json"):
                    self.fail("entered lane_environment with a temp folder inside the review copy")
        self.assertEqual([p.name for p in self.repo.iterdir() if p.name.startswith("review-tmp-")], [])

    def test_unwritable_temp_base_is_refused(self):
        with mock.patch.object(review.tempfile, "mkdtemp", side_effect=PermissionError(1, "denied")):
            with self.assertRaises(review.ReviewTempError):
                with review.lane_environment(self.repo, self.out):
                    self.fail("entered lane_environment with no temp folder")

    # who removes the folder
    def test_temp_folder_is_removed_after_timeout_and_after_error(self):
        for exc in (subprocess.TimeoutExpired("x", 1), RuntimeError("boom")):
            for lane in LANES:
                with self.subTest(lane=lane, exc=type(exc).__name__):
                    made = []

                    def on_run(argv, kw, exc=exc):
                        made.append(Path(kw["env"]["TMPDIR"]))
                        raise exc

                    h = Harness(lane, self.repo, self.out, on_run)
                    try:
                        h.go()
                    except RuntimeError:
                        pass
                    self.assertEqual(len(made), 1)
                    self.assertFalse(made[0].exists(), "temp folder left behind after %s" % type(exc).__name__)
        self.assertEqual([p.name for p in self.outdir.iterdir()], [])

    # the reason the folder is not inside the review copy: the receipt needs a clean tree
    def test_tree_stays_clean_after_a_lane_whose_reviewer_makes_a_temp_folder(self):
        for lane in LANES:
            with self.subTest(lane=lane):
                def on_run(argv, kw):
                    d = Path(tempfile.mkdtemp(dir=kw["env"]["TMPDIR"]))   # what a reviewer's test harness does
                    (d / "scratch.txt").write_text("x")

                Harness(lane, self.repo, self.out, on_run).go()
                self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all"), "")

    def test_control_a_temp_folder_inside_the_copy_does_dirty_the_tree(self):
        # makes the check above able to fail: the card's proposed <review copy>/.review-tmp would do this
        (self.repo / ".review-tmp").mkdir()
        (self.repo / ".review-tmp" / "scratch.txt").write_text("x")
        self.assertNotEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all"), "")


class CodexCmdTmpTests(unittest.TestCase):
    def test_without_tmp_the_command_is_unchanged(self):
        out = Path(tempfile.mkdtemp()) / "r.json"
        cmd, _ = review._codex_cmd("/bin/codex", out)
        self.assertNotIn("allow_login_shell=false", cmd)
        self.assertEqual(cmd.count("--add-dir"), 1)

    def test_tmp_adds_a_writable_root_before_the_stdin_marker(self):
        out = Path(tempfile.mkdtemp()) / "r.json"
        tmp = Path(tempfile.mkdtemp())
        cmd, _ = review._codex_cmd("/bin/codex", out, tmp)
        self.assertEqual(cmd[-1], "-")
        self.assertEqual(cmd.count("--add-dir"), 2)
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], str(out.parent.resolve()))


class BriefTextTests(unittest.TestCase):
    def test_run_facts_name_the_temp_folder_only_for_lanes_that_get_one(self):
        self.assertIn("Temp folders:", review._shell_run_facts(BASE, HEAD, "codex", temp_folder=True))
        self.assertNotIn("Temp folders:", review._shell_run_facts(BASE, HEAD, "minimax"))

    def test_reviewer_brief_template_says_where_temp_folders_go(self):
        text = (Path(__file__).resolve().parents[1] / "references" / "reviewer-brief.md").read_text()
        self.assertIn("Temp folders:", text)


if __name__ == "__main__":
    unittest.main()
