"""Every reviewer is told what blocks a release, from one file (UNI-4315, ruling 22.1).

The briefs said any P0 or P1 is a FAIL and never said what a P0 or P1 is, so each reviewer
decided alone. These tests read the brief the lane actually receives, not the template: a
definition nobody is sent changes nothing.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_discovery_first as flow  # noqa: E402  (its stub lane records the brief it gets)

runner = flow.runner
REFS = Path(__file__).resolve().parents[1] / "references"
HARMS = ("lose money", "leak data", "wrong figures or a wrong report", "lose someone's work",
         "lock a customer out", "break the law")
STILL_BLOCK = ("a regression test that cannot fail", "weakened or deleted",
               "a guard that does not guard", "a wrong safety instruction or figure")


class EveryLaneIsToldWhatBlocks(flow.VerdictNeedsDiscoveryTests):
    def _brief(self, *mode) -> str:
        code, text = self.run_main(*mode)
        self.assertEqual(len(self.briefs), 1, (code, text))
        return self.briefs[0]

    def _assert_rule(self, brief):
        for words in HARMS + STILL_BLOCK + ("IN NORMAL USE", "HARM:", "WHO:", "STEPS:"):
            self.assertIn(words, brief)
        self.assertEqual(brief.count("THE ONLY DEFINITION OF P0 AND P1"), 1)

    def test_verdict_brief_carries_the_rule_once(self):
        self._assert_rule(self._brief("--skip-discovery", "test"))

    def test_discover_brief_carries_the_rule_once(self):
        self._assert_rule(self._brief("--mode", "discover"))

    def test_the_rule_comes_after_a_brief_that_says_otherwise(self):
        self.brief.write_text(self.brief.read_text() + "\nBlock (P1) on any correctness defect.\n")
        brief = self._brief("--skip-discovery", "test")
        self.assertLess(brief.index("any correctness defect"), brief.index("THE ONLY DEFINITION"))
        self.assertIn("replaces any other description of P0, P1", brief)

    def test_no_review_starts_when_the_rule_cannot_be_read(self):
        empty, binary = self.root / "empty.md", self.root / "binary.md"
        empty.write_text(" \n")
        binary.write_bytes(b"\xff\xfe\x00")
        for path in (self.root / "absent.md", empty, binary):
            for mode in (("--skip-discovery", "test"), ("--mode", "discover")):
                with self.subTest(path=path.name, mode=mode[0]), \
                        patch.object(runner, "WHAT_BLOCKS", path):
                    code, text = self.run_main(*mode)
                    self.assertEqual((code, self.briefs), (3, []))
                    self.assertIn("cannot read what blocks a release", text)


class NothingIsLost(unittest.TestCase):
    def test_a_finding_that_does_not_block_has_a_place_in_the_report(self):
        shape = runner._report_shape("4" * 40, "7" * 40, "codex")
        self.assertNotIn("leave them out", shape)
        self.assertIn('top-level "warnings" list', shape)


class OneOwner(unittest.TestCase):
    def test_no_older_line_still_fails_a_release_on_any_defect(self):
        brief = (REFS / "reviewer-brief.md").read_text(encoding="utf-8")
        self.assertNotIn("cite it (then FAIL)", brief)
        self.assertNotIn("A real failure is a blocking finding",
                         runner._report_shape("4" * 40, "7" * 40, "codex"))

    def test_the_briefs_and_schema_point_at_the_file_and_never_restate_it(self):
        for name in ("reviewer-brief.md", "discovery-brief.md", "reviewer-report-schema.md"):
            text = (REFS / name).read_text(encoding="utf-8")
            self.assertIn("what-blocks.md", text, name)
            for words in HARMS:
                self.assertNotIn(words, text, name)


def load_tests(loader, _tests, _pattern):
    """Only this file's tests: the borrowed base class runs in its own suite."""
    names = [n for n in vars(EveryLaneIsToldWhatBlocks) if n.startswith("test_")]
    suite = unittest.TestSuite(EveryLaneIsToldWhatBlocks(n) for n in names)
    suite.addTests(loader.loadTestsFromTestCase(OneOwner))
    suite.addTests(loader.loadTestsFromTestCase(NothingIsLost))
    return suite


if __name__ == "__main__":
    unittest.main()
