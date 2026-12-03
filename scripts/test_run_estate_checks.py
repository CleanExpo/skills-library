#!/usr/bin/env python3
"""run-estate-checks.py: what a failing suite printed must reach the log.

THE FAULT THIS EXISTS FOR. The runner printed only the last 40 lines of a failing suite.
skills/spm/scripts/test_preflight.py prints 89. On 14/11/2026 two of its early checks
failed, twice (CI mirror logs for 7ad0b1f3 and c7ebff34). The log held
`FAIL: preflight (2 failing)` and 39 OK lines. The names of the two failing checks were
above the cut, so nobody could say what broke. (UNI-3406)

HOW THESE CASES RUN. Each one builds a throwaway repo that holds a COPY of the runner
that sits beside this file, one fake suite and a one-line manifest, then runs that copy
the way CI runs the real one. The real runner is never edited and nothing is imported
from it, so this file run beside an older runner fails on what that runner prints, not on
a missing function.

Stdlib only.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
RUNNER = os.path.join(HERE, "run-estate-checks.py")
INDENT = "      "  # the runner indents a failing suite's lines by six spaces
TIMEOUT_LINE = "\nTIMEOUT = 900\n"
IDLE_LINE = "\nHANG_IDLE = 300\n"

OK_60 = 'for i in range(60): print("OK   | check %03d" % i)\n'
EARLY_FAIL = 'print("FAIL | early check broke")\n' + OK_60 + "raise SystemExit(1)\n"


FALLBACK_LINE = '\nTMP_FALLBACKS = ("/tmp", "/var/tmp")\n'


def run_fake(tmp, suite_source, timeout_s=None, log_dir=None, caller_tmp=None, fallbacks=None,
             others=None, args=()):
    """Run a copy of the runner over one fake suite. -> (exit code, output, body lines).

    `others` adds more fake suites ({name: source}; a source of None is a skipped suite) and
    `args` goes to the runner.
    Body lines are the fake suite's lines as the runner printed them, indent removed.
    """
    repo = os.path.join(tmp, "repo")
    os.makedirs(os.path.join(repo, "scripts"), exist_ok=True)
    with open(RUNNER, encoding="utf-8") as fh:
        source = fh.read()
    if timeout_s is not None:
        # Edit the COPY so a hung suite costs seconds, not 15 minutes. If the line this
        # looks for has moved, say so instead of silently testing a 900 second timeout.
        assert source.count(TIMEOUT_LINE) == 1, "the runner's TIMEOUT line changed; update this test"
        source = source.replace(TIMEOUT_LINE, "\nTIMEOUT = %d\n" % timeout_s)
        # A suite that sleeps uses no CPU, so it is stopped by HANG_IDLE, not by its cap.
        assert source.count(IDLE_LINE) == 1, "the runner's HANG_IDLE line changed; update this test"
        source = source.replace(IDLE_LINE, "\nHANG_IDLE = %d\n" % timeout_s)
    if fallbacks is not None:
        assert source.count(FALLBACK_LINE) == 1, "the runner's TMP_FALLBACKS line changed; update this test"
        source = source.replace(FALLBACK_LINE, "\nTMP_FALLBACKS = %r\n" % (tuple(fallbacks),))
    with open(os.path.join(repo, "scripts", "run-estate-checks.py"), "w", encoding="utf-8") as fh:
        fh.write(source)
    with open(os.path.join(repo, "scripts", "test-manifest.txt"), "w", encoding="utf-8") as fh:
        fh.write("run  test_fake.py\n")
        for name, source in (others or {}).items():
            fh.write("skip %s  # fake\n" % name if source is None else "run  %s\n" % name)
    for name, source in (others or {}).items():
        with open(os.path.join(repo, name), "w", encoding="utf-8") as fh:
            fh.write(source or "raise SystemExit(1)\n")
    with open(os.path.join(repo, "test_fake.py"), "w", encoding="utf-8") as fh:
        fh.write(suite_source)
    try:
        # Its own repository, so discovery lists this folder and nothing around it.
        # Without git the runner walks the folder instead, which finds the same one file.
        subprocess.run(["git", "init", "-q", repo], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pass
    env = dict(os.environ)
    env.pop("ESTATE_TEST_LOG_DIR", None)  # a fake suite must not write into CI's log folder
    if log_dir is not None:
        env["ESTATE_TEST_LOG_DIR"] = log_dir
    # Always a caller temp folder inside `tmp`, so the folders the runner keeps for failing
    # fake suites are deleted with `tmp` instead of piling up in the real temp folder.
    caller_tmp = caller_tmp or os.path.join(tmp, "caller_tmp")
    os.makedirs(caller_tmp, exist_ok=True)
    env.update(TMPDIR=caller_tmp, TMP=caller_tmp, TEMP=caller_tmp)
    r = subprocess.run([sys.executable, os.path.join(repo, "scripts", "run-estate-checks.py"),
                        *args],
                       capture_output=True, text=True, timeout=180, env=env)
    out = r.stdout + r.stderr
    body = [ln[len(INDENT):] for ln in out.splitlines() if ln.startswith(INDENT)]
    return r.returncode, out, body


def test_early_fail_line_is_printed(tmp):
    """The measured fault: one FAIL line, then more lines than the tail holds."""
    code, out, body = run_fake(tmp, EARLY_FAIL)
    assert code == 1, out
    assert "FAIL  test_fake.py" in out, out
    assert "FAIL | early check broke" in body, "the failing line is missing:\n" + out
    assert "OK   | check 059" in body, "the tail is missing:\n" + out
    assert "0/1 suites passed" in out and "failed: test_fake.py" in out, out


def test_fail_line_one_above_the_tail_is_printed(tmp):
    """The smallest output that used to lose a line: 41 lines, the first one failing."""
    src = ('print("FAIL | first of 41")\n'
           'for i in range(40): print("OK   | check %03d" % i)\n'
           "raise SystemExit(1)\n")
    code, out, body = run_fake(tmp, src)
    assert code == 1, out
    assert "FAIL | first of 41" in body, out
    assert "OK   | check 000" in body and "OK   | check 039" in body, out


def test_error_text_without_a_fail_prefix_is_printed(tmp):
    """Only lines that look like passes may be hidden. Anything else is shown, so a
    failure format nobody has seen yet is not lost."""
    src = ('print("expected 3 got 4")\n'
           'print("Traceback (most recent call last):")\n'
           'print("  File \\"x.py\\", line 1, in check")\n'
           'print("ok=False for tenant 7")\n'
           'print("passing nothing through")\n'
           'print("OKAY so far")\n'
           'print("..F..")\n'
           + OK_60 + "raise SystemExit(1)\n")
    code, out, body = run_fake(tmp, src)
    assert code == 1, out
    for want in ("expected 3 got 4", "Traceback (most recent call last):",
                 '  File "x.py", line 1, in check', "ok=False for tenant 7",
                 "passing nothing through", "OKAY so far", "..F.."):
        assert want in body, "missing %r:\n%s" % (want, out)


def test_pass_lines_above_the_tail_stay_hidden(tmp):
    """The log stays short: pass lines above the tail are counted, not printed."""
    code, out, body = run_fake(tmp, EARLY_FAIL)
    assert code == 1, out
    assert "OK   | check 000" not in body and "OK   | check 019" not in body, out
    assert "OK   | check 020" in body, "the tail must start at check 020:\n" + out
    assert "20 pass or blank line(s) hidden" in out, out


def test_other_pass_line_shapes_are_hidden(tmp):
    """The shapes this repo's suites print for a pass, plus blank lines."""
    src = ('print("PASS test_a")\nprint("pass: b")\nprint("passed")\nprint("  ok   c")\n'
           'print("ok")\nprint("test_d (m.T.test_d) ... ok")\nprint("....")\nprint("")\n'
           'print("FAIL test_e")\n' + OK_60 + "raise SystemExit(1)\n")
    code, out, body = run_fake(tmp, src)
    assert code == 1, out
    assert "FAIL test_e" in body, out
    for hidden in ("PASS test_a", "pass: b", "passed", "  ok   c", "ok",
                   "test_d (m.T.test_d) ... ok", "...."):
        assert hidden not in body, "%r should be hidden:\n%s" % (hidden, out)
    assert "28 pass or blank line(s) hidden" in out, out


