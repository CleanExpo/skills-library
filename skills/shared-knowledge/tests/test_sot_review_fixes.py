#!/usr/bin/env python3
"""Guards for the sot-installer sweep findings (20/11/2026): budget env, date parsing, fenced headings,
remote path quoting, ssh only for ghost /Volumes paths, malformed jobs, per-field machine match."""
import importlib.util, os, subprocess, sys, tempfile, traceback
HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "system-state", "scripts"))
import sot_board


def test_invalid_founder_budget_env_does_not_crash_import(tmp):
    env = dict(os.environ, SOT_FOUNDER_BUDGET="abc", SOT_OPS=os.path.join(tmp, "x"))
    r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import sot_hook" % SCRIPTS],
                       capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr[-300:]


def _hook():
    spec = importlib.util.spec_from_file_location("sot_hook_t", os.path.join(SCRIPTS, "sot_hook.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m


def test_impossible_slash_date_is_undated(tmp):
    h = _hook()
    assert h.heading_date("rule 11/20/2026") == (0, 0, 0)
    assert h.heading_date("rule 20/11/2026") == (2026, 11, 20)


def test_hash_line_in_a_fence_does_not_end_a_founder_section(tmp):
    h = _hook()
    sk = ["## HARD RULE (Phill)", "```", "# a comment, not a heading", "```", "after the fence", "## Other"]
    text, _ = h.founder_rules(sk, budget=10000)
    assert "after the fence" in text, text


def test_remote_path_is_fully_quoted_with_apostrophe(tmp):
    seen = []
    runner = lambda cmd, t: (seen.append(cmd) or (0, "{}", ""))
    sot_board.read_ops_file("/Volumes/Phill's Mini/ops", "jobs.json", "mini", 5, runner)
    assert seen[0][-1] == "cat '/Volumes/Phill'\"'\"'s Mini/ops/jobs.json'", seen[0][-1]


def test_malformed_job_makes_the_board_unavailable(tmp):
    p = os.path.join(tmp, "jobs.json")
    open(p, "w").write('{"jobs": [{"id": 1}, "oops"]}')
    try:
        sot_board.load_jobs(tmp, "mini", 5, board_file=p)
    except sot_board.Unavailable as e:
        assert "job 1" in str(e)
    else:
        raise AssertionError("malformed job silently dropped")


def test_wip_matches_each_field_separately(tmp):
    import system_state
    p = os.path.join(tmp, "jobs.json")
    open(p, "w").write('{"jobs": [{"id": 1, "status": "doing", "claimed_by": "Mac", "assigned_to": "Mini", "title": "t"}]}')
    out = "\n".join(system_state.read_board(p, "mini", "MacBook", 5))
    assert "WIP for MacBook: 1/5" in out, out


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
if __name__ == "__main__":
    passed = 0
    for t in TESTS:
        tmp = tempfile.mkdtemp(prefix="sk-rf-")
        try:
            t(tmp); passed += 1; print("PASS", t.__name__)
        except Exception:
            traceback.print_exc(); print("FAIL", t.__name__)
    print("%d/%d passed" % (passed, len(TESTS)))
    sys.exit(0 if passed == len(TESTS) else 1)
