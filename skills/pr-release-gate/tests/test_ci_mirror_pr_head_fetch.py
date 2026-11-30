"""A step that only fetches the PR head commit is skipped when that commit is already here.

22/11/2026: RestoreAssist's migration-merge-gate.yml runs
`git fetch --no-tags --depth=1 origin "$HEAD_SHA"` (HEAD_SHA = the PR head sha). The release
gate mirrors CI BEFORE the push, so origin cannot have the head yet and the step failed with
"upload-pack: not our ref", blocking every release. The commit is already in the local repo,
so the fetch drops nothing; anything more than that one fetch still runs as before.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401

FETCH = 'git fetch --no-tags --depth=1 origin "$HEAD_SHA"'
ENV = {"HEAD_SHA": "${{ github.event.pull_request.head.sha }}"}


def _git(d, *args):
    return subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class PrHeadFetchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "a").write_text("1")
        _git(str(self.root), "add", ".")
        _git(str(self.root), "commit", "-qm", "one")
        self.head = _git(str(self.root), "rev-parse", "HEAD")
        (self.root / "a").write_text("2")
        _git(str(self.root), "commit", "-qam", "two")
        self.other = _git(str(self.root), "rev-parse", "HEAD")
        _git(str(self.root), "checkout", "-q", self.head)
        self.absent = "0123456789abcdef0123456789abcdef01234567"

    def _run(self, step, head=None, env=None, before=()):
        head = head or self.head
        ctx = mirror.Ctx(self.root, "b", head, "br", "main")
        files = {k: Path(self._tmp.name) / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        for f in files.values():
            f.write_text("")
        rows = []
        mirror.run_steps("wf", {}, "gate", {"steps": [*before, step]}, self.root, ctx, {},
                         {"PATH": "/usr/bin:/bin", "GITHUB_ENV": str(files["GITHUB_ENV"]),
                          **(env or {})}, files, 30,
                         lambda name, status, detail="", secs=0.0: rows.append((status, detail)))
        return rows[-1]

    def step(self, run=FETCH, env=ENV):
        return {"name": "Fetch the PR head commit", "env": dict(env), "run": run}

    def test_the_restoreassist_step_with_the_head_present_is_skipped_as_setup(self):
        self.assertEqual(self._run(self.step())[0], "SKIP-setup")

    def test_other_plain_spellings_of_the_same_fetch_are_skipped(self):
        for run in ('git fetch --no-tags --depth=1 origin $HEAD_SHA',
                    'git fetch -q --depth 1 origin "${HEAD_SHA}"',
                    'git fetch origin "$HEAD_SHA"',
                    f'git fetch --depth=1 origin {self.head}'):
            with self.subTest(run=run):
                self.assertEqual(self._run(self.step(run))[0], "SKIP-setup")

    def test_the_head_absent_locally_is_not_skipped(self):
        status, _ = self._run(self.step(), head=self.absent)
        self.assertEqual(status, "FAIL")

    def test_anything_more_than_the_fetch_is_not_skipped(self):
        for run in (FETCH + " && curl -s http://127.0.0.1:9/x",
                    FETCH + "; touch /tmp/x",
                    FETCH + " | cat",
                    FETCH + "\ncurl -s http://127.0.0.1:9/x"):
            with self.subTest(run=run):
                self.assertNotEqual(self._run(self.step(run))[0], "SKIP-setup")

    def test_a_workflow_job_or_github_env_that_changes_git_is_never_skipped(self):
        """Review of 41ab9c8a: the real fetch fails under a job-level GIT_DIR; the mirror must
        run it (and so fail it) rather than skip. The skip reads the effective env."""
        for env in ({"GIT_DIR": "/nonexistent"}, {"git_work_tree": "/nonexistent"},
                    {"BASH_ENV": "/nonexistent"}, {"XDG_CONFIG_HOME": "/nonexistent"}):
            with self.subTest(env=env):
                self.assertNotEqual(self._run(self.step(), env=env)[0], "SKIP-setup")
        setter = {"name": "set", "run": 'printf "GIT_DIR=/nonexistent\\n" >> "$GITHUB_ENV"'}
        self.assertEqual(self._run(self.step(), before=[setter])[0], "FAIL")
        self.assertEqual(self._run(self.step(), env={"CI_NOTE": "x"})[0], "SKIP-setup")

    def test_a_line_bash_would_reject_is_never_skipped(self):
        """Review of cadb287b: `"sha'` and `${HEAD_SHA` are bash syntax errors, so GitHub fails
        the step; the mirror must not call them setup. Every skipped spelling parses in bash."""
        bad = (f'git fetch origin "{self.head}\'', f"git fetch origin '{self.head}\"",
               f'git fetch origin "{self.head}', "git fetch origin ${HEAD_SHA",
               'git fetch origin "${HEAD_SHA"', 'git fetch origin "$HEAD_SHA',
               'git fetch origin "$HEAD_SHA\'')
        for run in bad:
            with self.subTest(run=run):
                self.assertNotEqual(subprocess.run(["bash", "-n", "-c", run]).returncode, 0)
                self.assertNotEqual(self._run(self.step(run))[0], "SKIP-setup")
        for run in ('git fetch origin "$HEAD_SHA"', "git fetch origin ${HEAD_SHA}",
                    f"git fetch origin '{self.head}'", f'git fetch origin "{self.head}"'):
            with self.subTest(run=run):
                self.assertEqual(subprocess.run(["bash", "-n", "-c", run]).returncode, 0)
                self.assertEqual(self._run(self.step(run))[0], "SKIP-setup")

    def test_only_the_exact_allow_listed_lines_are_skipped(self):
        """Founder ruling 23/11/2026 (reviews of cadb287b and 75882745): the skip is a literal
        compare against a closed list of strings, not a parse, so text that git or bash
        rejects (`--depth=0`) or that is merely a different spelling is run, never skipped."""
        for run in ('git fetch --no-tags --depth=0 origin "$HEAD_SHA"',   # git: depth 0 invalid
                    'git fetch --no-tags --depth=2 origin "$HEAD_SHA"',
                    'git fetch --no-tags --depth=01 origin "$HEAD_SHA"',
                    'git fetch --no-tags  --depth=1 origin "$HEAD_SHA"',  # double space
                    'git fetch --quiet origin "$HEAD_SHA"',
                    'git fetch --depth=1 --no-tags origin "$HEAD_SHA"',  # other order
                    'git fetch --no-tags --depth=1 origin "$OTHER_SHA"',
                    f'git fetch origin "{self.head}\'',
                    'git fetch origin ${HEAD_SHA'):
            with self.subTest(run=run):
                self.assertNotEqual(self._run(self.step(run, {**ENV, "OTHER_SHA": self.head}))[0],
                                    "SKIP-setup")
        self.assertEqual(self._run(self.step(FETCH))[0], "SKIP-setup")

    def test_a_different_sha_ref_or_remote_is_not_skipped(self):
        for run, env in ((FETCH, {"HEAD_SHA": self.other}),
                         (f"git fetch origin {self.other}", ENV),
                         ("git fetch origin main", ENV),
                         ('git fetch origin "$HEAD_SHA:refs/heads/x"', ENV),
                         ('git fetch evil "$HEAD_SHA"', ENV),
                         ("git fetch origin $HEAD_SHA}", ENV),  # valid bash, a different word
                         ('git fetch --upload-pack=x origin "$HEAD_SHA"', ENV),
                         ("git fetch origin '$HEAD_SHA'", ENV)):
            with self.subTest(run=run, env=env):
                self.assertNotEqual(self._run(self.step(run, env))[0], "SKIP-setup")


if __name__ == "__main__":
    unittest.main()
