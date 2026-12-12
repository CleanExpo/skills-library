"""The crowd: a seeded, replayable Monte Carlo over the Decision Map.

Each simulated person walks the map once. Where they go is drawn from the policy (a prior, a
Jev answer or observed behaviour). Whether the product lets them through is read from the
proof ledger. Because the ledger has unknowns, every person is walked under four scenarios
that share the same random draws, so the only difference between them is the evidence:

  ideal        everything works, including known defects. The design's ceiling.
  optimistic   known defects and gaps fail; every unknown cell works.
  expected     unknown cells work with a stated probability (an assumption, shown as one).
  pessimistic  only proven cells work.

The spread between optimistic and pessimistic is the cost of what has not been proven.
Everything this module returns is SIMULATED. It ranks what to prove next; it proves nothing.
"""
from __future__ import annotations

import math
import random
from bisect import bisect_right

from . import proof, shapes
from . import world as _world

SCHEMA = "proving-ground.sim/1"
POLICY_SCHEMA = "proving-ground.policy/1"
SCENARIOS = ("ideal", "optimistic", "expected", "pessimistic")
# A cell's status as a small number, 0 for a cell that needs no proof. The order is proof.STATUSES,
# which owns the words; the assert below keeps the names and the numbers in step.
NONE, PROVEN, FLAKY, STALE, UNMEASURED, UNTESTED, GAP, DEFECT = range(8)
NAME = ["none", *proof.STATUSES]
CODE = {name: code for code, name in enumerate(NAME) if code}
assert [NAME[c] for c in (PROVEN, FLAKY, STALE, UNMEASURED, UNTESTED, GAP, DEFECT)] == list(proof.STATUSES)
# Chance that a cell works in the expected scenario. These are assumptions, not measurements.
P_WORKS = {"flaky": 0.5, "stale": 0.9, "unmeasured": 0.6, "untested": 0.6}
assert tuple(P_WORKS) == proof.UNKNOWN
ENDS = ("goal", "lost", "blocked", "timeout")
SOURCES = ("prior", "jev", "observed")
_MASK = (1 << 62) - 1
_EXPECTED_SALT = 0x5DEECE66D     # the "expected" scenario draws from its own stream, seeded from the journey's


def journey_seed(seed, j):
    return (seed * 1000003 + j) & _MASK


def wilson(k, n, z=1.96):
    """95% Wilson interval for k successes in n trials."""
    if n == 0:
        return [0.0, 1.0]
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [max(0.0, (c - h) / d), min(1.0, (c + h) / d)]


