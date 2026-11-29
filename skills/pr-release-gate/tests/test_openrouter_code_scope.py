"""The OpenRouter lane sends repository code only (founder scope, 19-20/11/2026).

Codex round 3 on 5f142275 showed a diff carrying a claim-record.txt reached the outbound
payload. These tests build a real git repo, mock every network step, and prove a non-code
file refuses the lane before the cap check or the completion request runs, while a
code-only diff still reaches the request.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402

MARKER = "SYNTHETIC_CLIENT_CLAIM_MARKER"


def _git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, text=True,
                          capture_output=True, env=env).stdout.strip()


class CodeScope(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        _git(self.repo, "init", "-q")
        (self.repo / "app.py").write_text("x = 1\n")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "base")
        self.base = _git(self.repo, "rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def _commit(self, files: dict[str, str]) -> str:
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "change")
        return _git(self.repo, "rev-parse", "HEAD")

    def _run_lane(self, head: str):
        out = self.repo / "report.json"
        with mock.patch.object(runner, "resolve_secret_source",
                               return_value=("inert-key", "test")) as resolve, \
             mock.patch.object(runner, "_openrouter_cap_refusal", return_value=None) as cap, \
             mock.patch.object(runner, "_http_json",
                               return_value={"choices": [{"message": {"content": ""}}]}) as http:
            ok, msg = runner.lane_openrouter("brief\n", self.repo, out, self.base, head)
        return ok, msg, resolve, cap, http

    def test_claim_file_never_reaches_the_request(self):
        head = self._commit({"app.py": "x = 2\n", "claim-record.txt": MARKER + "\n"})
        ok, msg, resolve, cap, http = self._run_lane(head)
        self.assertFalse(ok)
        self.assertIn("claim-record.txt", msg)
        self.assertIn("repository code only", msg)
        http.assert_not_called()
        cap.assert_not_called()
        resolve.assert_not_called()

    def test_data_types_are_refused(self):
        for name in ("export.csv", "scan.pdf", "photo.jpg", "notes.txt", "NOSUFFIX"):
            with self.subTest(name=name):
                head = self._commit({name: MARKER + name + "\n"})
                ok, msg, _, _, http = self._run_lane(head)
                self.assertFalse(ok)
                self.assertIn(name, msg)
                http.assert_not_called()

    def test_code_only_diff_reaches_the_request(self):
        head = self._commit({"app.py": "x = 3\n", "docs/readme.md": "# r\n",
                             "scripts/test-manifest.txt": "run x\n", "Dockerfile": "FROM x\n"})
        ok, msg, _, cap, http = self._run_lane(head)
        cap.assert_called_once()
        http.assert_called_once()
        self.assertNotIn("repository code only", msg)

    def test_unreadable_changed_files_fail_closed(self):
        with mock.patch.object(runner.subprocess, "run", side_effect=OSError("boom")):
            msg = runner._openrouter_scope_refusal(self.repo, self.base, self.base)
        self.assertIn("unreadable", msg)


if __name__ == "__main__":
    unittest.main()
