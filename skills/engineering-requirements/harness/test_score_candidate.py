#!/usr/bin/env python3
"""score_candidate.py: controls, caps, guards and the KEEP rule, all on a scripted fake lane (no model is ever called)."""
import fcntl, json, shlex, os, shutil, subprocess, sys, tempfile, time, traceback
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import score_candidate as sc  # noqa: E402

SEAT = "---\nname: eng-x\nmodel: opus\n---\n# eng-x\nHITS: d1\n"
DEFECTS = [dict(id="d%d" % i, title="t", expected_seat="eng-x", mechanism="mech d%d" % i, must_include=["term-d%d" % i],
                held_out=True) for i in (1, 2, 3, 4)]
DEFECTS += [dict(id="y1", title="t", expected_seat="eng-y", mechanism="m", must_include=["term-y1"], held_out=True),
            dict(id="t1", title="t", expected_seat="eng-x", mechanism="m", must_include=["term-t1"], held_out=False)]


def seat(hits, extra=""):
    return "---\nname: eng-x\nmodel: opus\n---\n# eng-x\nHITS: %s\n%s" % (" ".join(hits), extra)


class Env:
    def __init__(self, tmp):
        self.tmp, self.ops = tmp, os.path.join(tmp, "ops")
        os.makedirs(self.ops)
        self.inc = self.write("inc.md", SEAT)
        self.cases = self.write("cases.json", json.dumps({"inputs": {"fixture": "review this"}, "defects": DEFECTS}))
        self.calls, self.pct, self.serving, self.hooks = [], [50.0], "model-1", []

    def write(self, name, text):
        p = os.path.join(self.tmp, name)
        open(p, "w").write(text)
        return p

    def call_model(self, lane, model, seat_text, inp, cwd):
        self.calls.append(seat_text)
        for h in self.hooks:
            h(len(self.calls))
        hits = set(next(l for l in seat_text.splitlines() if l.startswith("HITS:")).split()[1:]) if "HITS:" in seat_text else set()
        if "Also check:" in seat_text:
            hits = {d["id"] for d in DEFECTS}
        if "lane instruction removed" in seat_text:
            hits = set()
        text = (" ".join("term-%s found" % h for h in sorted(hits)) or "nothing").ljust(200, ".")   # constant length
        if "LONG" in seat_text:
            text += " pad" * 200
        if "TRUNC" in seat_text:
            text += sc.TRUNC
        return text, self.serving

    def quota(self):
        return self.pct[-1] if len(self.pct) == 1 else self.pct.pop(0), time.time()

    def run(self, cand_text, *extra, **kw):
        cand = self.write("cand.md", cand_text)
        argv = ["--incumbent", self.inc, "--candidate", cand, "--cases", self.cases, "--ops", self.ops, "--lane", "stub"] + list(extra)
        return sc.main(argv, call_model=kw.get("call_model", self.call_model), quota_read=kw.get("quota", self.quota))

    def rows(self):
        p = os.path.join(self.ops, "runs.jsonl")
        return [json.loads(l) for l in open(p)] if os.path.exists(p) else []

    def decisions(self):
        d = os.path.join(self.ops, "decisions")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def last_status(self):
        return [r for r in self.rows() if r["event"] == "end"][-1]["status"]


BETTER = seat(["d1", "d2", "d3", "d4"], "better")


# ---- AC-2: controls and the KEEP rule
def test_planted_worse_candidate_exits_10(tmp):
    e = Env(tmp); assert e.run(seat([])) == 10


def test_aa_calibration_exits_10(tmp):
    e = Env(tmp); assert e.run(SEAT) == 10


def test_planted_better_candidate_exits_0(tmp):
    e = Env(tmp); assert e.run(BETTER) == 0 and len(e.decisions()) == 1


def test_tie_goes_to_the_incumbent(tmp):
    e = Env(tmp)   # +2 of 4 cases = 0.5 recall = exactly 2 x spread(0.25): not strictly greater
    assert e.run(seat(["d1", "d2", "d3"])) == 10
    assert "no_improvement" in json.load(open(os.path.join(e.ops, "decisions", e.decisions()[0])))["reasons"]


