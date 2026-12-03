"""The one strict main for the pull-request owner suites (UNI-3748, spec section 13).

The estate runner starts each suite as a script and reads its exit status. `unittest.main()`
exits 0 when every test was skipped, and on the Pythons this estate runs it also exits 0
when no test ran at all, so either one reads as a pass. This main exits non-zero on both.
Its own red cases are in test_pr_pause.py.

    import strict_main
    if __name__ == "__main__":
        strict_main.main()
"""
import sys
import unittest


def main(module="__main__"):
    result = unittest.main(module=module, exit=False).result
    problems = []
    if not result.testsRun:
        problems.append("no test ran")
    if result.skipped:
        problems.append("%d skipped: %s" % (len(result.skipped), ", ".join(str(t) for t, _ in result.skipped)))
    if problems:
        print("STRICT MAIN: FAIL: " + "; ".join(problems), file=sys.stderr)
    sys.exit(0 if result.wasSuccessful() and not problems else 1)
