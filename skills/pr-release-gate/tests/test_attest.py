from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pr_release_gate_attest", ROOT / "scripts" / "pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(gate)

HEAD = "a" * 40


class AttestTests(unittest.TestCase):
    """`attest` posts nexus/release-receipt only for a verified receipt on the exact pushed head."""

    def setUp(self):
        # attest refuses ambient GIT_*/GH_* target variables; start each test without them
        ambient = {k: v for k, v in os.environ.items()
                   if (k.startswith("GIT_") and k not in ("GIT_EDITOR", "GIT_PAGER")) or k in ("GH_HOST", "GH_REPO")}
        for k in ambient:
            del os.environ[k]
        self.addCleanup(os.environ.update, ambient)
        self.cwd = os.getcwd()  # attest() chdirs into the repo path
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.saved = {n: getattr(gate, n) for n in
                      ("verify_receipt", "repo_state", "receipt_path", "run_git", "declares_exemption", "KEY_PATH")}
        # a throwaway key: the suite must run where no attestation key is installed (CI),
        # and must never sign with the machine's real one
        gate.KEY_PATH = self.root / "test.key"
        gate.KEY_PATH.write_bytes(b"test-key")
        self.write_receipt(HEAD)
        self.calls: list[list[str]] = []
        self.branch_reads: list[str] = []
        self.branch = "feat/x"
        self.saved_run = gate.subprocess.run
        gate.verify_receipt = self.verify_reads_file
        gate.repo_state = lambda root: (self.root, HEAD, "branch")
        gate.receipt_path = lambda root: self.root / "receipt.json"
        self.remote_head = HEAD
        self.origin = "git@github.com:CleanExpo/Unite-Group.git"
        self.local_config: dict[str, str] = {}  # branch.<name>.remote / .merge, unset by default
        gate.declares_exemption = lambda root: False

        def run_git(*args, cwd=None):
            if args[0] == "symbolic-ref":
                return self.branch
            if args == ("config", "--local", "--get", "remote.origin.url"):
                return self.origin
            if args[:3] == ("config", "--local", "--get") and args[3].startswith("branch."):
                if args[3] not in self.local_config:
                    raise RuntimeError("")  # git config --get exits 1 for an unset key
                return self.local_config[args[3]]
            raise AssertionError(args)
        gate.run_git = run_git

        def fake_run(cmd, **kwargs):
            self.calls.append(list(cmd))
            if cmd[:3] == ["gh", "repo", "view"]:  # gh's default repo is a fork: must be ignored
                return SimpleNamespace(returncode=0, stdout="someone/fork\n", stderr="")
            if cmd[:2] == ["gh", "api"] and "/branches/" in cmd[2]:
                self.branch_reads.append(cmd[2])
                if not self.remote_head:
                    return SimpleNamespace(returncode=1, stdout="", stderr="Branch not found")
                return SimpleNamespace(returncode=0, stdout=self.remote_head + "\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        gate.subprocess.run = fake_run

    def write_receipt(self, head, signed=True):
        body = {"head_sha": head, "reviewer_agent": "cursor", "review_report_sha256": "f" * 64}
        if signed:
            body["signature"] = gate.sign(dict(body))
        (self.root / "receipt.json").write_text(json.dumps(body))

    def verify_reads_file(self, root, rerun_tests=True, validated=None):
        # what a passing verify_receipt hands back: the signed receipt it read
        body = json.loads((self.root / "receipt.json").read_text())
        body.pop("signature")
        validated["receipt"] = body
        return 0

    def tearDown(self):
        for n, f in self.saved.items():
            setattr(gate, n, f)
        gate.subprocess.run = self.saved_run
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def attest(self) -> int:
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = gate.attest(argparse.Namespace(repo_path=str(self.root)))
        self.stderr = err.getvalue()
        return rc

    def posts(self) -> list[list[str]]:
        return [c for c in self.calls if c[:4] == ["gh", "api", "--method", "POST"]]

    def test_posts_one_success_status_on_the_exact_head(self):
        self.assertEqual(self.attest(), 0)
        # the pushed head was read from the repository the status is posted to
        self.assertEqual(self.branch_reads, ["repos/CleanExpo/Unite-Group/branches/feat%2Fx"])
        [post] = self.posts()
        self.assertIn(f"repos/CleanExpo/Unite-Group/statuses/{HEAD}", post)
        self.assertIn("context=nexus/release-receipt", post)
        self.assertIn("state=success", post)

    def test_every_github_call_is_pinned_to_github_com(self):
        # gh's default host comes from GH_CONFIG_DIR / XDG_CONFIG_HOME, which attest does not
        # refuse, so each API call must name github.com itself
        self.assertEqual(self.attest(), 0)
        api = [c for c in self.calls if c[:2] == ["gh", "api"]]
        self.assertEqual(len(api), 2)  # the tip read and the status post
        for call in api:
            i = call.index("--hostname")
            self.assertEqual(call[i + 1], "github.com")

    def test_posts_to_the_origin_repository_in_https_form(self):
        self.origin = "https://github.com/CleanExpo/Unite-Group"
        self.assertEqual(self.attest(), 0)
        [post] = self.posts()
        self.assertIn(f"repos/CleanExpo/Unite-Group/statuses/{HEAD}", post)

    def test_refuses_an_origin_that_is_not_github(self):
        self.origin = "https://gitlab.com/CleanExpo/Unite-Group.git"
        self.assertEqual(self.attest(), 2)
        self.assertEqual(self.posts(), [])

    def test_refuses_a_repository_that_declares_itself_exempt(self):
        # verify still hands back a valid receipt, so only the exemption refusal can stop this
        gate.declares_exemption = lambda root: True
        self.assertEqual(self.attest(), 2)
        self.assertIn("declares itself exempt", self.stderr)
        self.assertEqual(self.posts(), [])

    def test_refuses_when_any_git_redirect_is_set(self):
        # Written out here, not read from the gate: a shortened gate list must fail this test.
        redirects = {
            "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
            "GIT_PREFIX", "GIT_QUARANTINE_PATH", "GIT_CONFIG", "GIT_CONFIG_GLOBAL",
            "GIT_CONFIG_SYSTEM", "GIT_INDEX_VERSION",
        }
        self.assertTrue(redirects <= set(gate.GIT_REDIRECT_VARS))
        for name in sorted(redirects):
            with self.subTest(name=name), mock.patch.dict(os.environ, {name: str(self.root)}):
                self.calls.clear()
                self.assertEqual(self.attest(), 2)
                self.assertIn(name, self.stderr)
                self.assertEqual(self.posts(), [])

    def test_refuses_when_head_moved_after_the_receipt(self):
        # verify passed for the receipt's SHA, then HEAD and the remote both moved on
        gate.repo_state = lambda root: (self.root, "b" * 40, "branch")
        self.remote_head = "b" * 40
        self.assertEqual(self.attest(), 2)
        self.assertEqual(self.posts(), [])

    def test_refuses_an_unsigned_receipt_rewritten_after_verify(self):
        # verify passed for HEAD; the file is then rewritten, unsigned, for SHA B,
        # and HEAD and the remote both move to B
        def verify_then_rewrite(root, rerun_tests=True, validated=None):
            self.verify_reads_file(root, validated=validated)
            self.write_receipt("b" * 40, signed=False)
            return 0
        gate.verify_receipt = verify_then_rewrite
        gate.repo_state = lambda root: (self.root, "b" * 40, "branch")
        self.remote_head = "b" * 40
        self.assertEqual(self.attest(), 2)
        self.assertEqual(self.posts(), [])

    def test_refuses_a_signed_receipt_swapped_in_after_verify(self):
        # verify passed for HEAD; a validly signed receipt for SHA B, which never
        # passed verification in this call, replaces it, and HEAD and the remote move to B
        def verify_then_swap(root, rerun_tests=True, validated=None):
            self.verify_reads_file(root, validated=validated)
            self.write_receipt("b" * 40)
            return 0
        gate.verify_receipt = verify_then_swap
        gate.repo_state = lambda root: (self.root, "b" * 40, "branch")
        self.remote_head = "b" * 40
        self.assertEqual(self.attest(), 2)
        self.assertEqual(self.posts(), [])

    def test_refuses_when_verification_returns_no_receipt(self):
        gate.verify_receipt = lambda root, rerun_tests=True, validated=None: 0
        self.assertEqual(self.attest(), 2)
        self.assertEqual(self.posts(), [])

    def test_refuses_any_other_git_or_gh_target_variable(self):
        # GIT_CONFIG_* injects url.*.insteadOf; GH_* points gh at another host or repo
        for name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_SSH_COMMAND",
                     "GIT_EXEC_PATH", "GIT_SOMETHING_NEW", "GH_HOST", "GH_REPO"):
            with self.subTest(name=name), mock.patch.dict(os.environ, {name: "x"}):
                self.calls.clear()
                self.assertEqual(self.attest(), 2)
                self.assertIn(name, self.stderr)
                self.assertEqual(self.posts(), [])

    CLOUDROOM = {
        "GIT_CONFIG_COUNT": "3",
        "GIT_CONFIG_KEY_0": "hook.cloudroom-strip-ai-co-authors.command",
        "GIT_CONFIG_VALUE_0": "SECRET-VALUE-MUST-NOT-LEAK",
        "GIT_CONFIG_KEY_1": "hook.cloudroom-strip-ai-co-authors.event",
        "GIT_CONFIG_VALUE_1": "commit-msg",
        "GIT_CONFIG_KEY_2": "hook.cloudroom-strip-ai-co-authors.event",
        "GIT_CONFIG_VALUE_2": "prepare-commit-msg",
    }

    def assert_config_env_refused(self, env):
        with mock.patch.dict(os.environ, env):
            self.calls.clear()
            self.assertEqual(self.attest(), 2)
            self.assertIn("GIT_CONFIG", self.stderr)
            self.assertNotIn("SECRET-VALUE-MUST-NOT-LEAK", self.stderr)
            self.assertEqual(self.posts(), [])
            with self.assertRaisesRegex(ValueError, "redirected"):
                gate.publication_environment()

    def test_cloudroom_hook_only_git_config_triple_is_allowed(self):
        with mock.patch.dict(os.environ, self.CLOUDROOM):
            gate.publication_environment()  # must not raise
            self.assertEqual(self.attest(), 0, self.stderr)
        self.assertEqual(len(self.posts()), 1)

    def test_git_config_count_zero_is_allowed(self):
        with mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": "0"}):
            gate.publication_environment()

    def test_git_config_quotepath_is_allowed(self):
        # core.quotePath only changes how paths print; it cannot move the publication target
        with mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.quotePath",
                                          "GIT_CONFIG_VALUE_0": "false"}):
            gate.publication_environment()  # must not raise

    def test_git_config_core_keys_that_run_or_redirect_stay_refused(self):
        for key in ("core.hooksPath", "core.fsmonitor", "core.sshCommand", "core.pager"):
            with self.subTest(key=key):
                self.assert_config_env_refused({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": key,
                                                "GIT_CONFIG_VALUE_0": "SECRET-VALUE-MUST-NOT-LEAK"})

    def test_git_config_remote_url_key_is_refused(self):
        self.assert_config_env_refused({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "remote.origin.url",
                                        "GIT_CONFIG_VALUE_0": "SECRET-VALUE-MUST-NOT-LEAK"})

    def test_git_config_insteadof_key_is_refused(self):
        self.assert_config_env_refused({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "url.x.insteadOf",
                                        "GIT_CONFIG_VALUE_0": "SECRET-VALUE-MUST-NOT-LEAK"})

    def test_git_config_count_larger_than_keys_is_refused(self):
        self.assert_config_env_refused({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "hook.a.command",
                                        "GIT_CONFIG_VALUE_0": "SECRET-VALUE-MUST-NOT-LEAK"})

    def test_git_config_mixed_hook_and_core_hookspath_is_refused(self):
        env = dict(self.CLOUDROOM, GIT_CONFIG_COUNT="4", GIT_CONFIG_KEY_3="core.hooksPath",
                   GIT_CONFIG_VALUE_3="SECRET-VALUE-MUST-NOT-LEAK")
        self.assert_config_env_refused(env)

    def test_git_config_extra_index_beyond_count_is_refused(self):
        self.assert_config_env_refused(dict(self.CLOUDROOM, GIT_CONFIG_KEY_3="hook.x.command",
                                            GIT_CONFIG_VALUE_3="v"))

    def test_git_config_non_integer_or_orphan_entries_are_refused(self):
        for env in ({"GIT_CONFIG_COUNT": "x"}, {"GIT_CONFIG_COUNT": "-1"}, {"GIT_CONFIG_COUNT": "1.0"},
                    {"GIT_CONFIG_KEY_0": "hook.a.command", "GIT_CONFIG_VALUE_0": "v"},
                    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "hook.a.command"},
                    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_VALUE_0": "v"},
                    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "hook.a.command",
                     "GIT_CONFIG_VALUE_0": "v", "GIT_CONFIG_PARAMETERS": "'core.x=y'"}):
            with self.subTest(env=sorted(env)):
                self.assert_config_env_refused(env)

    def test_editor_and_pager_variables_are_allowed(self):
        with mock.patch.dict(os.environ, {"GIT_EDITOR": "vi", "GIT_PAGER": "less"}):
            self.assertEqual(self.attest(), 0)
        self.assertEqual(len(self.posts()), 1)

    def test_credential_prompt_variable_is_allowed(self):
        # Claude Code shells always export GIT_ASKPASS; it picks no repository (RA-7791)
        with mock.patch.dict(os.environ, {"GIT_ASKPASS": "/some/askpass"}):
            self.assertEqual(self.attest(), 0, self.stderr)
        self.assertEqual(len(self.posts()), 1)

    def test_reads_the_origin_upstream_branch_not_the_local_name(self):
        # local ug-dep-1154 tracking origin/dependabot/... was refused as absent (RA-7791);
        # an upstream on any other remote keeps the local name
        self.branch = "ug-dep-1154"
        for remote, expected in (("origin", "dependabot%2Fnpm_and_yarn%2Fx-1.2"),
                                 ("fork", "ug-dep-1154")):
            with self.subTest(remote=remote):
                self.branch_reads = []
                self.local_config = {"branch.ug-dep-1154.remote": remote,
                                     "branch.ug-dep-1154.merge": "refs/heads/dependabot/npm_and_yarn/x-1.2"}
                self.attest()
                self.assertEqual(self.branch_reads, [f"repos/CleanExpo/Unite-Group/branches/{expected}"])

    def test_encodes_a_branch_name_that_would_end_the_api_path(self):
        # main#candidate is a valid ref; unencoded, the request would be for branches/main
        for branch, encoded in (("main#candidate", "main%23candidate"), ("feat?x=1", "feat%3Fx%3D1")):
            with self.subTest(branch=branch):
                self.branch, self.branch_reads = branch, []
                self.attest()
                self.assertEqual(self.branch_reads, [f"repos/CleanExpo/Unite-Group/branches/{encoded}"])

    def test_refuses_a_dot_git_repository_name(self):
        self.origin = "https://github.com/CleanExpo/.git"
        self.assertEqual(self.attest(), 2)
        self.assertEqual(self.posts(), [])

    def test_refuses_when_receipt_does_not_verify(self):
        gate.verify_receipt = lambda root, rerun_tests=True, validated=None: 2
        self.assertEqual(self.attest(), 2)
        self.assertEqual(self.posts(), [])

    def test_refuses_when_remote_branch_is_another_commit(self):
        self.remote_head = "b" * 40
        self.assertEqual(self.attest(), 2)
        self.assertEqual(self.posts(), [])

    def test_refuses_when_branch_was_never_pushed(self):
        self.remote_head = ""
        self.assertEqual(self.attest(), 2)
        self.assertEqual(self.posts(), [])


if __name__ == "__main__":
    unittest.main()