def test_short_failing_output_is_printed_whole(tmp):
    """At or under the tail size nothing is hidden and no note is added."""
    src = ('print("OK   | a")\nprint("FAIL | b")\nprint("OK   | c")\n'
           "raise SystemExit(1)\n")
    code, out, body = run_fake(os.path.join(tmp, "three"), src)
    assert code == 1, out
    assert body == ["OK   | a", "FAIL | b", "OK   | c"], out

    # Exactly the tail size: 40 lines, the first one failing.
    src = ('print("FAIL | first of 40")\n'
           'for i in range(39): print("OK   | check %03d" % i)\n'
           "raise SystemExit(1)\n")
    code, out, body = run_fake(os.path.join(tmp, "forty"), src)
    assert code == 1, out
    assert body == ["FAIL | first of 40"] + ["OK   | check %03d" % i for i in range(39)], out


def test_failing_suite_that_prints_nothing(tmp):
    """No output is still a failure, and the runner must not trip over it."""
    code, out, body = run_fake(tmp, "raise SystemExit(1)\n")
    assert code == 1, out
    assert "FAIL  test_fake.py" in out and "0/1 suites passed" in out, out
    assert body == [], out


def test_full_output_still_goes_to_the_log_file(tmp):
    """What the screen hides or cuts is only hidden on the screen. With
    ESTATE_TEST_LOG_DIR set, the log file holds every line, uncut."""
    logs = os.path.join(tmp, "logs")
    src = ('print("FAIL | early check broke")\n' 'print("L" + "y" * 5000)\n'
           + OK_60 + "raise SystemExit(1)\n")
    code, out, body = run_fake(tmp, src, log_dir=logs)
    assert code == 1, out
    assert "OK   | check 000" not in body, out
    with open(os.path.join(logs, "test_fake.py.log"), encoding="utf-8") as fh:
        logged = fh.read().splitlines()
    assert logged[:2] == ["FAIL | early check broke", "L" + "y" * 5000], logged[:2]
    assert logged[2:] == ["OK   | check %03d" % i for i in range(60)], "the log lost lines"


