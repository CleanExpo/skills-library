"""Calibration: does the crowd behave like real people?

Observed behaviour is a list of counts: how many real people (pilot users, or personas in a
recorded run) took which option at which state. Counts only. No names, no accounts, nothing
that identifies a person belongs in an observed file.

The score is the multi-class Brier score (0 is perfect, 2 is as wrong as possible), set
against a know-nothing baseline that gives every option the same chance. A policy that does
not beat that baseline is not telling you anything about your customers yet.
"""
from __future__ import annotations

import datetime
import json

from . import world as _world
from .sim import POLICY_SCHEMA, _Tables, check_policy


def read_observed(path):
    """Read observed decisions: one JSON object per line with persona, state, option, n, traits."""
    rows = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            r = json.loads(line, object_pairs_hook=_world.strict_object)
            if not isinstance(r, dict):
                raise ValueError(f"{path} line {n}: not an object")
            for field in ("persona", "state", "option"):
                if not isinstance(r.get(field), str) or not r[field].strip():
                    raise ValueError(f"{path} line {n}: needs a text {field}")
            count = r.get("n", 1)
            if not isinstance(count, int) or isinstance(count, bool) or count < 1:
                raise ValueError(f"{path} line {n}: n must be a whole count of 1 or more, not {count!r}")
            traits = r.get("traits", {})
            if not isinstance(traits, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                       for k, v in traits.items()):
                raise ValueError(f"{path} line {n}: traits must map trait names to text values")
            if "source" in r and not isinstance(r["source"], str):
                raise ValueError(f"{path} line {n}: source must be text")
            extra = set(r) - {"persona", "state", "option", "n", "traits", "source"}
            if extra:
                raise ValueError(f"{path} line {n}: unexpected field(s) {sorted(extra)}; an observed "
                                 "file holds counts only, never anything that identifies a person")
            rows.append(r)
    return rows


def _predict(T, p, s, traits):
    """Predicted option probabilities. With full traits: that person's row. Without: the persona's mix."""
    W = T.W
    codes, weights = [], []
    for full in W.all_codes():
        values = W.decode(full)
        if any(traits.get(W.axes[a]) not in (None, values[a]) for a in range(len(W.axes))):
            continue
        w = 1.0
        for a, v in enumerate(values):
            cum = W.personas[p].axis_cum[a]
            i = W.axis_values[a].index(v)
            w *= cum[i] - (cum[i - 1] if i else 0.0)
        if w > 0:
            codes.append(full)
            weights.append(w)
    total = sum(weights)
    out = [0.0] * len(W.options[s])
    for full, w in zip(codes, weights):
        cum = T.dist[p][s][full] or T.build(p, s, full)
        prev = 0.0
        for k, c in enumerate(cum):
            out[k] += (c - prev) * w / total
            prev = c
    return out


def calibrate(world, policy, rows, min_n=30):
    """Score the policy against observed counts. Returns (report, cells that could be written)."""
    W = world
    T = _Tables(W, None, policy, None)
    groups = {}
    for r in rows:
        if r["persona"] not in W.pidx or r["state"] not in W.sidx:
            raise ValueError(f"observed row names unknown persona or state: {r['persona']} / {r['state']}")
        p, s = W.pidx[r["persona"]], W.sidx[r["state"]]
        ids = [op.id for op in W.options[s]]
        if r["option"] not in ids:
            raise ValueError(f"observed row names option {r['option']!r}, which {r['state']} does not have")
        count = r.get("n", 1)
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise ValueError(f"observed row n must be a whole count of 1 or more, not {count!r}")
        traits = r.get("traits") or {}
        if not isinstance(traits, dict):
            raise ValueError("observed row traits must map trait names to values")
        for a, v in traits.items():
            if a not in W.axes or v not in W.axis_values[W.axes.index(a)]:
                raise ValueError(f"observed row names trait {a}={v!r}, which the world does not have")
        have_all = all(W.axes[a] in traits for a in W.rel_axes[s])
        sig = ",".join(f"{W.axes[a]}={traits[W.axes[a]]}" for a in W.rel_axes[s]) if have_all else None
        key = (p, s, sig, json.dumps({a: traits[a] for a in sorted(traits)}))
        g = groups.setdefault(key, {"counts": [0] * len(ids), "traits": traits})
        g["counts"][ids.index(r["option"])] += r.get("n", 1)
    report, writable = [], {}
    tot_n = tot_bs = tot_base = 0.0
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    for (p, s, sig, _), g in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or "")):
        n = sum(g["counts"])
        if n == 0:
            continue
        m = len(g["counts"])
        freq = [c / n for c in g["counts"]]
        pred = _predict(T, p, s, g["traits"])
        brier = sum(q * q for q in pred) - 2 * sum(f * q for f, q in zip(freq, pred)) + 1
        base = 1 - 1 / m
        tv = 0.5 * sum(abs(f - q) for f, q in zip(freq, pred))
        ids = [op.id for op in W.options[s]]
        key = f"{W.personas[p].id}|{W.state_ids[s]}|{sig}" if sig is not None else None
        report.append({"persona": W.personas[p].id, "state": W.state_ids[s], "sig": sig, "n": n,
                       "observed": dict(zip(ids, [round(f, 4) for f in freq])),
                       "predicted": dict(zip(ids, [round(q, 4) for q in pred])),
                       "brier": round(brier, 4), "baseline": round(base, 4), "gap": round(tv, 4),
                       "can_update": bool(key and n >= min_n)})
        tot_n += n
        tot_bs += brier * n
        tot_base += base * n
        if key and n >= min_n:
            smooth = [(c + 0.5) / (n + 0.5 * m) for c in g["counts"]]
            writable[key] = {"p": dict(zip(ids, [round(x, 6) for x in smooth])), "source": "observed",
                             "n": n, "at": now}
    report.sort(key=lambda r: -r["gap"] * min(1.0, r["n"] / max(1, min_n)))
    summary = {"observations": int(tot_n), "groups": len(report),
               "brier": round(tot_bs / tot_n, 4) if tot_n else None,
               "baseline": round(tot_base / tot_n, 4) if tot_n else None}
    summary["skill"] = (round(1 - summary["brier"] / summary["baseline"], 4)
                        if tot_n and summary["baseline"] else None)
    return {"summary": summary, "groups": report}, writable


def apply(policy, product, writable):
    policy = check_policy(policy, product) or {"schema": POLICY_SCHEMA, "product": product, "cells": {}}
    policy["cells"].update(writable)
    return policy