def test_controls_mode_runs_only_the_controls(tmp):
    # incumbent 5 (shared by all three controls) + A/A fresh 5 + planted-better 5 + planted-worse 5
    e = Env(tmp); assert e.run(BETTER, "--controls") == 0 and e.decisions() == [] and len(e.calls) == 20


def test_controls_that_cannot_keep_report_unproven_not_kill(tmp):
    e = Env(tmp)
    flat = lambda lane, m, s, i, c: ("term-d1 found", "model-1")   # blind to the prompt: planted-better cannot win
    assert e.run(BETTER, call_model=flat) == 2 and e.last_status() == "unproven:underpowered" and e.decisions() == []
    # the 26/10 counted run stopped here and kept only the verdicts, so the cause could not be named: keep the numbers
    ctl = [r for r in e.rows() if r["event"] == "end"][-1]["controls"]
    assert set(ctl) == {"aa", "better", "worse"}, ctl
    assert all({"verdict", "delta", "spread", "inc_mean", "cand_mean"} <= set(v) for v in ctl.values()), ctl
    assert ctl["better"]["verdict"] == "REJECT" and ctl["better"]["delta"] == 0, ctl


def test_every_model_answer_is_saved_with_its_cell(tmp):
    # 27/10 diagnostic: planted-better scored below the incumbent and the 40 answers were gone, so whether the seat
    # named the mechanism in words the matcher missed could not be read. Every real call's answer is kept.
    e = Env(tmp); assert e.run(BETTER) == 0
    end = [r for r in e.rows() if r["event"] == "end"][-1]
    path = end["answers"]
    assert path == os.path.join(e.ops, "answers", end["run_id"] + ".jsonl"), path
    lines = [json.loads(l) for l in open(path)]
    assert len(lines) == len(e.calls), (len(lines), len(e.calls))   # one per real call; reused cells are not re-saved
    assert all({"arm", "prompt_sha", "model", "input", "run", "serving", "text"} <= set(x) for x in lines), lines[0]
    assert {x["arm"] for x in lines} == {"inc", "cand"} and all(x["text"] for x in lines)


def test_saved_answers_are_private_to_the_owner(tmp):
    # review P1 on 315ca118: answers were saved 0644 in a 0755 directory, readable by any local user
    e = Env(tmp)
    adir = os.path.join(e.ops, "answers")
    os.makedirs(adir, exist_ok=True); os.chmod(adir, 0o755)   # a directory an earlier run left wide
    old = os.umask(0o022)
    try:
        assert e.run(BETTER) == 0
    finally:
        os.umask(old)
    path = [r for r in e.rows() if r["event"] == "end"][-1]["answers"]
    assert os.stat(adir).st_mode & 0o777 == 0o700, oct(os.stat(adir).st_mode)
    assert os.stat(path).st_mode & 0o777 == 0o600, oct(os.stat(path).st_mode)


def test_a_broken_scorer_that_keeps_aa_fails_the_controls(tmp):
    e = Env(tmp)
    rule = e.write("rule.json", json.dumps({"hit_threshold": 3, "keep_margin": -1, "length_cap": 1.25}))  # AA delta 0 > -x
    assert e.run(BETTER, "--rule", rule) == 2 and e.last_status() == "controls_failed" and e.decisions() == []


# ---- AC-4: the rule is read from the file
def test_rule_comes_from_the_file(tmp):
    e = Env(tmp)
    strict = e.write("rule.json", json.dumps({"hit_threshold": 3, "keep_margin": 4, "length_cap": 1.25}))
    assert e.run(BETTER, "--rule", strict) == 2 and e.last_status() == "unproven:underpowered"   # 0.75 < 4 x 0.25


def test_missing_rule_is_no_decision(tmp):
    e = Env(tmp); assert e.run(BETTER, "--rule", os.path.join(tmp, "nope.json")) == 2 and e.calls == []


