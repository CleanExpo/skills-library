"""`--lane-timeout SECONDS` really reaches the reviewer process, and the report says so.

UNI-4186. On 21/12/2026 two reviews of RestoreAssist PR 2831 ended with no report, one of them
logged as "cursor timed out after 2400s". The limit was a constant inside independent_review.py,
so the caller's longer outer `timeout 5400` could not lengthen it. These cases run main() with
the real lane functions; only the reviewer process itself is replaced, and the `timeout` it was
started with is what is judged. No network, no real cursor-agent or codex.
"""
from __future__ import annotations

import contextlib
import io
import json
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

REAL_RUN = subprocess.run
EXE = {"cursor": "/bin/cursor-agent", "codex": "/bin/codex"}
LANES = [("cursor", runner.lane_cursor), ("codex", runner.lane_codex)]


def _git(repo: Path, *args: str) -> str:
    return REAL_RUN(["git", *args], cwd=repo, check=True, capture_output=True,
                    text=True).stdout.strip()


class LaneTimeout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "t@example.invalid")
        _git(self.repo, "config", "user.name", "t")
        (self.repo / "one.py").write_text("x = 1\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "base")
        self.base = _git(self.repo, "rev-parse", "HEAD")
        (self.repo / "one.py").write_text("x = 2\n")
        _git(self.repo, "commit", "-qam", "head")
        self.head = _git(self.repo, "rev-parse", "HEAD")
        self.brief = self.root / "brief.md"
        self.brief.write_text("Review.\nFAILURE-PATH INVENTORY: not applicable - test fixture")
        self.out = self.root / "out.json"
        self.timeouts: list = []

    def review(self, lane: str, *extra: str, expire: bool = False, lanes=None) -> tuple[int, str]:
        """main() for one lane; the reviewer writes a report, or runs out of time."""
        def fake_run(argv, *args, **kwargs):
            if str(argv[0]) != EXE.get(lane):
                return REAL_RUN(argv, *args, **kwargs)
            self.timeouts.append(kwargs.get("timeout"))
            if expire:
                raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
            (Path(kwargs["cwd"]) / "reviewer-report.json").write_text("{}")
            # stdin_bytes.run (codex) decodes the output itself, so it gets bytes.
            empty = "" if kwargs.get("text") else b""
            return subprocess.CompletedProcess(argv, 0, empty, empty)

        def accept(path, *_args, **_kwargs):
            # The report contract has its own suites; here a written file is a valid report.
            return (True, "stub") if Path(path).is_file() else (False, "no report file written")

        self.out.unlink(missing_ok=True)
        argv = ["independent_review.py", "--brief", str(self.brief), "--repo", str(self.repo),
                "--base", self.base, "--head", self.head, "--out", str(self.out),
                "--skip-discovery", "fixture", "--skip-static-check", "fixture",
                "--skip-tests", "fixture", "--lane", lane, *extra]
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.dict(os.environ, {"PR_GATE_DISCOVERY_DIR": str(self.root / "state")}), \
                mock.patch.object(runner, "SCOPE_PATHS", []), \
                mock.patch.object(runner, "LANES", lanes or LANES), \
                mock.patch.object(runner, "which", side_effect=lambda n: f"/bin/{n}"), \
                mock.patch.object(runner, "resolve_codex", return_value=(EXE["codex"], "test codex")), \
                mock.patch.object(runner, "validate_report", side_effect=accept), \
                mock.patch.object(subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                code = runner.main()
            except SystemExit as exc:
                code = exc.code
        return code, buf.getvalue()

    def recorded(self) -> dict | None:
        return json.loads(self.out.read_text()).get("lane_timeout")

    def test_the_flag_reaches_each_lane_and_is_recorded(self):
        for lane in EXE:
            with self.subTest(lane=lane):
                self.timeouts.clear()
                code, output = self.review(lane, "--lane-timeout", "5400")
                self.assertEqual(code, 0, output)
                self.assertEqual(self.timeouts, [5400])
                self.assertEqual(self.recorded(),
                                 {"lane": lane, "seconds": 5400, "source": "--lane-timeout"})

    def test_without_the_flag_each_default_is_unchanged_and_recorded(self):
        # After a run WITH the flag, so a value left behind by it would show here.
        self.review("cursor", "--lane-timeout", "5400")
        for lane, seconds in (("cursor", 2400), ("codex", 3600)):
            with self.subTest(lane=lane):
                self.timeouts.clear()
                code, output = self.review(lane)
                self.assertEqual(code, 0, output)
                self.assertEqual(self.timeouts, [seconds])
                self.assertEqual(self.recorded(),
                                 {"lane": lane, "seconds": seconds, "source": "default"})

    def test_a_lane_that_runs_out_of_time_names_the_limit_it_had(self):
        for lane in EXE:
            with self.subTest(lane=lane):
                code, output = self.review(lane, "--lane-timeout", "77", expire=True)
                self.assertEqual(code, 2, output)
                self.assertIn(f"{lane} timed out after 77s", output)
                self.assertFalse(self.out.exists())

    def test_a_value_that_is_not_a_positive_whole_number_is_refused(self):
        for value in ("0", "-5", "abc", "1.5", "nan"):
            with self.subTest(value=value):
                code, output = self.review("cursor", f"--lane-timeout={value}")
                self.assertEqual(code, 2, output)
                self.assertIn("argument --lane-timeout", output)
                self.assertEqual(self.timeouts, [])

    def test_a_lane_the_flag_cannot_reach_is_refused_not_ignored(self):
        called = []
        stub = [("other", lambda *a: called.append(a) or (False, "stub"))]
        code, output = self.review("other", "--lane-timeout", "5400", lanes=stub)
        self.assertEqual(code, 2, output)
        self.assertIn("--lane-timeout applies to", output)
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
