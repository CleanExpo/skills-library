"""Shell review lanes get a writable temp folder that cannot dirty the reviewed tree (12/11/2026).

Board card 1PCT-CODEX-REVIEW-TMPDIR-INSIDE-WORKTREE: a Codex review could not make temp folders
(mkdtemp EPERM), so mutation-control, guard-falsification and clean-env came back N/A. Reproduced
against the real sandbox: Codex runs each command through `zsh -lc`, whose profile resets TMPDIR to
a folder outside the sandbox's writable roots. The fix is one helper (lane_environment) both live
lanes call, plus `-c allow_login_shell=false` on the Codex command.

    python3 skills/pr-release-gate/tests/test_review_lane_tmpdir.py     (exit 1 on any failure)

What these tests do NOT prove: that the real Codex sandbox accepts the folder. That was probed by hand
against codex-cli 0.167.1 (see the board card); a unit test that env["TMPDIR"] was passed can pass
while the sandbox still denies. At run time the real guard is _codex_tmp_preflight (a short real Codex
run whose result is read from files on disk); the tests below only pin how it judges and that the chain
calls it. Cursor: probed 12/11/2026, its shell also resets $TMPDIR but it is not sandboxed, so temp
creation works and lands outside the repository; the brief therefore names the literal folder.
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
import stdin_bytes  # noqa: E402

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


def overlaps(a, b):
    """The test's own judge of 'one folder is, or sits inside, the other' (not the runner's)."""
    a, b = os.path.realpath(a), os.path.realpath(b)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep) or b.startswith(a.rstrip(os.sep) + os.sep)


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
        head = git(self.repo, "rev-parse", "HEAD").strip()   # the review copy is made at a real commit
        with mock.patch.object(review, "which", return_value=exe), \
                mock.patch.object(review, "resolve_codex", return_value=(exe, "test codex")), \
                mock.patch.object(review, "_codex_limit_reached", return_value=None), \
                mock.patch.object(review.subprocess, "run", side_effect=fake_run):
            return getattr(review, self.lane)("brief", self.repo, self.out, BASE, head)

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
        brief = stdin_bytes.fed_text(kw)
        self.assertIn("Temp folders:", brief)
        self.assertIn(str(tmp), brief, "the brief must name the literal folder")

    def test_cursor_lane_gets_a_writable_temp_folder(self):
        h = self.check_lane_env("lane_cursor")
        argv, kw = h.lane_calls()[0]
        tmp = Path(kw["env"]["TMPDIR"])
        self.assertIn("Temp folders:", argv[-1])
        # probed 12/11/2026: Cursor's shell resets $TMPDIR (login profile), so the brief must give the
        # literal path and the export, not only say "TMPDIR is set"
        self.assertIn(str(tmp), argv[-1])
        self.assertIn("export TMPDIR=", argv[-1])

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


class CandidateStaysUnchangedTests(unittest.TestCase):
    """UNI-3363 (12/11/2026): a Codex review reformatted 1,101 files of the builder's worktree and
    wrote its report into the repo root. The reviewer now runs in a disposable copy at head; the
    candidate (the worktree passed as --repo) must come back byte-for-byte as it went in."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name).resolve()
        self.repo = make_repo(self.root)
        self.outdir = self.root / "reports"
        self.outdir.mkdir()
        self.out = self.outdir / "report.json"
        self.addCleanup(self.t.cleanup)

    def assert_candidate_unchanged(self):
        self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all", "--ignored"), "")
        self.assertEqual((self.repo / "a.txt").read_bytes(), b"a\n")
        self.assertEqual(len(git(self.repo, "worktree", "list", "--porcelain").split("worktree ")) - 1, 1,
                         "a review copy is still registered against the candidate")

    @staticmethod
    def formatter(argv, kw):
        """Plays the 12/11 reviewer: rewrites a tracked file, plants a file and drops its report,
        all relative to the directory it was started in."""
        cwd = Path(kw["cwd"])
        (cwd / "a.txt").write_text("A, reformatted\n")
        (cwd / "reviewer-evidence").mkdir()
        (cwd / "reviewer-evidence" / "log.txt").write_text("mutant run\n")
        (cwd / "reviewer-report.json").write_text("{}")

    def test_a_reviewer_that_rewrites_files_leaves_the_candidate_clean(self):
        Harness("lane_codex", self.repo, self.out, self.formatter).go()
        self.assert_candidate_unchanged()

    def test_the_reviewer_runs_in_a_copy_at_head_that_is_removed_afterwards(self):
        seen = {}

        def on_run(argv, kw):
            cwd = Path(kw["cwd"])
            seen["cwd"] = cwd
            seen["head"] = git(cwd, "rev-parse", "HEAD").strip()

        Harness("lane_codex", self.repo, self.out, on_run).go()
        self.assertFalse(overlaps(seen["cwd"], self.repo), seen["cwd"])
        self.assertEqual(seen["head"], git(self.repo, "rev-parse", "HEAD").strip())
        self.assertFalse(seen["cwd"].exists(), "the review copy was not removed")
        self.assertEqual([p for p in self.outdir.iterdir() if p.name.startswith("review-copy-")], [])

    def test_the_reviewers_evidence_and_refused_report_are_kept_beside_out(self):
        h = Harness("lane_codex", self.repo, self.out, self.formatter)
        ok, why = h.go()
        self.assertFalse(ok)
        self.assertIn("report written but rejected", why)
        ev = self.outdir / "report-evidence"
        self.assertEqual((ev / "reviewer-evidence" / "log.txt").read_text(), "mutant run\n")
        self.assertEqual((ev / "reviewer-report.rejected.json").read_text(), "{}")

    def test_the_preflight_also_runs_in_a_copy(self):
        def fake_run(argv, **kw):
            if isinstance(argv, list) and argv and str(argv[0]).startswith("git"):
                return REAL_RUN(argv, **kw)
            self.formatter(argv, kw)
            return subprocess.CompletedProcess(argv, 0, "DONE", "")

        with mock.patch.object(review, "resolve_codex", return_value=("/bin/codex", "test codex")), \
                mock.patch.object(review.subprocess, "run", side_effect=fake_run):
            review._codex_tmp_preflight(self.repo, self.out)
        self.assert_candidate_unchanged()

    def test_no_copy_means_the_reviewer_is_not_launched(self):
        # fail closed: never fall back to running in the candidate
        h = Harness("lane_codex", self.repo, self.out)
        with mock.patch.object(review, "review_copy", side_effect=review.ReviewTempError("no copy")):
            ok, why = h.go()
        self.assertFalse(ok)
        self.assertIn("codex not launched: no copy", why)
        self.assertEqual(h.lane_calls(), [])

    def test_a_head_that_is_not_a_commit_is_refused_before_launch(self):
        calls = []
        with mock.patch.object(review, "resolve_codex", return_value=("/bin/codex", "test codex")), \
                mock.patch.object(review.subprocess, "run",
                                  side_effect=lambda a, **k: REAL_RUN(a, **k) if str(a[0]) == "git"
                                  else calls.append(a)):
            ok, why = review.lane_codex("brief", self.repo, self.out, BASE, "c" * 40)
        self.assertFalse(ok)
        self.assertIn("codex not launched", why)
        self.assertEqual(calls, [])
        self.assert_candidate_unchanged()

    def test_control_the_fake_reviewer_does_dirty_a_tree_it_is_started_in(self):
        # makes the clean-tree checks above able to fail: the same fake, run in the candidate
        self.formatter([], {"cwd": str(self.repo)})
        self.assertNotEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all"), "")