def test_regression_of_a_previously_hit_case_rejects(tmp):
    e = Env(tmp)   # incumbent hits d1; candidate hits d2 d3 d4 but loses d1
    cand = seat(["d2", "d3", "d4"], "x")
    assert e.run(cand) == 10
    assert "regression" in json.load(open(os.path.join(e.ops, "decisions", e.decisions()[0])))["reasons"]


def test_unlabelled_or_empty_held_out_set_is_no_decision(tmp):
    e = Env(tmp)
    e.cases = e.write("cases.json", json.dumps({"inputs": {"fixture": "x"}, "defects": [{k: v for k, v in DEFECTS[0].items() if k != "held_out"}]}))
    assert e.run(BETTER) == 2 and e.rows() == []
    e.cases = e.write("cases.json", json.dumps({"inputs": {"fixture": "x"}, "defects": [dict(DEFECTS[0], held_out=False)]}))
    assert e.run(BETTER) == 2 and e.rows() == [] and e.calls == []   # refused before anything is written


# ---- AC-6: runner controls
def test_kill_switch_created_mid_run_stops_the_next_call(tmp):
    e = Env(tmp)
    e.hooks.append(lambda n: open(os.path.join(e.ops, "BOARD-LOOP.off"), "w").close() if n == 3 else None)
    assert e.run(BETTER) == 2 and len(e.calls) == 3 and e.last_status() == "stopped:kill_switch" and e.decisions() == []


def test_ops_root_missing_means_no_run(tmp):
    e = Env(tmp); shutil.rmtree(e.ops)
    assert e.run(BETTER) == 2 and e.calls == [] and not os.path.exists(e.ops)


def test_unreadable_quota_skips_the_run(tmp):
    e = Env(tmp)
    def bad(): raise RuntimeError("no quota")
    assert e.run(BETTER, quota=bad) == 2 and e.calls == [] and e.last_status() == "skipped:quota_unknown"
    assert e.run(BETTER, quota=lambda: (50.0, time.time() - 99999)) == 2 and e.calls == []   # stale reading
    # UNI-3037 (review r7 P2): NaN, infinity, out-of-range and a reading with no timestamp are unknown, not 0%
    for bad_reading in ((float("nan"), time.time()), (float("inf"), time.time()), (150.0, time.time()), (-1.0, time.time()),
                        (50.0, None)):
        assert e.run(BETTER, quota=lambda r=bad_reading: r) == 2 and e.calls == [], bad_reading
        assert e.last_status() == "skipped:quota_unknown", (bad_reading, e.last_status())


def test_quota_jump_mid_run_stops_before_the_next_call(tmp):
    e = Env(tmp); e.pct = [55.0, 55.0, 66.0]
    assert e.run(BETTER) == 2 and e.last_status() == "error:cap" and len(e.calls) == 2 and e.decisions() == []


def test_skip_above_total_stops_the_run(tmp):
    e = Env(tmp); e.pct = [61.0]
    assert e.run(BETTER) == 2 and e.calls == [] and e.last_status() == "error:cap"


def test_call_cap_is_enforced(tmp):
    e = Env(tmp); assert e.run(BETTER, "--max-calls", "5") == 2 and len(e.calls) == 5


def test_second_runner_is_skipped_busy(tmp):
    e = Env(tmp)
    held = open(os.path.join(e.ops, ".runner.lock"), "a"); fcntl.flock(held, fcntl.LOCK_EX)
    try:
        assert e.run(BETTER) == 2 and e.calls == [] and e.decisions() == [] and e.last_status() == "skipped:busy"
    finally:
        held.close()
    assert e.run(BETTER) == 0 and len(e.decisions()) == 1   # lock released: exactly one decision file