class _Tables:
    """Everything the walk needs, as plain lists."""

    def __init__(self, world, status_table, policy, p_works):
        W = self.W = world
        status_table = status_table or {}
        self.policy = (check_policy(policy, world.product) or {}).get("cells", {})
        self.to = [[op.to for op in row] for row in W.options]
        self.on_fail = [[op.on_fail for op in row] for row in W.options]
        self.degr = [[op.impact == "degrades" for op in row] for row in W.options]
        self.nopt = [len(row) for row in W.options]
        self.endk = [ENDS.index(k) if k else -1 for k in W.end_kind]
        self.cid, self.cells, self.codes = [], [], []
        for s, row in enumerate(W.options):
            ids, codes = [], []
            for k, op in enumerate(row):
                ids.append(len(self.cells))
                self.cells.append((s, k))
                st = status_table.get(op.cell, {}).get("status", "untested")
                codes.append(CODE[st] if op.prove else NONE)
            self.cid.append(ids)
            self.codes.append(codes)
        pw = dict(P_WORKS)
        pw.update(p_works or {})
        self.p_works = pw
        # the chance a cell works, by status code, in each scenario
        self.works = {
            "ideal": [1.0] * len(NAME),
            "optimistic": [0.0 if n in proof.BROKEN else 1.0 for n in NAME],
            "expected": [pw[n] if n in proof.UNKNOWN else 0.0 if n in proof.BROKEN else 1.0 for n in NAME],
            "pessimistic": [1.0 if c in (NONE, PROVEN) else 0.0 for c in range(len(NAME))],
        }
        ncodes = len(W.all_codes())
        self.dist = [[[None] * ncodes if row else None for row in W.options] for _ in W.personas]
        self.src = [[[0] * ncodes if row else None for row in W.options] for _ in W.personas]

    def build(self, p, s, full):
        """Cumulative option probabilities for persona p, with trait code `full`, at state s."""
        W = self.W
        values = W.decode(full)
        weights, source = W.prior(p, s, values), 0
        cell = self.policy.get(W.policy_key(p, s, values))
        if cell:
            ids = [op.id for op in W.options[s]]
            probs = cell.get("p", {})
            if set(probs) != set(ids):
                raise ValueError(f"policy cell {W.policy_key(p, s, values)} names options "
                                 f"{sorted(probs)} but the world has {sorted(ids)}")
            if cell.get("source") not in SOURCES:
                raise ValueError(f"policy cell {W.policy_key(p, s, values)} must say where its numbers came "
                                 f"from (source: {', '.join(SOURCES)}); nothing is assumed observed")
            if not all(shapes.nonneg(probs[i]) for i in ids):
                raise ValueError(f"policy cell {W.policy_key(p, s, values)}: every weight must be a "
                                 "number of 0 or more")
            n = cell.get("n")
            if cell["source"] == "observed" and not shapes.count(n):
                raise ValueError(f"policy cell {W.policy_key(p, s, values)} says observed but gives no "
                                 "whole count n of observed decisions")
            weights = [float(probs[i]) for i in ids]
            source = SOURCES.index(cell["source"])
        total = sum(weights)
        if not math.isfinite(total):
            # The one place weights become chances. A total that is not a number would make
            # every chance nan or 0 and the simulated figures meaningless.
            raise ValueError(f"{W.policy_key(p, s, values)}: the option weights add up to more than "
                             "a number can hold, so no chance can be worked out")
        if total <= 0:
            raise ValueError(f"{W.policy_key(p, s, values)}: every option has weight 0, "
                             "so this person can never leave the state")
        run, cum = 0.0, []
        for w in weights:
            run += w / total
            cum.append(run)
        cum[-1] = 1.0
        self.dist[p][s][full] = cum
        self.src[p][s][full] = source
        return cum


def _person(T, rng):
    """Draw a persona and a trait code. Uses 1 + len(axes) draws, always."""
    W = T.W
    u, p = rng.random(), 0
    acc = 0.0
    for i, per in enumerate(W.personas):
        acc += per.share
        p = i
        if u < acc:
            break
    full = 0
    for a, cum in enumerate(W.personas[p].axis_cum):
        v = min(bisect_right(cum, rng.random()), W.radix[a] - 1)
        full = full * W.radix[a] + v
    return p, full


def _walk(T, p, full, draws, rng, works, ev_rng, max_steps, record=None):
    """Walk one person under one scenario. Returns (end index, end state, degraded, first failed cell)."""
    W = T.W
    s, i, degraded, first = W.personas[p].start, 0, False, -1
    while True:
        ek = T.endk[s]
        if ek >= 0:
            return ek, s, degraded, first
        if i >= max_steps:
            return 3, s, degraded, first
        if i < len(draws):
            u = draws[i]
        else:
            u = rng.random()
            draws.append(u)
        i += 1
        cum = T.dist[p][s][full] or T.build(p, s, full)
        k = min(bisect_right(cum, u), T.nopt[s] - 1)
        code = T.codes[s][k]
        pw = works[code]
        # a draw is made only for a chance strictly between 0 and 1 (nan counts as one: it is not <= 0)
        ok = pw >= 1.0 or (not pw <= 0.0 and ev_rng.random() < pw)
        if record is not None:
            record.append((s, k, code, ok))
        if ok:
            s = T.to[s][k]
        else:
            if first < 0:
                first = T.cid[s][k]
            if T.degr[s][k]:
                degraded = True
                s = T.to[s][k]
            else:
                s = T.on_fail[s][k]


def check_policy(policy, product):
    """The one check of a policy document's outer shape: its schema, its product, and a cells
    object. Cells themselves are checked where they are used. Returns the policy, or None for
    none. Raises ValueError for anything else."""
    if policy is None:
        return None
    if not isinstance(policy, dict) or policy.get("schema") != POLICY_SCHEMA \
            or not isinstance(policy.get("cells"), dict) \
            or not all(isinstance(c, dict) for c in policy["cells"].values()):
        raise ValueError(f"the policy is not a {POLICY_SCHEMA} document with a cells object")
    if policy.get("product") != product:
        raise ValueError(f"the policy belongs to product {policy.get('product')!r}, not {product!r}")
    return policy


