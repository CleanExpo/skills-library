"""Post-push publication must close the local-receipt/remote-status handoff."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from datetime import datetime, timezone
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "gate_publish", Path(__file__).resolve().parents[1] / "scripts/pr_release_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
HEAD, BASE = "a" * 40, "b" * 40
CONTEXT = "nexus/release-receipt"
REAL_VERIFY = gate.verify_receipt
REAL_REPO_STATE = gate.repo_state
REAL_RUN_GIT = gate.run_git
REAL_CLEAN = gate.clean
REAL_HEAD_PROBLEMS = gate.head_github_problems
REAL_ATTEST = gate.attest


class PublishFixture(unittest.TestCase):
    def setUp(self):
        # Match AttestTests: inherited Git-hook targeting variables belong to the
        # harness, while explicit redirect tests below must still exercise refusal.
        ambient = {k: v for k, v in os.environ.items()
                   if (k.startswith("GIT_") and k not in ("GIT_EDITOR", "GIT_PAGER")) or k in ("GH_HOST", "GH_REPO")}
        for k in ambient:
            del os.environ[k]
        self.addCleanup(os.environ.update, ambient)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.original_cwd = os.getcwd()
        self.addCleanup(os.chdir, self.original_cwd)
        self.receipt = dict(head_sha=HEAD, base_sha=BASE, reviewer_agent="cursor",
                            review_report_sha256="f" * 64,
                            tests=[{"command": "test -d .", "exit_code": 0}])  # as issue records
        self.requirements = [{"context": "tests", "app_id": 7},
                             {"context": CONTEXT, "app_id": None}]
        self.statuses = []
        self.runs = [dict(id=1, name="tests", head_sha=HEAD, status="completed",
                          conclusion="success", app={"id": 7, "slug": "github-actions"})]
        self.posts = 0
        self.head, self.remote, self.base = HEAD, HEAD, BASE
        self.main_tip = BASE
        self.branch = "feature/test"
        self.api_calls = []
        self.failure = None
        self.strict = False
        self.patch("repo_state", lambda root=None: (self.root, self.head, self.base))
        self.patch("clean", lambda root: True)
        # verify_receipt re-reads the branch's PR history through `gh` since 13/11/2026; these
        # tests fake every GitHub call, so that read is faked too (its own tests:
        # test_push_refuses_merged_branch.py).
        self.patch("ensure_branch_not_reused", lambda root, *_: None)
        self.patch("declares_exemption", lambda root: False)
        self.patch("verify_receipt", self.verify)
        self.patch("run_git", self.git)
        self.patch("_publication_api", self.api, create=True)
        self.patch("attest", self.attest)
        self.patch("head_github_problems", lambda *a, **kw: [])

    def patch(self, name, value, **kwargs):
        patcher = mock.patch.object(gate, name, value, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args, **kwargs):
        if args == ("rev-parse", "HEAD"):
            return self.head
        if args[0] == "symbolic-ref":
            return self.branch
        if args[-1] == "remote.origin.url":
            return "git@github.com:Owner/Repo.git"
        raise RuntimeError("no upstream")

    def verify(self, root=None, rerun_tests=True, validated=None, published=None):
        if self.failure:
            raise ValueError(self.failure)
        if validated is not None:
            validated["receipt"] = dict(self.receipt)
        return 0

    def api(self, path, root):
        self.api_calls.append(path)
        if path == "user":
            return {"id": 42, "login": "publisher"}
        if "/branches/feature%2Ftest" in path:
            return {"commit": {"sha": self.remote}}
        if path.endswith("/branches/main"):
            return {"commit": {"sha": self.main_tip}}
        if "/protection/required_status_checks" in path:
            return {"strict": self.strict, "contexts": [x["context"] for x in self.requirements],
                    "checks": list(self.requirements)}
        if "/rules/branches/main" in path:
            return []
        if "/check-runs?" in path:
            return {"total_count": len(self.runs), "check_runs": self.runs}
        if "/statuses?" in path:
            return self.statuses
        raise AssertionError(path)

    def attest(self, args):
        self.posts += 1
        self.statuses.insert(0, dict(id=self.posts, context=CONTEXT, state="success",
                                    creator={"id": 42},
                                    description="PASS reviewer=cursor review=" + self.receipt["review_report_sha256"][:12]))
        return 0

    def publish(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = gate.publish(argparse.Namespace(repo_path=str(self.root)))
        self.output = out.getvalue() + err.getvalue()
        return rc


class PublishTests(PublishFixture):
    def test_publish_then_resume_without_reposting_or_source_push(self):
        self.assertEqual(self.publish(), 0, self.output)
        self.assertEqual(self.posts, 1)
        self.assertEqual(self.publish(), 0, self.output)
        self.assertEqual(self.posts, 1)
        self.assertIn("PR_RELEASE_GATE_PUBLISHED", self.output)

    def test_unrelated_real_main_advance_preserves_receipted_merge_base(self):
        def git(*args):
            return subprocess.run(["git", "-C", str(self.root), *args], check=True,
                                  text=True, capture_output=True).stdout.strip()
        def commit(name):
            (self.root / name).write_text(name)
            git("add", name)
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "-qm", name)
            return git("rev-parse", "HEAD")
        git("init", "-q", "-b", "main")
        self.base = commit("base.txt")
        git("branch", self.branch)
        self.main_tip = commit("unrelated.txt")
        git("update-ref", "refs/remotes/origin/main", self.main_tip)
        git("checkout", "-q", self.branch)
        self.head = self.remote = commit("feature.txt")
        git("config", "remote.origin.url", "git@github.com:Owner/Repo.git")
        self.receipt.update(head_sha=self.head, base_sha=self.base)
        self.runs[0]["head_sha"] = self.head
        self.patch("run_git", REAL_RUN_GIT)
        self.patch("repo_state", REAL_REPO_STATE)
        self.patch("clean", REAL_CLEAN)
        self.assertNotEqual(self.main_tip, self.base)
        self.assertEqual(REAL_REPO_STATE(self.root)[2], self.base)
        self.assertEqual(self.publish(), 0, self.output)
        self.assertEqual(self.posts, 1)
        # Changing the actual merge-base still invalidates the authenticated binding.
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "rebase", "-q", "main")
        self.head = self.remote = git("rev-parse", "HEAD")
        self.runs[0]["head_sha"] = self.head
        self.assertNotEqual(REAL_REPO_STATE(self.root)[2], self.base)
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 1)

    def test_missing_review_or_invalid_receipt_never_writes(self):
        for problem in ("missing independent review", "invalid signature", "stale receipt"):
            self.failure = problem
            self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    CONFLICT = "PR conflicts with main; GitHub cannot run CI. Rebuild or update the branch first"

    def _with_pr(self, pulls, detail):
        """Serve the PR lookup publish makes when a required check is absent."""
        base_api = self.api

        def api(path, root):
            if path == f"repos/Owner/Repo/commits/{HEAD}/pulls":
                self.api_calls.append(path)
                if isinstance(pulls, Exception):
                    raise pulls
                return pulls
            if path == "repos/Owner/Repo/pulls/7":
                self.api_calls.append(path)
                return detail
            return base_api(path, root)
        self.patch("_publication_api", api, create=True)

    def test_conflicting_pr_is_named_instead_of_an_absent_check(self):
        """Ledger kind 2, 24/11/2026 09:24Z, CARSI #1348: GitHub runs no CI on a conflicting
        PR, and publish blamed 'absent or wrong publisher'. GitHub's REST answer for that PR
        was mergeable=false, mergeable_state=dirty on pulls/N (null on the commit's list)."""
        self.runs = []
        self._with_pr([{"number": 7, "state": "open", "head": {"sha": HEAD}, "mergeable": None}],
                      {"number": 7, "state": "open", "head": {"sha": HEAD},
                       "mergeable": False, "mergeable_state": "dirty"})
        self.assertEqual(self.publish(), 2)
        self.assertIn(self.CONFLICT, self.output)
        self.assertNotIn("absent or wrong publisher", self.output)
        self.assertEqual(self.posts, 0)

    def test_unknown_mergeability_or_failed_lookup_keeps_the_absent_message(self):
        open_pr = [{"number": 7, "state": "open", "head": {"sha": HEAD}}]
        cases = {
            "not yet computed": (open_pr, {"head": {"sha": HEAD}, "mergeable": None}),
            "mergeable": (open_pr, {"head": {"sha": HEAD}, "mergeable": True}),
            "no PR": ([], None),
            "closed PR": ([{"number": 7, "state": "closed", "head": {"sha": HEAD}}],
                          {"head": {"sha": HEAD}, "mergeable": False}),
            "PR on another head": (open_pr, {"head": {"sha": "c" * 40}, "mergeable": False}),
            "lookup failed": (ValueError("could not read"), None),
        }
        for name, (pulls, detail) in cases.items():
            with self.subTest(name):
                self.runs = []
                self._with_pr(pulls, detail)
                self.assertEqual(self.publish(), 2)
                self.assertIn("required check tests: absent or wrong publisher", self.output)
                self.assertNotIn(self.CONFLICT, self.output)
        self.assertEqual(self.posts, 0)

    def test_present_checks_never_look_up_the_pr(self):
        self.assertEqual(self.publish(), 0, self.output)
        self.assertFalse([p for p in self.api_calls if "/pulls" in p], self.api_calls)

    def test_required_classic_status_with_null_app_binding_is_enforced(self):
        self.requirements.append({"context": "external", "app_id": None})
        self.assertEqual(self.publish(), 2)
        self.statuses.append(dict(id=9, context="external", state="success", creator={"id": 99}))
        self.assertEqual(self.publish(), 0, self.output)

    def test_required_failure_pending_neutral_skipped_and_wrong_app_block(self):
        for conclusion in ("failure", "neutral", "skipped", None):
            self.runs[0]["conclusion"] = conclusion
            self.assertEqual(self.publish(), 2)
        self.runs[0]["conclusion"] = "success"
        self.runs[0]["app"]["id"] = 8
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_only_exact_own_context_is_excluded(self):
        self.requirements.append({"context": CONTEXT + "-other", "app_id": None})
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_own_named_check_failure_or_pending_blocks_new_and_resumed_publication(self):
        for resumed in (False, True):
            for state, conclusion in (("completed", "failure"), ("in_progress", None)):
                with self.subTest(resumed=resumed, state=state):
                    self.statuses, self.posts = [], 0
                    self.runs = self.runs[:1]
                    if resumed:
                        self.attest(None)
                    before = self.posts
                    self.runs.append(dict(id=9, name=CONTEXT, head_sha=HEAD, status=state,
                                          conclusion=conclusion, app={"id": 99}))
                    self.assertEqual(self.publish(), 2)
                    self.assertEqual(self.posts, before)
        self.runs[-1].update(status="completed", conclusion="success")
        self.assertEqual(self.publish(), 0, self.output)

    def test_own_named_check_introduced_during_attest_must_pass_final_readback(self):
        for state, conclusion in (("completed", "failure"), ("in_progress", None)):
            with self.subTest(state=state):
                self.statuses, self.posts = [], 0
                self.runs = self.runs[:1]
                def introduce(args):
                    self.attest(args)
                    self.runs.append(dict(id=9, name=CONTEXT, head_sha=HEAD, status=state,
                                          conclusion=conclusion, app={"id": 99}))
                    return 0
                with mock.patch.object(gate, "attest", introduce):
                    self.assertEqual(self.publish(), 2)
                    self.assertNotIn("PR_RELEASE_GATE_PUBLISHED", self.output)
                self.assertEqual(self.posts, 1)

    def test_partial_check_pages_and_status_pages_refuse(self):
        original = self.api
        def partial(path, root):
            if "/check-runs?" in path:
                return {"total_count": 2, "check_runs": self.runs if "page=1" in path else []}
            return original(path, root)
        self.patch("_publication_api", partial)
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_failure_on_later_check_page_is_not_hidden(self):
        first = self.runs + [dict(id=i, name="optional", head_sha=HEAD, status="completed",
                                  conclusion="success", app={"id": 7}) for i in range(2, 101)]
        last = [dict(id=101, name="tests", head_sha=HEAD, status="completed",
                     conclusion="failure", app={"id": 7})]
        original = self.api
        def pages(path, root):
            if "/check-runs?" in path:
                return {"total_count": 101, "check_runs": first if path.endswith("page=1") else last}
            return original(path, root)
        self.patch("_publication_api", pages)
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_strictness_policy_drift_refuses_before_attest(self):
        original = self.api
        def change(path, root):
            result = original(path, root)
            if "/check-runs?" in path:
                self.strict = True
            return result
        self.patch("_publication_api", change)
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_identity_and_policy_drift_before_attest_refuse(self):
        original = self.api
        for drift in ("head", "branch", "base", "remote", "main_tip", "policy"):
            self.head, self.remote, self.base, self.branch = HEAD, HEAD, BASE, "feature/test"
            self.main_tip = BASE
            count = 0
            def mutate(path, root):
                nonlocal count
                result = original(path, root)
                if "/check-runs?" in path:
                    count += 1
                    if drift == "policy":
                        self.requirements.append({"context": "changed", "app_id": None})
                    else:
                        setattr(self, drift, "c" * 40 if drift != "branch" else "other")
                return result
            with mock.patch.object(gate, "_publication_api", mutate):
                self.assertEqual(self.publish(), 2, drift)
            self.requirements = self.requirements[:2]
        self.assertEqual(self.posts, 0)

    def test_failed_attest_requires_authoritative_matching_readback(self):
        self.patch("attest", lambda args: 1)
        self.assertNotEqual(self.publish(), 0)
        self.assertNotIn("PR_RELEASE_GATE_PUBLISHED", self.output)

    def test_lost_ack_can_recover_from_latest_matching_status(self):
        def lost_ack(args):
            self.attest(args)
            return 1
        self.patch("attest", lost_ack)
        self.assertEqual(self.publish(), 0, self.output)

    def test_wrong_publisher_or_newer_failure_does_not_prove_publication(self):
        for change in ({"creator": {"id": 99}}, {"state": "failure"}, {"state": "pending"},
                       {"description": "forged"}, {"context": CONTEXT + "-other"}):
            def invalid(args):
                self.attest(args)
                self.statuses[0].update(change)
                return 0
            self.patch("attest", invalid)
            self.statuses = []
            self.assertEqual(self.publish(), 2)

    def test_handoff_publishes_when_required_only(self):
        self.assertEqual(gate.publish_if_required(self.root), 0)
        self.assertEqual(self.posts, 1)
        self.requirements = self.requirements[:1]
        self.statuses = []
        self.assertEqual(gate.publish_if_required(self.root), 0)
        self.assertEqual(self.posts, 1)

    def test_actual_missing_receipt_file_refuses_before_any_write(self):
        self.patch("verify_receipt", REAL_VERIFY)
        self.patch("receipt_path", lambda root: self.root / "absent-receipt.json")
        self.assertEqual(self.publish(), 2)
        self.assertIn("missing exact-SHA", self.output)
        self.assertEqual(self.posts, 0)

    def test_dirty_candidate_refuses(self):
        self.patch("clean", lambda root: False)
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_handoff_environment_redirects_refuse_before_policy_or_git_reads(self):
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_EXEC_PATH",
                     "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GH_HOST", "GH_REPO"):
            with mock.patch.dict(os.environ, {name: "redirected"}), \
                    mock.patch.object(gate, "run_git") as git, \
                    mock.patch.object(gate, "_publication_api") as api:
                with self.assertRaisesRegex(ValueError, "redirected"):
                    gate.publish_if_required(self.root)
                git.assert_not_called()
                api.assert_not_called()
                self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_receipt_swap_after_checks_refuses_before_attest(self):
        original = self.api
        def swapped(path, root):
            result = original(path, root)
            if "/check-runs?" in path:
                self.receipt["review_report_sha256"] = "e" * 64
            return result
        self.patch("_publication_api", swapped)
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_optional_failure_is_visible_and_does_not_become_required(self):
        self.runs.append(dict(id=2, name="advisory", head_sha=HEAD, status="completed",
                              conclusion="failure", app={"id": 8}))
        self.assertEqual(self.publish(), 0, self.output)
        self.assertIn("advisory", self.output)

    def test_receipt_app_binding_and_malformed_publisher_objects_refuse(self):
        self.requirements[1]["app_id"] = 42
        self.assertEqual(self.publish(), 2)
        self.requirements[1]["app_id"] = None
        self.runs[0]["app"] = "malformed"
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_api_host_pinning_and_unreadable_policy_are_not_an_exemption(self):
        spec = importlib.util.spec_from_file_location("transport_gate", Path(gate.__file__))
        transport = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(transport)
        with mock.patch.object(transport.subprocess, "run", return_value=SimpleNamespace(
                returncode=0, stdout="[]", stderr="")) as run:
            self.assertEqual(transport._publication_api("repos/Owner/Repo/rules/branches/main", self.root), [])
            self.assertEqual(run.call_args.args[0][-2:], ["--hostname", "github.com"])
        for message in ("Not Found", "Resource not accessible by integration"):
            with mock.patch.object(transport.subprocess, "run", return_value=SimpleNamespace(
                    returncode=1, stdout=json.dumps({"message": message}), stderr=message)):
                with self.assertRaises(ValueError):
                    transport._publication_api("repos/Owner/Repo/branches/main/protection/required_status_checks", self.root)

    def test_protected_branch_without_required_checks_reads_as_empty_policy(self):
        # GitHub's exact 404 body when main is protected but requires no status checks
        # (observed on CleanExpo/RestoreAssist 23/10/2026). It is as definite as
        # "Branch not protected"; a generic 404 still refuses (test above).
        spec = importlib.util.spec_from_file_location("transport_gate", Path(gate.__file__))
        transport = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(transport)
        for message in ("Branch not protected", "Required status checks not enabled"):
            with mock.patch.object(transport.subprocess, "run", return_value=SimpleNamespace(
                    returncode=1, stdout=json.dumps({"message": message, "status": "404"}), stderr=message)):
                self.assertEqual(
                    transport._publication_api("repos/Owner/Repo/branches/main/protection/required_status_checks", self.root),
                    {"contexts": [], "checks": []})
        # The same body on any other path is not an exemption.
        with mock.patch.object(transport.subprocess, "run", return_value=SimpleNamespace(
                returncode=1, stdout=json.dumps({"message": "Required status checks not enabled"}), stderr="")):
            with self.assertRaises(ValueError):
                transport._publication_api("repos/Owner/Repo/branches/main", self.root)

    def test_publish_cli_has_no_push_option(self):
        with mock.patch.object(gate.sys, "argv", ["gate", "publish", "--repo-path", str(self.root), "--push"]), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as rejected:
            gate.main()
        self.assertEqual(rejected.exception.code, 2)
        self.assertEqual(self.posts, 0)

    def test_classic_failure_and_ruleset_binding_are_required(self):
        self.requirements.append({"context": "external", "app_id": None})
        self.statuses = [dict(id=10, context="external", state="failure")]
        self.assertEqual(self.publish(), 2)
        original = self.api
        def bound_rules(path, root):
            if "/rules/branches/main" in path:
                return [{"type": "required_status_checks", "parameters": {
                    "required_status_checks": [{"context": "tests", "integration_id": 8}]}}]
            return original(path, root)
        self.requirements = self.requirements[:2]
        self.statuses = []
        self.patch("_publication_api", bound_rules)
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_app_bound_success_does_not_override_same_name_classic_failure(self):
        for state in ("failure", "pending"):
            self.statuses = [dict(id=999, context="tests", state=state)]
            self.assertEqual(self.publish(), 2, state)
            self.assertEqual(self.posts, 0)
        self.runs = []
        self.statuses = [dict(id=999, context="tests", state="success")]
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_final_receipt_revalidation_covers_new_and_existing_publication(self):
        original = self.api
        for already_published in (False, True):
            self.failure = None
            self.statuses = []
            self.posts = 0
            if already_published:
                self.attest(None)
            reads = 0
            def invalidate(path, root):
                nonlocal reads
                result = original(path, root)
                if "/statuses?" in path:
                    reads += 1
                    if reads == 3:
                        self.failure = "independent review report changed during remote readback"
                return result
            with mock.patch.object(gate, "_publication_api", invalidate):
                self.assertEqual(self.publish(), 2)
                self.assertIn("review report changed", self.output)

    def test_actual_report_change_and_receipt_deletion_during_readback_refuse(self):
        # Exercise real HMAC/file-integrity validation; report-schema and mirror
        # semantics have their own unchanged suites and are stubbed only here.
        key = self.root / "throwaway.key"
        key.write_bytes(b"fixture-only-key")
        receipt_file, report = self.root / "receipt.json", self.root / "review.json"
        self.patch("KEY_PATH", key)
        self.patch("receipt_path", lambda root: receipt_file)
        self.patch("verify_receipt", REAL_VERIFY)
        self.patch("load_review", lambda *args: {})
        self.patch("check_ci_mirror", lambda *args: None)
        self.patch("check_engineering_requirements", lambda *args: None)
        self.patch("has_content_delta", lambda *args: True)
        original = self.api
        for already_published in (False, True):
            for mutation in ("report", "receipt"):
                with self.subTest(existing=already_published, mutation=mutation):
                    report.write_text("{}")
                    self.receipt.update(schema=gate.SCHEMA, root=str(self.root), primary_agent="codex",
                                        issued_at=datetime.now(timezone.utc).isoformat(),
                                        review_report_path=str(report),
                                        review_report_sha256=hashlib.sha256(report.read_bytes()).hexdigest())
                    receipt_file.write_text(json.dumps(dict(self.receipt, signature=gate.sign(self.receipt))))
                    self.statuses, self.posts = [], 0
                    if already_published:
                        self.attest(None)
                    reads = 0
                    def invalidate(path, root):
                        nonlocal reads
                        result = original(path, root)
                        if "/statuses?" in path:
                            reads += 1
                            if reads == 3:
                                if mutation == "report":
                                    report.write_text('{"changed":true}')
                                else:
                                    receipt_file.unlink()
                        return result
                    with mock.patch.object(gate, "_publication_api", invalidate):
                        self.assertEqual(self.publish(), 2)
                    self.assertNotIn("PR_RELEASE_GATE_PUBLISHED", self.output)
                    self.assertIn("changed after receipt issue" if mutation == "report" else "missing exact-SHA", self.output)

    def test_unknown_policy_and_incomplete_status_history_refuse(self):
        original = self.api
        for malformed in (None, {}, {"contexts": []}, {"contexts": ["tests"], "checks": "unknown"}):
            def bad_policy(path, root):
                return malformed if "/protection/required_status_checks" in path else original(path, root)
            with mock.patch.object(gate, "_publication_api", bad_policy):
                self.assertEqual(self.publish(), 2)
        def repeated_page(path, root):
            if "/statuses?" in path:
                return [dict(id=i, context="external", state="success") for i in range(100)]
            return original(path, root)
        self.patch("_publication_api", repeated_page)
        self.assertEqual(self.publish(), 2)
        self.assertEqual(self.posts, 0)

    def test_newer_failure_supersedes_older_matching_success(self):
        self.attest(None)
        self.statuses.insert(0, dict(id=10, context=CONTEXT, state="failure", creator={"id": 42}))
        self.patch("attest", lambda args: 1)
        self.assertEqual(self.publish(), 2)

    def test_pr_create_cannot_forget_required_publication(self):
        self.patch("ensure_branch_not_reused", lambda root, *_: None)
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            return SimpleNamespace(returncode=0, stdout="created\n", stderr="")
        self.patch("subprocess", SimpleNamespace(run=run))
        args = argparse.Namespace(repo_path=str(self.root), base="main", title="Fix", body_file="body.md")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gate.pr_create(args), 0)
        self.assertEqual(self.posts, 1)
        self.assertEqual(commands[0][:3], ["gh", "pr", "create"])
        self.statuses = []
        self.patch("attest", lambda args: 1)
        commands.clear()
        self.assertEqual(gate.pr_create(args), 2)
        self.assertEqual(commands, [])

    def test_hook_create_and_ready_cannot_forget_required_publication(self):
        self.patch("remote_checks_problems", lambda *args: [])
        # `ready` is refused for every agent since the founder ruling of 24/11/2026 (R2), so
        # only `create` reaches publication; a refused `ready` posts nothing. An agent's create
        # must be a draft (UNI-3547).
        for action, want in (("create --draft", 0), ("ready", 2)):
            self.statuses = []
            payload = json.dumps({"tool_input": {"command": "gh pr " + action, "cwd": str(self.root)}})
            with mock.patch.object(gate.sys, "stdin", io.StringIO(payload)), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(gate.hook(), want, action)
        self.assertEqual(self.posts, 1)

    def test_the_hook_tells_verify_that_a_pr_action_publishes_no_commit(self):
        """UNI-3566: [] (no commit), never None, which means the destination is unknown."""
        seen = []
        self.patch("remote_checks_problems", lambda *args: [])
        self.patch("verify_receipt", lambda *a, **k: seen.append(k.get("published")) or 1)
        payload = json.dumps({"tool_input": {"command": "gh pr create --draft", "cwd": str(self.root)}})
        with mock.patch.object(gate.sys, "stdin", io.StringIO(payload)), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            gate.hook()
        self.assertEqual(seen[0], [])