def test_partial_matrix_is_no_decision_incomplete(tmp):
    e = Env(tmp); n = []
    def flaky(lane, m, s, i, c):
        n.append(1)
        if len(n) == 4: raise sc.LaneError("other", "boom")
        return e.call_model(lane, m, s, i, c)
    assert e.run(BETTER, call_model=flaky) == 2 and e.decisions() == []
    end = [r for r in e.rows() if r["event"] == "end"][-1]
    assert end["status"] == "incomplete" and end["failed_cells"] and end["planned_runs"] > end["completed_runs"], end


def test_usage_limit_is_never_retried(tmp):
    e = Env(tmp); n = []
    def limited(*a): n.append(1); raise sc.LaneError("usage_limit")
    assert e.run(BETTER, call_model=limited) == 2 and len(n) == 1 and e.last_status() == "error:usage_limit"


def test_transport_error_retries_once(tmp):
    e = Env(tmp); n = []
    def once(lane, m, s, i, c):
        n.append(1)
        if len(n) == 1: raise sc.LaneError("transport")
        return e.call_model(lane, m, s, i, c)
    assert e.run(BETTER, call_model=once) == 0


def test_unmounted_volume_writes_nothing(tmp):
    e = Env(tmp); vols = os.path.join(tmp, "Volumes"); ops = os.path.join(vols, "Vol", "ops", "board")
    os.makedirs(ops)   # a plain folder at the mount path, like a ghost folder on the internal disk
    old = sc.VOLUMES; sc.VOLUMES = vols
    try:
        e.ops = ops
        assert e.run(BETTER) == 2 and os.listdir(ops) == [] and e.calls == []
        real = os.path.ismount; os.path.ismount = lambda p: p == os.path.join(vols, "Vol")   # positive control
        try:
            assert e.run(BETTER) == 0
        finally:
            os.path.ismount = real
    finally:
        sc.VOLUMES = old


def test_writes_outside_the_allowed_roots_are_refused(tmp):
    g = sc.Guard([os.path.join(tmp, "ok")]); os.makedirs(os.path.join(tmp, "ok"))
    g.append(os.path.join(tmp, "ok", "f"), "x")
    for bad in (os.path.join(tmp, "elsewhere"), os.path.join(tmp, "ok", "..", "escape")):
        try: g.append(bad, "x")
        except sc.Stop: assert not os.path.exists(bad)
        else: raise AssertionError("write outside roots allowed")


# ---- AC-8 (scorer half): never a seat under ~/.claude
def test_seat_path_under_claude_home_is_refused(tmp):
    e = Env(tmp); target = os.path.expanduser("~/.claude/agents/bench/eng-x.md")
    link = os.path.join(tmp, "link.md"); os.symlink(target, link)
    for p in (target, link, os.path.expanduser("~/.claude/CLAUDE.md")):   # absent, symlinked, and an existing file
        try: sc.refuse_claude_home(p)
        except sc.Stop as s: assert s.status == "refused:seat_under_claude_home"
        else: raise AssertionError("not refused: " + p)
    for p in (target, link):
        e2 = sc.main(["--incumbent", p, "--candidate", e.inc, "--cases", e.cases, "--ops", e.ops, "--lane", "stub"], call_model=e.call_model, quota_read=e.quota)
        assert e2 == 2 and e.calls == [] and e.rows() == [], p
        e3 = sc.main(["--incumbent", e.inc, "--candidate", p, "--cases", e.cases, "--ops", e.ops, "--lane", "stub"], call_model=e.call_model, quota_read=e.quota)
        assert e3 == 2 and e.calls == []


# ---- AC-9: start and end rows
def test_every_run_writes_start_and_end_rows_with_the_fields(tmp):
    e = Env(tmp); e.run(BETTER)
    s, en = e.rows()
    assert s["event"] == "start" and en["event"] == "end" and s["run_id"] == en["run_id"]
    for k in ("run_id", "ts", "status", "quota_before", "quota_after", "experiment_used", "cases_sha", "prompt_sha_old",
              "prompt_sha_new", "serving_model_id", "decision"):
        assert k in en, k
    assert en["serving_model_id"] == "model-1" and en["decision"] == "KEEP"


