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
import datetime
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
READ = {"name": "Read origin", "run": "git ls-remote --exit-code origin refs/heads/main"}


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

    def _job(self, *steps, wf=None, job=None):
        self.ctx = mirror.Ctx(self.checkout, self.base_sha, self.head, "feature", "main")
        rows = []
        job = {"env": dict(NO_SSH), "steps": list(steps), **(job or {})}
        mirror._run_job_body("wf", wf or {}, "job", job, self.checkout, self.ctx, [], rows,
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

    def test_the_unshallow_repair_needs_no_host_sign_in(self):
        """03/12/2026: over SSH the MacBook had no GitHub sign-in. A step's depth-1 fetch was
        answered by the stand-in, the mirror's own repair went to the real origin and failed,
        and the founder's shared Unite-Group repository was left shallow. The repair reads
        the same stand-in the step read."""
        (self.host_home / ".gitconfig").write_text("", encoding="utf-8")  # no route to origin
        rows = self._job(CHECKOUT, COMPARE)
        self.assertEqual(_git(self.repo, "rev-parse", "--is-shallow-repository"), "false", rows)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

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
        # Skipping the job HOME's config drops the redirect: these stand for another session.
        outside = "GIT_CONFIG_GLOBAL=/dev/null git update-ref"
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
                 "with": {"repository": "${{ github.repository }}", "persist-credentials": "true"}}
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
        # A dry run too: on GitHub a read-only job token is refused before any dry run.
        before = self._origin_refs()
        for pushurl in (None, URL):
            if pushurl:
                _git(self.repo, "config", "remote.origin.pushurl", pushurl)
            for command in ("git push origin", "git push --dry-run origin", f"git push {URL}",
                            f"git push --dry-run {URL}"):
                with self.subTest(command, pushurl=pushurl):
                    rows = self._job(CHECKOUT, {"name": "push", "run":
                                                f"{command} HEAD:refs/heads/pushed"})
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
                "GIT_CONFIG_GLOBAL=/dev/null git update-ref -d refs/remotes/origin/topic\n"
                "GIT_CONFIG_GLOBAL=/dev/null git update-ref refs/remotes/origin/topic/two "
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
        # An unquoted true is refused too: the workflow loader also reads `yes` and `on` as
        # that value, and checkout reads those as text, which keeps no sign-in.
        for value, last in ((0, "FAIL"), ("0", "FAIL"), ("no", "FAIL"), ("", "FAIL"),
                            (None, "FAIL"), (True, "FAIL"), ("yes", "FAIL"), ("TRUE", "PASS"),
                            (" true ", "PASS")):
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

    # Every YAML scalar type `path` can be (round 3 of review: an unquoted `false` or `0` was
    # read as the root). The workflow loader turns `false`, `no`, `0` and `0.0` into a bool or
    # a number; GitHub hands checkout the text, a folder of that name under the workspace.
    NOT_TEXT_PATHS = (False, True, 0, 1, 10, 0.0, 1.5, float("inf"), datetime.date(2020, 1, 1),
                      datetime.datetime(2020, 1, 1, 12, 0))

    def test_a_path_that_is_not_text_is_a_subfolder_never_the_root(self):
        for path in self.NOT_TEXT_PATHS:
            with self.subTest(path=path):
                # a subfolder checkout gives the root no sign-in ...
                self.assertEqual(self._reads(self._checkout_with(path=path)), "FAIL")
                # ... and leaves an earlier root sign-in where it was
                later = self._checkout_with(path=path, persist_credentials="false")
                rows = self._job(CHECKOUT, later, READ)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "SKIP-setup", "PASS"],
                                 rows)

    def test_a_path_whose_folder_is_unknown_removes_the_root_sign_in(self):
        # null, a list or a mapping: not proven to be a subfolder, so it may be the root
        for path in (None, [], ["a"], {"a": "b"}, b"a"):
            with self.subTest(path=path):
                self.assertEqual(self._reads(self._checkout_with(path=path)), "FAIL")
                rows = self._job(CHECKOUT, self._checkout_with(path=path), READ)
                self.assertEqual(self._statuses(rows)[-1], "FAIL", rows)

    def test_inputs_that_are_not_a_mapping_give_no_sign_in(self):
        for with_ in (None, False, 0, "", [], "path: sub", ["path"]):
            with self.subTest(with_=with_):
                step = {"uses": "actions/checkout@v4", "with": with_}
                self.assertEqual(self._reads(step), "FAIL")
        self.assertEqual(self._reads({"uses": "actions/checkout@v4"}), "PASS")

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

    # A sign-in only when the workflow's own text proves it (review of dbf38f06).
    def _reads(self, checkout, **job):
        return self._statuses(self._job(checkout, READ, **job))[-1]

    def test_an_input_not_proven_to_leave_a_sign_in_gets_none(self):
        refused = (("ssh-key", "x"), ("github-server-url", "x"), ("an-input-added-later", "x"),
                   ("Token", "${{ github.token }}"), ("token", ""), ("token", None),
                   ("token", "x"), ("token", "${{ secrets.OTHER }}"),
                   ("token", "${{ github.token }}x"), ("repository", "${{ inputs.repo }}"),
                   ("repository", "${{ vars.REPO }}"), ("ref", "main"),
                   ("ref", "${{ github.event.pull_request.base.sha }}"),
                   ("ref", "${{ github.sha || 'main' }}"), ("filter", "blob:none"),
                   ("submodules", True), ("lfs", True), ("fetch-depth", "all"),
                   ("clean", "maybe"), ("path", "${{ matrix.folder }}"), ("path", "../out"))
        for name, value in refused:
            with self.subTest(name, value=value):
                step = {"uses": "actions/checkout@v4", "with": {name: value}}
                self.assertEqual(self._reads(step), "FAIL")

    def test_the_ordinary_checkout_inputs_keep_the_sign_in(self):
        accepted = ({"token": "${{ github.token }}"}, {"token": "${{secrets.GITHUB_TOKEN}}"},
                    {"ref": "${{ github.event.pull_request.head.sha || github.sha }}"},
                    {"ref": "${{ github.head_ref }}", "repository": ""},
                    {"fetch-depth": 0, "fetch-tags": True, "clean": False, "lfs": False,
                     "submodules": "false", "sparse-checkout": "a\nb", "show-progress": "false",
                     "set-safe-directory": True, "sparse-checkout-cone-mode": False})
        for inputs in accepted:
            with self.subTest(inputs=inputs):
                self.assertEqual(self._reads({"uses": "actions/checkout@v4", "with": inputs}),
                                 "PASS")

    # Every way a workflow can name the checkout release (round 3 of review: a commit pin of
    # v1 was trusted). Written from `git ls-remote --tags https://github.com/actions/checkout`
    # on 03/12/2026, independently of the mirror's own table.
    KNOWN_RELEASES = (
        "v2", "v2.0.0", "v2.8.0", "v3", "v3.7.0", "v4", "v4.2.2", "v4.4.0", "v5.1.0",
        "v6.0.3", "v7", "v7.0.1",
        "722adc63f1aa60a57ec37892e133b1d319cae598",  # v2.0.0
        "0717577d45739eb3c851188b29f50ed6c0b2194e",  # v2, v2.8.0
        "11d5960a326750d5838078e36cf38b85af677262",  # v4, v4.4.0 (pinned in Unite-Group)
        "df4cb1c069e1874edd31b4311f1884172cec0e10",  # v6.0.3, an annotated tag's commit
        "3d3c42e5aac5ba805825da76410c181273ba90b1")  # v7, v7.0.1 (pinned in Unite-Group)
    NOT_A_RELEASE_THAT_SIGNS_IN = (
        "v1", "v1.0.0", "v1.2.0", "1.0.0", "v2-beta", "v6-beta",  # v1 keeps no sign-in
        "v4.2", "v8", "v12", "v99.0.0", "V4", "main", "releases/v1", "",  # no such release
        "50fbc622fc4ef5163becd7fab6573eac35f8462e",  # v1 and v1.2.0
        "af513c7a016048ae468971c52ed77d9562c7c819",  # v1.0.0
        "0b496e91ec7ae4428c3ed2eeb4c3a40df431f2cc",  # v1.1.0
        "a6747255bd19d7a757dbdda8c654a9f84db19839",  # v2-beta
        "9f698171ed81b15d1823a05fc7211befd50c8ae0",  # v6.0.3's tag object, not its commit
        "3D3C42E5AAC5BA805825DA76410C181273BA90B1", "3d3c42e",  # other spellings of v7.0.1
        "3d3c42e5aac5ba805825da76410c181273ba90b10",
        "0000000000000000000000000000000000000000")

    def test_only_a_known_checkout_release_leaves_a_sign_in(self):
        for ref in self.KNOWN_RELEASES:
            with self.subTest(ref):
                self.assertEqual(self._reads({"uses": f"actions/checkout@{ref}"}), "PASS")
        for ref in self.NOT_A_RELEASE_THAT_SIGNS_IN:
            with self.subTest(ref):
                self.assertEqual(self._reads({"uses": f"actions/checkout@{ref}"}), "FAIL")
                # and after a checkout that did sign in, the root's sign-in is gone
                rows = self._job(CHECKOUT, {"uses": f"actions/checkout@{ref}"}, READ)
                self.assertEqual(self._statuses(rows)[-1], "FAIL", rows)
        for uses in ("actions/checkout", "actions/checkout@"):
            with self.subTest(uses):
                self.assertEqual(self._reads({"uses": uses}), "FAIL")

    def test_checkout_named_in_another_case_removes_the_root_sign_in(self):
        # GitHub finds an action whatever the case of its owner and name, so this is a
        # checkout of the root; nothing proves what it keeps, so it keeps nothing.
        self._job(CHECKOUT)
        for uses in ("Actions/Checkout@v4", "actions/Checkout@v4", "ACTIONS/CHECKOUT@v4",
                     " actions/checkout@v4"):
            with self.subTest(uses):
                self.assertIs(mirror.root_sign_in_after({"uses": uses}, {}, {}, self.checkout,
                                                        self.ctx), False)

    def test_a_checkout_step_with_any_other_setting_gets_no_sign_in(self):
        plain = {"name": "get the code", "id": "code", **CHECKOUT}
        self.assertEqual(self._reads(plain), "PASS")
        for key, value in (("if", "true"), ("env", {"A": "b"}), ("continue-on-error", True),
                           ("timeout-minutes", 5)):
            with self.subTest(key):
                self.assertEqual(self._reads({**CHECKOUT, key: value}), "FAIL")

    def test_a_job_token_that_cannot_read_the_code_gets_no_sign_in(self):
        none, other = {"permissions": {}}, {"permissions": {"issues": "write"}}
        read = {"permissions": {"contents": "read"}}
        for label, wf, job, last in (
                ("workflow gives nothing", none, {}, "FAIL"),
                ("job gives nothing", read, none, "FAIL"),
                ("job lists other scopes", {}, other, "FAIL"),
                ("empty value", {"permissions": None}, {}, "FAIL"),
                ("contents none", {}, {"permissions": {"contents": "none"}}, "FAIL"),
                ("workflow reads", read, {}, "PASS"),
                ("job overrides", none, {"permissions": {"contents": "write"}}, "PASS"),
                ("read-all", {"permissions": "read-all"}, {}, "PASS"),
                ("write-all", {}, {"permissions": "write-all"}, "PASS")):
            with self.subTest(label):
                self.assertEqual(self._reads(CHECKOUT, wf=wf, job=job), last)

    def test_a_root_checkout_the_mirror_does_not_run_still_replaces_the_sign_in(self):
        later = {"uses": "actions/checkout@v4", "if": "false",
                 "with": {"repository": "acme/other"}}
        rows = self._job(CHECKOUT, later, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "SKIP-filter", "FAIL"], rows)

    def test_a_git_too_old_to_guard_symbolic_refs_gets_no_stand_in(self):
        real = mirror.git

        def older(root, *args):
            return "git version 2.45.2" if args == ("version",) else real(root, *args)

        with mock.patch.object(mirror, "git", older):
            rows = self._job(CHECKOUT, COMPARE)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        self.assertIn("2.46", rows[0]["detail"])
        self.assertIsNone(self.ctx.origin_stand_in)

    def test_no_step_sees_a_git_override_variable(self):
        """UNI-3742, 03/12/2026: the redirect went into every step as GIT_CONFIG_COUNT/KEY/
        VALUE. A runner sets none of these, and Unite-Group's evidence collector refuses to
        run when one is set, so 29 of its tests failed only in the mirror. The step reads
        origin as well: a mirror that dropped the redirect would also pass the first line."""
        refuse = ("env | grep -E '^(GIT_CONFIG[A-Z0-9_]*|GIT_DIR|GIT_COMMON_DIR|GIT_WORK_TREE|"
                  "GIT_INDEX_FILE|GIT_OBJECT_DIRECTORY|GIT_ALTERNATE_OBJECT_DIRECTORIES)=' "
                  "&& exit 1\n")
        step = {"name": "no overrides", "run": refuse + READ["run"]}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

    # Named limit (UNI-3742). GitHub keeps the sign-in in the checkout's own .git/config, so
    # there a step that moves HOME or GIT_CONFIG_GLOBAL still reads origin. Here the redirect
    # lives in the job HOME's .gitconfig (the checkout's config is the real repository's
    # shared file), so such a step loses it. It must then FAIL, never reach the host's
    # sign-in and pass: a false red, not a false green.
    def test_a_step_that_moves_home_or_global_config_loses_the_redirect_and_fails(self):
        script = (f'export HOME="$RUNNER_TEMP" GIT_CONFIG_GLOBAL={os.devnull}\n'
                  + COMPARE["run"])
        moved = (("HOME", {**COMPARE, "env": {"HOME": "${{ runner.temp }}"}}),
                 ("global config", {**COMPARE, "env": {"GIT_CONFIG_GLOBAL": os.devnull}}),
                 ("inside the script", {"name": "export", "run": script}))
        for name, step in moved:
            with self.subTest(name):
                rows = self._job(CHECKOUT, step)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)

    def test_the_sign_in_lives_in_the_job_homes_gitconfig(self):
        """The step finds the include in $HOME/.gitconfig (the job's scratch HOME), and the
        host's HOME and the repository's shared config are byte-identical afterwards."""
        host = (self.host_home / ".gitconfig").read_bytes()
        config = _git(self.repo, "config", "--local", "--list")
        step = {"name": "where", "run":
                "test \"$(git config --show-origin --get-regexp '^includeif\\.' | cut -f1)\" "
                '= "file:$HOME/.gitconfig"\n'
                'case "$(basename "$HOME")" in ci-mirror-home-*) ;; *) exit 1;; esac\n'
                "git fetch origin"}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)
        self.assertEqual((self.host_home / ".gitconfig").read_bytes(), host)
        self.assertEqual(_git(self.repo, "config", "--local", "--list"), config)

    def test_a_later_checkout_without_a_sign_in_takes_the_redirect_away(self):
        """A step after a checkout that keeps no sign-in must not find the include the
        earlier checkout left in the job HOME."""
        rows = self._job(CHECKOUT, READ, self._checkout_with(persist_credentials=False),
                         {**READ, "name": "Read again"})
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS", "SKIP-setup", "FAIL"],
                         rows)

    def test_a_link_a_step_planted_is_never_written_through(self):
        """Review of 9705d302 (P1): a step made $HOME/.gitconfig (or $HOME itself) a link to
        a real file, and the next step's `git config --file` wrote the include there. The
        file the link names stays byte-identical; the step that would need the write FAILs."""
        outside = self.host_home.parent / "outside"
        outside.mkdir()
        target = outside / ".gitconfig"
        plants = (("config link", f'ln -sf "{target}" "$HOME/.gitconfig"'),
                  ("home link", f'cd /\nrm -rf "$HOME"\nln -s "{outside}" "$HOME"'))
        for name, plant in plants:
            with self.subTest(name):
                target.write_bytes(b"[user]\n\tname = real\n")
                rows = self._job(CHECKOUT, {"name": "plant", "run": plant}, READ)
                self.assertEqual(target.read_bytes(), b"[user]\n\tname = real\n", rows)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS", "FAIL"], rows)

    def test_without_a_job_home_of_its_own_the_sign_in_is_not_written(self):
        """The sign-in goes only into the mirror's scratch HOME, never another folder."""
        for home in (None, str(self.host_home)):
            with self.subTest(home=home):
                ctx = mirror.Ctx(self.checkout, self.base_sha, self.head, "feature", "main")
                ctx.origin_include = ("includeIf.gitdir:/nowhere/.path", "/nowhere")
                ctx.origin_signed_in = True
                ctx.job_home = home
                with self.assertRaises(mirror.Unrunnable):
                    mirror.place_checkout_sign_in(ctx)
        self.assertNotIn("nowhere", (self.host_home / ".gitconfig").read_text())

    def test_a_steps_own_git_variables_still_apply(self):
        step = {"name": "own", "env": {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "probe.kept",
                                       "GIT_CONFIG_VALUE_0": "yes"},
                "run": 'test "$(git config probe.kept)" = yes\ngit fetch origin'}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

    def test_a_steps_own_git_variables_are_left_to_git(self):
        """The mirror no longer reads a step's GIT_CONFIG_COUNT: a step that sets a bad one
        and never runs git passes, as on GitHub."""
        step = {"name": "bad", "env": {"GIT_CONFIG_COUNT": "two"}, "run": "true"}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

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
                        f"GIT_CONFIG_GLOBAL=/dev/null git update-ref {ref} {newer}\n{fetch}"}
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
                f"GIT_CONFIG_GLOBAL=/dev/null git update-ref -d {ref}\ngit fetch origin"}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(_git(self.repo, "for-each-ref", ref), "", rows)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        self.assertIn(ref, rows[1]["detail"])

    def test_a_local_branch_is_never_moved_or_deleted(self):
        ahead = self._newer_commit()  # a commit origin does not have
        behind = _git(self.repo, "rev-parse", f"{self.base_sha}~1")
        _git(self.repo, "branch", "work", ahead)
        _git(self.repo, "branch", "behind", behind)
        for branch, at, command in (
                ("work", ahead, "git fetch origin +main:work"),
                ("work", ahead, "git fetch --prune origin '+refs/heads/wo*:refs/heads/wo*'"),
                ("work", ahead, "git branch -D work"),
                ("behind", behind, "git fetch origin main:behind")):  # a fast-forward
            with self.subTest(command):
                rows = self._job(CHECKOUT, {"name": "branch", "run": command})
                self.assertEqual(_git(self.repo, "for-each-ref", "--format=%(objectname)",
                                      f"refs/heads/{branch}"), at, rows)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)

    def test_ordinary_ref_work_in_a_step_is_not_refused(self):
        step = {"name": "ordinary", "run":
                # automatic housekeeping would prune loose refs, which the guard refuses
                'test "$(git config maintenance.auto)" = false\n'
                'test "$(git config gc.auto)" = 0\n'
                "git remote set-head origin main\n"
                "git fetch origin main:refs/remotes/origin/copy\n"
                "git branch step-made\n"
                "git update-ref refs/worktree/scratch HEAD\n"  # this checkout's own name
                "git update-ref refs/worktree/scratch HEAD~1\n"
                "git update-ref -d refs/worktree/scratch\n"
                "git fetch --prune --tags origin main"}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)

    # The finding on dbf38f06: another writer deletes a symbolic ref, a step writes it again.
    def test_a_symbolic_ref_deleted_during_a_step_is_not_brought_back(self):
        ref = "refs/remotes/origin/HEAD"
        for label, target in (("resolving", "main"), ("dangling", "pruned-branch")):
            with self.subTest(label):
                _git(self.repo, "symbolic-ref", ref, f"refs/remotes/origin/{target}")
                step = {"name": "race", "run":
                        f"GIT_CONFIG_GLOBAL=/dev/null git symbolic-ref -d {ref}\n"
                        "git fetch origin\n"
                        "git remote set-head origin main"}
                rows = self._job(CHECKOUT, step)
                left = subprocess.run(["git", "-C", str(self.repo), "symbolic-ref", "-q", ref],
                                      capture_output=True, text=True).stdout
                self.assertEqual(left, "", rows)
                self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
                self.assertIn(ref, rows[1]["detail"])

    def test_a_checkout_into_a_folder_named_by_an_expression_may_replace_the_root(self):
        unknown = self._checkout_with(path="${{ matrix.where }}", persist_credentials="false")
        rows = self._job(CHECKOUT, unknown, READ)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "SKIP-setup", "FAIL"], rows)

    def _refused(self, step):
        rows = self._job(CHECKOUT, {"name": "refused", "run": step})
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        self.assertIn("ci-mirror: refused", rows[1]["detail"])

    # A Mac's disk reads `casey` and `Casey` as one file, so the new name replaces the old.
    def test_a_name_differing_only_in_case_is_not_created(self):
        _git(self.repo, "branch", "Casey", self.base_sha)
        _git(self.repo, "pack-refs", "--all")
        self._refused(f"git update-ref refs/heads/casey {self._newer_commit()}")
        self.assertEqual(_git(self.repo, "rev-parse", "refs/heads/Casey"), self.base_sha)

    # Git reads a missing `refs/x` as the branch `refs/heads/refs/x` when one exists.
    def test_a_branch_named_like_a_deleted_ref_does_not_let_it_back(self):
        ref = "refs/remotes/origin/twin"
        for name in (ref, f"refs/heads/{ref}"):
            _git(self.repo, "update-ref", name, self.base_sha)
        self._refused(f"GIT_CONFIG_GLOBAL=/dev/null git update-ref -d {ref}\n"
                      f"git update-ref {ref} {self.base_sha}")
        self.assertEqual(_git(self.repo, "for-each-ref", ref), "")

    def test_another_checkouts_head_is_not_moved(self):
        newer = self._newer_commit()
        self._refused(f"git update-ref --no-deref main-worktree/HEAD {newer}")
        self.assertEqual(_git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/main")

    def test_without_its_list_the_guard_refuses_every_new_name(self):
        step = {"name": "no list", "run":
                'rm "$(git config core.hooksPath)/refs-at-step-start"\n'
                "git branch step-made"}
        rows = self._job(CHECKOUT, step)
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "FAIL"], rows)
        self.assertEqual(_git(self.repo, "for-each-ref", "refs/heads/step-made"), "")

    def test_the_guard_lets_a_step_write_only_a_name_nobody_had(self):
        """The whole table: namespace x ref type x what another writer did x what the step
        writes. After the step's write a ref is what it was just before it, unless it was
        absent then and absent when the step began, in which case the write stands."""
        newer = self._newer_commit()
        shas = (self.base_sha, newer)
        targets = ("refs/heads/main", "refs/heads/feature")
        writes = [(f"update-ref --no-deref REF {sha}", sha) for sha in shas]
        writes += [(f"symbolic-ref REF {to}", f"ref:{to}") for to in targets]
        writes.append(("update-ref --no-deref -d REF", "absent"))
        out = self.checkout.parent / "table.txt"
        script = ["outside() { GIT_CONFIG_GLOBAL=/dev/null git \"$@\"; }",
                  'now() { local v; if v=$(outside symbolic-ref -q "$1"); then echo "ref:$v"; '
                  'else outside rev-parse -q --verify "$1" || echo absent; fi; }']
        cases = []
        for space in ("heads", "remotes/origin", "remotes/upstream", "tags", "notes"):
            for symbolic in (False, True):
                first, second = ([f"symbolic-ref REF {to}" for to in targets] if symbolic else
                                 [f"update-ref --no-deref REF {sha}" for sha in shas])
                for existed, other in ((True, None), (True, second),
                                       (True, "update-ref --no-deref -d REF"),
                                       (False, None), (False, first)):
                    for command, value in writes:
                        number = len(cases)
                        ref = f"refs/{space}/case-{number}"
                        if existed:
                            _git(self.repo, *first.replace("REF", ref).split())
                        if other:
                            script.append("outside " + other.replace("REF", ref))
                        script += [f"before=$(now {ref})",
                                   f"git {command.replace('REF', ref)} 2>/dev/null || true",
                                   f'echo "{number} $before $(now {ref})" >> "{out.as_posix()}"']
                        cases.append((ref, existed, other, value))
        rows = self._job(CHECKOUT, {"name": "table", "run": "\n".join(script)})
        self.assertEqual(self._statuses(rows), ["SKIP-setup", "PASS"], rows)
        seen = [line.split() for line in out.read_text().splitlines()]
        self.assertEqual(len(seen), len(cases))
        wrong = []
        for number, before, after in seen:
            ref, existed, other, value = cases[int(number)]
            expected = value if before == "absent" and not existed else before
            if after != expected:
                wrong.append((ref, existed, other, value, before, after))
        self.assertEqual(wrong, [])


if __name__ == "__main__":
    unittest.main()
