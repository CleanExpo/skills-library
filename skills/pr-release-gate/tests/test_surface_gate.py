"""RA-8226: no bot surfaces a PR to the founder unless pr_merge_ready says ready on the exact head."""
import pathlib
import sys
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
import surface_gate  # noqa: E402

SHA = "b" * 40


def run(verdict_result, head=None):
    with mock.patch.object(surface_gate.pr_merge_ready, "verdict", return_value=verdict_result):
        return surface_gate.surface("CleanExpo/RestoreAssist", 2498, head)


class SurfaceGate(unittest.TestCase):
    def test_ready_is_surfaced(self):
        code, text = run(("ready", SHA, []))
        self.assertEqual(code, 0)
        self.assertTrue(text.startswith("SURFACE_OK CleanExpo/RestoreAssist#2498 head=bbbbbbbb"))

    def test_no_receipt_is_refused_with_the_shared_text(self):
        code, text = run(("not_ready", SHA, ["no independent release receipt on head bbbbbbbb yet"]))
        self.assertEqual(code, 1)
        self.assertTrue(text.startswith("SURFACE_REFUSED CleanExpo/RestoreAssist#2498 head=bbbbbbbb"))
        self.assertIn(surface_gate.REFUSAL_RULE, text)
        self.assertIn("no independent release receipt", text)

    def test_failed_review_p1_is_refused(self):
        code, text = run(("not_ready", SHA, ["release receipt on head bbbbbbbb is failure"]))
        self.assertEqual(code, 1)
        self.assertIn("do not wake the founder", text)

    def test_draft_is_refused_not_surfaced(self):
        code, text = run(("draft_only", SHA, ["PR is a draft"]))
        self.assertEqual(code, 1)
        self.assertIn("SURFACE_REFUSED", text)

    def test_unreadable_fails_closed(self):
        code, text = run(("unreadable", None, ["ReadError: boom"]))
        self.assertEqual(code, 2)
        self.assertIn("SURFACE_REFUSED", text)
        self.assertIn("ReadError: boom", text)

    def test_unknown_word_fails_closed(self):
        code, text = run(("something_new", SHA, []))
        self.assertEqual(code, 1)
        self.assertIn("SURFACE_REFUSED", text)

    def test_head_is_passed_to_the_rule(self):
        with mock.patch.object(surface_gate.pr_merge_ready, "verdict", return_value=("ready", SHA, [])) as v:
            surface_gate.surface("o/r", 1, SHA)
        v.assert_called_once_with("o/r", 1, SHA)


class WatchersDoNotSelfCertify(unittest.TestCase):
    """The Guardian watcher reports failures only. It must never print a readiness claim of its own."""

    def test_guardian_watcher_has_no_readiness_phrase(self):
        src = (HERE.parents[2] / "guardian" / "scripts" / "guardian-watcher.py").read_text().lower()
        for phrase in ("merge-ready", "ready to merge", "press merge", "mergeable"):
            self.assertNotIn(phrase, src)


if __name__ == "__main__":
    unittest.main()