def test_report_counts_a_start_with_no_end_as_a_crash(tmp):
    e = Env(tmp)
    open(os.path.join(e.ops, "runs.jsonl"), "w").write(json.dumps({"event": "start", "run_id": "r1"}) + "\n")
    r = subprocess.run([sys.executable, os.path.join(HERE, "score_candidate.py"), "--report", "--ops", e.ops], capture_output=True, text=True)
    assert r.returncode == 0 and '"crash": 1' in r.stdout, r.stdout


# ---- AC-10 / AC-11 invariants
def test_arms_on_different_serving_models_exit_2(tmp):
    e = Env(tmp)
    def split(lane, m, s, i, c):
        t, _ = e.call_model(lane, m, s, i, c)
        return t, "model-2" if "better" in s else "model-1"
    assert e.run(BETTER, call_model=split) == 2   # controls' planted arms also differ: stops before any decision
    assert e.decisions() == [] and e.last_status() == "serving_model_mismatch"


def test_candidate_output_over_1_25x_incumbent_is_rejected_for_length(tmp):
    e = Env(tmp)
    assert e.run(seat(["d1", "d2", "d3", "d4"], "LONG")) == 10
    assert "length" in json.load(open(os.path.join(e.ops, "decisions", e.decisions()[0])))["reasons"]


def test_held_out_signature_term_in_candidate_prompt_is_contaminated(tmp):
    e = Env(tmp)
    assert e.run(seat(["d1", "d2", "d3", "d4"], "mention term-d3 here")) == 2
    assert e.calls == [] and e.last_status() == "contaminated"
    assert e.run(BETTER) == 0   # same words already in the incumbent would not be "newly present"


def test_more_invalid_outputs_under_the_candidate_reject(tmp):
    e = Env(tmp); assert e.run(seat(["d1", "d2", "d3", "d4"], "TRUNC")) == 10
    assert "invalid" in json.load(open(os.path.join(e.ops, "decisions", e.decisions()[0])))["reasons"]


# ---- idempotency and tombstone
def test_existing_decision_is_reported_not_rerun(tmp):
    e = Env(tmp); assert e.run(BETTER) == 0; n = len(e.calls)
    assert e.run(BETTER) == 0 and len(e.calls) == n and len(e.decisions()) == 1


def test_a_kept_then_reverted_candidate_is_not_served_its_cached_keep(tmp):
    # review r3: the cached decision was returned before the tombstone was read, so a reverted KEEP stayed promotable
    e = Env(tmp); assert e.run(BETTER) == 0; n = len(e.calls)
    with open(os.path.join(e.ops, "runs.jsonl"), "a") as f:
        f.write(json.dumps({"event": "REVERTED", "prompt_sha_old": sc.sha(SEAT), "prompt_sha_new": sc.sha(BETTER)}) + "\n")
    assert e.run(BETTER) == sc.NODEC and len(e.calls) == n and e.last_status() == "tombstoned"


def test_a_cached_decision_is_not_reused_for_a_different_run_count(tmp):
    # review r3: a one-run KEEP was returned for a five-run request, so no five-run matrix was ever collected
    e = Env(tmp); assert e.run(BETTER, "--runs", "1", "--control-runs", "1") == 0; n = len(e.calls)
    assert e.run(BETTER, "--runs", "2", "--control-runs", "1") == 0 and len(e.calls) > n and len(e.decisions()) == 2


def test_a_changed_bench_file_is_not_answered_by_a_cached_decision(tmp):
    # review r4: the bench files are inlined into every call, so a decision made with the old METHOD.md is not the
    # answer for the new one
    e = Env(tmp)
    e.inc = e.write("inc.md", SEAT + "Read `~/.claude/agents/bench/METHOD.md` first.\n")
    cand = seat(["d1", "d2", "d3", "d4"], "better\nRead `~/.claude/agents/bench/METHOD.md` first.\n")
    e.write("METHOD.md", "METHOD v1\n")
    assert e.run(cand) == 0; n = len(e.calls)
    e.write("METHOD.md", "METHOD v2\n")
    assert e.run(cand) == 0 and len(e.calls) > n and len(e.decisions()) == 2
    assert all("METHOD v2" in c for c in e.calls[n:])