def replay(world, status_table, policy, seed, j, p_works=None, max_steps=400):
    """Re-walk journey number j exactly as simulate() did. Slow, clear, and the reference."""
    T = _Tables(world, status_table, policy, p_works)
    js = journey_seed(seed, j)
    rng = random.Random(js)
    p, full = _person(T, rng)
    draws, out = [], {}
    for sc in SCENARIOS:
        rec = []
        ev = random.Random(js ^ _EXPECTED_SALT) if sc == "expected" else None
        ek, s, degraded, first = _walk(T, p, full, draws, rng, T.works[sc], ev, max_steps, rec)
        out[sc] = {
            "end": ENDS[ek], "end_state": world.state_ids[s], "degraded": degraded,
            "first_failed": world.options[T.cells[first][0]][T.cells[first][1]].cell if first >= 0 else "",
            "steps": [{"state": world.state_ids[a], "option": world.options[a][k].id,
                       "status": NAME[c], "ok": ok} for a, k, c, ok in rec],
        }
    return {"id": j, "persona": world.personas[p].id, "traits": world.decode(full), "scenarios": out}


def simulate(world, status_table=None, policy=None, journeys=100000, seed=20261212,
             p_works=None, max_steps=400, exemplars=30):
    """Walk `journeys` simulated people. Returns the sim summary (a JSON-ready dict)."""
    W = world
    T = _Tables(W, status_table, policy, p_works)
    nS, nC, nP = len(W.state_ids), len(T.cells), len(W.personas)
    endk, to, nopt, codes, cid = T.endk, T.to, T.nopt, T.codes, T.cid
    dist, src, by_world = T.dist, T.src, W.by_world
    starts = [per.start for per in W.personas]
    ends = {sc: [0, 0, 0, 0] for sc in SCENARIOS}
    end_states = {sc: [0] * nS for sc in SCENARIOS}
    degraded_goal = {sc: 0 for sc in SCENARIOS}
    persona_n = [0] * nP
    persona_goal = {sc: [0] * nP for sc in SCENARIOS}
    cell_j, cell_v, cell_goal = [0] * nC, [0] * nC, [0] * nC
    stops = {"optimistic": [0] * nC, "pessimistic": [0] * nC}
    state_j, seen_c, seen_s = [0] * nS, [0] * nC, [0] * nS
    src_steps = [0, 0, 0]
    vouched = vouched_goal = 0
    picked, picked_keys = [], set()
    Random = random.Random

    for j in range(journeys):
        js = journey_seed(seed, j)
        rng = Random(js)
        p, full = _person(T, rng)
        persona_n[p] += 1
        rnd = rng.random
        drow, srow = dist[p], src[p]
        # ---- the ideal walk, inlined: it is the hot loop and it gathers the traffic ----
        s, draws, path, worst, stamp = starts[p], [], [], 0, j + 1
        unknown = bad = False
        ek = endk[s]
        while ek < 0 and len(draws) < max_steps:
            u = rnd()
            draws.append(u)
            cum = drow[s][full] or T.build(p, s, full)
            k = bisect_right(cum, u)
            if k >= nopt[s]:
                k = nopt[s] - 1
            if not by_world[s]:
                src_steps[srow[s][full]] += 1
            c = cid[s][k]
            code = codes[s][k]
            if code > PROVEN:
                if code >= GAP:
                    bad = True
                else:
                    unknown = True
            path.append(c)
            if seen_s[s] != stamp:
                seen_s[s] = stamp
                state_j[s] += 1
            s = to[s][k]
            ek = endk[s]
        if ek < 0:
            ek = 3
        elif seen_s[s] != stamp:
            seen_s[s] = stamp
            state_j[s] += 1
        goal = ek == 0
        for c in path:
            cell_v[c] += 1
            if seen_c[c] != stamp:
                seen_c[c] = stamp
                cell_j[c] += 1
                if goal:
                    cell_goal[c] += 1
        ends["ideal"][ek] += 1
        end_states["ideal"][s] += 1
        if goal:
            persona_goal["ideal"][p] += 1
        if not (unknown or bad):
            vouched += 1
            vouched_goal += goal
        # ---- the other three scenarios reuse the same draws ------------------------------
        first_pess = first_opt = -1
        for sc in ("optimistic", "expected", "pessimistic"):
            if sc == "optimistic" and not bad or not (unknown or bad):
                e2, s2, deg, first = ek, s, False, -1
            else:
                ev = Random(js ^ _EXPECTED_SALT) if sc == "expected" else None
                e2, s2, deg, first = _walk(T, p, full, draws, rng, T.works[sc], ev, max_steps)
            ends[sc][e2] += 1
            end_states[sc][s2] += 1
            if e2 == 0:
                persona_goal[sc][p] += 1
                degraded_goal[sc] += deg
            if first >= 0 and goal and sc in stops:
                stops[sc][first] += 1
            if sc == "optimistic":
                first_opt = first
            elif sc == "pessimistic":
                first_pess = first
        if len(picked) < exemplars:
            key = (p, first_opt, first_pess, ek)
            if key not in picked_keys:
                picked_keys.add(key)
                picked.append(j)

    n = journeys
    opts = [W.options[s][k] for s, k in T.cells]
    cells = {}
    for c, op in enumerate(opts):
        s, k = T.cells[c]
        cells[op.cell] = {
            "state": W.state_ids[s], "option": op.id, "label": op.label, "kind": op.kind,
            "rank": op.rank, "status": NAME[codes[s][k]], "journeys": cell_j[c],
            "share": cell_j[c] / n if n else 0.0, "visits": cell_v[c], "at_risk": cell_goal[c],
            "stops_optimistic": stops["optimistic"][c], "stops_pessimistic": stops["pessimistic"][c],
        }
    rank_i = {r: i for i, r in enumerate(_world.RANKS)}

    def queue(statuses, stop_key):
        rows = [dict(v, cell=cellid) for cellid, v in cells.items() if v["status"] in statuses]
        rows.sort(key=lambda r: (rank_i[r["rank"]], -r["at_risk"], -r[stop_key], -r["journeys"], r["cell"]))
        return rows

    scen = {}
    for sc in SCENARIOS:
        g = ends[sc][0]
        scen[sc] = {
            "goal": g, "lost": ends[sc][1], "blocked": ends[sc][2], "timeout": ends[sc][3],
            "goal_rate": g / n if n else 0.0, "ci95": wilson(g, n), "goal_degraded": degraded_goal[sc],
            "end_states": {W.state_ids[i]: v for i, v in enumerate(end_states[sc]) if v},
        }
    steps = sum(src_steps)
    return {
        "schema": SCHEMA, "product": W.product, "label": "SIMULATED", "journeys": n, "seed": seed,
        "max_steps": max_steps, "p_works": T.p_works, "world_sha256": W.sha256,
        "scenarios": scen,
        "band": {"ceiling": scen["ideal"]["goal_rate"], "high": scen["optimistic"]["goal_rate"],
                 "expected": scen["expected"]["goal_rate"], "low": scen["pessimistic"]["goal_rate"],
                 "width": scen["optimistic"]["goal_rate"] - scen["pessimistic"]["goal_rate"]},
        # of the customers who would reach their goal, the share whose whole journey is proven
        "vouched": {"journeys": vouched, "goal": vouched_goal,
                    "share": vouched_goal / ends["ideal"][0] if ends["ideal"][0] else 0.0},
        "personas": {per.id: {"label": per.label, "journeys": persona_n[i],
                              "goal": {sc: persona_goal[sc][i] for sc in SCENARIOS}}
                     for i, per in enumerate(W.personas)},
        "cells": cells,
        "states": {W.state_ids[i]: {"journeys": v, "share": v / n if n else 0.0}
                   for i, v in enumerate(state_j)},
        "policy_sources": dict({name: (src_steps[i] / steps if steps else 0.0)
                                for i, name in enumerate(SOURCES)}, steps=steps),
        "proof_queue": queue(proof.UNKNOWN, "stops_pessimistic"),
        "defect_queue": queue(proof.BROKEN, "stops_optimistic"),
        "exemplars": [replay(W, status_table, policy, seed, j, p_works, max_steps) for j in picked],
    }
