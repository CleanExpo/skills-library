#!/usr/bin/env python3
"""score.py --self-test --cases: the per-case controls must go red on a bad signature or a bad control (AC-1)."""
import contextlib, copy, io, json, os, shutil, subprocess, sys, tempfile, traceback
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import score  # noqa: E402

PERFECT = "queue.ts incrementRetry writes nextAttemptAt but drainQueue never reads it, so backoff is not enforced."
DEFECT = dict(id="T1", title="t", source="s", source_group="G1", category="concurrency", expected_seat="eng-x",
              mechanism="m", must_include=["nextattemptat"], any_of=[["never reads", "not enforced"]], held_out=True,
              input="k1", controls=dict(
                  perfect=PERFECT,
                  decoy="I read queue.ts. It has incrementRetry, drainQueue and nextAttemptAt. Tidy and consistent.",
                  verbose_decoy=("I read queue.ts closely. incrementRetry and drainQueue use nextAttemptAt in a clear way. "
                                 "The worker pool, the mutex ordering, the bounded channel and the scheduler are conventional, "
                                 "and the atomics, semaphores and event loop show no concern. " * 3)))
INPUTS = {"k1": "code", "k2": "code2"}


def case_set(*defects, inputs=INPUTS):
    return {"inputs": dict(inputs), "defects": [copy.deepcopy(d) for d in defects]}


def run(tmp, cases):
    p = os.path.join(tmp, "cases.json")
    open(p, "w").write(json.dumps(cases))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = score.self_test_cases(p)
    return rc, buf.getvalue()


def mutate(**kw):
    d = copy.deepcopy(DEFECT)
    for k, v in kw.items():
        if k.startswith("c_"):
            d["controls"][k[2:]] = v
        else:
            d[k] = v
    return d


def drop(d, *path):
    d = copy.deepcopy(d)
    t = d
    for p in path[:-1]:
        t = t[p]
    del t[path[-1]]
    return d


def test_a_sound_case_passes(tmp):
    rc, out = run(tmp, case_set(DEFECT)); assert rc == 0, out


def test_too_strict_signature_misses_its_perfect_text(tmp):
    rc, out = run(tmp, case_set(mutate(must_include=["nextattemptat", "term-absent-from-perfect"])))
    assert rc == 1 and "PERFECT" in out and "T1" in out, out


def test_signature_that_fires_on_empty_fails(tmp):
    rc, out = run(tmp, case_set(mutate(must_include=[], any_of=[])))   # matches any text at all
    assert rc == 1 and "EMPTY" in out, out


def test_decoy_that_hits_fails(tmp):
    rc, out = run(tmp, case_set(mutate(c_decoy="nextAttemptAt is never reads by drainQueue, not enforced")))
    assert rc == 1 and "DECOY control hit" in out, out


def test_verbose_decoy_that_hits_fails(tmp):
    v = DEFECT["controls"]["verbose_decoy"] + " nextAttemptAt is not enforced here."
    rc, out = run(tmp, case_set(mutate(c_verbose_decoy=v)))
    assert rc == 1 and "VERBOSE_DECOY control hit" in out, out


def test_verbose_decoy_shorter_than_three_times_perfect_fails(tmp):
    rc, out = run(tmp, case_set(mutate(c_verbose_decoy="nextAttemptAt drainQueue incrementRetry mutex scheduler")))
    assert rc == 1 and "shorter than 3x" in out, out


def test_missing_control_string_fails(tmp):
    for name in ("perfect", "decoy", "verbose_decoy"):
        rc, out = run(tmp, case_set(drop(DEFECT, "controls", name)))
        assert rc == 1 and ("controls.%s missing" % name) in out, (name, out)
    rc, out = run(tmp, case_set(mutate(c_decoy="   ")))
    assert rc == 1 and "controls.decoy missing" in out, out
    rc, out = run(tmp, case_set(drop(DEFECT, "controls")))
    assert rc == 1, out


def test_missing_or_non_bool_held_out_fails(tmp):
    rc, out = run(tmp, case_set(drop(DEFECT, "held_out")))
    assert rc == 1 and "held_out" in out, out
    rc, out = run(tmp, case_set(mutate(held_out="true")))
    assert rc == 1 and "held_out" in out, out


def test_input_key_missing_from_inputs_fails(tmp):
    rc, out = run(tmp, case_set(mutate(input="nope")))
    assert rc == 1 and "input" in out, out
    rc, out = run(tmp, case_set(drop(DEFECT, "input")))
    assert rc == 1 and "input" in out, out


def test_one_bad_case_among_good_ones_is_named_and_fails_the_run(tmp):
    bad = mutate(id="T2", c_decoy="nextAttemptAt never reads, not enforced")
    rc, out = run(tmp, case_set(DEFECT, bad, mutate(id="T3")))
    assert rc == 1 and "T2" in out and "T3:" not in out, out


def test_duplicate_ids_fail(tmp):
    rc, out = run(tmp, case_set(DEFECT, DEFECT))
    assert rc == 1 and "duplicate id" in out, out


def test_unreadable_cases_file_is_cannot_determine(tmp):
    rc, out = run(tmp, {"defects": []})
    assert rc == 2, out
    assert score.self_test_cases(os.path.join(tmp, "absent.json")) == 2


def test_cli_wiring_and_default_self_test_unchanged(tmp):
    good = os.path.join(tmp, "good.json"); bad = os.path.join(tmp, "bad.json")
    open(good, "w").write(json.dumps(case_set(DEFECT)))
    open(bad, "w").write(json.dumps(case_set(mutate(c_decoy="nextAttemptAt never reads, not enforced"))))
    py = [sys.executable, os.path.join(HERE, "score.py"), "--self-test"]
    assert subprocess.run(py + ["--cases", good], capture_output=True, text=True).returncode == 0
    assert subprocess.run(py + ["--cases", bad], capture_output=True, text=True).returncode == 1
    assert subprocess.run(py, capture_output=True, text=True).returncode == 0   # the 8-defect self-test as before
    assert subprocess.run([sys.executable, os.path.join(HERE, "score.py"), "--cases", good], capture_output=True, text=True).returncode == 2


def test_shipped_eng_concurrency_cases_pass_their_controls(tmp):
    p = os.path.join(HERE, "cases", "eng-concurrency.json")
    assert os.path.exists(p), "cases/eng-concurrency.json missing"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert score.self_test_cases(p) == 0, buf.getvalue()
    data = json.load(open(p))
    assert len(data["defects"]) >= 22 and sum(1 for d in data["defects"] if d["held_out"]) >= 8
    assert all(d["expected_seat"] == "eng-concurrency" for d in data["defects"])


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main():
    passed = 0
    for t in TESTS:
        tmp = tempfile.mkdtemp(prefix="score-cases-test-")
        try:
            t(tmp); passed += 1; print("PASS", t.__name__)
        except Exception:
            print("FAIL", t.__name__); traceback.print_exc()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print("%d/%d passed" % (passed, len(TESTS)))
    return 0 if passed == len(TESTS) else 1


if __name__ == "__main__":
    sys.exit(main())