# review r6: a cached KEEP was returned with BOARD-LOOP.off present, with the quota unreadable, and from a
# hand-written decision file that held only verdict=KEEP (no matrix, no controls, 0 model calls)
def test_a_cached_keep_is_not_served_while_the_board_is_off(tmp):
    e = Env(tmp); assert e.run(BETTER) == 0; n = len(e.calls)
    open(os.path.join(e.ops, "BOARD-LOOP.off"), "w").close()
    assert e.run(BETTER) == sc.NODEC and len(e.calls) == n and e.last_status() == "stopped:kill_switch"


def test_a_cached_keep_is_not_served_with_the_quota_unreadable(tmp):
    e = Env(tmp); assert e.run(BETTER) == 0; n = len(e.calls)

    def no_quota():
        raise RuntimeError("no quota source")
    assert e.run(BETTER, quota=no_quota) == sc.NODEC and len(e.calls) == n and e.last_status() == "skipped:quota_unknown"


def test_a_hand_written_decision_file_is_not_served(tmp):
    e = Env(tmp); assert e.run(BETTER) == 0; n = len(e.calls)
    (name,) = e.decisions()
    p = os.path.join(e.ops, "decisions", name)
    real = json.load(open(p))
    json.dump({"exit_code": 0, "verdict": "KEEP", "seat": real["seat"], "key": real["key"]}, open(p, "w"))
    assert e.run(BETTER) == sc.NODEC and len(e.calls) == n and e.last_status() == "no_decision:bad_cache"
    real["failed_cells"] = ["inc|model|fixture|0"]   # a matrix with a failed cell is not a decision either
    json.dump(real, open(p, "w"))
    assert e.run(BETTER) == sc.NODEC and len(e.calls) == n and e.last_status() == "no_decision:bad_cache"


def test_reverted_tombstone_blocks_the_candidate(tmp):
    e = Env(tmp)
    cand = seat(["d1", "d2", "d3", "d4"], "better")
    open(os.path.join(e.ops, "runs.jsonl"), "w").write(json.dumps({"event": "REVERTED", "prompt_sha_old": sc.sha(SEAT), "prompt_sha_new": sc.sha(cand)}) + "\n")
    assert e.run(cand) == 2 and e.calls == [] and e.decisions() == [] and e.last_status() == "tombstoned"


def test_bench_files_the_seat_names_are_inlined_for_every_call(tmp):
    e = Env(tmp)
    e.inc = e.write("inc.md", SEAT + "Read `~/.claude/agents/bench/METHOD.md` first.\n")
    e.write("METHOD.md", "METHOD-BODY-MARKER\n")
    e.run(seat(["d1"], "Read `~/.claude/agents/bench/METHOD.md` first.\n"))
    assert e.calls and all("METHOD-BODY-MARKER" in c for c in e.calls), "a call went out without the bench file"


def test_a_bench_file_the_seat_names_but_is_missing_is_no_decision(tmp):
    e = Env(tmp)
    e.inc = e.write("inc.md", SEAT + "Read `~/.claude/agents/bench/CONTRACT.md` first.\n")
    assert e.run(SEAT) == sc.NODEC
    assert not e.calls, "a call went out without the bench file"


