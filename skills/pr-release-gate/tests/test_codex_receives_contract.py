"""The real Codex subprocess receives schema-2 report and shell delivery contracts.

Schema-2 shape is shared by API reply instructions and shell run facts. Capture
only the reviewer process: later git restoration probes must not erase its input.
"""
from __future__ import annotations

import contextlib
import importlib.util
import subprocess
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

BASE = "4" * 40
HEAD = "7" * 40


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


review = load("independent_review_codex_contract", SCRIPTS / "independent_review.py")


def captured_brief() -> str:
    """Run the REAL lane_codex, intercepting the brief at the subprocess boundary.

    Asserting on `_report_instruction` directly would pass even if lane_codex never
    called it - which is exactly the defect. The only honest place to read the brief
    is where it leaves the process.
    """
    seen: dict[str, str] = {}

    def fake_run(cmd, **kw):
        if cmd[0] == "/usr/bin/true":
            data = kw.get("input", b"")
            # The brief leaves as UTF-8 bytes (stdin_bytes.run), never text-mode str.
            seen["brief"] = data.decode("utf-8") if isinstance(data, bytes) else data
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    @contextlib.contextmanager
    def plain_copy(candidate, commit, out):
        # Stands in for the git review copy (UNI-3363, covered by test_review_lane_tmpdir.py),
        # which needs a real commit; this test reads only the brief.
        with tempfile.TemporaryDirectory() as d:
            yield Path(d)

    real_run, real_which, real_copy = subprocess.run, review.which, review.review_copy
    subprocess.run = fake_run
    review.which = lambda name: "/usr/bin/true"
    review.review_copy = plain_copy
    try:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as reports:
            work = Path(td)
            # --out outside the candidate: the lane refuses one inside it (UNI-3363)
            review.lane_codex("CALLER BRIEF: review the diff.", work,
                              Path(reports) / "out.json", BASE, HEAD)
    finally:
        subprocess.run = real_run
        review.which = real_which
        review.review_copy = real_copy
    return seen.get("brief", "")


class CodexReceivesTheContract(unittest.TestCase):
    def setUp(self):
        self.brief = captured_brief()

    def test_brief_reached_the_subprocess(self):
        self.assertTrue(self.brief, "lane_codex sent no input to codex")

    def test_carries_the_schema_field(self):
        # The exact omission that sank the 746a02e6e review.
        self.assertIn('"schema"', self.brief)

    def test_carries_every_required_checklist_item(self):
        self.assertIn('"schema": 2', self.brief)
        self.assertIn('"checklist"', self.brief)
        self.assertIn('"coverage"', self.brief)
        for item in review.CHECKLIST_IDS:
            with self.subTest(checklist=item):
                self.assertIn(item, self.brief)

    def test_carries_the_shell_contract_header(self):
        self.assertIn("RUN FACTS", self.brief)

    def test_shell_delivery_and_identity_are_explicit(self):
        self.assertIn("Write the report as `reviewer-report.json` at the REPOSITORY ROOT", self.brief)
        self.assertIn("base_sha: " + BASE, self.brief)
        self.assertIn("head_sha: " + HEAD, self.brief)
        self.assertIn("reviewer_agent: codex", self.brief)

    def test_still_names_the_report_file(self):
        self.assertIn("reviewer-report.json", self.brief)

    def test_every_repo_lane_states_the_contract(self):
        # API replies and shell file delivery share the same shape through different helpers.
        src = (SCRIPTS / "independent_review.py").read_text()
        for lane in ("lane_codex", "lane_gemini", "lane_openrouter"):
            with self.subTest(lane=lane):
                start = src.index("def %s(" % lane)
                nxt = src.find("\ndef ", start + 1)
                body = src[start:nxt if nxt != -1 else len(src)]
                helper = "_shell_run_facts" if lane == "lane_codex" else "_report_instruction"
                self.assertIn(helper, body,
                              "%s never sends the reviewer the report contract" % lane)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
