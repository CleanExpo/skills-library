"""The Codex review copy gets the candidate's dependencies before the reviewer starts (UNI-3518).

Since UNI-3363 the reviewer runs in a disposable `git clone --shared` copy with no node_modules.
On 21/11/2026 five reviews answered mutation-control, guard-falsification and
clean-environment-suite N/A because the reviewer could not start the test runner ("vitest:
command not found"). These tests hold the runner to four things:

  - after provisioning, the copy can run the fixture's own test command;
  - a lockfile that differs from the candidate's falls back to a clean install;
  - a failed or timed-out install is recorded ("deps not provisioned: <reason>") in what the
    reviewer is told and in the accepted report, never a silent N/A;
  - the candidate is never written, including through the cloned node_modules.

The package manager is a fake `npm` on PATH, so the tests need no network. It installs one
dependency (`dep`) and records where it ran. `node` runs the fixture's test command.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as review  # noqa: E402
import stdin_bytes  # noqa: E402

BASE = "a" * 40
REAL_RUN = subprocess.run
NODE = shutil.which("node")

FAKE_NPM = textwrap.dedent("""\
    #!/usr/bin/env python3
    import os, pathlib, sys, time
    log = os.environ["FAKE_NPM_LOG"]
    with open(log, "a") as fh:
        fh.write(os.getcwd() + "\\t" + " ".join(sys.argv[1:]) + "\\t" + os.environ.get("NODE_ENV", "<unset>") + "\\n")
    if os.environ.get("FAKE_NPM_ESCAPE"):
        # Plays an install script that writes to an absolute path no path check can see.
        pathlib.Path(os.environ["FAKE_NPM_ESCAPE"]).write_text("escaped\\n")
    if sys.argv[1:2] == ["run"]:
        pathlib.Path("BUILT-HERE").write_text("built\\n")
        sys.exit(0)
    if os.environ.get("FAKE_NPM_SLEEP"):
        time.sleep(float(os.environ["FAKE_NPM_SLEEP"]))
    code = int(os.environ.get("FAKE_NPM_EXIT", "0"))
    if code:
        print("npm ERR! fake install failure")
        sys.exit(code)
    nm = pathlib.Path("node_modules")
    (nm / "dep").mkdir(parents=True, exist_ok=True)
    (nm / "dep" / "index.js").write_text("module.exports = 42;\\n")
    (nm / ".package-lock.json").write_text("{}")
""")

TEST_JS = "if (require('dep') !== 42) process.exit(3);\n"


def git(cwd, *args):
    return REAL_RUN(["git", *args], cwd=cwd, text=True, capture_output=True, check=True).stdout


def tree_digest(root: Path) -> dict:
    """Every file under `root` (symlinks as their target text) -> its bytes. The test's own judge."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]:
            p = os.path.join(dirpath, name)
            rel = os.path.relpath(p, root)
            out[rel] = ("link:" + os.readlink(p)) if os.path.islink(p) else Path(p).read_bytes()
    return out


DARWIN = sys.platform == "darwin"


@unittest.skipUnless(NODE and DARWIN, "needs node, and macOS: provisioning runs only under "
                                       "sandbox-exec (off macOS it is refused and recorded, "
                                       "see test_off_macos_nothing_is_provisioned)")
class ReviewCopyDepsTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.root = Path(self.t.name).resolve()
        self.bin = self.root / "fake bin"
        self.bin.mkdir()
        npm = self.bin / "npm"
        npm.write_text(FAKE_NPM)
        npm.chmod(0o755)
        self.log = self.root / "npm.log"
        env = {"PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
               "FAKE_NPM_LOG": str(self.log)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = self.make_repo()
        self.outdir = self.root / "reports"
        self.outdir.mkdir()
        self.out = self.outdir / "report.json"

    def make_repo(self) -> Path:
        repo = self.root / "candi date"          # a space on purpose
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.email", "t@t")
        git(repo, "config", "user.name", "t")
        (repo / ".gitignore").write_text("node_modules/\n")
        (repo / "package.json").write_text(json.dumps(
            {"name": "fixture", "version": "1.0.0", "scripts": {"test": "node test.js"},
             "dependencies": {"dep": "1.0.0"}}))
        (repo / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "v": 1}))
        (repo / "test.js").write_text(TEST_JS)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "fixture")
        return repo

    def install_in_candidate(self):
        """The builder's own install, with a sentinel only the candidate's node_modules has."""
        REAL_RUN(["npm", "ci"], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "node_modules" / "dep" / "CANDIDATE-SENTINEL").write_text("candidate\n")
        self.log.unlink()

    def npm_calls(self) -> list[str]:
        if not self.log.is_file():
            return []
        return [line.split("\t")[0] for line in self.log.read_text().splitlines()]

    def provision(self):
        """provision_review_copy in a real review copy; returns (deps, digest of the copy's files)."""
        with review.review_copy(self.repo, "HEAD", self.out) as copy:
            deps = review.provision_review_copy(self.repo, copy)
            ran = REAL_RUN([NODE, "test.js"], cwd=copy, capture_output=True, text=True)
            copy_files = tree_digest(copy)
        return deps, ran, copy_files

    # ── after provisioning, the copy can run its test command ────────────────
    def test_control_a_bare_copy_cannot_run_the_test_command(self):
        with review.review_copy(self.repo, "HEAD", self.out) as copy:
            ran = REAL_RUN([NODE, "test.js"], cwd=copy, capture_output=True, text=True)
        self.assertNotEqual(ran.returncode, 0, "the fixture's test passes with no install, so it "
                                               "cannot show that provisioning worked")

    def test_the_reviewer_can_run_the_test_command_in_its_copy(self):
        seen = {}

        def reviewer(argv, kw):
            seen["rc"] = REAL_RUN([NODE, "test.js"], cwd=kw["cwd"], capture_output=True).returncode
            seen["brief"] = stdin_bytes.fed_text(kw)

        self.run_lane(reviewer)
        self.assertEqual(seen.get("rc"), 0, "the reviewer's copy could not run `node test.js`")
        self.assertIn("node_modules at .: clean `npm ci`", seen["brief"])

    def test_clean_install_when_the_candidate_has_no_node_modules(self):
        deps, ran, _ = self.provision()
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertTrue(deps.provisioned, deps.lines)
        self.assertEqual(len(self.npm_calls()), 1)
        self.assertFalse((self.repo / "node_modules").exists(), "the install ran in the candidate")

    # ── fast path, and the lockfile-mismatch fallback ────────────────────────
    def test_the_install_does_not_inherit_node_env(self):
        """NODE_ENV=production in the shell made `npm ci` skip devDependencies (UNI-4000)."""
        with mock.patch.dict(os.environ, {"NODE_ENV": "production"}):
            deps, _, _ = self.provision()
        self.assertTrue(deps.provisioned, deps.lines)
        self.assertEqual([line.split("\t")[2] for line in self.log.read_text().splitlines()], ["<unset>"])

    def test_matching_lockfile_clones_the_candidates_node_modules(self):
        self.install_in_candidate()
        probe = self.root / "probe-src"
        probe.mkdir()
        if review._clone_tree(probe, self.root / "probe-dst"):
            self.skipTest("no copy-on-write clone on this filesystem; the fallback tests cover it")
        deps, ran, copy_files = self.provision()
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(self.npm_calls(), [], "a matching lockfile still ran an install")
        self.assertIn("copy-on-write clone", deps.lines[0])
        self.assertIn("node_modules/dep/CANDIDATE-SENTINEL", copy_files)

    def test_a_lockfile_that_differs_falls_back_to_a_clean_install(self):
        self.install_in_candidate()
        # The candidate's working lockfile moves on; the copy is at the committed one.
        (self.repo / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "v": 2}))
        deps, ran, copy_files = self.provision()
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(len(self.npm_calls()), 1, "no clean install ran")
        self.assertFalse(review._is_inside(Path(self.npm_calls()[0]), self.repo),
                         "the clean install ran in the candidate")
        self.assertIn("clean `npm ci`", deps.lines[0])
        self.assertIn("package-lock.json at head differs from the candidate's", deps.lines[0])
        self.assertNotIn("node_modules/dep/CANDIDATE-SENTINEL", copy_files,
                         "the candidate's node_modules was used despite the lockfile mismatch")

    def test_an_unfinished_candidate_install_is_not_cloned(self):
        self.install_in_candidate()
        (self.repo / "node_modules" / ".package-lock.json").unlink()
        deps, ran, copy_files = self.provision()
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertIn("finished-install marker", deps.lines[0])
        self.assertNotIn("node_modules/dep/CANDIDATE-SENTINEL", copy_files)

    def test_a_symlink_back_into_the_candidate_is_not_cloned(self):
        self.install_in_candidate()
        (self.repo / "node_modules" / "escape").symlink_to(self.repo / "test.js")
        deps, ran, copy_files = self.provision()
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(len(self.npm_calls()), 1)
        self.assertNotIn("node_modules/escape", copy_files)

    def test_a_symlink_to_a_folder_above_the_candidate_is_not_cloned(self):
        # Review round 1 (P1): a link to the candidate's PARENT is not "inside" the candidate,
        # yet the candidate is reachable through it, so a write via the copy changed it.
        self.install_in_candidate()
        (self.repo / "node_modules" / "parent-link").symlink_to(self.repo.parent)
        before = (self.repo / "test.js").read_bytes()
        with review.review_copy(self.repo, "HEAD", self.out) as copy:
            deps = review.provision_review_copy(self.repo, copy)
            through = copy / "node_modules" / "parent-link" / self.repo.name / "test.js"
            if through.exists():
                through.write_text("written through the copy\n")
        self.assertEqual((self.repo / "test.js").read_bytes(), before,
                         "a write in the copy reached the candidate")
        self.assertIn("resolves outside the review copy", deps.lines[0])

    # ── review round 2 (P1) and the design change: provisioning cannot write the candidate ──
    def add_linked_package(self):
        """Round 2's reproduction: a committed `file:` package whose folder is a committed symlink
        into the candidate, with a build script and an entrypoint, so provision_steps builds it."""
        real = self.repo / "realpkg"
        real.mkdir()
        (real / "package.json").write_text(json.dumps(
            {"name": "realpkg", "main": "index.js", "scripts": {"build": "echo build"}}))
        (real / "index.js").write_text("module.exports = 1;\n")
        (self.repo / "pkg").symlink_to(real)
        manifest = json.loads((self.repo / "package.json").read_text())
        manifest["dependencies"]["realpkg"] = "file:./pkg"
        (self.repo / "package.json").write_text(json.dumps(manifest))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "linked package")

    def test_a_linked_package_build_cannot_write_the_candidate_on_a_clean_install(self):
        self.add_linked_package()
        before = tree_digest(self.repo)
        deps, _, _ = self.provision()
        self.assertEqual(tree_digest(self.repo), before, "provisioning wrote the candidate")
        self.assertFalse((self.repo / "realpkg" / "BUILT-HERE").exists())
        self.assertTrue(deps.lines[0].startswith("deps not provisioned: "), deps.lines)
        self.assertIn("outside the review copy", deps.lines[0])

    def test_a_linked_package_build_cannot_write_the_candidate_on_the_clone_path(self):
        self.add_linked_package()
        self.install_in_candidate()
        before = tree_digest(self.repo)
        deps, _, _ = self.provision()
        self.assertEqual(tree_digest(self.repo), before, "provisioning wrote the candidate")
        self.assertTrue(deps.lines[0].startswith("deps not provisioned: "), deps.lines)

    def test_an_install_script_writing_into_the_candidate_is_stopped_by_the_sandbox(self):
        escape = self.repo / "escaped.txt"
        with mock.patch.dict(os.environ, {"FAKE_NPM_ESCAPE": str(escape)}):
            deps, _, _ = self.provision()
        self.assertFalse(escape.exists(), "an install step wrote into the candidate")
        self.assertTrue(deps.lines[0].startswith("deps not provisioned: "), deps.lines)

    def test_control_the_escaping_install_script_does_write_when_not_sandboxed(self):
        # Makes the test above able to fail: the same fake npm, run plainly, writes the file.
        escape = self.repo / "escaped.txt"
        REAL_RUN(["npm", "ci"], cwd=self.root, capture_output=True,
                 env=dict(os.environ, FAKE_NPM_ESCAPE=str(escape)))
        self.assertTrue(escape.exists())

    def test_install_scripts_cannot_write_the_candidates_git_directory(self):
        # A builder's candidate is a worktree: its shared git directory sits OUTSIDE the
        # candidate folder, so denying the candidate alone would not cover it.
        wt = self.root / "work tree"
        git(self.repo, "worktree", "add", "-q", "--detach", str(wt))
        common = Path(git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        self.assertFalse(review._is_inside(common, wt), "fixture: the git dir must be outside")
        escape = common / "escaped.txt"
        with mock.patch.dict(os.environ, {"FAKE_NPM_ESCAPE": str(escape)}), \
                review.review_copy(wt, "HEAD", self.out) as copy:
            deps = review.provision_review_copy(wt, copy)
        self.assertFalse(escape.exists(), "an install step wrote the candidate's git directory")
        self.assertTrue(deps.lines[0].startswith("deps not provisioned: "), deps.lines)

    def test_a_sandbox_that_does_not_deny_means_nothing_is_provisioned(self):
        with mock.patch.object(review, "SANDBOX_PROFILE", "(version 1)(allow default)"):
            deps, _, _ = self.provision()
        self.assertEqual(self.npm_calls(), [], "an install ran without a working sandbox")
        self.assertEqual(deps.lines, ["deps not provisioned: the sandbox canary wrote into a "
                                      "protected folder, so the sandbox does not hold"])

    def test_off_macos_nothing_is_provisioned(self):
        with mock.patch.object(review.sys, "platform", "linux"):
            deps, _, _ = self.provision()
        self.assertEqual(self.npm_calls(), [])
        self.assertEqual(deps.lines, ["deps not provisioned: no write-protection sandbox for "
                                      "the candidate on linux"])

    def test_a_symlink_to_any_folder_outside_the_copy_is_not_cloned(self):
        self.install_in_candidate()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.repo / "node_modules" / "out-link").symlink_to(elsewhere)
        deps, ran, copy_files = self.provision()
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertIn("resolves outside the review copy", deps.lines[0])
        self.assertNotIn("node_modules/out-link", copy_files)

    # ── a failed install is reported, never a silent N/A ─────────────────────
    def test_a_failed_install_is_recorded(self):
        with mock.patch.dict(os.environ, {"FAKE_NPM_EXIT": "1"}):
            deps, _, _ = self.provision()
        self.assertFalse(deps.provisioned)
        self.assertTrue(deps.lines[0].startswith("deps not provisioned: node_modules at .: "
                                                 "`npm ci` exited 1"), deps.lines)
        self.assertIn("npm ERR! fake install failure", deps.lines[0])

    def test_a_failed_install_reaches_the_reviewer_and_the_accepted_report(self):
        seen = {}

        def reviewer(argv, kw):
            seen["brief"] = stdin_bytes.fed_text(kw)
            Path(kw["cwd"], "reviewer-report.json").write_text(json.dumps(self.pass_report()))

        with mock.patch.dict(os.environ, {"FAKE_NPM_EXIT": "1"}):
            ok, why = self.run_lane(reviewer)
        self.assertIn("deps not provisioned: node_modules at .: `npm ci` exited 1", seen["brief"])
        self.assertTrue(ok, why)
        stamped = json.loads(self.out.read_text())["review_copy_deps"]
        self.assertFalse(stamped["provisioned"])
        self.assertTrue(stamped["lines"][0].startswith("deps not provisioned: "), stamped)

    def test_an_install_that_runs_too_long_is_stopped_and_recorded(self):
        # The planted install never ends by itself (a day), so provisioning that returns at all
        # was stopped by the install limit; no elapsed time is compared. 120 s is a HANG limit
        # only provisioning with no working limit reaches. On a very slow machine the 2 s may
        # be used up before the install starts: the report then names the same limit.
        got: dict = {}

        def provision():
            got["deps"], _, _ = self.provision()

        with mock.patch.dict(os.environ, {"FAKE_NPM_SLEEP": "86400"}), \
                mock.patch.object(review, "REVIEW_DEPS_TIMEOUT_S", 2):
            worker = threading.Thread(target=provision, daemon=True)
            worker.start()
            worker.join(120)
        self.assertFalse(worker.is_alive(), "HANG: nothing stopped the install")
        deps = got["deps"]
        self.assertRegex(deps.lines[0],
                         r"did not finish within the 2s install limit|the 2s install limit was used up")
        self.assertFalse(deps.provisioned)

    # ── the candidate is never written ───────────────────────────────────────
    def test_a_reviewer_that_edits_the_copys_node_modules_leaves_the_candidate_unchanged(self):
        self.install_in_candidate()
        before = tree_digest(self.repo)

        def reviewer(argv, kw):
            for f in (Path(kw["cwd"]) / "node_modules" / "dep").iterdir():
                f.write_text("planted by the reviewer\n")
            (Path(kw["cwd"]) / "node_modules" / "new-file").write_text("x")

        self.run_lane(reviewer)
        self.assertEqual(tree_digest(self.repo), before)
        self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=all"), "")

    def test_control_the_editing_reviewer_does_change_a_tree_it_writes(self):
        # Makes the test above able to fail: the same edit, made in the candidate, is seen.
        self.install_in_candidate()
        before = tree_digest(self.repo)
        (self.repo / "node_modules" / "dep" / "index.js").write_text("planted by the reviewer\n")
        self.assertNotEqual(tree_digest(self.repo), before)

    # ── scope ────────────────────────────────────────────────────────────────
    def test_a_lockfile_nobody_installed_is_not_installed(self):
        (self.repo / "vendor" / "tool").mkdir(parents=True)
        (self.repo / "vendor" / "tool" / "package.json").write_text('{"name":"tool"}')
        (self.repo / "vendor" / "tool" / "package-lock.json").write_text("{}")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "vendored")
        deps, _, _ = self.provision()
        self.assertEqual([c for c in self.npm_calls() if "vendor" in c], [])
        self.assertEqual(len(deps.lines), 1, deps.lines)

    def test_only_a_vendored_lockfile_needs_no_sandbox_and_is_not_a_failure(self):
        # Discovery P2: with no project selected, the sandbox check ran anyway and could turn a
        # repo with nothing to install into "deps not provisioned".
        for name in ("package-lock.json", "package.json"):
            (self.repo / name).unlink()
        (self.repo / "vendor").mkdir()
        (self.repo / "vendor" / "package-lock.json").write_text("{}")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "vendored only")
        with mock.patch.object(review.Confinement, "problem",
                               side_effect=AssertionError("sandbox checked")):
            deps, _, _ = self.provision()
        self.assertTrue(deps.provisioned, deps.lines)
        self.assertIn("none needed", deps.lines[0])

    def test_a_step_that_cannot_start_is_recorded_not_raised(self):
        with mock.patch.object(review.Confinement, "argv",
                               return_value=[str(self.root / "no-such-sandbox"), "x"]):
            deps, _, _ = self.provision()
        self.assertTrue(deps.lines[0].startswith("deps not provisioned: node_modules at .: "
                                                 "`npm ci` could not start: "), deps.lines)

    def test_anything_unexpected_in_provisioning_is_recorded_not_raised(self):
        with mock.patch.object(review, "_node_projects", side_effect=RuntimeError("boom")):
            deps, _, _ = self.provision()
        self.assertEqual(deps.lines, ["deps not provisioned: provisioning raised RuntimeError: boom"])

    def test_a_repo_with_nothing_to_install_starts_no_process(self):
        (self.repo / "package-lock.json").unlink()
        (self.repo / "package.json").unlink()
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "no node")
        with mock.patch.object(review, "_run_step", side_effect=AssertionError("spawned")):
            deps, _, _ = self.provision()
        self.assertTrue(deps.provisioned)
        self.assertIn("none needed", deps.lines[0])

    # ── helpers ──────────────────────────────────────────────────────────────
    def pass_report(self) -> dict:
        head = git(self.repo, "rev-parse", "HEAD").strip()
        checklist = [{"id": cid, "verdict": "N/A", "evidence": f"read the diff for {cid}",
                      "reason": "deps not provisioned: node_modules at .: `npm ci` exited 1"}
                     if cid not in review.DESK_CHECKLIST_ITEMS else
                     {"id": cid, "verdict": "PASS", "evidence": f"read the diff for {cid}"}
                     for cid in sorted(review.CHECKLIST_IDS)]
        return {"schema": 2, "implementation_agent": "claude", "reviewer_agent": "codex",
                "reviewer_session_id": "s-1", "base_sha": BASE, "head_sha": head,
                "verdict": "PASS", "blocking_findings": [], "checklist": checklist,
                "coverage": {"reviewed": ["test.js"], "not_reviewed": []},
                "reviewed_at": datetime.now(timezone.utc).isoformat()}

    def run_lane(self, reviewer):
        """lane_codex for real, with only the codex process replaced by `reviewer(argv, kw)`."""
        def fake_run(argv, **kw):
            if isinstance(argv, list) and argv and str(argv[0]).endswith("codex"):
                reviewer(argv, kw)
                return subprocess.CompletedProcess(argv, 0, "", "")
            return REAL_RUN(argv, **kw)

        head = git(self.repo, "rev-parse", "HEAD").strip()
        with mock.patch.object(review, "resolve_codex", return_value=("/bin/codex", "test codex")), \
                mock.patch.object(review, "_codex_limit_reached", return_value=None), \
                mock.patch.object(review.subprocess, "run", side_effect=fake_run):
            return review.lane_codex("brief", self.repo, self.out, BASE, head)


@unittest.skipUnless(sys.platform == "darwin", "provisioning runs only under sandbox-exec")
class ReviewCopyPythonTests(unittest.TestCase):
    def test_root_requirements_get_a_venv_beside_the_copy(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t).resolve()
            repo = root / "py repo"
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.email", "t@t")
            git(repo, "config", "user.name", "t")
            (repo / "requirements.txt").write_text("# nothing to fetch: the test runs offline\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "py")
            out = root / "reports" / "report.json"
            with review.review_copy(repo, "HEAD", out) as copy:
                deps = review.provision_review_copy(repo, copy)
                self.assertTrue(deps.provisioned, deps.lines)
                venv = Path(deps.env["VIRTUAL_ENV"])
                self.assertFalse(review._is_inside(venv, copy), "the venv dirties the copy")
                self.assertFalse(review._is_inside(venv, repo))
                prefix = REAL_RUN(["python", "-c", "import sys; print(sys.prefix)"],
                                  env=dict(os.environ, **deps.env), capture_output=True,
                                  text=True).stdout.strip()
                self.assertEqual(Path(prefix).resolve(), venv.resolve())
                self.assertEqual(git(copy, "status", "--porcelain"), "")


if __name__ == "__main__":
    unittest.main()