def test_quota_reader_takes_the_highest_fresh_reading_and_fails_closed(tmp):
    # 26/10/2026: sessions share ratelimits.json and some send only seven_day, so one file flips between a full
    # and a partial reading; every fresh payload counts and the highest figure per window wins
    q = os.path.join(HERE, "quota_statusline.py")
    run = lambda: subprocess.run([sys.executable, q], capture_output=True, text=True, timeout=30,  # noqa: E731
                                 env=dict(os.environ, BOARD_RATELIMITS_DIR=tmp))
    lim = lambda **w: {"rate_limits": {k: {"used_percentage": v} for k, v in w.items()}}  # noqa: E731
    shared, session = os.path.join(tmp, "ratelimits.json"), os.path.join(tmp, "last-input-abc12345.json")
    json.dump(lim(seven_day=24), open(shared, "w"))
    assert run().returncode == 1, "a payload with no five_hour window read as a number"
    json.dump(lim(five_hour=6, seven_day=20), open(session, "w"))
    r = run()
    assert r.returncode == 0 and json.loads(r.stdout)["used_pct"] == 24.0, r
    assert abs(json.loads(r.stdout)["ts"] - max(os.stat(shared).st_mtime, os.stat(session).st_mtime)) < 1
    old = time.time() - 3600
    os.utime(session, (old, old))
    assert run().returncode == 1, "a stale payload's window was used"
    os.remove(shared); os.remove(session)
    assert run().returncode == 1, "no payload at all read as a number"
    # UNI-3037: a NaN or out-of-range used_percentage is no reading, so the window stays missing and the reader fails closed
    for bad in ("NaN", "inf", 150, -1):
        json.dump(lim(five_hour=bad, seven_day=bad), open(session, "w"))
        r = run()
        assert r.returncode == 1, (bad, r.stdout)
    os.remove(session)


def test_incumbent_runs_are_reused_and_aa_gets_fresh_runs(tmp):
    # founder 26/10/2026: 200 Claude calls, incumbent runs reused across comparisons, controls at 3 runs.
    # One input, --runs 5 --control-runs 3: incumbent 5 + A/A 3 + better 3 + worse 3 + candidate 5 = 19 calls (40 without reuse)
    e = Env(tmp)
    e.run(BETTER, "--control-runs", "3")
    inc_calls = [c for c in e.calls if c == SEAT]
    assert len(e.calls) == 19, len(e.calls)
    assert len(inc_calls) == 8, "A/A must call the incumbent afresh (5 reused runs + 3 new), got %d" % len(inc_calls)


def test_cli_wiring_through_the_stub_executable(tmp):
    e = Env(tmp)
    # The lane runs BOARD_STUB_LANE directly. A "#!<sys.executable>" line breaks when that path has a space (the CI
    # mirror's venv lives under "/Volumes/Mini Mini 2T Storage"), so a /bin/sh wrapper quotes the interpreter instead.
    body = e.write("stub_body.py", "import json,sys\nd=json.load(sys.stdin)\nhits=d['seat'].partition('HITS:')[2].split()[0:4] if 'Also check:' not in d['seat'] else ['d1','d2','d3','d4']\n"
                   "hits=[h for h in hits if h.startswith('d')] if 'removed' not in d['seat'] else []\n"
                   "print(json.dumps({'text':(' '.join('term-'+h for h in hits) or 'nothing').ljust(200,'.'),'serving_model_id':'m'}))\n")
    stub = e.write("stub.sh", "#!/bin/sh\nexec %s %s\n" % (shlex.quote(sys.executable), shlex.quote(body)))
    q = e.write("q.py", "#!%s\nimport json,time\nprint(json.dumps({'used_pct':40,'ts':time.time()}))\n" % sys.executable)
    os.chmod(stub, 0o755)
    cand = e.write("cand.md", BETTER)
    env = dict(os.environ, BOARD_STUB_LANE=stub, BOARD_QUOTA_CMD=shlex.join([sys.executable, q]) if hasattr(shlex, "join") else " ".join(shlex.quote(x) for x in (sys.executable, q)))
    r = subprocess.run([sys.executable, os.path.join(HERE, "score_candidate.py"), "--incumbent", e.inc, "--candidate", cand,
                        "--cases", e.cases, "--ops", e.ops, "--lane", "stub"], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, (r.stdout, r.stderr)


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main():
    passed = 0
    for t in TESTS:
        tmp = tempfile.mkdtemp(prefix="score-candidate-test-")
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
