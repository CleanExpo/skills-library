"""A job that checks out its own repository can read origin, with no credential.

UNI-3697, 01/12/2026: three Unite-Group steps failed in the mirror with `could not read
Username for 'https://github.com': Device not configured`. actions/checkout leaves a
sign-in in the checkout, so on GitHub a later `git fetch origin` works. The mirror gives
each job an empty HOME and recorded checkout as setup without that sign-in, so the same
steps failed once the repository stopped being readable by anyone.

Here the "private" origin is a dead URL that only the host's own HOME can reach (an
insteadOf in that HOME), which is what a founder sign-in is to the mirror: absent from the
job.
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
import ci_mirror as mirror  # noqa: E402

# Nothing listens on port 1, so an origin that is not answered locally fails at once and no
# case depends on the network. GIT_SSH_COMMAND does the same for the ssh spelling.
URL = "https://127.0.0.1:1/acme/widget.git"
NO_SSH = {"GIT_SSH_COMMAND": "false"}
CHECKOUT = {"uses": "actions/checkout@v4", "with": {"fetch-depth": 0}}
# --depth=1 leaves the clone shallow, so the mirror's own unshallow repair runs after it.
# Two-dot diff: a depth-1 fetch cuts the history a three-dot diff would need, from any origin.
COMPARE = {"name": "Compare with the base",
           "run": 'git fetch origin "${{ github.base_ref }}" --depth=1\n'
                  'git diff --stat "origin/${{ github.base_ref }}" HEAD'}


def _git(d, *args):
    return subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t",
                           *args], check=True, capture_output=True, text=True).stdout.strip()


class CheckoutOriginTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # A space and a bracket: both are in real paths, and `[` is special to includeIf.
        base = Path(os.path.realpath(tmp.name)) / "a space [x]"
        self.host_home = base / "host-home"
        self.host_home.mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"HOME": str(self.host_home),
                                           "USERPROFILE": str(self.host_home)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME"):
            os.environ.pop(name, None)
        self.addCleanup(mirror.discard_scratch)

        self.repo = base / "repo"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        _git(self.repo, "checkout", "-q", "-b", "main")
        self._commit("a", "1")
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self._commit("b", "1")
        self.head = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "main")
        self._commit("c", "1")
        self.base_sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "tag", "-a", "v1", "-m", "v1")

        self.origin = base / "real" / "acme" / "widget.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.repo), str(self.origin)], check=True)
        (self.host_home / ".gitconfig").write_text(
            f'[url "{self.origin.as_posix()}"]\n\tinsteadOf = {URL}\n', encoding="utf-8")
        _git(self.repo, "remote", "add", "origin", URL)
        _git(self.repo, "fetch", "-q", "origin")  # the host can; its refs are now current
        # Older Git does not add origin/HEAD on a fetch; set it so every version starts alike.
        _git(self.repo, "remote", "set-head", "origin", "main")
        # The release gate mirrors in a detached, linked checkout of the real repository.
        self.checkout = base / "mirror checkout"
        _git(self.repo, "worktree", "add", "-q", "--detach", str(self.checkout), self.head)

    def _commit(self, name, text):
        (self.repo / name).write_text(text)
        _git(self.repo, "add", name)
        _git(self.repo, "commit", "-qm", name)

    def _job(self, *steps):
        self.ctx = mirror.Ctx(self.checkout, self.base_sha, self.head, "feature", "main")
        rows = []
        job = {"env": dict(NO_SSH), "steps": list(steps)}
        mirror._run_job_body("wf", {}, "job", job, self.checkout, self.ctx, [], rows,
                             lambda name, status, detail="", secs=0.0:
                             rows.append({"step": name, "status": status, "detail": detail}))
        return rows

    def _statuses(self, rows):
        return [r["status"] for r in rows]

    def _origin_refs(self):
        return _git(self.origin, "for-each-ref")

    def _redirect_file(self):
        return Path(self.ctx.job_home) / ".ci-mirror-origin.gitconfig"

    # The reported fault.
    def test_a_checkout_job_reads_its_origin_without_a_sign_in(self):
        tracked = _git(self.repo, "for-each-ref", "refs/remotes", "refs/tags", "refs/heads")
        config = _git(self.repo, "config", "--local", "--list")
        host = (self.host_home / ".gitconfig").read_text()
        rows = self._job(CHECKOUT, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)
        self.assertEqual(_git(self.repo, "rev-parse", "--is-shallow-repository"), "false")
        self.assertEqual(_git(self.repo, "for-each-ref", "refs/remotes", "refs/tags",
                              "refs/heads"), tracked)
        self.assertEqual(_git(self.repo, "config", "--local", "--list"), config)
        self.assertEqual((self.host_home / ".gitconfig").read_text(), host)

    def test_what_origin_answers_is_what_the_repository_holds(self):
        step = {"name": "read", "run":
                f'test "$(git ls-remote origin refs/heads/main | cut -f1)" = {self.base_sha}\n'
                "git ls-remote --exit-code origin refs/tags/v1\n"
                "git fetch --prune --tags origin\n"
                "git rev-parse --verify refs/tags/v1\n"
                f"git fetch origin {self.base_sha}\n"
                "test \"$(git ls-remote origin refs/heads/never-fetched | wc -l)\" -eq 0"}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

    def test_a_ref_moved_during_the_job_is_not_rewound(self):
        """Another session may fetch, add or prune while a job runs. A fetch from a stale
        stand-in would write the old values back into the shared repository's refs."""
        newer = _git(self.repo, "commit-tree", f"{self.base_sha}^{{tree}}", "-p", self.base_sha,
                     "-m", "newer")
        _git(self.repo, "update-ref", "refs/remotes/origin/gone", self.base_sha)
        elsewhere = {"name": "another session", "run":
                     f"git update-ref refs/remotes/origin/main {newer}\n"
                     f"git update-ref refs/remotes/origin/added {newer}\n"
                     "git update-ref -d refs/remotes/origin/gone"}
        fetch = {"name": "fetch", "run": "git fetch origin"}
        rows = self._job(CHECKOUT, elsewhere, fetch)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS", "PASS"], rows)
        self.assertEqual(
            _git(self.repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/remotes"),
            f"refs/remotes/origin/HEAD {newer}\n"
            f"refs/remotes/origin/added {newer}\n"
            f"refs/remotes/origin/feature {self.head}\n"
            f"refs/remotes/origin/main {newer}")

    def test_a_fetch_does_not_add_origin_head(self):
        _git(self.repo, "remote", "set-head", "origin", "--delete")
        rows = self._job(CHECKOUT, {"name": "fetch", "run": "git fetch origin"})
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)
        self.assertNotIn("origin/HEAD", _git(self.repo, "for-each-ref", "refs/remotes"))

    def test_naming_this_repository_or_an_ssh_origin_is_answered_too(self):
        named = {"uses": "actions/checkout@v4",
                 "with": {"repository": "${{ github.repository }}", "persist-credentials": True}}
        with self.subTest("repository names this one"):
            self.assertEqual(self._statuses(self._job(named, COMPARE)), ["SKIP-setup", "PASS"])
        with self.subTest("ssh origin"):
            ssh = "git@127.0.0.1:acme/widget.git"
            _git(self.repo, "remote", "set-url", "origin", ssh)
            (self.host_home / ".gitconfig").write_text(
                f'[url "{self.origin.as_posix()}"]\n\tinsteadOf = {ssh}\n', encoding="utf-8")
            self.assertEqual(self._statuses(self._job(CHECKOUT, COMPARE)), ["SKIP-setup", "PASS"])

    # Everything that must stay as it was.
    def test_without_a_checkout_step_the_read_still_fails(self):
        self.assertEqual(self._statuses(self._job(COMPARE)), ["FAIL"])

    def test_persist_credentials_false_leaves_origin_unreachable(self):
        for value in (False, "false"):
            with self.subTest(value=value):
                step = {"uses": "actions/checkout@v4", "with": {"persist-credentials": value}}
                self.assertEqual(self._statuses(self._job(step, COMPARE)), ["SKIP-setup", "FAIL"])

    def test_checking_out_another_repository_leaves_origin_unreachable(self):
        step = {"uses": "actions/checkout@v4", "with": {"repository": "acme/other"}}
        self.assertEqual(self._statuses(self._job(step, COMPARE)), ["SKIP-setup", "FAIL"])

    def test_a_push_is_refused_and_the_real_origin_is_unchanged(self):
        before = self._origin_refs()
        for pushurl in (None, URL):
            with self.subTest(pushurl=pushurl):
                if pushurl:
                    _git(self.repo, "config", "remote.origin.pushurl", pushurl)
                rows = self._job(CHECKOUT, {"name": "push", "run":
                                            "git push origin HEAD:refs/heads/pushed"})
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
                self.assertEqual(self._origin_refs(), before)

    def test_only_this_checkout_is_redirected(self):
        step = {"name": "other", "run":
                'git init -q "$RUNNER_TEMP/other"\n'
                f'git -C "$RUNNER_TEMP/other" remote add origin {URL}\n'
                f'test "$(git -C "$RUNNER_TEMP/other" ls-remote --get-url origin)" = {URL}\n'
                f'test "$(git ls-remote --get-url origin)" != {URL}'}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

    def test_an_origin_url_naming_a_user_is_left_alone(self):
        url = URL.replace("https://", "https://someone@")
        _git(self.repo, "remote", "set-url", "origin", url)
        rows = self._job(CHECKOUT, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        self.assertFalse(self._redirect_file().exists())

    def test_a_local_path_origin_is_left_alone(self):
        _git(self.repo, "remote", "set-url", "origin", str(self.origin))
        rows = self._job(CHECKOUT, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)
        self.assertFalse(self._redirect_file().exists())

    def test_a_stand_in_that_cannot_be_built_fails_the_checkout_step(self):
        real = mirror.git

        def broken(root, *args):
            if "--git-common-dir" in args:
                raise subprocess.CalledProcessError(128, args, stderr="boom")
            return real(root, *args)

        with mock.patch.object(mirror, "git", broken):
            rows = self._job(CHECKOUT)
        self.assertEqual(self._statuses(rows), ["FAIL"], rows)
        self.assertIn("origin", rows[0]["detail"])

    def test_a_second_checkout_step_sets_the_redirect_up_once(self):
        rows = self._job(CHECKOUT, CHECKOUT, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "SKIP-setup", "PASS"], rows)
        config = (Path(self.ctx.job_home) / ".gitconfig").read_text()
        self.assertEqual(config.count(self._redirect_file().name), 1, config)

    def test_a_repository_with_no_origin_is_left_alone(self):
        _git(self.repo, "remote", "remove", "origin")
        rows = self._job(CHECKOUT)
        self.assertEqual(self._statuses(rows), ["SKIP-setup"], rows)
        self.assertFalse(self._redirect_file().exists())

    def test_a_stand_in_that_cannot_be_refreshed_fails_that_step(self):
        real, calls = mirror.sync_stand_in, []

        def second_call_breaks(root, stand_in):
            calls.append(stand_in)
            if len(calls) > 1:
                raise OSError("boom")
            real(root, stand_in)

        with mock.patch.object(mirror, "sync_stand_in", second_call_breaks):
            rows = self._job(CHECKOUT, {"name": "later", "run": "true"})
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        self.assertIn("refresh", rows[1]["detail"])


    def test_a_branch_replaced_by_a_folder_of_branches_is_followed(self):
        _git(self.repo, "update-ref", "refs/remotes/origin/topic", self.base_sha)
        swap = {"name": "another session", "run":
                "git update-ref -d refs/remotes/origin/topic\n"
                f"git update-ref refs/remotes/origin/topic/two {self.base_sha}"}
        read = {"name": "read", "run":
                "git fetch origin\n"
                "git ls-remote --exit-code origin refs/heads/topic/two"}
        rows = self._job(CHECKOUT, swap, read)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS", "PASS"], rows)

    def test_the_scratch_sweeper_knows_the_stand_in_folder(self):
        self._job(CHECKOUT)
        name = self.ctx.origin_stand_in.parents[1].name  # <scratch>/<owner>/<repo>.git
        self.assertTrue(mirror.SCRATCH_NAME.fullmatch(name), name)

    def test_without_a_job_home_nothing_is_set_up(self):
        ctx = mirror.Ctx(self.checkout, self.base_sha, self.head, "feature", "main")
        self.assertEqual(mirror.answer_origin_reads(self.checkout, ctx), "")

if __name__ == "__main__":
    unittest.main()