def test_runaway_failing_output_is_bounded(tmp):
    """5,000 error lines must not become 5,000 log lines, and the log says what it cut."""
    src = ('for i in range(5000): print("ERROR line %04d" % i)\n'
           "raise SystemExit(1)\n")
    code, out, body = run_fake(tmp, src)
    assert code == 1, out[:2000]
    assert len(body) <= 250, "printed %d lines for one failing suite" % len(body)
    assert "ERROR line 0000" in body, "the first failing line is missing"
    assert "ERROR line 0199" in body and "ERROR line 0200" not in body, "the cap is not 200"
    assert "ERROR line 4999" in body and "ERROR line 4960" in body, "the tail is missing"
    # 5000 lines: 40 in the tail, 4960 above it, 200 of those shown, 4760 not shown.
    assert "4760 more line(s) not shown" in out, out[:2000]


def test_one_huge_line_is_cut(tmp):
    """One 200,000 character line, above the tail or inside it, must not flood the log."""
    above = 'print("E" + "x" * 200000)\n' + OK_60 + "raise SystemExit(1)\n"
    inside = OK_60 + 'print("E" + "x" * 200000)\nraise SystemExit(1)\n'
    for name, src in (("above", above), ("inside", inside)):
        sub = os.path.join(tmp, name)
        os.makedirs(sub)
        code, out, body = run_fake(sub, src)
        assert code == 1, out[:2000]
        assert len(out) < 20000, "%s the tail: %d characters printed" % (name, len(out))
        cut = [ln for ln in body if ln.startswith("E" + "x" * 50)]
        assert len(cut) == 1, "%s the tail: the long line's start is missing" % name
        assert "more chars cut" in cut[0], cut[0][-80:]


def test_exit_code_alone_decides_pass_or_fail(tmp):
    """Showing more lines must not change the verdict. The exit code decides, never the text."""
    looks_bad = os.path.join(tmp, "a")
    os.makedirs(looks_bad)
    code, out, body = run_fake(looks_bad, 'print("FAIL | looks bad")\n' + OK_60)
    assert code == 0, out
    assert "PASS  test_fake.py" in out and "1/1 suites passed" in out, out
    assert body == [], "a passing suite's lines were printed:\n" + out

    looks_fine = os.path.join(tmp, "b")
    os.makedirs(looks_fine)
    code, out, body = run_fake(looks_fine, OK_60 + "raise SystemExit(3)\n")
    assert code == 1, out
    assert "FAIL  test_fake.py" in out and "0/1 suites passed" in out, out


