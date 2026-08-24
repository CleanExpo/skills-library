#!/usr/bin/env python3

import json
import hashlib
import ast
import io
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT = pathlib.Path(__file__).with_name("senior_harness.py")
PIN = "11bd71901bbe5b1630ceea73d27597364c9af683"
sys.path.insert(0, str(SCRIPT.parent))

from senior_harness import (
    Harness,
    is_windows,
    main,
    workflow_action_references,
    write_atomic,
)


class SeniorHarnessTests(unittest.TestCase):
    def make_repo(self) -> pathlib.Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = pathlib.Path(temporary.name)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "harness@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "Harness Test"], check=True)
        (root / ".github/workflows").mkdir(parents=True)
        (root / ".github/workflows/ci.yml").write_text(
            "on: [pull_request]\npermissions: {contents: read}\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@" + PIN + "\n",
            encoding="utf-8",
        )
        (root / "package.json").write_text('{"name":"fixture","private":true}\n', encoding="utf-8")
        (root / "src").mkdir()
        (root / "src/index.ts").write_text("export const healthy = true;\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "fixture"], check=True)
        return root

    def commit_fixture_changes(self, root: pathlib.Path) -> None:
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            text=True,
            stdout=subprocess.PIPE,
            check=True,
        )
        if status.stdout:
            subprocess.run(
                ["git", "-C", str(root), "commit", "-qm", "fixture update"],
                check=True,
            )

    def run_harness(
        self, root: pathlib.Path, fail_on: str = "never", extra_args=(),
        commit_changes: bool = True,
    ):
        if commit_changes:
            self.commit_fixture_changes(root)
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(root), "--fail-on", fail_on, *extra_args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        return result, json.loads(result.stdout)

    def run_harness_without_site_packages(
        self, root: pathlib.Path, fail_on: str = "never", extra_args=(),
        commit_changes: bool = True,
    ):
        if commit_changes:
            self.commit_fixture_changes(root)
        result = subprocess.run(
            [
                sys.executable,
                "-S",
                str(SCRIPT),
                str(root),
                "--fail-on",
                fail_on,
                *extra_args,
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        return result, json.loads(result.stdout)

    def test_all_required_planes_are_reported(self):
        result, report = self.run_harness(self.make_repo())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(report["planes"]), 13)
        self.assertEqual(report["verdict"], "UNPROVEN")
        self.assertTrue(all(value in {"PROVEN", "FAILED", "UNPROVEN", "NOT_APPLICABLE"} for value in report["planes"].values()))

    def test_unpinned_action_mutant_is_caught_and_restoration_passes(self):
        root = self.make_repo()
        clean, clean_report = self.run_harness(root)
        self.assertFalse(any(item["id"] == "SH-SUPPLY-001" for item in clean_report["findings"]))

        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(workflow.read_text(encoding="utf-8").replace("@" + PIN, "@v4"), encoding="utf-8")
        mutant, mutant_report = self.run_harness(root, "failed")
        self.assertEqual(mutant.returncode, 1, mutant.stderr)
        finding = next(item for item in mutant_report["findings"] if item["id"] == "SH-SUPPLY-001")
        self.assertEqual(finding["status"], "FAILED")
        self.assertIn("actions/checkout@v4", "\n".join(finding["evidence"]))

        workflow.write_text(workflow.read_text(encoding="utf-8").replace("@v4", "@" + PIN), encoding="utf-8")
        restored, restored_report = self.run_harness(root, "failed")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertFalse(any(item["id"] == "SH-SUPPLY-001" for item in restored_report["findings"]))

    def test_duplicate_migration_prefix_is_blocking(self):
        root = self.make_repo()
        migrations = root / "supabase/migrations"
        migrations.mkdir(parents=True)
        (migrations / "20260824000000_one.sql").write_text("select 1;\n", encoding="utf-8")
        (migrations / "20260824000000_two.sql").write_text("select 2;\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        result, report = self.run_harness(root, "failed")
        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(item for item in report["findings"] if item["id"] == "SH-DB-001")
        self.assertTrue(finding["blocking"])
        self.assertEqual(finding["status"], "FAILED")

    def test_same_migration_prefix_in_independent_products_is_not_a_collision(self):
        root = self.make_repo()
        first = root / "apps/one/migrations"
        second = root / "apps/two/migrations"
        first.mkdir(parents=True)
        second.mkdir(parents=True)
        (first / "0001_init.sql").write_text("select 1;\n", encoding="utf-8")
        (second / "0001_init.sql").write_text("select 2;\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        result, report = self.run_harness(root, "failed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(item["id"] == "SH-DB-001" for item in report["findings"]))

    def test_fail_on_unproven_has_distinct_exit_code(self):
        result, report = self.run_harness(self.make_repo(), "unproven")
        self.assertEqual(report["verdict"], "UNPROVEN")
        self.assertEqual(result.returncode, 3)

    def test_remote_credentials_are_redacted_from_the_entire_receipt(self):
        root = self.make_repo()
        subprocess.run(
            ["git", "-C", str(root), "remote", "add", "origin", "https://canary-user:CANARY_REDACT_ME@example.invalid/org/repo.git"],
            check=True,
        )
        result, report = self.run_harness(root, commit_changes=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        rendered = json.dumps(report)
        self.assertNotIn("CANARY_REDACT_ME", rendered)
        self.assertNotIn("canary-user", rendered)
        self.assertNotIn("example.invalid", rendered)
        self.assertEqual(
            len(report["inventory"]["remote_host_hashes"]),
            1,
        )
        self.assertTrue(
            all(
                re.fullmatch(r"[0-9a-f]{64}", item["stdout"]["opaque_sha256"])
                for item in report["commands"]
            )
        )

    def test_signed_url_query_and_path_credentials_are_redacted_from_the_entire_receipt(self):
        root = self.make_repo()
        remote = (
            "https://example.invalid/token/CANARY_PATH_TOKEN/org/repo.git"
            "?X-Amz-Signature=CANARY_AMZ_SIGNATURE"
            "&X-Amz-Credential=CANARY_AMZ_CREDENTIAL"
            "&sig=CANARY_SHORT_SIGNATURE"
        )
        subprocess.run(
            ["git", "-C", str(root), "remote", "add", "origin", remote],
            check=True,
        )

        result, report = self.run_harness(root, commit_changes=False)

        self.assertEqual(result.returncode, 0, result.stderr)
        rendered = json.dumps(report)
        for canary in (
            "CANARY_PATH_TOKEN",
            "CANARY_AMZ_SIGNATURE",
            "CANARY_AMZ_CREDENTIAL",
            "CANARY_SHORT_SIGNATURE",
        ):
            self.assertNotIn(canary, rendered)
        self.assertNotIn("example.invalid", rendered)
        self.assertNotIn("org/repo", rendered)
        self.assertEqual(
            len(report["inventory"]["remote_repository_hashes"]),
            1,
        )

    def test_remote_names_repository_paths_and_dirty_filenames_are_not_serialized(self):
        root = self.make_repo()
        dirty_name = "CANARY_CUSTOMER_PII_FILENAME.txt"
        remote_name = "CANARY_REMOTE_NAME"
        repository_secret = "CANARY_REPO_PATH_SECRET"
        (root / dirty_name).write_text("private fixture\n", encoding="utf-8")
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "remote",
                "add",
                remote_name,
                "https://example.invalid/org/token/"
                + repository_secret
                + ".git",
            ],
            check=True,
        )

        result, report = self.run_harness(root, commit_changes=False)

        self.assertEqual(result.returncode, 0, result.stderr)
        rendered = json.dumps(report)
        for canary in (dirty_name, remote_name, repository_secret):
            self.assertNotIn(canary, rendered)
        self.assertTrue(report["inventory"]["dirty_worktree"])
        self.assertEqual(report["inventory"]["remote_count"], 1)

    def test_sensitive_environment_name_variants_are_not_inherited_by_commands(self):
        root = self.make_repo()
        sensitive = {
            "OPENAI_API_KEY_BACKUP": "CANARY_OPENAI_BACKUP",
            "DATABASE_URL": "CANARY_DATABASE_URL",
            "SUPABASE_SERVICE_ROLE": "CANARY_SERVICE_ROLE",
        }
        command = [
            sys.executable,
            "-c",
            "import os; print('|'.join(os.getenv(name, 'MISSING') for name in "
            "('OPENAI_API_KEY_BACKUP','DATABASE_URL','SUPABASE_SERVICE_ROLE')))",
        ]

        with mock.patch.dict(os.environ, sensitive, clear=False):
            harness = Harness(root)
            result = harness.run(command)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "MISSING|MISSING|MISSING")
        rendered = json.dumps(harness.commands)
        for canary in sensitive.values():
            self.assertNotIn(canary, rendered)

    def test_command_output_is_summarized_not_serialized(self):
        root = self.make_repo()
        harness = Harness(root)
        emitter = root / "emit.py"
        emitter.write_text(
            "print('CANARY_RAW_COMMAND_OUTPUT')\n",
            encoding="utf-8",
        )

        result = harness.run([sys.executable, str(emitter)])

        self.assertIn("CANARY_RAW_COMMAND_OUTPUT", result.stdout)
        rendered = json.dumps(harness.commands)
        self.assertNotIn("CANARY_RAW_COMMAND_OUTPUT", rendered)
        opaque = harness.commands[0]["stdout"]["opaque_sha256"]
        self.assertRegex(opaque, r"^[0-9a-f]{64}$")
        self.assertNotEqual(
            opaque,
            hashlib.sha256(result.stdout.encode("utf-8")).hexdigest(),
        )

    def test_missing_command_is_a_structured_result(self):
        root = self.make_repo()
        harness = Harness(root)

        with mock.patch(
            "senior_harness.subprocess.run",
            side_effect=FileNotFoundError,
        ):
            result = harness.run(["missing-command"])

        self.assertEqual(result.returncode, 127)
        self.assertIn("unavailable from this runtime", result.stderr)
        self.assertEqual(harness.commands[0]["exit_code"], 127)

    def test_timed_out_command_is_a_structured_result(self):
        root = self.make_repo()
        harness = Harness(root)

        with mock.patch(
            "senior_harness.subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                cmd=["git", "status"],
                timeout=30,
            ),
        ):
            result = harness.run(["git", "status"])

        self.assertEqual(result.returncode, 124)
        self.assertIn("timed out", result.stderr)
        self.assertEqual(harness.commands[0]["exit_code"], 124)

    def test_failed_repository_probes_cannot_produce_proven_identity(self):
        root = self.make_repo()
        matching_remote = "git@github.com:example-org/example-repo.git\n"
        cases = {
            "head_failed": [
                subprocess.CompletedProcess([], 0, "true\n", ""),
                subprocess.CompletedProcess([], 128, "", "head failed"),
                subprocess.CompletedProcess([], 0, "", ""),
                subprocess.CompletedProcess([], 0, "origin\n", ""),
                subprocess.CompletedProcess([], 0, matching_remote, ""),
            ],
            "status_failed": [
                subprocess.CompletedProcess([], 0, "true\n", ""),
                subprocess.CompletedProcess([], 0, "a" * 40 + "\n", ""),
                subprocess.CompletedProcess([], 128, "", "status failed"),
                subprocess.CompletedProcess([], 0, "origin\n", ""),
                subprocess.CompletedProcess([], 0, matching_remote, ""),
            ],
        }
        for label, results in cases.items():
            with self.subTest(label=label):
                harness = Harness(
                    root,
                    expected_repository="example-org/example-repo",
                )
                with mock.patch.object(harness, "run", side_effect=results):
                    harness.probe_repository()

                identity = next(
                    item
                    for item in harness.findings
                    if item.id == "SH-REPO-002"
                )
                probe = next(
                    item
                    for item in harness.findings
                    if item.id == "SH-REPO-004"
                )
                self.assertEqual(identity.status, "UNPROVEN")
                self.assertEqual(probe.status, "FAILED")
                self.assertTrue(probe.blocking)
                if label == "head_failed":
                    self.assertIsNone(harness.inventory["head_sha"])
                if label == "status_failed":
                    self.assertIsNone(harness.inventory["dirty_worktree"])

    @unittest.skipIf(os.name == "nt", "POSIX permission bits are not portable to Windows")
    def test_receipt_file_is_owner_only(self):
        root = self.make_repo()
        output = root / "receipt.json"

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(root),
                "--output",
                str(output),
                "--fail-on",
                "never",
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
        json.loads(output.read_text(encoding="utf-8"))

    def test_documented_interpreter_invocation_runs(self):
        skill = SCRIPT.parent.parent / "SKILL.md"
        content = skill.read_text(encoding="utf-8")
        self.assertIn("python3 scripts/senior_harness.py", content)
        self.assertIn("py -3 scripts/senior_harness.py", content)

        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("portable Senior Harness baseline", result.stdout)

    def test_scanner_parses_with_python_3_9_grammar(self):
        ast.parse(
            SCRIPT.read_text(encoding="utf-8"),
            filename=str(SCRIPT),
            feature_version=(3, 9),
        )

    def test_windows_file_output_fails_closed_without_acl_proof(self):
        root = self.make_repo()
        output = root / "receipt.json"
        stderr = io.StringIO()
        with mock.patch("senior_harness.is_windows", return_value=True), mock.patch.object(
            sys,
            "argv",
            [str(SCRIPT), str(root), "--output", str(output)],
        ), mock.patch("senior_harness.write_atomic") as writer, mock.patch(
            "sys.stderr", stderr
        ):
            result = main()

        self.assertEqual(result, 2)
        writer.assert_not_called()
        self.assertFalse(output.exists())
        self.assertIn("owner-only ACL", stderr.getvalue())

    def test_windows_detection_maps_runtime_name_without_global_mutation(self):
        for runtime_name, expected in (("nt", True), ("posix", False)):
            with self.subTest(runtime_name=runtime_name):
                runtime_os = mock.Mock(wraps=os)
                runtime_os.name = runtime_name
                with mock.patch("senior_harness.os", runtime_os):
                    self.assertIs(is_windows(), expected)

    def test_write_atomic_fails_closed_without_acl_proof(self):
        root = self.make_repo()
        output = root / "receipt.json"

        with mock.patch("senior_harness.is_windows", return_value=True):
            with self.assertRaisesRegex(OSError, "owner-only file ACL"):
                write_atomic(output, "{}\n")

        self.assertFalse(output.exists())

    def test_quoted_full_sha_action_is_accepted(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            workflow.read_text(encoding="utf-8").replace(
                "uses: actions/checkout@" + PIN,
                "uses: 'actions/checkout@" + PIN + "'",
            ),
            encoding="utf-8",
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(
            any(item["id"] == "SH-SUPPLY-001" for item in report["findings"])
        )

    def test_mutable_action_forms_are_blocked(self):
        cases = {
            "mutable_docker": "      - uses: docker://alpine:latest\n",
            "flow_mapping": "      - { uses: actions/checkout@v4 }\n",
            "spaced_key": "      - uses : actions/checkout@v4\n",
            "quoted_block_key": "      - \"uses\": actions/checkout@v4\n",
            "quoted_flow_key": "      - { 'uses': actions/checkout@v4 }\n",
            "escaped_quoted_key": "      - \"u\\u0073es\": actions/checkout@v4\n",
            "explicit_key": "      - ? uses\n        : actions/checkout@v4\n",
            "unresolved_alias": "      - uses: *unknown_action\n",
        }
        for label, action_line in cases.items():
            with self.subTest(label=label):
                root = self.make_repo()
                workflow = root / ".github/workflows/ci.yml"
                workflow.write_text(
                    "on: [pull_request]\n"
                    "permissions: {contents: read}\n"
                    "jobs:\n"
                    "  test:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    steps:\n"
                    + action_line,
                    encoding="utf-8",
                )

                for runner in (
                    self.run_harness,
                    self.run_harness_without_site_packages,
                ):
                    with self.subTest(runner=runner.__name__):
                        result, report = runner(root, "failed")

                        self.assertEqual(result.returncode, 1, result.stderr)
                        finding = next(
                            item
                            for item in report["findings"]
                            if item["id"] == "SH-SUPPLY-001"
                        )
                        self.assertTrue(finding["blocking"])

    def test_invalid_workflow_yaml_is_blocking(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text("jobs: [\n", encoding="utf-8")

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-004"
        )
        self.assertEqual(finding["status"], "FAILED")
        self.assertTrue(finding["blocking"])

    def test_non_action_uses_mappings_are_ignored_with_and_without_pyyaml(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\n"
            "env:\n"
            "  uses: actions/global-data@v4\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    env:\n"
            "      uses: actions/job-data@v4\n"
            "    steps:\n"
            "      - uses: actions/checkout@"
            + PIN
            + "\n"
            "        with:\n"
            "          uses: arbitrary-input-value\n"
            "      - name: data only\n"
            "        env:\n"
            "          uses: actions/step-data@v4\n"
            "      - { name: flow data, with: { uses: actions/nested-data@v4 } }\n",
            encoding="utf-8",
        )

        for runner in (self.run_harness, self.run_harness_without_site_packages):
            with self.subTest(runner=runner.__name__):
                result, report = runner(root, "failed")
                expected_exit = (
                    1
                    if runner.__name__ == "run_harness_without_site_packages"
                    else 0
                )
                self.assertEqual(result.returncode, expected_exit, result.stderr)
                self.assertFalse(
                    any(
                        item["id"] == "SH-SUPPLY-001"
                        for item in report["findings"]
                    )
                )
                if expected_exit == 1:
                    finding = next(
                        item
                        for item in report["findings"]
                        if item["id"] == "SH-SUPPLY-005"
                    )
                    self.assertTrue(finding["blocking"])

    def test_mutable_reusable_job_is_blocked_with_and_without_pyyaml(self):
        cases = {
            "block": (
                "jobs:\n"
                "  delegated:\n"
                "    uses: example/reusable/.github/workflows/run.yml@v4\n"
            ),
            "flow": (
                "jobs:\n"
                "  delegated: { uses: example/reusable/.github/workflows/run.yml@v4 }\n"
            ),
            "whole_flow": (
                "jobs: { delegated: { uses: example/reusable/.github/workflows/run.yml@v4 } }\n"
            ),
        }
        for label, jobs in cases.items():
            with self.subTest(label=label):
                root = self.make_repo()
                workflow = root / ".github/workflows/ci.yml"
                workflow.write_text(
                    "on: [workflow_call]\n" + jobs,
                    encoding="utf-8",
                )

                for runner in (
                    self.run_harness,
                    self.run_harness_without_site_packages,
                ):
                    with self.subTest(runner=runner.__name__):
                        result, report = runner(root, "failed")
                        self.assertEqual(result.returncode, 1, result.stderr)
                        finding = next(
                            item
                            for item in report["findings"]
                            if item["id"]
                            == (
                                "SH-SUPPLY-005"
                                if runner.__name__
                                == "run_harness_without_site_packages"
                                else "SH-SUPPLY-001"
                            )
                        )
                        self.assertTrue(finding["blocking"])

    def test_flow_sequence_step_is_blocked_or_semantic_gate_fails_closed(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps: [{ uses: actions/checkout@v4 }]\n",
            encoding="utf-8",
        )

        for runner in (self.run_harness, self.run_harness_without_site_packages):
            with self.subTest(runner=runner.__name__):
                result, report = runner(root, "failed")
                self.assertEqual(result.returncode, 1, result.stderr)
                expected = (
                    "SH-SUPPLY-005"
                    if runner.__name__ == "run_harness_without_site_packages"
                    else "SH-SUPPLY-001"
                )
                finding = next(
                    item for item in report["findings"] if item["id"] == expected
                )
                self.assertTrue(finding["blocking"])

    def test_mutable_composite_action_dependency_is_blocked(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: ./.github/actions/local\n",
            encoding="utf-8",
        )
        action = root / ".github/actions/local/action.yml"
        action.parent.mkdir(parents=True)
        action.write_text(
            "name: local\n"
            "runs:\n"
            "  using: composite\n"
            "  steps:\n"
            "    - uses: actions/cache@v4\n",
            encoding="utf-8",
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-001"
        )
        self.assertTrue(finding["blocking"])
        self.assertEqual(report["inventory"]["composite_action_files"], 1)

        no_site, no_site_report = self.run_harness_without_site_packages(
            root, "failed"
        )
        self.assertEqual(no_site.returncode, 1, no_site.stderr)
        unavailable = next(
            item
            for item in no_site_report["findings"]
            if item["id"] == "SH-SUPPLY-005"
        )
        self.assertTrue(unavailable["blocking"])

    def test_pinned_composite_action_dependency_is_accepted_semantically(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: ./.github/actions/local\n",
            encoding="utf-8",
        )
        action = root / ".github/actions/local/action.yaml"
        action.parent.mkdir(parents=True)
        action.write_text(
            "name: local\n"
            "runs:\n"
            "  using: composite\n"
            "  steps:\n"
            "    - uses: actions/cache@"
            + PIN
            + "\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(root), "commit", "-qm", "tracked local action"],
            check=True,
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(
            any(item["id"] == "SH-SUPPLY-001" for item in report["findings"])
        )

    @unittest.skipIf(os.name == "nt", "POSIX symlink semantics are required")
    def test_external_workflow_symlink_is_blocked_without_disclosure(self):
        root = self.make_repo()
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = pathlib.Path(outside.name) / "CANARY_EXTERNAL_WORKFLOW.yml"
        canary = "CANARY_EXTERNAL_WORKFLOW_CONTENT"
        target.write_text(
            "jobs:\n  delegated:\n    uses: " + canary + "@v4\n",
            encoding="utf-8",
        )
        workflow = root / ".github/workflows/ci.yml"
        workflow.unlink()
        workflow.symlink_to(target)
        subprocess.run(
            ["git", "-C", str(root), "add", "-f", ".github/workflows/ci.yml"],
            check=True,
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-006"
        )
        self.assertTrue(finding["blocking"])
        rendered = json.dumps(report)
        self.assertNotIn(canary, rendered)
        self.assertNotIn(str(target), rendered)
        self.assertNotIn(target.name, rendered)
        self.assertTrue(
            all(
                re.fullmatch(
                    r"source_opaque_sha256=[0-9a-f]{64}; reason="
                    r"(?:symlink_or_non_regular|inaccessible)",
                    evidence,
                )
                for evidence in finding["evidence"]
            )
        )

    @unittest.skipIf(os.name == "nt", "POSIX symlink semantics are required")
    def test_external_action_symlink_is_blocked_without_disclosure(self):
        root = self.make_repo()
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = pathlib.Path(outside.name) / "CANARY_EXTERNAL_ACTION.yml"
        canary = "CANARY_EXTERNAL_ACTION_CONTENT"
        target.write_text(
            "name: external\nruns:\n  using: composite\n  steps:\n"
            "    - uses: " + canary + "@v4\n",
            encoding="utf-8",
        )
        action = root / "tools/local/action.yml"
        action.parent.mkdir(parents=True)
        action.symlink_to(target)
        subprocess.run(
            ["git", "-C", str(root), "add", "-f", "tools/local/action.yml"],
            check=True,
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-006"
        )
        self.assertTrue(finding["blocking"])
        rendered = json.dumps(report)
        self.assertNotIn(canary, rendered)
        self.assertNotIn(str(target), rendered)
        self.assertNotIn(target.name, rendered)

    @unittest.skipIf(os.name == "nt", "POSIX symlink semantics are required")
    def test_tracked_symlink_to_ignored_private_source_is_opaque_and_blocking(self):
        root = self.make_repo()
        private = root / ".private/private-ci.yml"
        private.parent.mkdir()
        canary = "CANARY_IGNORED_PRIVATE_CONTENT"
        private.write_text(
            "jobs:\n  delegated:\n    uses: " + canary + "@v4\n",
            encoding="utf-8",
        )
        (root / ".gitignore").write_text(".private/\n", encoding="utf-8")
        workflow = root / ".github/workflows/ci.yml"
        workflow.unlink()
        workflow.symlink_to("../../.private/private-ci.yml")
        subprocess.run(
            ["git", "-C", str(root), "add", ".gitignore"], check=True
        )
        subprocess.run(
            ["git", "-C", str(root), "add", "-f", ".github/workflows/ci.yml"],
            check=True,
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-006"
        )
        self.assertTrue(finding["blocking"])
        rendered = json.dumps(report)
        self.assertNotIn(canary, rendered)
        self.assertNotIn("private-ci.yml", rendered)
        self.assertNotIn(".private", rendered)

    @unittest.skipIf(os.name == "nt", "POSIX no-follow flags are required")
    def test_regular_ci_file_uses_no_follow_and_reads_successfully(self):
        root = self.make_repo()
        harness = Harness(root)
        real_open = os.open
        supported_dir_fd = set(os.supports_dir_fd)
        with mock.patch("senior_harness.os.open", wraps=real_open) as opener:
            with mock.patch(
                "senior_harness.os.supports_dir_fd",
                supported_dir_fd | {opener},
            ):
                content, error = harness.read_text_safe(
                    ".github/workflows/ci.yml"
                )

        self.assertIsNone(error)
        self.assertIn("actions/checkout@" + PIN, content)
        leaf_calls = [
            call
            for call in opener.call_args_list
            if call.args and call.args[0] == "ci.yml"
        ]
        self.assertEqual(len(leaf_calls), 1)
        self.assertTrue(leaf_calls[0].args[1] & os.O_NOFOLLOW)

    @unittest.skipIf(os.name == "nt", "POSIX symlink semantics are required")
    def test_local_action_directory_symlink_is_unresolved_and_opaque(self):
        root = self.make_repo()
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = pathlib.Path(outside.name)
        canary = "CANARY_EXTERNAL_LOCAL_ACTION"
        (target / "action.yml").write_text(
            "name: external\nruns:\n  using: composite\n  steps:\n"
            "    - uses: " + canary + "@v4\n",
            encoding="utf-8",
        )
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - uses: ./tools/local\n",
            encoding="utf-8",
        )
        (root / "tools").mkdir()
        (root / "tools/local").symlink_to(target, target_is_directory=True)
        subprocess.run(
            [
                "git", "-C", str(root), "add", "-f",
                ".github/workflows/ci.yml", "tools/local",
            ],
            check=True,
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-007"
        )
        self.assertTrue(finding["blocking"])
        rendered = json.dumps(report)
        self.assertNotIn(canary, rendered)
        self.assertNotIn(str(target), rendered)
        self.assertNotIn("tools/local", rendered)

    def test_missing_local_action_manifest_is_blocking_and_opaque(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - uses: ./CANARY_MISSING/action\n",
            encoding="utf-8",
        )
        subprocess.run(
            ["git", "-C", str(root), "add", ".github/workflows/ci.yml"],
            check=True,
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-007"
        )
        self.assertTrue(finding["blocking"])
        self.assertNotIn("CANARY_MISSING", json.dumps(report))

    def test_untracked_local_action_cannot_satisfy_committed_caller(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - uses: ./tools/local\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(root), "commit", "-qm", "committed caller"],
            check=True,
        )
        action = root / "tools/local/action.yml"
        action.parent.mkdir(parents=True)
        action.write_text(
            "name: untracked\nruns:\n  using: composite\n  steps:\n"
            "    - uses: actions/checkout@" + PIN + "\n",
            encoding="utf-8",
        )

        result, report = self.run_harness(
            root, "failed", commit_changes=False
        )

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-007"
        )
        self.assertTrue(
            any(
                item.endswith("reason=untracked_local_action_manifest")
                for item in finding["evidence"]
            )
        )
        self.assertNotIn("tools/local", json.dumps(report))

    def test_untracked_reusable_workflow_cannot_satisfy_committed_caller(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\njobs:\n  delegated:\n"
            "    uses: ./.github/workflows/CANARY_UNTRACKED.yml\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(root), "commit", "-qm", "committed caller"],
            check=True,
        )
        reusable = root / ".github/workflows/CANARY_UNTRACKED.yml"
        reusable.write_text("on: [workflow_call]\njobs: {}\n", encoding="utf-8")

        result, report = self.run_harness(
            root, "failed", commit_changes=False
        )

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-007"
        )
        self.assertTrue(
            any(
                item.endswith("reason=untracked_local_workflow")
                for item in finding["evidence"]
            )
        )
        self.assertNotIn("CANARY_UNTRACKED", json.dumps(report))

    def test_working_tree_cannot_hide_mutable_workflow_in_head(self):
        for staged in (False, True):
            with self.subTest(staged=staged):
                root = self.make_repo()
                workflow = root / ".github/workflows/ci.yml"
                workflow.write_text(
                    workflow.read_text(encoding="utf-8").replace(
                        "@" + PIN, "@v4"
                    ),
                    encoding="utf-8",
                )
                subprocess.run(["git", "-C", str(root), "add", "."], check=True)
                subprocess.run(
                    ["git", "-C", str(root), "commit", "-qm", "mutable head"],
                    check=True,
                )
                workflow.write_text(
                    workflow.read_text(encoding="utf-8").replace(
                        "@v4", "@" + PIN
                    ),
                    encoding="utf-8",
                )
                if staged:
                    subprocess.run(
                        ["git", "-C", str(root), "add", str(workflow)],
                        check=True,
                    )

                result, report = self.run_harness(
                    root, "failed", commit_changes=False
                )

                self.assertEqual(result.returncode, 1, result.stderr)
                finding = next(
                    item
                    for item in report["findings"]
                    if item["id"] == "SH-SUPPLY-006"
                )
                self.assertTrue(
                    any(
                        item.endswith("reason=head_content_mismatch")
                        for item in finding["evidence"]
                    )
                )
                self.assertFalse(
                    any(
                        item["id"] == "SH-SUPPLY-002"
                        for item in report["findings"]
                    )
                )

    def test_working_tree_cannot_hide_mutable_local_action_in_head(self):
        for staged in (False, True):
            with self.subTest(staged=staged):
                root = self.make_repo()
                workflow = root / ".github/workflows/ci.yml"
                workflow.write_text(
                    "on: [pull_request]\njobs:\n  test:\n"
                    "    runs-on: ubuntu-latest\n    steps:\n"
                    "      - uses: ./tools/local\n",
                    encoding="utf-8",
                )
                action = root / "tools/local/action.yml"
                action.parent.mkdir(parents=True)
                action.write_text(
                    "name: local\nruns:\n  using: composite\n  steps:\n"
                    "    - uses: actions/cache@v4\n",
                    encoding="utf-8",
                )
                subprocess.run(["git", "-C", str(root), "add", "."], check=True)
                subprocess.run(
                    ["git", "-C", str(root), "commit", "-qm", "mutable head"],
                    check=True,
                )
                action.write_text(
                    action.read_text(encoding="utf-8").replace(
                        "@v4", "@" + PIN
                    ),
                    encoding="utf-8",
                )
                if staged:
                    subprocess.run(
                        ["git", "-C", str(root), "add", str(action)],
                        check=True,
                    )

                result, report = self.run_harness(
                    root, "failed", commit_changes=False
                )

                self.assertEqual(result.returncode, 1, result.stderr)
                finding = next(
                    item
                    for item in report["findings"]
                    if item["id"] == "SH-SUPPLY-006"
                )
                self.assertTrue(
                    any(
                        item.endswith("reason=head_content_mismatch")
                        for item in finding["evidence"]
                    )
                )
                self.assertFalse(
                    any(
                        item["id"] == "SH-SUPPLY-002"
                        for item in report["findings"]
                    )
                )

    def test_staged_delete_or_rename_cannot_remove_head_workflow_from_scan(self):
        for operation in ("delete", "rename"):
            with self.subTest(operation=operation):
                root = self.make_repo()
                workflow = root / ".github/workflows/ci.yml"
                workflow.write_text(
                    workflow.read_text(encoding="utf-8").replace(
                        "@" + PIN, "@v4"
                    ),
                    encoding="utf-8",
                )
                self.commit_fixture_changes(root)
                if operation == "delete":
                    subprocess.run(
                        ["git", "-C", str(root), "rm", "-q", str(workflow)],
                        check=True,
                    )
                else:
                    subprocess.run(
                        [
                            "git", "-C", str(root), "mv", str(workflow),
                            str(root / ".github/workflows/renamed.yml"),
                        ],
                        check=True,
                    )

                result, report = self.run_harness(
                    root, "failed", commit_changes=False
                )

                self.assertEqual(result.returncode, 1, result.stderr)
                finding = next(
                    item
                    for item in report["findings"]
                    if item["id"] == "SH-SUPPLY-006"
                )
                self.assertTrue(finding["blocking"])
                self.assertFalse(
                    any(
                        item["id"] == "SH-SUPPLY-002"
                        for item in report["findings"]
                    )
                )

    def test_staged_delete_cannot_remove_reusable_head_workflow_from_scan(self):
        root = self.make_repo()
        caller = root / ".github/workflows/ci.yml"
        caller.write_text(
            "on: [pull_request]\njobs:\n  delegated:\n"
            "    uses: ./.github/workflows/reusable.yml\n",
            encoding="utf-8",
        )
        reusable = root / ".github/workflows/reusable.yml"
        reusable.write_text(
            "on: [workflow_call]\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - uses: actions/checkout@v4\n",
            encoding="utf-8",
        )
        self.commit_fixture_changes(root)
        subprocess.run(
            ["git", "-C", str(root), "rm", "-q", str(reusable)], check=True
        )

        result, report = self.run_harness(
            root, "failed", commit_changes=False
        )

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-006"
        )
        self.assertTrue(finding["blocking"])
        self.assertFalse(
            any(item["id"] == "SH-SUPPLY-002" for item in report["findings"])
        )

    def test_malformed_head_tree_inventory_fails_closed(self):
        object_id = "a" * 40
        cases = {
            "unsupported_length": (
                "100644 blob " + ("a" * 41) + "\tfile.txt\0"
            ),
            "non_hex": "100644 blob " + ("z" * 40) + "\tfile.txt\0",
            "invalid_mode": "100600 blob " + object_id + "\tfile.txt\0",
            "malformed_metadata": "gibberish blob\tfile.txt\0",
            "duplicate_path": (
                "100644 blob " + object_id + "\tfile.txt\0"
                "100644 blob " + ("b" * 40) + "\tfile.txt\0"
            ),
            "mixed_object_formats": (
                "100644 blob " + object_id + "\tone.txt\0"
                "100644 blob " + ("b" * 64) + "\ttwo.txt\0"
            ),
            "parent_component": (
                "100644 blob " + object_id + "\ta/../file.txt\0"
            ),
            "absolute_path": (
                "100644 blob " + object_id + "\t/file.txt\0"
            ),
            "leading_dot": (
                "100644 blob " + object_id + "\t./file.txt\0"
            ),
            "doubled_separator": (
                "100644 blob " + object_id + "\ta//file.txt\0"
            ),
        }
        for label, output in cases.items():
            with self.subTest(label=label):
                root = self.make_repo()
                harness = Harness(root)
                tree = subprocess.CompletedProcess([], 0, output, "")
                combined = subprocess.CompletedProcess(
                    [], 0, ".github/workflows/ci.yml\0", ""
                )
                with mock.patch.object(
                    harness, "run", side_effect=[tree, combined]
                ):
                    harness.discover_files()

                self.assertFalse(harness.tracked_file_inventory_proven)
                finding = next(
                    item for item in harness.findings if item.id == "SH-REPO-006"
                )
                self.assertTrue(finding.blocking)

    def test_noncanonical_head_path_cannot_hide_mutable_head_content(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            workflow.read_text(encoding="utf-8").replace("@" + PIN, "@v4"),
            encoding="utf-8",
        )
        self.commit_fixture_changes(root)
        head_blob = subprocess.run(
            [
                "git", "-C", str(root), "rev-parse",
                "HEAD:.github/workflows/ci.yml",
            ],
            text=True,
            stdout=subprocess.PIPE,
            check=True,
        ).stdout.strip()
        workflow.write_text(
            workflow.read_text(encoding="utf-8").replace("@v4", "@" + PIN),
            encoding="utf-8",
        )
        subprocess.run(["git", "-C", str(root), "add", str(workflow)], check=True)
        malformed = subprocess.CompletedProcess(
            [],
            0,
            "100644 blob "
            + head_blob
            + "\t.github//workflows/ci.yml\0",
            "",
        )
        combined = subprocess.CompletedProcess(
            [], 0, ".github/workflows/ci.yml\0", ""
        )
        harness = Harness(root)
        with mock.patch.object(
            harness, "run", side_effect=[malformed, combined]
        ):
            harness.discover_files()
        harness.probe_delivery_security()

        inventory = next(
            item for item in harness.findings if item.id == "SH-REPO-006"
        )
        supply = next(
            item for item in harness.findings if item.id == "SH-SUPPLY-006"
        )
        self.assertTrue(inventory.blocking)
        self.assertTrue(supply.blocking)
        self.assertFalse(
            any(item.id == "SH-SUPPLY-002" for item in harness.findings)
        )

    def test_local_reusable_workflow_resolves_to_tracked_workflow(self):
        root = self.make_repo()
        reusable = root / ".github/workflows/reusable.yml"
        reusable.write_text(
            "on: [workflow_call]\njobs:\n  run:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - uses: actions/checkout@" + PIN + "\n",
            encoding="utf-8",
        )
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\njobs:\n  delegated:\n"
            "    uses: ./.github/workflows/reusable.yml\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(root), "commit", "-qm", "tracked reusable"],
            check=True,
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(
            any(item["id"] == "SH-SUPPLY-007" for item in report["findings"])
        )

    def test_invalid_utf8_workflow_is_unsafe_without_content_disclosure(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        canary = "CANARY_INVALID_UTF8_ACTION"
        workflow.write_bytes(
            b"on: [pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            b"    steps:\n      - u\xffses: "
            + canary.encode("ascii")
            + b"@v4\n"
        )
        subprocess.run(
            ["git", "-C", str(root), "add", ".github/workflows/ci.yml"],
            check=True,
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-006"
        )
        self.assertTrue(finding["blocking"])
        self.assertTrue(
            any(item.endswith("reason=invalid_utf8") for item in finding["evidence"])
        )
        self.assertNotIn(canary, json.dumps(report))

    @unittest.skipIf(os.name == "nt", "POSIX descriptor race control is required")
    def test_same_inode_content_race_is_discarded(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text("A" * 140_000, encoding="utf-8")
        harness = Harness(root)
        real_read = os.read
        reads = 0

        def attacking_read(file_descriptor, count):
            nonlocal reads
            data = real_read(file_descriptor, count)
            reads += 1
            if reads == 1:
                with workflow.open("r+b", buffering=0) as stream:
                    stream.seek(65_536)
                    stream.write(b"CANARY_IN_PLACE_RACE" + b"B" * 69_980)
            return data

        with mock.patch("senior_harness.os.read", side_effect=attacking_read):
            content, error = harness.read_text_safe(
                ".github/workflows/ci.yml"
            )

        self.assertEqual(error, "path_identity_changed")
        self.assertEqual(content, "")
        self.assertGreater(reads, 1)

    def test_malformed_composite_action_yaml_is_blocking(self):
        root = self.make_repo()
        action = root / ".github/actions/local/action.yml"
        action.parent.mkdir(parents=True)
        action.write_text("runs: [\n", encoding="utf-8")

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-004"
        )
        self.assertTrue(finding["blocking"])

    def test_non_composite_action_uses_data_is_ignored(self):
        root = self.make_repo()
        action = root / ".github/actions/local/action.yml"
        action.parent.mkdir(parents=True)
        action.write_text(
            "name: javascript action\n"
            "uses: actions/data-only@v4\n"
            "runs:\n"
            "  using: node20\n"
            "  main: index.js\n",
            encoding="utf-8",
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(
            any(item["id"] == "SH-SUPPLY-001" for item in report["findings"])
        )

    def test_transitive_local_composite_dependency_is_scanned(self):
        root = self.make_repo()
        parent = root / ".github/actions/parent/action.yml"
        child = root / "tools/child-action/action.yml"
        parent.parent.mkdir(parents=True)
        child.parent.mkdir(parents=True)
        parent.write_text(
            "name: parent\n"
            "runs:\n"
            "  using: composite\n"
            "  steps:\n"
            "    - uses: ./tools/child-action\n",
            encoding="utf-8",
        )
        child.write_text(
            "name: child\n"
            "runs:\n"
            "  using: composite\n"
            "  steps:\n"
            "    - uses: actions/cache@v4\n",
            encoding="utf-8",
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(
            item for item in report["findings"] if item["id"] == "SH-SUPPLY-001"
        )
        self.assertTrue(finding["blocking"])
        self.assertEqual(report["inventory"]["composite_action_files"], 2)

    def test_uses_text_inside_run_block_is_not_an_action(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\n"
            "permissions: {contents: read}\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - run: |2\n"
            "          echo 'uses: actions/checkout@v4'\n"
            "      - env_text: >-\n"
            "          uses: actions/checkout@v4\n"
            "      - uses: actions/checkout@"
            + PIN
            + "\n",
            encoding="utf-8",
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(
            any(item["id"] == "SH-SUPPLY-001" for item in report["findings"])
        )

    def test_digest_pinned_docker_action_is_accepted(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\n"
            "permissions: {contents: read}\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: docker://alpine@sha256:"
            + ("a" * 64)
            + "\n",
            encoding="utf-8",
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(
            any(item["id"] == "SH-SUPPLY-001" for item in report["findings"])
        )

    def test_anchored_pinned_action_is_accepted(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\n"
            "permissions: {contents: read}\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: &checkout actions/checkout@"
            + PIN
            + "\n",
            encoding="utf-8",
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(
            any(item["id"] == "SH-SUPPLY-001" for item in report["findings"])
        )

    def test_pinned_action_alias_is_accepted(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/ci.yml"
        workflow.write_text(
            "on: [pull_request]\n"
            "x-action: &checkout actions/checkout@"
            + PIN
            + "\n"
            "permissions: {contents: read}\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: *checkout\n",
            encoding="utf-8",
        )

        result, report = self.run_harness(root, "failed")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(
            any(item["id"] == "SH-SUPPLY-001" for item in report["findings"])
        )

    def test_workflow_scan_falls_back_and_stays_unproven_without_pyyaml(self):
        real_import = __import__

        def import_without_yaml(name, *args, **kwargs):
            if name == "yaml":
                raise ImportError("blocked for fallback test")
            return real_import(name, *args, **kwargs)

        content = (
            "env:\n"
            "  uses: actions/ignored@v4\n"
            "x-action: &checkout actions/checkout@" + PIN + "\n"
            "script: |\n"
            "  uses: actions/cache@v4\n"
            "jobs:\n"
            "  test:\n"
            "    env:\n"
            "      uses: actions/ignored@v4\n"
            "    steps:\n"
            "      - run: |\n"
            "          uses: actions/cache@v4\n"
            "      - \"u\\u0073es\": actions/checkout@v4\n"
            "      - ? uses\n"
            "        : docker://alpine:latest\n"
            "      - uses: *checkout\n"
            "      - 'uses': 'actions/checkout@" + PIN + "'\n"
            "      - name: input data\n"
            "        with:\n"
            "          uses: arbitrary-input-value\n"
            "  reusable:\n"
            "    uses: example/workflow@v4\n"
        )
        with mock.patch("builtins.__import__", side_effect=import_without_yaml):
            references, semantic_available, parse_error = (
                workflow_action_references(content)
            )

        self.assertEqual(
            references,
            [
                "actions/checkout@v4",
                "docker://alpine:latest",
                "actions/checkout@" + PIN,
                "actions/checkout@" + PIN,
                "example/workflow@v4",
            ],
        )
        self.assertFalse(semantic_available)
        self.assertIsNone(parse_error)

    def test_untracked_harness_workflow_is_scanned_during_local_development(self):
        root = self.make_repo()
        workflow = root / ".github/workflows/senior-harness.yml"
        workflow.write_text(
            "on:\n  schedule:\n    - cron: '0 0 * * *'\njobs:\n  scan:\n    runs-on: ubuntu-latest\n    steps: []\n",
            encoding="utf-8",
        )
        result, report = self.run_harness(root, commit_changes=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["inventory"]["workflow_files"], 2)
        finding = next(item for item in report["findings"] if item["id"] == "SH-DELIVERY-001")
        self.assertEqual(finding["status"], "UNPROVEN")

    def test_schedule_text_in_scalar_and_nested_workflow_are_not_discovered(self):
        root = self.make_repo()
        top = root / ".github/workflows/ci.yml"
        top.write_text(
            "on: [pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - run: |\n          schedule:\n",
            encoding="utf-8",
        )
        nested = root / ".github/workflows/CANARY_PRIVATE/senior-harness.yml"
        nested.parent.mkdir()
        nested.write_text(
            "on:\n  schedule:\n    - cron: '0 0 * * *'\njobs: {}\n",
            encoding="utf-8",
        )

        result, report = self.run_harness(root)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["inventory"]["workflow_files"], 1)
        self.assertEqual(report["inventory"]["scheduled_workflows"], 0)
        self.assertNotIn("CANARY_PRIVATE", json.dumps(report))

    def test_failed_git_file_inventory_does_not_fallback_to_filesystem(self):
        root = self.make_repo()
        canary = root / "CANARY_IGNORED_PRIVATE.txt"
        canary.write_text("private\n", encoding="utf-8")
        harness = Harness(root)
        failed = subprocess.CompletedProcess([], 124, "", "timed out")

        with mock.patch.object(harness, "run", return_value=failed):
            harness.discover_files()
        harness.probe_inventory()

        self.assertEqual(harness.files, [])
        inventory = next(item for item in harness.findings if item.id == "SH-REPO-005")
        architecture = next(item for item in harness.findings if item.id == "SH-ARCH-001")
        self.assertEqual(inventory.status, "FAILED")
        self.assertTrue(inventory.blocking)
        self.assertEqual(architecture.status, "UNPROVEN")
        self.assertNotIn(canary.name, json.dumps([item.as_dict() for item in harness.findings]))

    def test_mutation_asset_filename_is_not_serialized(self):
        root = self.make_repo()
        canary = root / "CANARY_CUSTOMER_STRYKER_CONFIG.py"
        canary.write_text("# mutation config\n", encoding="utf-8")

        result, report = self.run_harness(root, commit_changes=False)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["inventory"]["mutation_files"], 1)
        self.assertNotIn(canary.name, json.dumps(report))

    def test_diagnostic_repairs_are_not_keyword_guessed_as_protected_actions(self):
        result, report = self.run_harness(self.make_repo())
        self.assertEqual(result.returncode, 0, result.stderr)
        repair_by_id = {item["finding_id"]: item for item in report["repair_program"]}
        self.assertFalse(repair_by_id["SH-RUNTIME-001"]["protected_action"])
        self.assertFalse(repair_by_id["SH-TEST-002"]["protected_action"])
        self.assertEqual(repair_by_id["SH-RUNTIME-001"]["action_class"], "internal_diagnostic")

    def test_unrelated_repository_fails_a_canonical_identity_assertion(self):
        root = self.make_repo()
        subprocess.run(
            ["git", "-C", str(root), "remote", "add", "origin", "https://example.invalid/other/repo.git"],
            check=True,
        )
        result, report = self.run_harness(
            root,
            "failed",
            ("--expected-repository", "example-org/example-repo"),
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        finding = next(item for item in report["findings"] if item["id"] == "SH-REPO-002")
        self.assertEqual(finding["status"], "FAILED")

    def test_canonical_repository_identity_can_be_proven(self):
        root = self.make_repo()
        subprocess.run(
            ["git", "-C", str(root), "remote", "add", "origin", "git@github.com:example-org/example-repo.git"],
            check=True,
        )
        result, report = self.run_harness(
            root,
            "never",
            ("--expected-repository", "example-org/example-repo"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        finding = next(item for item in report["findings"] if item["id"] == "SH-REPO-002")
        self.assertEqual(finding["status"], "PROVEN")

    def test_expected_repository_identifier_is_not_serialized(self):
        root = self.make_repo()
        private_identity = "CANARY_PRIVATE_OWNER/CANARY_PRIVATE_REPOSITORY"
        result, report = self.run_harness(
            root,
            "never",
            ("--expected-repository", private_identity),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["target"], "repository")
        self.assertNotIn(private_identity, json.dumps(report))
        self.assertNotIn("CANARY_PRIVATE", json.dumps(report))

    def test_receipt_has_runtime_timestamp_owner_and_hash_fields(self):
        root = self.make_repo()
        result, report = self.run_harness(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["target"], "repository")
        self.assertNotIn(str(root.parent), json.dumps(report))
        self.assertRegex(report["target_path_opaque_sha256"], r"^[0-9a-f]{64}$")
        self.assertRegex(report["inventory"]["runtime"]["host_fingerprint"], r"^[0-9a-f]{16}$")
        self.assertRegex(report["receipt"]["content_sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(report["findings"][0]["observed_at"])
        self.assertEqual(report["findings"][0]["owner"], "Senior Harness")
        self.assertRegex(report["findings"][0]["evidence_sha256"], r"^[0-9a-f]{64}$")

    def test_scanner_source_does_not_self_attest_as_a_mutation_framework(self):
        root = self.make_repo()
        tools = root / "tools"
        tools.mkdir()
        (tools / "senior_harness.py").write_text(
            'SIGNATURES = ("@stryker-mutator/", "[tool.mutmut]", "[cosmic-ray]")\n',
            encoding="utf-8",
        )
        result, report = self.run_harness(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["inventory"]["mutation_files"], 0)


if __name__ == "__main__":
    unittest.main()
