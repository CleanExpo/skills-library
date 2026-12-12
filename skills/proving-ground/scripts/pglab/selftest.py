"""Self-test: prove the engine works on the bundled sample, and that its checks can fail.

Every check is a plain function that raises AssertionError with the reason. Half of them are
negative controls: a broken world must be refused, a pass on the wrong commit must not count,
a mixed-run evidence file must be rejected, an unstable Jev answer must not become policy. A
check that cannot fail proves nothing, so each control plants the fault and expects the refusal.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile

from . import calibrate as cal
from . import gates, jevplan, pack, proof, shapes, sim
from . import world as wm

COMMIT = "sample-commit-1"


class Ctx:
    def __init__(self, sample, console, tmp=None):
        self.sample, self.console = sample, console
        self.raw, digest = wm.load(os.path.join(sample, "world.json"))
        self.world = wm.World(self.raw, digest)
        self.tmp = tmp or tempfile.mkdtemp(prefix="pglab-selftest-")

    def fixture_dir(self):
        """A copy of the sample run with a stand-in file for each screenshot it names.

        The library keeps the run's results and not its images, so the stand-ins let the
        frame handling be checked without them.
        """
        d = tempfile.mkdtemp(prefix="run-", dir=self.tmp)
        with open(os.path.join(self.sample, "walkthrough", "results.jsonl"), "rb") as f:
            blob = f.read()
        shapes.save_bytes(os.path.join(d, "results.jsonl"), blob)
        os.makedirs(os.path.join(d, "shots"))
        for line in blob.decode("utf-8").splitlines():
            shot = json.loads(line).get("screenshot") if line.strip() else None
            if shot:
                shapes.save_bytes(os.path.join(d, shot), b"\xff\xd8\xff\xd9")   # the shortest valid JPEG
        return d

    def fixture_ledger(self):
        led = proof.new_ledger(self.world.product)
        run = proof.ingest_walkthrough(led, self.world, self.fixture_dir(), COMMIT, "sample-local")
        return led, run


def _broken(ctx, edit):
    raw = copy.deepcopy(ctx.raw)
    edit(raw)
    return wm.validate(raw)[0]


def world_is_usable(ctx):
    assert not ctx.world.warnings, ctx.world.warnings
    assert len(ctx.world.proof_cells()) == 18, len(ctx.world.proof_cells())


def trap_state_is_refused(ctx):
    def edit(raw):
        raw["states"]["T4"]["options"] = {"again": {"label": "Tries again", "to": "T4"}}
    errors = _broken(ctx, edit)
    assert any("no path from here reaches any end" in e for e in errors), errors


def fault_chosen_by_a_person_is_refused(ctx):
    def edit(raw):
        raw["states"]["T2"]["options"]["incomplete"]["kind"] = "fault"
    errors = _broken(ctx, edit)
    assert any("a fault is something the world does" in e for e in errors), errors


def unknown_target_is_refused(ctx):
    def edit(raw):
        raw["states"]["S1"]["options"]["start_trial"]["to"] = "S9"
    assert any('"S9" is not a state' in e for e in _broken(ctx, edit))


def same_seed_same_crowd(ctx):
    a = sim.simulate(ctx.world, {}, None, journeys=3000, seed=11, exemplars=0)
    b = sim.simulate(ctx.world, {}, None, journeys=3000, seed=11, exemplars=0)
    c = sim.simulate(ctx.world, {}, None, journeys=3000, seed=12, exemplars=0)
    assert a == b, "two runs with one seed differ"
    assert a["scenarios"] != c["scenarios"], "a different seed gave the identical crowd"


def replay_matches_the_fast_loop(ctx):
    led, _ = ctx.fixture_ledger()
    table = proof.statuses(led, COMMIT)
    n = 600
    fast = sim.simulate(ctx.world, table, None, journeys=n, seed=5, exemplars=0)
    ends = {sc: {"goal": 0, "lost": 0, "blocked": 0, "timeout": 0} for sc in sim.SCENARIOS}
    stops = {}
    for j in range(n):
        one = sim.replay(ctx.world, table, None, 5, j)
        for sc in sim.SCENARIOS:
            ends[sc][one["scenarios"][sc]["end"]] += 1
        first = one["scenarios"]["pessimistic"]["first_failed"]
        if first and one["scenarios"]["ideal"]["end"] == "goal":
            stops[first] = stops.get(first, 0) + 1
    for sc in sim.SCENARIOS:
        got = {k: fast["scenarios"][sc][k] for k in ends[sc]}
        assert got == ends[sc], f"{sc}: fast loop {got}, replay {ends[sc]}"
    for cell, v in fast["cells"].items():
        assert v["stops_pessimistic"] == stops.get(cell, 0), f"{cell}: {v['stops_pessimistic']} vs {stops.get(cell, 0)}"


def pass_on_another_commit_is_only_stale(ctx):
    led = proof.new_ledger("x")
    proof.add(led, "A/ok", "pass", "run", "2026-12-01T00:00:00Z", "r1", run="r1", commit="aaa", env="e", source="t1")
    assert proof.status_of(proof.statuses(led, "aaa"), "A/ok") == "proven"
    assert proof.status_of(proof.statuses(led, "bbb"), "A/ok") == "stale"


def failure_stands_until_disproven(ctx):
    led = proof.new_ledger("x")
    proof.add(led, "A/ok", "fail", "run", "2026-12-01T00:00:00Z", "r1", run="r1", commit="aaa", env="e", source="t2")
    assert proof.status_of(proof.statuses(led, "bbb"), "A/ok") == "defect", "an old failure was forgotten"
    proof.add(led, "A/ok", "unmeasured", "run", "2026-12-02T00:00:00Z", "r2", run="r2", commit="bbb", env="e", source="t3")
    assert proof.status_of(proof.statuses(led, "bbb"), "A/ok") == "defect", "an unmeasured run cleared a failure"
    proof.add(led, "A/ok", "pass", "run", "2026-12-03T00:00:00Z", "r3", run="r3", commit="bbb", env="e", source="t4")
    assert proof.status_of(proof.statuses(led, "bbb"), "A/ok") == "proven"
    proof.add(led, "A/ok", "fail", "run", "2026-12-04T00:00:00Z", "r4", run="r4", commit="bbb", env="e", source="t5")
    proof.add(led, "A/ok", "pass", "run", "2026-12-05T00:00:00Z", "r5", run="r5", commit="bbb", env="e", source="t6")
    assert proof.status_of(proof.statuses(led, "bbb"), "A/ok") == "flaky"


def document_never_proves(ctx):
    led = proof.new_ledger("x")
    proof.ingest_records(led, [{"cell": "A/ok", "result": "pass", "at": "2026-11-29", "ref": "a document"}])
    assert proof.status_of(proof.statuses(led), "A/ok") == "stale"
    try:
        proof.add(led, "A/ok", "pass", "run", "2026-12-01", "r", run="r", commit="", env="e", source="t7")
    except proof.LedgerError:
        return
    raise AssertionError("a run with no commit was accepted")


def fixture_is_read_as_recorded(ctx):
    led, run = ctx.fixture_ledger()
    assert not run["unmapped"] and not run["problems"], (run["unmapped"], run["problems"])
    table = proof.statuses(led, COMMIT)
    got = {}
    for cell in ctx.world.proof_cells():
        st = proof.status_of(table, cell)
        got[st] = got.get(st, 0) + 1
    assert got == {"proven": 8, "defect": 1, "gap": 1, "unmeasured": 1, "untested": 7}, got
    assert proof.status_of(table, "S2/double_submit") == "defect"
    assert proof.status_of(table, "T3n/holds") == "proven", "an evidence key did not reach its cell"
    assert all(st["frame"] for st in run["steps"]), "a screenshot inside the run folder was dropped"


def mixed_runs_are_rejected(ctx):
    d = os.path.join(ctx.tmp, "mixed")
    os.makedirs(d)
    with open(os.path.join(ctx.sample, "walkthrough", "results.jsonl"), encoding="utf-8") as f:
        lines = f.read().splitlines()
    lines[3] = lines[3].replace("run-sample-0001", "run-other-0002")
    shapes.save_text(os.path.join(d, "results.jsonl"), "\n".join(lines) + "\n")
    try:
        proof.ingest_walkthrough(proof.new_ledger(ctx.world.product), ctx.world, d, COMMIT, "e")
    except proof.LedgerError as e:
        assert "one file proves one run" in str(e)
        return
    raise AssertionError("a results file that mixes two runs was accepted")


def failure_without_network_is_unmeasured(ctx):
    d = os.path.join(ctx.tmp, "bare")
    os.makedirs(d)
    rec = {"step": "T4", "runId": "r9", "title": "Submit", "outcome": "FAIL", "note": "no session",
           "screenshot": "../../etc/hosts", "observed": 0, "at": "2026-12-01T00:00:00Z"}
    shapes.save_text(os.path.join(d, "results.jsonl"), json.dumps(rec) + "\n")
    led = proof.new_ledger(ctx.world.product)
    run = proof.ingest_walkthrough(led, ctx.world, d, COMMIT, "e")
    assert run["steps"][0]["result"] == "unmeasured", "a failure that reached no network counted as measured"
    assert run["steps"][0]["frame"] == "", "a screenshot path outside the run folder was used"
    assert proof.status_of(proof.statuses(led, COMMIT), "T4/ok") == "unmeasured"


def evidence_moves_the_band(ctx):
    empty = sim.simulate(ctx.world, {}, None, journeys=4000, seed=3, exemplars=0)
    assert empty["band"]["low"] == 0.0 and empty["vouched"]["share"] == 0.0, "an empty ledger vouched for something"
    led = proof.new_ledger(ctx.world.product)
    for cell in ctx.world.proof_cells():
        proof.add(led, cell, "pass", "run", "2026-12-01T00:00:00Z", "r1", run="r1", commit=COMMIT, env="e", source="t8")
    full = sim.simulate(ctx.world, proof.statuses(led, COMMIT), None, journeys=4000, seed=3, exemplars=0)
    assert full["band"]["width"] == 0.0 and full["vouched"]["share"] == 1.0, full["band"]
    assert full["band"]["low"] == empty["band"]["ceiling"], "proving every cell did not reach the ceiling"


def known_defect_costs_customers(ctx):
    led, _ = ctx.fixture_ledger()
    r = sim.simulate(ctx.world, proof.statuses(led, COMMIT), None, journeys=20000, seed=3, exemplars=4)
    assert r["band"]["high"] < r["band"]["ceiling"], "a known defect cost nobody"
    assert r["defect_queue"][0]["cell"] == "S2/double_submit", r["defect_queue"][0]["cell"]
    assert r["proof_queue"][0]["rank"] == "exposed", "rank 1 cells are not first in the queue"
    assert r["scenarios"]["pessimistic"]["goal"] <= r["scenarios"]["expected"]["goal"] <= r["scenarios"]["optimistic"]["goal"]
    assert r["exemplars"] and r["exemplars"][0]["scenarios"]["ideal"]["steps"]


def unknown_is_never_a_pass(ctx):
    led, _ = ctx.fixture_ledger()
    table = proof.statuses(led, COMMIT)
    r = sim.simulate(ctx.world, table, None, journeys=2000, seed=3, exemplars=0)
    bar = gates.evaluate(ctx.world, table, r, None)
    by = {g["id"]: g["result"] for g in bar["gates"]}
    assert by["map-matches-product"] == "UNKNOWN" and not bar["met"], by
    assert by["no-known-blockers"] == "FAIL" and by["behaviour-evidence"] == "FAIL", by
    d = gates.drift(ctx.world, ["/", "/pricing", "/signup", "/field/[id]/photos", "/admin/billing"])
    assert d["unmapped"] == ["/admin/billing"], d
    assert gates.evaluate(ctx.world, table, r, d)["gates"][7]["result"] == "FAIL"


def _answers(plan_doc, respond):
    """Fake scout output: respond(card, order) -> probabilities for that rotation."""
    results = []
    for st in plan_doc["states"]:
        for card in st["cards"]:
            results.append({"path": card["path"], "model": "selftest", "answers": {
                tid: {"type": "choice", "probabilities": respond(card, order)}
                for tid, order in zip(st["templates"], st["orders"])}})
    return [{"results": results, "actual_usd": 0.0}]


def jev_rotation_removes_first_option_lean(ctx):
    out = os.path.join(ctx.tmp, "jev")
    plan_doc = jevplan.plan(ctx.world, out, "proving-ground/jev")
    assert not plan_doc["problems"], plan_doc["problems"]
    assert plan_doc["totals"]["cards"] == 12, plan_doc["totals"]
    with open(os.path.join(out, "manifest-proposal.json"), encoding="utf-8") as f:
        proposal = json.load(f)
    assert all("content" in q["question"] and q["state"] == ["content"] for q in proposal["questions"].values())

    def truth(card):
        state = card["key"].split("|")[1]
        ids = [o for o in ctx.raw["states"][state]["options"]]
        return {i: (0.7 if n == 0 else 0.3 / (len(ids) - 1)) for n, i in enumerate(ids)}

    def leaning(card, order):
        p = dict(truth(card))
        p[order[0]] += 0.15                      # whatever is listed first gets a boost
        total = sum(p.values())
        return {k: v / total for k, v in p.items()}

    cells, report = jevplan.ingest(ctx.world, plan_doc, _answers(plan_doc, leaning))
    assert len(report["written"]) == 12 and not report["unstable"], report
    for key, cell in cells.items():
        want = truth({"key": key})
        assert max(cell["p"], key=cell["p"].get) == max(want, key=want.get), key
        assert max(abs(cell["p"][i] - want[i]) for i in want) < 0.15, (key, cell["p"], want)
    plain, _ = jevplan.ingest(ctx.world, plan_doc, _answers(plan_doc, lambda card, order: truth(card)))
    first = next(iter(cells))
    skew = max(cells[first]["p"].values()) - max(plain[first]["p"].values())
    assert abs(skew) < 0.12, "rotation left a lean toward the first option"


def unstable_jev_answer_is_not_policy(ctx):
    plan_doc = jevplan.plan(ctx.world, os.path.join(ctx.tmp, "jev2"), "proving-ground/jev")

    def follows_the_order(card, order):
        return {o: (0.9 if n == 0 else 0.1 / (len(order) - 1)) for n, o in enumerate(order)}

    cells, report = jevplan.ingest(ctx.world, plan_doc, _answers(plan_doc, follows_the_order))
    assert not cells and len(report["unstable"]) == 12, (len(cells), len(report["unstable"]))


def jev_never_replaces_observed(ctx):
    key = "owner|S1|"
    policy = {"schema": sim.POLICY_SCHEMA, "product": "sample-job-desk",
              "cells": {key: {"p": {"start_trial": 0.5, "leave": 0.5}, "source": "observed", "n": 80}}}
    merged, kept = jevplan.merge_policy(policy, "sample-job-desk",
                                        {key: {"p": {"start_trial": 0.9, "leave": 0.1}, "source": "jev"}})
    assert kept == 1 and merged["cells"][key]["source"] == "observed"
    r = sim.simulate(ctx.world, {}, merged, journeys=20000, seed=3, exemplars=0)
    left = r["scenarios"]["ideal"]["end_states"].get("end:left", 0)
    assert r["policy_sources"]["observed"] > 0 and left > 6000, "the observed cell did not steer the crowd"


def calibration_can_tell_good_from_bad(ctx):
    like = [{"persona": "owner", "state": "S1", "option": "start_trial", "n": 70},
            {"persona": "owner", "state": "S1", "option": "leave", "n": 30}]
    unlike = [{"persona": "owner", "state": "S1", "option": "leave", "n": 100}]
    good, writable = cal.calibrate(ctx.world, None, like)
    bad, _ = cal.calibrate(ctx.world, None, unlike)
    assert good["summary"]["skill"] > 0 > bad["summary"]["skill"], (good["summary"], bad["summary"])
    assert writable["owner|S1|"]["source"] == "observed"
    path = os.path.join(ctx.tmp, "named.jsonl")
    shapes.save_text(path, json.dumps({"persona": "owner", "state": "S1", "option": "leave", "email": "a@b.c"}) + "\n")
    try:
        cal.read_observed(path)
    except ValueError as e:
        assert "counts only" in str(e)
        return
    raise AssertionError("an observed file carrying a personal field was accepted")


def console_carries_the_pack(ctx):
    led, run = ctx.fixture_ledger()
    table = proof.statuses(led, COMMIT)
    r = sim.simulate(ctx.world, table, None, journeys=2000, seed=3, exemplars=6)
    pk = pack.build(ctx.world, table, r, gates.evaluate(ctx.world, table, r), [run], label="SAMPLE", commit=COMMIT)
    out = os.path.join(ctx.tmp, "console")
    os.makedirs(out)
    assert pack.place_frames(pk, out) == 11
    page = os.path.join(out, "console.html")
    pack.write_console(pack.read_console(ctx.console), pk, page)
    with open(page, encoding="utf-8") as f:
        html = f.read()
    a = html.index(pack.MARK_OPEN) + len(pack.MARK_OPEN)
    back = json.loads(html[a:html.index(pack.MARK_CLOSE, a)])
    assert back["counts"] == pk["counts"] and back["sim"]["band"] == pk["sim"]["band"]
    assert os.path.isfile(os.path.join(out, back["runs"][0]["steps"][0]["frame"]))
    kinds = {e["type"] for e in pack.events(pk)}
    assert kinds == {"snapshot", "run", "step", "sim", "finding", "gate", "bar"}, kinds


CHECKS = [
    world_is_usable, trap_state_is_refused, fault_chosen_by_a_person_is_refused, unknown_target_is_refused,
    same_seed_same_crowd, replay_matches_the_fast_loop, pass_on_another_commit_is_only_stale,
    failure_stands_until_disproven, document_never_proves, fixture_is_read_as_recorded,
    mixed_runs_are_rejected, failure_without_network_is_unmeasured, evidence_moves_the_band,
    known_defect_costs_customers, unknown_is_never_a_pass, jev_rotation_removes_first_option_lean,
    unstable_jev_answer_is_not_policy, jev_never_replaces_observed, calibration_can_tell_good_from_bad,
    console_carries_the_pack,
]


def run(sample, console):
    # The folder is the standard library's own temporary folder, which it removes itself; this
    # tool deletes nothing.
    with tempfile.TemporaryDirectory(prefix="pglab-selftest-") as tmp:
        return _run(Ctx(sample, console, tmp))


def _run(ctx):
    failed = 0
    for check in CHECKS:
        try:
            check(ctx)
            print(f"ok    {check.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {check.__name__}: {e}")
    print(f"SELFTEST {'PASS' if not failed else 'FAIL'}  {len(CHECKS) - failed} of {len(CHECKS)}")
    return 1 if failed else 0