class DispatchHintOnRefusalTests(PublishFixture):
    """UNI-3640, 29/11/2026, RestoreAssist 646c4f82: where `main` requires the receipt status,
    the publish step refuses before head_github_problems does, and its text never named the
    workflow the repository declares in `.github/pr-release-gate-dispatch` (RA-8630). These use
    a real repository with real declarations and the real head_github_problems, so whichever
    step refuses first is the one measured."""

    COMMAND = "gh workflow run pr-checks.yml --ref feature/test"
    SUITE = "Unit Tests"

    def setUp(self):
        super().setUp()
        self.workflows, self.hidden = [], 0  # None: GitHub could not be read
        # Passed in, not patched: the api default was bound when the gate was imported.
        self.patch("head_github_problems",
                   lambda head, cwd, api=self.gh_api: REAL_HEAD_PROBLEMS(head, cwd, api))
        for name, text in {"workflows/pr-checks.yml": "on: workflow_dispatch\n",
                           "workflows/deploy.yml": "on: workflow_dispatch\n",
                           "pr-release-gate-dispatch": "pr-checks.yml  # safe\n",
                           "pr-release-gate-full-suite": self.SUITE + "\n"}.items():
            path = self.root / ".github" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.real_git("init", "-q", "-b", self.branch)
        self.commit_all()

    def commit_all(self):
        self.real_git("add", "-A")
        self.real_git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                      "commit", "-qm", "declare")
        self.head = self.remote = self.real_git("rev-parse", "HEAD")
        self.receipt["head_sha"] = self.runs[0]["head_sha"] = self.head

    def real_git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, text=True,
                              capture_output=True).stdout.strip()

    def gh_api(self, path, cwd):
        if "/check-runs?" in path:
            return {"total_count": len(self.runs), "check_runs": self.runs}
        if "/actions/runs?" in path:
            return self.workflow_list(path, "{owner}/{repo}")
        return {"steps": [1], "runner_name": "r"}

    def api(self, path, root):
        if "/actions/runs?" in path:
            return self.workflow_list(path, "Owner/Repo")
        return super().api(path, root)

    def workflow_list(self, path, repo):
        self.assertEqual(path, f"repos/{repo}/actions/runs?head_sha={self.head}&per_page=100")
        if self.workflows is None:
            raise ValueError("could not read GitHub")
        return {"total_count": len(self.workflows) + self.hidden, "workflow_runs": self.workflows}

    def add_run(self, name, conclusion="success", app=7, slug="github-actions"):
        self.runs.append(dict(id=len(self.runs) + 50, name=name, head_sha=self.head,
                              status="completed" if conclusion else "in_progress",
                              conclusion=conclusion, app={"id": app, "slug": slug}))

    @contextlib.contextmanager
    def gh_commands(self, stdout=""):
        """Every `gh` command the gate runs, faked; every other command runs for real."""
        ran, real = [], subprocess.run

        def run(command, *args, **kwargs):
            if command[0] != "gh":
                return real(command, *args, **kwargs)
            ran.append(command)
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        with mock.patch.object(gate.subprocess, "run", run):
            yield ran

    def by_pr_create(self):
        """(exit code, everything printed, gh commands run) from the `pr-create` command."""
        args = argparse.Namespace(repo_path=str(self.root), base="main", title="Fix",
                                  body_file="body.md")
        out = io.StringIO()
        with self.gh_commands("created\n") as ran, contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            rc = gate.pr_create(args)
        return rc, out.getvalue(), ran

    def by_hook(self):
        """The same three from the PreToolUse hook on a typed `gh pr create`."""
        payload = json.dumps({"tool_input": {"command": "gh pr create --draft", "cwd": str(self.root)}})
        out = io.StringIO()
        with self.gh_commands() as ran, mock.patch.object(gate.sys, "stdin", io.StringIO(payload)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = gate.hook()
        return rc, out.getvalue(), ran

    def refused(self, path):
        rc, text, ran = path()
        self.assertEqual(rc, 2, text)
        self.assertEqual(ran, [], "a refused create ran gh")
        self.assertNotIn("deploy.yml", text)  # undeclared: never named
        return text

    def assert_named_once(self, text):
        self.assertEqual(text.count(self.COMMAND), 1, text)

    def full_suite_absent(self, path):
        text = self.refused(path)
        self.assertIn(f"full-suite check '{self.SUITE}': absent", text)
        self.assert_named_once(text)
        self.assertEqual(self.posts, 0)

    def test_pr_create_names_the_declared_workflow_when_the_full_suite_is_absent(self):
        self.full_suite_absent(self.by_pr_create)

    def test_hook_names_the_declared_workflow_when_the_full_suite_is_absent(self):
        self.full_suite_absent(self.by_hook)

    def test_a_head_with_no_actions_run_names_it_whatever_refuses_first(self):
        def external(state):
            return dict(id=9, context="external", state=state, creator={"id": 99})
        receipt = self.requirements[1]
        outside = {"context": "external", "app_id": None}
        # label: (required contexts, statuses, what the refusal says)
        cases = {
            "required check absent": (self.requirements, [], "required check tests: absent"),
            "required status pending": ([outside, receipt], [external("pending")],
                                        "required status external: pending"),
            "required status failed": ([outside, receipt], [external("failure")],
                                       "required status external: failure"),
            "full suite absent": ([receipt], [], "full-suite check 'Unit Tests': absent"),
        }
        for label, (requirements, statuses, says) in cases.items():
            for path in (self.by_pr_create, self.by_hook):
                with self.subTest(label, path=path.__name__):
                    self.runs = []
                    self.add_run("Vercel", app=8, slug="vercel")
                    self.requirements, self.statuses = list(requirements), list(statuses)
                    text = self.refused(path)
                    self.assertIn(says, text)
                    self.assert_named_once(text)
        self.assertEqual(self.posts, 0)

    def test_no_actions_run_is_reason_enough_where_no_suite_is_declared(self):
        (self.root / ".github/pr-release-gate-full-suite").unlink()
        self.commit_all()
        pending = dict(id=9, context="external", state="pending", creator={"id": 99})
        receipt = self.requirements[1]
        self.requirements = [{"context": "external", "app_id": None}, receipt]
        for slug, named in (("vercel", True), ("github-actions", False)):
            for path in (self.by_pr_create, self.by_hook):
                with self.subTest(slug, path=path.__name__):
                    self.runs, self.statuses = [], [pending]
                    self.add_run("Vercel" if named else "lint", slug=slug)
                    text = self.refused(path)
                    self.assertIn("required status external: pending", text)
                    self.assertEqual(text.count(self.COMMAND), int(named), text)
        # Nothing for publish to refuse: the head check that follows it must name it instead.
        for path in (self.by_pr_create, self.by_hook):
            with self.subTest("publish passes", path=path.__name__):
                self.runs, self.statuses, self.requirements = [], [], [receipt]
                self.add_run("Vercel", slug="vercel")
                text = self.refused(path)
                self.assertIn("no GitHub Actions run", text)
                self.assert_named_once(text)

    def test_without_a_required_receipt_the_head_check_names_it_once_and_visibly(self):
        # No publish step here, so head_github_problems refuses. Its callers print only the
        # first eight problems: neither the absent suite nor the hint may sit behind them.
        self.requirements = self.requirements[:1]
        for failed in (0, 12):
            for path in (self.by_pr_create, self.by_hook):
                with self.subTest(failed=failed, path=path.__name__):
                    self.runs = self.runs[:1]
                    for n in range(failed):
                        self.add_run(f"shard {n}", "failure")
                    self.full_suite_absent(path)

    def test_another_apps_check_of_the_same_name_does_not_hide_it(self):
        # A hand start makes an Actions run, so only an Actions run of the suite counts as one.
        for required in (self.requirements, self.requirements[:1]):
            for path in (self.by_pr_create, self.by_hook):
                with self.subTest(required=len(required), path=path.__name__):
                    self.runs = self.runs[:1]
                    self.add_run(self.SUITE, "failure", app=8, slug="vercel")
                    self.requirements = list(required)
                    text = self.refused(path)
                    self.assertIn(f"full-suite check '{self.SUITE}': failure", text)
                    self.assert_named_once(text)

    def test_many_declared_suites_do_not_push_the_no_actions_reason_out_of_sight(self):
        names = [f"Suite {n}" for n in range(12)]
        (self.root / ".github/pr-release-gate-full-suite").write_text("\n".join(names) + "\n")
        self.commit_all()
        self.requirements = self.requirements[:1]
        for path in (self.by_pr_create, self.by_hook):
            with self.subTest(path.__name__):
                self.runs = []
                self.add_run("Vercel", slug="vercel", app=8)
                for n in range(12):
                    self.add_run(f"other {n}", "failure", slug="vercel", app=8)
                text = self.refused(path)
                for says in ("no GitHub Actions run", *(f"'{n}': absent" for n in names)):
                    self.assertIn(says, text)
                self.assert_named_once(text)

    def two_declared(self):
        """Two declared workflows and suites: Unit Tests has an Actions run, Second Suite none."""
        (self.root / ".github/pr-release-gate-dispatch").write_text("pr-checks.yml\nsecond.yml\n")
        (self.root / ".github/workflows/second.yml").write_text("on: workflow_dispatch\n")
        (self.root / ".github/pr-release-gate-full-suite").write_text("Unit Tests\nSecond Suite\n")
        self.commit_all()
        self.add_run(self.SUITE, None)

    def ran(self, name, status="in_progress", **changed):
        return {"path": f".github/workflows/{name}", "status": status, "head_sha": self.head,
                **changed}

    def refusals(self):
        """The refusal on both paths, and from head_github_problems asked alone."""
        yield "pr-create", self.refused(self.by_pr_create)
        yield "hook", self.refused(self.by_hook)
        yield "head", " ".join(REAL_HEAD_PROBLEMS(self.head, str(self.root), self.gh_api)[:8])

    SECOND = "gh workflow run second.yml --ref feature/test"

    def test_only_a_workflow_with_no_run_on_the_head_is_named(self):
        self.two_declared()
        for status in ("queued", "in_progress", "completed"):
            self.workflows = [self.ran("pr-checks.yml", status)]
            for path, text in self.refusals():
                with self.subTest(status, path=path):
                    self.assertIn("full-suite check 'Second Suite': absent", text)
                    self.assertEqual(text.count(self.SECOND), 1, text)
                    self.assertNotIn(self.COMMAND, text)

    def test_no_command_is_given_when_every_declared_workflow_has_a_run(self):
        self.two_declared()
        self.workflows = [self.ran("pr-checks.yml"), self.ran("second.yml", "completed")]
        for path, text in self.refusals():
            with self.subTest(path):
                self.assertIn("full-suite check 'Second Suite': absent", text)
                self.assertIn("already has a run on this head", text)
                self.assertNotIn("gh workflow run", text)

    def test_a_list_that_cannot_be_read_in_full_names_no_workflow(self):
        self.two_declared()
        mine = self.ran("pr-checks.yml")
        for label, workflows, hidden in (
                ("refused", None, 0), ("partial", [mine], 3), ("over-full", [mine], -1),
                ("no path", [{"status": "queued", "head_sha": self.head}], 0),
                ("not a run", [None], 0), ("not a list", {}, 0),
                ("another head", [self.ran("second.yml", head_sha="b" * 40)], 0)):
            self.workflows, self.hidden = workflows, hidden
            for path, text in self.refusals():
                with self.subTest(label, path=path):
                    self.assertIn("full-suite check 'Second Suite': absent", text)
                    self.assertIn("could not be read", text)
                    self.assertNotIn("gh workflow run", text)

    def test_a_run_of_an_undeclared_workflow_hides_nothing(self):
        self.two_declared()
        self.workflows = [self.ran("deploy.yml"), self.ran("nested/pr-checks.yml")]
        for path, text in self.refusals():
            with self.subTest(path):
                for command in (self.COMMAND, self.SECOND):
                    self.assertEqual(text.count(command), 1, text)

    def test_a_suite_that_is_running_or_ran_red_is_never_told_to_start_again(self):
        # A second hand start cancels or doubles the first (RA-8630).
        for conclusion in (None, "failure", "cancelled"):
            for required in (self.requirements, self.requirements[:1]):
                for path in (self.by_pr_create, self.by_hook):
                    with self.subTest(conclusion=conclusion, required=len(required),
                                      path=path.__name__):
                        self.runs = self.runs[:1]
                        self.add_run(self.SUITE, conclusion)
                        self.requirements = list(required)
                        text = self.refused(path)
                        self.assertIn(self.SUITE, text)
                        self.assertNotIn("gh workflow run", text)

    def test_a_refusal_the_runs_did_not_cause_is_unchanged(self):
        self.add_run(self.SUITE)
        self.statuses = [dict(id=9, context="tests", state="failure", creator={"id": 99})]
        for path in (self.by_pr_create, self.by_hook):
            with self.subTest(path.__name__):
                text = self.refused(path)
                self.assertIn("required status tests: failure\n", text)
                self.assertNotIn("gh workflow run", text)

    def test_a_conflicting_pr_is_still_told_only_to_rebuild(self):
        # A hand start cannot make a conflicting PR mergeable, so it is not offered one.
        self.runs = []
        self.patch("pr_conflicts_with_main", lambda *a: True)
        for path in (self.by_pr_create, self.by_hook):
            with self.subTest(path.__name__):
                text = self.refused(path)
                self.assertIn(gate.CONFLICTING_PR, text)
                self.assertNotIn("gh workflow run", text)

    def test_attest_run_by_itself_names_it_too(self):
        self.patch("attest", REAL_ATTEST)
        err = io.StringIO()
        with self.gh_commands(self.head + "\n") as ran, contextlib.redirect_stderr(err):
            self.assertEqual(gate.attest(argparse.Namespace(repo_path=str(self.root))), 2)
        self.assertIn(f"full-suite check '{self.SUITE}': absent", err.getvalue())
        self.assert_named_once(err.getvalue())
        self.assertFalse([c for c in ran if "POST" in c], "a refused attest posted")

    def test_a_green_head_still_opens_the_pr(self):
        self.add_run(self.SUITE)
        rc, text, ran = self.by_pr_create()
        self.assertEqual(rc, 0, text)
        self.assertEqual(ran[0][:3], ["gh", "pr", "create"])
        self.assertEqual(self.posts, 1)


class StartsTheDeclaredFullSuite(PublishFixture):
    """RA-8653. RestoreAssist's "Unit Tests" runs only on pull_request (pr-checks.yml), so a new
    branch has no run of it, and publish refused "full-suite check 'Unit Tests': absent" until
    someone started the workflow by hand (25/11/2026, head dd18c9c22). Now `publish` and
    `pr-create` start the workflow the repository declares in .github/pr-release-gate-dispatch,
    once, on the exact pushed head, wait for the check, and judge it exactly as before. On the
    old code every test here that expects a publication refuses instead."""

    SUITE = "Unit Tests"
    WAIT = 600.0

    def setUp(self):
        super().setUp()
        self.patch("STATE_DIR", self.root / "state")
        self.workflows: list | None = []
        self.dispatched: list = []
        self.clock = 0.0
        self.on_dispatch = "success"  # the conclusion GitHub reaches for a started suite
        self.patch("_dispatch_workflow", self.dispatch, create=True)
        self.patch("_sleep", self.sleep, create=True)
        self.patch("_clock", lambda: self.clock, create=True)
        self.files = {"workflows/pr-checks.yml": "on: workflow_dispatch\n",
                      "workflows/deploy.yml": "on: workflow_dispatch\n",
                      "pr-release-gate-dispatch": "pr-checks.yml  # safe\n",
                      "pr-release-gate-full-suite": self.SUITE + "\n"}
        self.real_git("init", "-q", "-b", self.branch)
        self.commit(self.files)
        self.base = self.receipt["base_sha"] = self.head

    def real_git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, text=True,
                              capture_output=True).stdout.strip()

    def commit(self, files: dict) -> None:
        for name, text in files.items():
            path = self.root / ".github" / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.real_git("add", "-A")
        self.real_git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                      "commit", "-qm", "c", "--allow-empty")
        self.head = self.remote = self.receipt["head_sha"] = self.real_git("rev-parse", "HEAD")
        for run in self.runs:
            run["head_sha"] = self.head

    def api(self, path, root):
        if "/actions/runs?" in path:
            self.api_calls.append(path)
            if self.workflows is None:
                raise ValueError("could not read GitHub")
            return {"total_count": len(self.workflows), "workflow_runs": self.workflows}
        return super().api(path, root)

    def dispatch(self, repo, workflow, ref, root):
        self.dispatched.append((repo, workflow, ref))
        self.workflows.append({"path": f".github/workflows/{workflow}", "status": "queued",
                               "head_sha": self.head})

    def suite_run(self, conclusion):
        return dict(id=77, name=self.SUITE, head_sha=self.head,
                    status="completed" if conclusion else "in_progress", conclusion=conclusion,
                    app={"id": 7, "slug": "github-actions"})

    def sleep(self, seconds):
        # GitHub's side: a started suite shows up in progress, then finishes.
        self.clock += seconds
        if not self.dispatched and not self.workflows:
            return
        current = [r for r in self.runs if r.get("name") == self.SUITE]
        if not current:
            self.runs.append(self.suite_run(None))
        elif self.on_dispatch is not None:
            self.runs[self.runs.index(current[0])] = self.suite_run(self.on_dispatch)

    def publish_with(self, wait=WAIT):
        args = argparse.Namespace(repo_path=str(self.root))
        if wait is not None:
            args.full_suite_wait = wait
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = gate.publish(args)
        self.output = out.getvalue()
        return rc

    def test_absent_suite_is_started_once_then_published_when_it_passes(self):
        self.assertEqual(self.publish_with(), 0, self.output)
        self.assertEqual(self.dispatched, [("Owner/Repo", "pr-checks.yml", self.branch)])
        self.assertEqual(self.posts, 1)

    def test_pr_create_goes_from_gate_pass_to_a_draft_pr_with_no_hand_start(self):
        ran, real = [], subprocess.run

        def run(command, *args, **kwargs):
            if command[0] != "gh":
                return real(command, *args, **kwargs)
            ran.append(command)
            return SimpleNamespace(returncode=0, stdout="created\n", stderr="")
        args = argparse.Namespace(repo_path=str(self.root), base="main", title="Fix",
                                  body_file="body.md", full_suite_wait=self.WAIT)
        out = io.StringIO()
        with mock.patch.object(gate.subprocess, "run", run), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            rc = gate.pr_create(args)
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual([c[:4] for c in ran], [["gh", "pr", "create", "--draft"]])
        self.assertEqual(len(self.dispatched), 1)

    def test_a_suite_that_goes_red_after_the_start_still_refuses(self):
        self.on_dispatch = "failure"
        self.assertEqual(self.publish_with(), 2, self.output)
        self.assertIn(f"full-suite check '{self.SUITE}': failure", self.output)
        self.assertEqual((len(self.dispatched), self.posts), (1, 0))

    def test_a_suite_still_running_when_the_wait_ends_refuses_and_is_not_started_again(self):
        self.on_dispatch = None
        self.assertEqual(self.publish_with(), 2, self.output)
        self.assertIn(f"full-suite check '{self.SUITE}': in_progress", self.output)
        self.assertGreaterEqual(self.clock, self.WAIT)
        self.assertEqual(self.publish_with(), 2, self.output)
        self.assertEqual(len(self.dispatched), 1, "a second publish started the suite again")
        self.assertEqual(self.posts, 0)

    def test_a_workflow_already_started_on_the_head_is_waited_for_not_started(self):
        self.workflows = [{"path": ".github/workflows/pr-checks.yml", "status": "queued",
                           "head_sha": self.head}]
        self.assertEqual(self.publish_with(), 0, self.output)
        self.assertEqual(self.dispatched, [])

    def test_a_start_github_has_not_listed_yet_is_not_repeated(self):
        # GitHub lists a dispatched run a few seconds late: the machine remembers its start.
        self.patch("_dispatch_workflow", lambda *a: self.dispatched.append(a), create=True)
        self.on_dispatch = None
        self.publish_with(wait=0)
        self.publish_with(wait=0)
        self.assertEqual(len(self.dispatched), 1)

    def test_nothing_is_started_where_it_cannot_be_safely_chosen(self):
        cases = {
            "no dispatch declaration": {"pr-release-gate-dispatch": None},
            "declared workflow missing": {"workflows/pr-checks.yml": None},
            "no full-suite declaration": {"pr-release-gate-full-suite": None},
        }
        for label, change in cases.items():
            with self.subTest(label):
                self.setUp()
                self.commit(change)
                self.base = self.receipt["base_sha"] = self.head
                self.assertEqual(self.publish_with(), 0 if "full-suite" in label else 2,
                                 self.output)
                self.assertEqual(self.dispatched, [], label)

    def test_a_branch_cannot_add_a_workflow_to_start(self):
        # The list is read from the main commit the branch started from, never the branch.
        self.commit({"pr-release-gate-dispatch": None})
        self.base = self.receipt["base_sha"] = self.head
        self.commit({"pr-release-gate-dispatch": "deploy.yml\n"})
        self.assertEqual(self.publish_with(), 2, self.output)
        self.assertEqual(self.dispatched, [])

    def test_an_unreadable_run_list_starts_nothing(self):
        self.workflows = None
        self.assertEqual(self.publish_with(), 2, self.output)
        self.assertEqual(self.dispatched, [])

    def test_the_hook_lane_starts_nothing_it_only_names_the_way(self):
        # The PreToolUse hook holds a tool call open, so it never waits on a suite: its
        # publication (no full_suite_wait) refuses with the hint, as before.
        self.assertEqual(self.publish_with(wait=None), 2, self.output)
        self.assertEqual(self.dispatched, [])
        self.assertIn("gh workflow run pr-checks.yml --ref feature/test", self.output)
        self.assertIn("publish --repo-path", self.output)


if __name__ == "__main__":
    unittest.main()
