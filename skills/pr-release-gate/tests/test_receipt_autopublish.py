"""receipt_autopublish.py and its launchd installer fail closed.

Each case plants the bad input the 25/10/2026 review named: missing or running check data
read as green, a foreign same-name status read as the receipt, truncated pagination, and an
installer that overwrites a launch agent it does not own.
"""
import importlib.util
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


AP = load("receipt_autopublish", "scripts/receipt_autopublish.py")
OK = {"__typename": "CheckRun", "name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS",
      "completedAt": "2026-10-25T01:00:00Z"}


class OthersGreen(unittest.TestCase):
    def green(self, rollup):
        return AP.others_green({"statusCheckRollup": rollup})[0]

    def test_complete_success_is_green(self):
        self.assertTrue(self.green([OK]))

    def test_missing_or_empty_rollup_is_not_green(self):
        self.assertFalse(self.green(None))
        self.assertFalse(self.green([]))
        self.assertFalse(AP.others_green({})[0])

    def test_only_our_own_receipt_is_not_green(self):
        self.assertFalse(self.green([{"name": AP.CONTEXT, "status": "COMPLETED", "conclusion": "SUCCESS"}]))

    def test_running_check_is_not_green(self):
        self.assertFalse(self.green([OK, {**OK, "name": "slow", "status": "IN_PROGRESS", "conclusion": None}]))

    def test_unknown_status_context_state_is_not_green(self):
        self.assertFalse(self.green([OK, {"__typename": "StatusContext", "context": "x", "state": "BOGUS"}]))

    def test_failure_is_not_green(self):
        self.assertFalse(self.green([OK, {**OK, "name": "bad", "conclusion": "FAILURE"}]))


class HasReceipt(unittest.TestCase):
    def test_foreign_creator_does_not_count(self):
        status = [{"context": AP.CONTEXT, "state": "success", "creator": {"id": 999}}]
        with mock.patch.object(AP, "gh_json", return_value=status):
            self.assertFalse(AP.has_receipt("a" * 40, 1))

    def test_our_creator_counts(self):
        status = [{"context": AP.CONTEXT, "state": "success", "creator": {"id": 1}}]
        with mock.patch.object(AP, "gh_json", return_value=status):
            self.assertTrue(AP.has_receipt("a" * 40, 1))


class Pagination(unittest.TestCase):
    def page(self, resolved, more, cursor=None):
        return {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": more, "endCursor": cursor},
            "nodes": [{"isResolved": r} for r in resolved]}}}}}

    def test_unresolved_thread_on_a_later_page_is_counted(self):
        pages = [self.page([True] * 100, True, "c1"), self.page([False], False)]
        with mock.patch.object(AP, "gh_json", side_effect=pages):
            self.assertEqual(AP.unresolved_threads("o/r", 1), 1)

    def test_malformed_response_raises(self):
        with mock.patch.object(AP, "gh_json", return_value={"data": None}):
            with self.assertRaises(RuntimeError):
                AP.unresolved_threads("o/r", 1)

    def test_pr_list_at_the_limit_raises(self):
        with mock.patch.object(AP, "gh_json", return_value=[{}] * AP.PR_LIMIT):
            with self.assertRaises(RuntimeError):
                AP.open_prs("o/r", "number")


class Installer(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        patcher = mock.patch.dict(os.environ, {"HOME": self.home.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.home.cleanup)
        self.inst = load("install_receipt_autopublish", "install/install-receipt-autopublish.py")
        self.inst.PLIST.parent.mkdir(parents=True)

    def run_main(self, rc=0):
        calls = []

        def fake(*args):
            calls.append(args)
            return mock.Mock(returncode=rc if args[0] == "bootstrap" else 0, stderr="")
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(self.inst, "launchctl", fake), \
                mock.patch.object(sys, "argv", ["x"]):
            return self.inst.main(), calls

    def test_foreign_plist_is_left_untouched(self):
        foreign = plistlib.dumps({"Label": self.inst.LABEL, "ProgramArguments": ["/bin/true"]})
        self.inst.PLIST.write_bytes(foreign)
        rc, calls = self.run_main()
        self.assertEqual(rc, 1)
        self.assertEqual(self.inst.PLIST.read_bytes(), foreign)
        self.assertEqual(calls, [])

    def test_failed_bootstrap_restores_our_previous_plist(self):
        self.run_main()
        before = self.inst.PLIST.read_bytes()
        self.assertTrue(self.inst.is_ours(self.inst.PLIST))
        self.inst.SCRIPT = Path("/elsewhere/scripts/receipt_autopublish.py")
        rc, _ = self.run_main(rc=5)
        self.assertEqual(rc, 1)
        self.assertEqual(self.inst.PLIST.read_bytes(), before)

    def test_failed_first_install_leaves_no_plist(self):
        rc, _ = self.run_main(rc=5)
        self.assertEqual(rc, 1)
        self.assertFalse(self.inst.PLIST.exists())


if __name__ == "__main__":
    unittest.main()