def test_timeout_keeps_what_the_suite_printed(tmp):
    """A hung suite is a failing suite. What it printed before it hung is the only clue."""
    src = ("import time\n"
           'print("FAIL | printed before the hang", flush=True)\n'
           "time.sleep(600)\n")
    code, out, body = run_fake(tmp, src, timeout_s=8)
    assert code == 1, out
    assert body[-1].startswith("HUNG after ") and body[-1].endswith(
        "no CPU used and nothing printed for 8s"), out
    assert "FAIL | printed before the hang" in body, "the partial output was dropped:\n" + out


def test_timeout_with_no_output_says_only_that(tmp):
    """A suite that hangs before it prints anything reports the timeout and nothing else."""
    code, out, body = run_fake(tmp, "import time\ntime.sleep(600)\n", timeout_s=4)
    assert code == 1, out
    assert len(body) == 1 and body[0].startswith("HUNG after ") and body[0].endswith(
        "no CPU used and nothing printed for 4s"), out


# ---------------------------------------------------------------- the suite's temp folder

def probe(record):
    """A fake suite that appends the temp folder it sees to `record`, then checks it is a
    fresh, empty folder and leaves a file in it."""
    return ("import os, tempfile\n"
            "t = tempfile.gettempdir()\n"
            "open(%r, 'a').write(t + '\\n')\n"
            "assert os.path.isdir(t) and not os.listdir(t), t\n"
            "open(os.path.join(t, 'leftover'), 'w').write('x')\n" % record)


def seen(record):
    with open(record) as fh:
        return fh.read().splitlines()


def test_a_suite_never_sees_whitespace_in_its_temp_folder(tmp):
    """The caller's TMPDIR has spaces; the suite's temp folder must not."""
    record = os.path.join(tmp, "seen.txt")
    code, out, _ = run_fake(tmp, probe(record), caller_tmp=os.path.join(tmp, "caller tmp", "x y"))
    assert code == 0, out
    (t,) = seen(record)
    assert not any(c.isspace() for c in t), t
    assert "contains whitespace; suites use" in out, out


def whitespace_free_base():
    """A temp base with no whitespace in its path, chosen by the runner's own rule (one
    owner for that rule; this test does not keep a second copy of it)."""
    spec = importlib.util.spec_from_file_location("run_estate_checks", RUNNER)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    return runner.suite_temp_base()


def test_an_ordinary_caller_tmpdir_is_kept_as_the_base(tmp):
    # The caller folder must itself be free of whitespace, or the runner is right to move
    # off it. It used to be built under `tmp`, which inherits the machine's TMPDIR: on the
    # Mac Mini ("/Volumes/Mini Mini 2T Storage/hot/tmp") the runner then fell back to /tmp
    # and this case failed, though the runner was correct (UNI-3088).
    record = os.path.join(tmp, "seen.txt")
    caller = tempfile.mkdtemp(prefix="caller_tmp-", dir=whitespace_free_base())
    try:
        assert not any(c.isspace() for c in caller), caller
        code, out, _ = run_fake(tmp, probe(record), caller_tmp=caller)
        assert code == 0, out
        (t,) = seen(record)
        assert os.path.dirname(os.path.realpath(t)) == os.path.realpath(caller), (t, caller)
        assert "contains whitespace" not in out, out
    finally:
        shutil.rmtree(caller, ignore_errors=True)


def test_the_ordinary_case_holds_when_the_test_folder_has_spaces(tmp):
    """UNI-3088 guard. Plants the space itself, so it fails on a CI runner whose TMPDIR
    has none, not only on the one machine whose TMPDIR has spaces."""
    spaced = os.path.join(tmp, "parent with spaces")
    os.makedirs(spaced)
    test_an_ordinary_caller_tmpdir_is_kept_as_the_base(spaced)


