"""dod_gate.py judges only the task's own words (review of faa2a09e, UNI-2711).

TaskCompleted gives the hook task_id, task_subject and an optional task_description, plus
session metadata (session_id, transcript_path, cwd, permission_mode, hook_event_name, ...)
(https://code.claude.com/docs/en/hooks, "TaskCompleted input"). The gate used to search the
whole payload for an artifact, so a hex session_id passed as a "commit" and a transcript URL
as a "link", and a task naming nothing completed anyway.

UNITE_DOD_PY selects another dod_gate.py (positive_control.py runs these on a mutant).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GATE = Path(os.environ.get("UNITE_DOD_PY") or HERE / "plugin" / "scripts" / "dod_gate.py")
HEX = "abcdef12" * 2  # shaped like a commit, and no literal that reads as a credential
META = {"session_id": HEX, "transcript_path": "/home/u/%s.jsonl" % HEX,
        "cwd": "/work/repo", "permission_mode": "default", "hook_event_name": "TaskCompleted",
        "task_id": HEX, "transcript_url": "https://example.test/%s" % HEX}


def run(payload: dict) -> int:
    return subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), capture_output=True,
                          text=True, timeout=60).returncode


class DodGateTests(unittest.TestCase):
    def test_metadata_never_counts_as_the_artifact(self):
        self.assertEqual(run(dict(META, task_subject="did some work")), 2)
        self.assertEqual(run(dict(META, task_subject="did some work", task_description="tidied up")), 2)

    def test_the_older_task_object_without_an_artifact_is_refused(self):
        self.assertEqual(run(dict(META, task={"description": "did some work"})), 2)

    def test_a_task_naming_an_artifact_completes(self):
        cases = (
            {"task_subject": "Ship fix", "task_description": "https://github.com/o/r/pull/12"},
            {"task_subject": "Fix landed in commit 1a2b3c4d"},
            {"task_subject": "Stuck", "task_description": "BLOCKED-ON-FOUNDER: which account?"},
            {"task": {"description": "done, see https://example.test/report"}},
        )
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(run(dict(META, **case)), 0)

    # Review of 6230de89, kind "a bare number read as having a meaning" (as in guard.py's labels).
    def test_a_bare_number_or_a_word_is_not_an_artifact(self):
        for text in ("Processed 1234567 rows.", "Closed issue #123, no artifact yet.", "took 20261129 seconds",
                     "the facade was defaced", "step #4 of 9", "order 8005550100 shipped", "item 12#34"):
            with self.subTest(text=text):
                self.assertEqual(run(dict(META, task_subject="x", task_description=text)), 2)

    def test_a_commit_or_a_pull_request_is_an_artifact(self):
        for text in ("landed in 1a2b3c4d", "commit 1234567", "sha: 20261129", "commit: defaced0", "PR #12",
                     "pull request #7", "o/r/pull/44", "owner/repo#12", "PR 12", "head 4f7e0c1b9d2a"):
            with self.subTest(text=text):
                self.assertEqual(run(dict(META, task_subject="x", task_description=text)), 0)

    @unittest.skipUnless(os.name == "posix", "the gate's path rule matches POSIX absolute paths")
    def test_a_task_naming_an_existing_file_completes(self):
        with tempfile.NamedTemporaryFile(suffix=".md") as f:
            self.assertEqual(run(dict(META, task_subject="Wrote report", task_description=f.name)), 0)


if __name__ == "__main__":
    unittest.main()