class CodexWritableRootsTests(unittest.TestCase):
    """UNI-3363: no Codex launch, preflight or review, may be started in the candidate or be given
    a writable root (--add-dir) that is, sits inside, or contains the candidate. A cwd-relative fake
    cannot catch an absolute-path write, so the sandbox argv itself is checked."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name).resolve()
        self.repo = make_repo(self.root)
        self.addCleanup(self.t.cleanup)

    def outs(self):
        yield "out next to the candidate", self.root / "reports" / "report.json"
        yield "out folder that contains the candidate", self.root / "report.json"

    def launches(self, out):
        seen, results = [], []

        def fake_run(argv, **kw):
            if isinstance(argv, list) and argv and str(argv[0]).startswith("git"):
                return REAL_RUN(argv, **kw)
            seen.append((list(argv), Path(kw["cwd"])))
            return subprocess.CompletedProcess(argv, 1, "", "")

        head = git(self.repo, "rev-parse", "HEAD").strip()
        with mock.patch.object(review, "resolve_codex", return_value=("/bin/codex", "test codex")), \
                mock.patch.object(review, "_codex_limit_reached", return_value=None), \
                mock.patch.object(review.subprocess, "run", side_effect=fake_run):
            results.append(review._codex_tmp_preflight(self.repo, out))
            results.append(review.lane_codex("brief", self.repo, out, BASE, head))
        self.results = results
        return seen

    def test_default_in_tree_out_is_refused_before_any_launch(self):
        # Everything the runner writes goes at or beside --out; in the candidate it would dirty it.
        seen = self.launches(self.repo / "reviewer-report.json")
        self.assertEqual(seen, [], "codex was launched with --out inside the candidate")
        self.assertIn("inside the candidate", self.results[0])
        self.assertFalse(self.results[1][0])
        self.assertIn("inside the candidate", self.results[1][1])
        self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all"), "")

    def test_no_launch_can_write_the_candidate(self):
        for label, out in self.outs():
            with self.subTest(out=label):
                seen = self.launches(out)
                self.assertEqual(len(seen), 2, "expected one preflight and one review launch")
                for argv, cwd in seen:
                    self.assertFalse(overlaps(cwd, self.repo), f"started in {cwd}")
                    roots = [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"]
                    for r in roots:
                        self.assertFalse(overlaps(Path(r), self.repo),
                                         f"--add-dir {r} lets the sandbox write the candidate")
                    self.assertEqual(argv[argv.index("--sandbox") + 1], "workspace-write")
                self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all"), "")

    def test_a_temp_folder_that_overlaps_the_candidate_is_refused(self):
        with self.assertRaises(review.ReviewTempError):
            review._codex_cmd("/bin/codex", self.root / "r" / "o.json", self.repo / "tmp", protect=self.repo)

    def test_the_candidate_must_be_named_on_every_command(self):
        # a caller that forgets the candidate cannot get a command that might write it
        with self.assertRaises(TypeError):
            review._codex_cmd("/bin/codex", self.repo / "reviewer-report.json")

    def test_an_out_folder_inside_the_candidate_is_never_a_writable_root(self):
        cmd, _ = review._codex_cmd("/bin/codex", self.repo / "sub" / "r.json", protect=self.repo)
        self.assertNotIn("--add-dir", cmd)

    def test_main_refuses_an_out_inside_the_repo(self):
        head = git(self.repo, "rev-parse", "HEAD").strip()
        brief = self.root / "brief.md"
        brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief\n")
        p = REAL_RUN([sys.executable, str(SCRIPTS / "independent_review.py"), "--brief", str(brief),
                      "--base", head, "--head", head, "--repo", str(self.repo),
                      "--out", str(self.repo / "reviewer-report.json"), "--lane", "codex",
                      "--skip-discovery", "test"], capture_output=True, text=True, timeout=120,
                     # no codex on PATH: if the refusal ever regresses, no real model is called
                     env={**os.environ, "PATH": "/usr/bin:/bin"})
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("inside the candidate", p.stdout)


class CodexLaneLeftoverTests(unittest.TestCase):
    """Discovery round findings on UNI-3363: a report must never be lost, and never be stale."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name).resolve()
        self.repo = make_repo(self.root)
        self.outdir = self.root / "reports"
        self.outdir.mkdir()
        self.out = self.outdir / "report.json"
        self.addCleanup(self.t.cleanup)

    def test_a_report_written_before_a_timeout_is_kept(self):
        def times_out(argv, kw):
            (Path(kw["cwd"]) / "reviewer-report.json").write_text('{"half": true}')
            raise subprocess.TimeoutExpired("codex", 3600)

        ok, why = Harness("lane_codex", self.repo, self.out, times_out).go()
        self.assertFalse(ok)
        self.assertIn("timed out", why)
        self.assertFalse(self.out.exists(), "an unvalidated report must not become the verdict")
        kept = self.outdir / "report-evidence" / "reviewer-report.unvalidated.json"
        self.assertEqual(kept.read_text(), '{"half": true}')
        self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all"), "")

    def test_a_report_already_at_out_is_refused_not_judged(self):
        self.out.write_text("{}")
        h = Harness("lane_codex", self.repo, self.out)
        ok, why = h.go()
        self.assertFalse(ok)
        self.assertIn("earlier run", why)
        self.assertEqual(h.lane_calls(), [])
        self.assertEqual(self.out.read_text(), "{}")