def test_a_passing_suite_gets_a_fresh_folder_that_is_removed(tmp):
    record = os.path.join(tmp, "seen.txt")
    caller = os.path.join(tmp, "caller_tmp")
    for run in ("run_a", "run_b"):
        code, out, _ = run_fake(os.path.join(tmp, run), probe(record), caller_tmp=caller)
        assert code == 0, out
    first, second = seen(record)
    assert first != second, (first, second)
    assert not os.path.exists(first) and not os.path.exists(second), (first, second)


def test_a_failing_suite_keeps_its_folder_and_names_it(tmp):
    record = os.path.join(tmp, "seen.txt")
    code, out, body = run_fake(tmp, probe(record) + "raise SystemExit(1)\n",
                               caller_tmp=os.path.join(tmp, "caller_tmp"))
    assert code == 1, out
    (t,) = seen(record)
    assert os.path.exists(os.path.join(t, "leftover")), t
    assert "  temp folder kept for inspection: " + t in out.splitlines(), out
    assert not any("temp folder kept" in ln for ln in body), "mixed into the suite's output"
    shutil.rmtree(t, ignore_errors=True)


def test_no_whitespace_free_temp_folder_fails_instead_of_falling_back(tmp):
    record = os.path.join(tmp, "seen.txt")
    code, out, _ = run_fake(tmp, probe(record), caller_tmp=os.path.join(tmp, "caller tmp"),
                            fallbacks=[os.path.join(tmp, "no such folder")])
    assert code == 1 and "CANNOT RUN: no whitespace-free temp folder" in out, out
    assert not os.path.exists(record), "the suite ran anyway"


# ---------------------------------------------------------------- a selection (--only, UNI-3667)

OK_SUITE = 'print("1/1 passed")\n'


def test_only_runs_the_selected_suites_and_nothing_else(tmp):
    code, out, _ = run_fake(tmp, "raise SystemExit(1)\n",
                            others={"test_b.py": OK_SUITE, "test_c.py": OK_SUITE},
                            args=["--only", "test_c.py", "test_b.py"])
    assert code == 0, out
    assert "PASS  test_b.py" in out and "PASS  test_c.py" in out, out
    assert "test_fake.py" not in out and "2/2 suites passed" in out, out


def test_only_refuses_a_suite_the_manifest_does_not_run(tmp):
    """A name that selects nothing must never read as a pass: unknown, skipped, or no name."""
    for i, args in enumerate((["--only", "test_gone.py"], ["--only", "test_s.py"], ["--only"],
                              ["--only", "test_fake.py", "test_gone.py"],
                              ["--only", "--list"])):
        sub = os.path.join(tmp, str(i))
        os.makedirs(sub)
        code, out, _ = run_fake(sub, OK_SUITE, others={"test_s.py": None}, args=args)
        assert code == 2, (args, code, out)
        assert "PASS" not in out and "suites passed" not in out, (args, out)


def test_only_with_any_other_option_is_refused(tmp):
    """An option that returns early (--list, --self-test, --check-limits) would pass with the
    selection not run. Before or after --only, known or not, it is exit 2."""
    for i, opt in enumerate(("--list", "--self-test", "--check-limits", "--nope", "stray")):
        for j, args in enumerate(([opt, "--only", "test_fake.py"],
                                  ["--only", "test_fake.py", opt])):
            sub = os.path.join(tmp, "%d%d" % (i, j))
            os.makedirs(sub)
            code, out, _ = run_fake(sub, OK_SUITE, args=args)
            assert code == 2, (args, code, out)
            assert "nothing ran" in out and "PASS" not in out, (args, out)


def test_only_still_fails_on_an_undeclared_suite(tmp):
    """The coverage check is not part of the selection: it fails as it does in CI."""
    os.makedirs(os.path.join(tmp, "repo"))
    with open(os.path.join(tmp, "repo", "test_new.py"), "w") as fh:
        fh.write(OK_SUITE)
    code, out, _ = run_fake(tmp, OK_SUITE, args=["--only", "test_fake.py"])
    assert code == 1 and "NOT IN MANIFEST: test_new.py" in out, out


def test_only_a_failing_suite_is_a_failure_even_beside_an_empty_one(tmp):
    code, out, _ = run_fake(tmp, "raise SystemExit(5)\n", others={"test_e.py": "pass\n"},
                            args=["--only", "test_fake.py", "test_e.py"])
    assert code == 1 and "failed: test_fake.py" in out, out


