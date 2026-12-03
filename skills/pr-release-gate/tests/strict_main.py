"""The one strict main for the pull-request owner suites (UNI-3748, spec section 13).

The estate runner starts each suite as a script and reads its exit status. `unittest.main()`
exits 0 for a run that was all skips or expected failures, and on some of the Pythons this
estate runs for a run of no tests, so each reads as a pass. This main exits 0 only when at
least one test ran and every test that ran passed outright: it counts passes, so an outcome
nobody listed cannot count as one. Its red cases are in test_strict_main.py, which does not
run under this main.

    import strict_main
    if __name__ == "__main__":
        strict_main.main()
"""
import sys
import unittest


class _Counting(unittest.TextTestResult):
    passed = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1


class _Runner(unittest.TextTestRunner):
    resultclass = _Counting


def main(module="__main__"):
    result = unittest.main(module=module, testRunner=_Runner, exit=False).result
    problems = []
    if not result.testsRun:
        problems.append("no test ran")
    if result.skipped:
        problems.append("%d skipped: %s" % (len(result.skipped), ", ".join(str(t) for t, _ in result.skipped)))
    if result.passed != result.testsRun:
        problems.append("%d of %d tests passed outright" % (result.passed, result.testsRun))
    if problems:
        print("STRICT MAIN: FAIL: " + "; ".join(problems), file=sys.stderr)
    sys.exit(0 if result.wasSuccessful() and not problems else 1)