class CodexCmdTmpTests(unittest.TestCase):
    def test_without_tmp_the_command_is_unchanged(self):
        out = Path(tempfile.mkdtemp()) / "r.json"
        cmd, _ = review._codex_cmd("/bin/codex", out, protect=Path(tempfile.mkdtemp()))
        self.assertNotIn("allow_login_shell=false", cmd)
        self.assertEqual(cmd.count("--add-dir"), 1)

    def test_tmp_adds_a_writable_root_before_the_stdin_marker(self):
        out = Path(tempfile.mkdtemp()) / "r.json"
        tmp = Path(tempfile.mkdtemp())
        cmd, _ = review._codex_cmd("/bin/codex", out, tmp, protect=Path(tempfile.mkdtemp()))
        self.assertEqual(cmd[-1], "-")
        self.assertEqual(cmd.count("--add-dir"), 2)
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], str(out.parent.resolve()))


class CodexPreflightTests(unittest.TestCase):
    """The behavioural guard: a short real Codex run must really make temp folders and find tools.

    The verdict comes from FILES in the runner's temp folder, never from what the model says. The
    real-Codex runs (12/11/2026, codex-cli 0.167.1) are recorded on the board card: as shipped the
    preflight passed in 10 s; with `-c allow_login_shell=false` removed it failed naming the cause."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name).resolve()
        self.repo = make_repo(self.root)
        self.outdir = self.root / "reports"
        self.outdir.mkdir()
        self.out = self.outdir / "report.json"
        self.addCleanup(self.t.cleanup)
        self.argvs = []

    def run_preflight(self, behaviour):
        """behaviour(nonce, tmp) plays the reviewer: what it leaves in the runner's temp folder."""
        def fake_run(argv, **kw):
            if isinstance(argv, list) and argv and str(argv[0]).startswith("git"):
                return REAL_RUN(argv, **kw)
            self.argvs.append((argv, kw))
            nonce = stdin_bytes.fed_text(kw).split("preflight-")[1].split('"')[0]
            behaviour(nonce, Path(kw["env"]["TMPDIR"]))
            return subprocess.CompletedProcess(argv, 0, "DONE", "")

        with mock.patch.object(review, "resolve_codex", return_value=("/bin/codex", "test codex")), \
                mock.patch.object(review.subprocess, "run", side_effect=fake_run):
            return review._codex_tmp_preflight(self.repo, self.out)

    @staticmethod
    def good(nonce, tmp, tools=("node", "python3", "git")):
        (tmp / f"preflight-{nonce}").mkdir()
        (tmp / "node-AbC123").mkdir()
        (tmp / f"tools-{nonce}.txt").write_text("".join(f"/usr/bin/{t}\n" for t in tools))

    def test_passes_when_the_reviewer_really_made_the_folders_and_found_the_tools(self):
        self.assertIsNone(self.run_preflight(self.good))

    def test_runs_codex_with_the_same_flags_the_review_gets(self):
        self.run_preflight(self.good)
        argv, kw = self.argvs[0]
        tmp = Path(kw["env"]["TMPDIR"])
        pairs = [(argv[i], argv[i + 1]) for i in range(len(argv) - 1)]
        self.assertIn(("-c", "allow_login_shell=false"), pairs)
        self.assertIn(("--add-dir", str(tmp)), pairs)
        self.assertEqual(argv[-1], "-")

    def test_fails_when_the_model_says_done_but_nothing_was_created(self):
        # the model's words are not evidence: this is the control that makes the guard able to fail
        why = self.run_preflight(lambda nonce, tmp: None)
        self.assertIn("the temp-folder preflight failed", why)
        self.assertIn("mkdir", why)
        self.assertIn("Node mkdtemp", why)
        self.assertIn("tools resolved []", why)

    def test_fails_when_a_tool_does_not_resolve(self):
        why = self.run_preflight(lambda n, t: self.good(n, t, tools=("node", "git")))
        self.assertIn("tools resolved ['node', 'git']", why)

    def test_fails_when_node_cannot_make_its_folder(self):
        def behaviour(nonce, tmp):
            self.good(nonce, tmp)
            (tmp / "node-AbC123").rmdir()
        self.assertIn("Node mkdtemp", self.run_preflight(behaviour))

    def test_timeout_is_a_reason_not_a_pass(self):
        def codex_times_out(argv, **kw):   # git (the review copy) runs for real; codex times out
            if str(argv[0]) == "git":
                return REAL_RUN(argv, **kw)
            raise subprocess.TimeoutExpired("codex", 1)

        with mock.patch.object(review, "resolve_codex", return_value=("/bin/codex", "test codex")), \
                mock.patch.object(review.subprocess, "run", side_effect=codex_times_out):
            why = review._codex_tmp_preflight(self.repo, self.out)
        self.assertIn("timed out", why)

    def test_no_codex_on_path_is_a_reason(self):
        empty = self.root / "empty bin"
        empty.mkdir()
        absent = (str(self.root / "absent one"), str(self.root / "absent two"))
        for known, reason in (((), "codex not on PATH"),
                              (absent, f"codex not on PATH (also searched {absent[0]}, {absent[1]})")):
            with self.subTest(known=known), mock.patch.dict(os.environ, {"PATH": str(empty)}), \
                    mock.patch.object(review, "CODEX_KNOWN_DIRS", known):
                self.assertEqual(review._codex_tmp_preflight(self.repo, self.out), reason)

    def test_leaves_nothing_behind(self):
        self.run_preflight(self.good)
        self.assertEqual(list(self.outdir.iterdir()), [], "preflight left files next to --out")
        self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all"), "")
        tmp = Path(self.argvs[0][1]["env"]["TMPDIR"])
        self.assertFalse(tmp.exists())

    def test_checked_lane_does_not_launch_the_review_when_the_preflight_fails(self):
        with mock.patch.object(review, "_codex_tmp_preflight", return_value="no folder"), \
                mock.patch.object(review, "lane_codex") as lane:
            ok, why = review.lane_codex_checked("b", self.repo, self.out, BASE, HEAD)
        self.assertFalse(ok)
        self.assertIn("codex not launched: no folder", why)
        lane.assert_not_called()

    def test_checked_lane_runs_the_review_when_the_preflight_passes(self):
        with mock.patch.object(review, "_codex_tmp_preflight", return_value=None), \
                mock.patch.object(review, "lane_codex", return_value=(True, "ok")) as lane:
            self.assertEqual(review.lane_codex_checked("b", self.repo, self.out, BASE, HEAD), (True, "ok"))
        lane.assert_called_once()

    def test_the_chain_runs_the_checked_lane(self):
        # without this the preflight exists but the real chain never calls it
        self.assertIs(review._LANE_FUNCS["codex"], review.lane_codex_checked)
        self.assertIn(("codex", review.lane_codex_checked), review.LANES)