def test_only_a_suite_that_ran_no_test_has_its_own_exit_status(tmp):
    """Exit 0 with no sign of a test is not a pass. The caller then runs the full suite."""
    empty = {"nothing printed": "def test_x():\n    pass\n",
             "unittest": 'import sys\nprint("Ran 0 tests in 0.000s\\n\\nOK", file=sys.stderr)\n',
             "unittest 3.12": 'print("Ran 0 tests in 0.000s\\n\\nNO TESTS RAN")\n',
             "pytest": 'print("=== no tests ran in 0.01s ===")\n',
             "counted": 'print("0/0 passed")\n'}
    for i, (label, src) in enumerate(empty.items()):
        sub = os.path.join(tmp, "e%d" % i)
        os.makedirs(sub)
        code, out, _ = run_fake(sub, src, others={"test_b.py": OK_SUITE},
                                args=["--only", "test_fake.py", "test_b.py"])
        assert code == 5, (label, code, out)
        assert "no sign that a test ran: test_fake.py" in out, (label, out)


def test_only_output_of_an_inner_run_does_not_look_empty(tmp):
    """A suite that shows an inner empty run and then its own count ran its own tests."""
    for i, src in enumerate(('print("Ran 0 tests in 0.0s\\nNO TESTS RAN\\nRan 10 tests in 1s\\nOK")\n',
                             'print("0/0 passed\\n10/10 passed")\n',
                             'print("ok - the gate says no tests ran in 0.1s")\n',
                             'print("10/10 passed")\n')):
        sub = os.path.join(tmp, "i%d" % i)
        os.makedirs(sub)
        code, out, _ = run_fake(sub, src, args=["--only", "test_fake.py"])
        assert code == 0, (src, code, out)


def test_without_only_the_exit_status_is_unchanged(tmp):
    code, out, _ = run_fake(tmp, "pass\n")
    assert code == 0 and "1/1 suites passed" in out, out


TESTS = [
    test_only_runs_the_selected_suites_and_nothing_else,
    test_only_refuses_a_suite_the_manifest_does_not_run,
    test_only_with_any_other_option_is_refused,
    test_only_still_fails_on_an_undeclared_suite,
    test_only_a_failing_suite_is_a_failure_even_beside_an_empty_one,
    test_only_a_suite_that_ran_no_test_has_its_own_exit_status,
    test_only_output_of_an_inner_run_does_not_look_empty,
    test_without_only_the_exit_status_is_unchanged,
    test_a_suite_never_sees_whitespace_in_its_temp_folder,
    test_an_ordinary_caller_tmpdir_is_kept_as_the_base,
    test_the_ordinary_case_holds_when_the_test_folder_has_spaces,
    test_a_passing_suite_gets_a_fresh_folder_that_is_removed,
    test_a_failing_suite_keeps_its_folder_and_names_it,
    test_no_whitespace_free_temp_folder_fails_instead_of_falling_back,
    test_early_fail_line_is_printed,
    test_fail_line_one_above_the_tail_is_printed,
    test_error_text_without_a_fail_prefix_is_printed,
    test_pass_lines_above_the_tail_stay_hidden,
    test_other_pass_line_shapes_are_hidden,
    test_short_failing_output_is_printed_whole,
    test_failing_suite_that_prints_nothing,
    test_full_output_still_goes_to_the_log_file,
    test_runaway_failing_output_is_bounded,
    test_one_huge_line_is_cut,
    test_exit_code_alone_decides_pass_or_fail,
    test_timeout_keeps_what_the_suite_printed,
    test_timeout_with_no_output_says_only_that,
]


def main():
    passed = 0
    for t in TESTS:
        tmp = tempfile.mkdtemp(prefix="estate-runner-test-")
        try:
            t(tmp)
            passed += 1
            print("PASS", t.__name__)
        except Exception:
            print("FAIL", t.__name__)
            traceback.print_exc()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print("%d/%d passed" % (passed, len(TESTS)))
    return 0 if passed == len(TESTS) else 1


if __name__ == "__main__":
    sys.exit(main())
