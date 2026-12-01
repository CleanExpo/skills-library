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

    def _checkout_with(self, **inputs):
        return {"uses": "actions/checkout@v4",
                "with": {key.replace("_", "-"): value for key, value in inputs.items()}}

    def _newer_commit(self):
        return _git(self.repo, "commit-tree", f"{self.base_sha}^{{tree}}", "-p", self.base_sha,
                    "-m", "newer")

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
        newer = self._newer_commit()
        _git(self.repo, "update-ref", "refs/remotes/origin/gone", self.base_sha)
        # `env -u` drops the job's Git variables: these commands stand for another session.
        outside = "env -u GIT_CONFIG_COUNT git update-ref"
        elsewhere = {"name": "another session", "run":
                     f"{outside} refs/remotes/origin/main {newer}\n"
                     f"{outside} refs/remotes/origin/added {newer}\n"
                     f"{outside} -d refs/remotes/origin/gone"}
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
                'test -z "$(git -C "$RUNNER_TEMP/other" config core.hooksPath)"\n'
                f'test "$(git ls-remote --get-url origin)" != {URL}'}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

    def test_an_origin_url_naming_a_user_is_left_alone(self):
        url = URL.replace("https://", "https://someone@")
        _git(self.repo, "remote", "set-url", "origin", url)
        rows = self._job(CHECKOUT, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        self.assertIsNone(self.ctx.origin_stand_in)

    def test_a_local_path_origin_is_left_alone(self):
        _git(self.repo, "remote", "set-url", "origin", str(self.origin))
        rows = self._job(CHECKOUT, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)
        self.assertIsNone(self.ctx.origin_stand_in)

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
        with mock.patch.object(mirror, "build_stand_in", wraps=mirror.build_stand_in) as built:
            rows = self._job(CHECKOUT, CHECKOUT, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "SKIP-setup", "PASS"], rows)
        self.assertEqual(built.call_count, 1)

    def test_a_repository_with_no_origin_is_left_alone(self):
        _git(self.repo, "remote", "remove", "origin")
        rows = self._job(CHECKOUT)
        self.assertEqual(self._statuses(rows), ["SKIP-setup"], rows)
        self.assertIsNone(self.ctx.origin_stand_in)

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
                "env -u GIT_CONFIG_COUNT git update-ref -d refs/remotes/origin/topic\n"
                "env -u GIT_CONFIG_COUNT git update-ref refs/remotes/origin/topic/two "
                f"{self.base_sha}"}
        read = {"name": "read", "run":
                "git fetch origin\n"
                "git ls-remote --exit-code origin refs/heads/topic/two"}
        rows = self._job(CHECKOUT, swap, read)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS", "PASS"], rows)

    def test_the_scratch_sweeper_knows_the_stand_in_folder(self):
        self._job(CHECKOUT)
        name = self.ctx.origin_stand_in.parents[1].name  # <scratch>/<owner>/<repo>.git
        self.assertTrue(mirror.SCRATCH_NAME.fullmatch(name), name)

    # What checkout leaves in the workspace root, input by input (review of b54fcb78).
    def test_only_a_true_persist_credentials_leaves_a_sign_in(self):
        # checkout reads the input as: the given value, upper-cased, equals TRUE
        for value, last in ((0, "FAIL"), ("0", "FAIL"), ("no", "FAIL"), ("", "FAIL"),
                            (None, "FAIL"), ("TRUE", "PASS"), (" true ", "PASS")):
            with self.subTest(value=value):
                rows = self._job(self._checkout_with(persist_credentials=value), COMPARE)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", last], rows)

    def test_a_checkout_into_a_subfolder_gives_the_root_no_sign_in(self):
        rows = self._job(self._checkout_with(path="sub"), COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)

    def test_a_path_that_names_the_workspace_root_is_the_root(self):
        for path in (".", "./", "", "sub/..", str(self.checkout)):
            with self.subTest(path=path):
                rows = self._job(self._checkout_with(path=path), COMPARE)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

    def test_a_subfolder_checkout_leaves_the_root_sign_in_alone(self):
        other = self._checkout_with(repository="acme/other", path="other")
        rows = self._job(CHECKOUT, other, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "SKIP-setup", "PASS"], rows)

    def test_a_later_checkout_of_the_root_replaces_what_it_holds(self):
        for name, later in (
                ("another repository", self._checkout_with(repository="acme/other")),
                ("no sign-in kept", self._checkout_with(persist_credentials=False))):
            with self.subTest(name):
                rows = self._job(CHECKOUT, later, COMPARE)
                self.assertEqual(self._statuses(rows),
                                 ["SKIP-setup", "SKIP-setup", "FAIL"], rows)
                rows = self._job(CHECKOUT, later, CHECKOUT, COMPARE)
                self.assertEqual(self._statuses(rows),
                                 ["SKIP-setup", "SKIP-setup", "SKIP-setup", "PASS"], rows)

    def test_an_input_that_could_change_the_sign_in_gets_none(self):
        for name in ("ssh-key", "github-server-url", "an-input-added-later"):
            with self.subTest(name):
                step = {"uses": "actions/checkout@v4", "with": {name: "x"}}
                rows = self._job(step, COMPARE)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        ordinary = self._checkout_with(fetch_depth=0, ref="${{ github.sha }}", clean=False,
                                       token="x", fetch_tags=True, submodules=False)
        self.assertEqual(self._statuses(self._job(ordinary, COMPARE)), ["SKIP-setup", "PASS"])

    # GitHub keeps the sign-in in the checkout, whatever a later step does to its HOME.
    def test_a_step_that_moves_home_or_global_config_keeps_the_sign_in(self):
        script = (f'export HOME="$RUNNER_TEMP" GIT_CONFIG_GLOBAL={os.devnull}\n'
                  + COMPARE["run"])
        moved = (("HOME", {**COMPARE, "env": {"HOME": "${{ runner.temp }}"}}),
                 ("global config", {**COMPARE, "env": {"GIT_CONFIG_GLOBAL": os.devnull}}),
                 ("inside the script", {"name": "export", "run": script}))
        for name, step in moved:
            with self.subTest(name):
                rows = self._job(CHECKOUT, step)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

    def test_a_steps_own_git_variables_still_apply(self):
        step = {"name": "own", "env": {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "probe.kept",
                                       "GIT_CONFIG_VALUE_0": "yes"},
                "run": 'test "$(git config probe.kept)" = yes\ngit fetch origin'}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

    def test_a_git_variable_count_that_is_not_a_number_fails_that_step(self):
        step = {"name": "bad", "env": {"GIT_CONFIG_COUNT": "two"}, "run": "true"}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        self.assertIn("GIT_CONFIG_COUNT", rows[1]["detail"])

    # Another session moves a shared ref while a step is running.
    def test_a_ref_moved_during_one_step_is_not_rewound(self):
        newer = self._newer_commit()
        _git(self.repo, "push", "-q", str(self.origin), f"{newer}:refs/heads/holder")
        for ref, fetch in (("refs/remotes/origin/main", "git fetch origin"),
                           ("refs/remotes/origin/main", "git fetch origin main --depth=1"),
                           ("refs/remotes/origin/added", "git fetch --prune origin"),
                           ("refs/tags/v1", "git fetch --force --tags origin")):
            with self.subTest(fetch):
                before = _git(self.repo, "for-each-ref", "--format=%(objectname)", ref)
                # The other session moved the ref because origin itself moved. The mirror's
                # own unshallow repair reads the real origin, so that must agree.
                there = ref.replace("refs/remotes/origin/", "refs/heads/")
                _git(self.origin, "update-ref", there, newer)
                step = {"name": "race", "run":
                        f"env -u GIT_CONFIG_COUNT git update-ref {ref} {newer}\n{fetch}"}
                rows = self._job(CHECKOUT, step)
                self.assertEqual(_git(self.repo, "for-each-ref", "--format=%(objectname)", ref),
                                 newer, rows)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
                self.assertIn(ref, rows[1]["detail"])
                for repo, name in ((self.repo, ref), (self.origin, there)):
                    _git(repo, "update-ref", *([name, before] if before else ["-d", name]))

    def test_a_ref_deleted_during_a_step_is_not_brought_back(self):
        ref = "refs/remotes/origin/pruned"
        _git(self.repo, "update-ref", ref, self.base_sha)
        step = {"name": "race", "run":
                f"env -u GIT_CONFIG_COUNT git update-ref -d {ref}\ngit fetch origin"}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(_git(self.repo, "for-each-ref", ref), "", rows)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        self.assertIn(ref, rows[1]["detail"])

    def test_a_local_branch_is_never_rewound_or_deleted(self):
        ahead = self._newer_commit()  # a commit origin does not have
        _git(self.repo, "branch", "work", ahead)
        for command in ("git fetch origin +main:work",
                        "git fetch --prune origin '+refs/heads/wo*:refs/heads/wo*'",
                        "git branch -D work"):
            with self.subTest(command):
                rows = self._job(CHECKOUT, {"name": "branch", "run": command})
                self.assertEqual(_git(self.repo, "for-each-ref", "--format=%(objectname)",
                                      "refs/heads/work"), ahead, rows)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)

    def test_ordinary_ref_work_in_a_step_is_not_refused(self):
        _git(self.repo, "branch", "behind", f"{self.base_sha}~1")
        step = {"name": "ordinary", "run":
                # automatic housekeeping would prune loose refs, which the guard refuses
                'test "$(git config maintenance.auto)" = false\n'
                'test "$(git config gc.auto)" = 0\n'
                "git remote set-head origin main\n"
                "git fetch origin main:refs/remotes/origin/copy\n"
                "git fetch origin main:behind\n"
                "git branch step-made\n"
                "git fetch --prune --tags origin main"}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)
        self.assertEqual(_git(self.repo, "rev-parse", "behind"), self.base_sha)


if __name__ == "__main__":
    unittest.main()
