"""Proves from outside that the two suite mains of the pull-request owner can fail (UNI-3748).

A main that decides a suite's exit status cannot be proven by tests it runs itself: break
it, and their failures exit 0 with the rest. So this suite never runs under either main. It
ends in the standard library's `unittest.main()`, starts each target as its own process the
way scripts/run-estate-checks.py does, and reads the exit status and the printed reason.

  tests/strict_main.py                         planted suites, one per way not to pass
  the suites that use it                       each really calls it from its entry line
  skills/repo-captain/tests/test_repo_captain.py   a copy with planted cases

Named limit: this file's own entry line is the root of that chain. Nothing in a suite can
report the loss of the line that reports it.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
CAPTAIN = TESTS.parents[1] / "repo-captain" / "tests" / "test_repo_captain.py"
OWNER_SUITES = (
    "test_board_holds.py", "test_founder_view.py", "test_pr_classify.py", "test_pr_exclusions.py",
    "test_pr_isolation.py", "test_pr_limits.py", "test_pr_pagination.py", "test_pr_pause.py",
    "test_pr_py39.py", "test_pr_rule_unchanged.py", "test_pr_unreadable.py", "test_pr_waiting.py",
    "test_pr_withhold.py", "test_shepherd_watch.py")
MARK = "STRICT MAIN: FAIL"
ROOT_LINE = "ROOT = Path(__file__).resolve().parents[3]\n"


def run(argv, cwd=None):
    return subprocess.run([sys.executable, *argv], cwd=cwd, capture_output=True, text=True, timeout=180)


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="strict-main-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)


class StrictMainTest(TempCase):
    def planted(self, body, main="strict_main.main()"):
        path = self.tmp / "test_planted.py"
        path.write_text("import sys, unittest\nsys.path.insert(0, %r)\nimport strict_main\n\n%s\n"
                        "if __name__ == '__main__':\n    %s\n" % (str(TESTS), textwrap.dedent(body), main))
        return run([str(path)])

    def assert_refused(self, body, why):
        r = self.planted(body)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn(MARK, r.stderr)
        self.assertIn(why, r.stderr)

    def test_all_passing_exits_0(self):
        r = self.planted("""
            class T(unittest.TestCase):
                def test_a(self):
                    pass
                def test_b(self):
                    with self.subTest(n=1):
                        pass
        """)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(MARK, r.stderr)

    def test_no_test_at_all(self):
        self.assert_refused("x = 1", "no test ran")

    def test_one_skip_where_plain_unittest_passes(self):
        body = """
            class T(unittest.TestCase):
                def test_a(self):
                    pass
                def test_b(self):
                    self.skipTest('planted')
        """
        self.assertEqual(self.planted(body, "unittest.main()").returncode, 0)
        self.assert_refused(body, "1 skipped")

    def test_skipped_subtest(self):
        self.assert_refused("""
            class T(unittest.TestCase):
                def test_a(self):
                    with self.subTest(n=1):
                        self.skipTest('planted')
        """, "skipped")

    def test_class_skipped_in_set_up(self):
        self.assert_refused("""
            class T(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    raise unittest.SkipTest('planted')
                def test_a(self):
                    pass
        """, "no test ran")

    def test_expected_failure_where_plain_unittest_passes(self):
        body = """
            class T(unittest.TestCase):
                def test_a(self):
                    pass
                @unittest.expectedFailure
                def test_b(self):
                    self.fail('planted')
        """
        self.assertEqual(self.planted(body, "unittest.main()").returncode, 0)
        self.assert_refused(body, "1 of 2 tests passed outright")

    def test_unexpected_success(self):
        self.assert_refused("""
            class T(unittest.TestCase):
                @unittest.expectedFailure
                def test_a(self):
                    pass
        """, "0 of 1 tests passed outright")

    def test_failure(self):
        self.assert_refused("""
            class T(unittest.TestCase):
                def test_a(self):
                    self.fail('planted')
        """, "0 of 1 tests passed outright")

    def test_failing_subtest(self):
        self.assert_refused("""
            class T(unittest.TestCase):
                def test_a(self):
                    with self.subTest(n=1):
                        self.fail('planted')
        """, "0 of 1 tests passed outright")

    def test_error_in_set_up(self):
        self.assert_refused("""
            class T(unittest.TestCase):
                def setUp(self):
                    raise RuntimeError('planted')
                def test_a(self):
                    pass
        """, "0 of 1 tests passed outright")

    def test_error_in_class_tear_down_after_a_pass(self):
        r = self.planted("""
            class T(unittest.TestCase):
                @classmethod
                def tearDownClass(cls):
                    raise RuntimeError('planted')
                def test_a(self):
                    pass
        """)
        self.assertNotEqual(r.returncode, 0, r.stderr)


class OwnerSuiteEntryTest(unittest.TestCase):
    def test_every_suite_using_the_strict_main_is_listed(self):
        users = sorted(p.name for p in TESTS.glob("test_*.py")
                       if re.search(r"^import strict_main\b", p.read_text(encoding="utf-8"), re.M))
        self.assertEqual(users, sorted(OWNER_SUITES))

    def test_each_listed_suite_calls_the_strict_main_from_its_entry_line(self):
        for name in OWNER_SUITES:
            with self.subTest(suite=name):
                r = run([str(TESTS / name), "-k", "zz_matches_no_test"])
                self.assertNotEqual(r.returncode, 0, r.stderr)
                self.assertIn(MARK + ": no test ran", r.stderr)


# Appended to a copy of the captain suite. Its second ledger test replaces the real one in
# the copy, so the one allowed skip can be produced on a machine that can read the ledger.
PLANT = '''

def test_zzpass() -> None:
    assert True


def test_zzfail() -> None:
    assert False


def test_zzskip() -> None:
    pytest.skip("planted")


@pytest.mark.xfail
def test_zzxfail() -> None:
    assert False


@pytest.mark.xfail
def test_zzxpass() -> None:
    assert True


@pytest.fixture
def zzbroken() -> None:
    raise RuntimeError("planted")


def test_zzfixture(zzbroken: None) -> None:
    assert True


def test_ledger_columns_match_real_ledger() -> None:
    pytest.skip("planted: unreadable ledger")


def test_zzroot() -> None:
    assert (ROOT / "skills" / "repo-captain" / "SKILL.md").is_file(), ROOT
'''


class CaptainMainTest(TempCase):
    def setUp(self):
        super().setUp()
        self.copy = self.tmp / "test_copy.py"
        source = CAPTAIN.read_text(encoding="utf-8")
        # The copy is told where the repository is, never left to work it out from its folder.
        self.assertEqual(source.count(ROOT_LINE), 1, "the captain suite's ROOT line has changed")
        source = source.replace(ROOT_LINE, "ROOT = Path(%r)\n" % str(CAPTAIN.parents[3]))
        self.copy.write_text(source + PLANT, encoding="utf-8")
        # Its own settings file, so its folder is the root. Without one pytest roots at the
        # folder shared with the caller and lists everything above the copy: minutes on a
        # full temp drive.
        (self.tmp / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")

    def select(self, expression):
        return run([str(self.copy), "-k", expression], cwd=self.tmp)

    def test_the_copy_reads_the_real_repository_wherever_it_is_put(self):
        # A copy that works out the repository from its own folder breaks under a shallow
        # temporary root such as /tmp on Linux, before any planted case runs.
        r = self.select("zzroot")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_pass_alone_or_beside_the_allowed_skip_exits_0(self):
        for expression in ("zzpass", "zzpass or ledger_columns_match"):
            with self.subTest(select=expression):
                r = self.select(expression)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_every_other_outcome_exits_non_zero(self):
        for expression in ("zzmatchesnothing", "ledger_columns_match", "zzpass or zzfail",
                           "zzpass or zzskip", "zzpass or zzxfail", "zzpass or zzxpass",
                           "zzpass or zzfixture"):
            with self.subTest(select=expression):
                r = self.select(expression)
                self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(MARK, r.stderr)


if __name__ == "__main__":
    unittest.main()