class BriefTextTests(unittest.TestCase):
    def test_run_facts_name_the_temp_folder_only_for_lanes_that_get_one(self):
        text = review._shell_run_facts(BASE, HEAD, "codex", temp_folder="/some where/tmp")
        self.assertIn("Temp folders:", text)
        self.assertIn("/some where/tmp", text)
        self.assertNotIn("Temp folders:", review._shell_run_facts(BASE, HEAD, "minimax"))

    def test_the_export_line_in_the_run_facts_treats_the_folder_as_text_not_shell(self):
        """Review of 9574a9a1 (P1): the folder path sat inside double quotes in a line the reviewer is told
        to run, so `$(...)`, backticks and `"` in a --out parent ran as shell. The generated line is
        extracted from the real run facts and executed with a shell: the shell must see the path as one
        literal word, and no side effect may happen."""
        import re
        names = ["a$(touch PWNED)b", "a`touch PWNED`b", 'a"; touch PWNED; "b', "it's", "sp ace",
                 "$HOME", "a\\b", "x*y", "line\nbreak", "plain"]
        with tempfile.TemporaryDirectory() as t:
            for name in names:
                folder = f"{t}/{name}"
                facts = review._shell_run_facts(BASE, HEAD, "codex", temp_folder=folder)
                m = re.search(r"run `(export TMPDIR=.*?)` before commands", facts, re.S)
                self.assertIsNotNone(m, name)
                got = REAL_RUN(["sh", "-c", m.group(1) + ' && printf %s "$TMPDIR|$TMP|$TEMP"'], cwd=t,
                               text=True, capture_output=True)
                self.assertEqual(got.returncode, 0, (name, got.stderr))
                self.assertEqual(got.stdout, f"{folder}|{folder}|{folder}", name)
                self.assertFalse((Path(t) / "PWNED").exists(), f"the path ran as shell: {name!r}")

    def test_reviewer_brief_template_says_where_temp_folders_go(self):
        text = (Path(__file__).resolve().parents[1] / "references" / "reviewer-brief.md").read_text()
        self.assertIn("Temp folders:", text)


if __name__ == "__main__":
    unittest.main()
