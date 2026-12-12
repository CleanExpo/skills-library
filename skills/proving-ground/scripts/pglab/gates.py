"""The lab bar: binary gates over the evidence. Never a score out of ten.

Each gate is PASS, FAIL or UNKNOWN. UNKNOWN means the lab could not measure it; it is never
rounded up to a pass. The bar is met only when every gate is PASS. Meeting the lab bar is not
a release decision: that verdict belongs to readiness-architect and, after it, to Phill.

A world may set its own gates under `bar.gates`. These defaults follow gauntlet-ship's
ship-blocking ranks: anything that exposes data, money or access is proven three times over;
the core job is proven; nothing known to be broken sits on a ranked cell.
"""
from __future__ import annotations

from . import proof as _proof

KINDS = ("no_defects", "all_proven", "vouched_min", "band_max", "timeouts_max", "drift_max",
         "policy_evidence_min")
DEFAULT_GATES = [
    {"id": "no-known-blockers", "kind": "no_defects", "ranks": ["exposed", "legal", "core", "undetected"],
     "says": "Nothing known to be broken sits on a ship-blocking cell"},
    {"id": "rank-1-proven-3x", "kind": "all_proven", "ranks": ["exposed", "legal"], "min_passes": 3,
     "says": "Every data, money, access and legal cell passed 3 times on this commit"},
    {"id": "core-job-proven", "kind": "all_proven", "ranks": ["core"], "min_passes": 1,
     "says": "Every step of the core paid job passed on this commit"},
    {"id": "detection-proven", "kind": "all_proven", "ranks": ["undetected"], "min_passes": 1,
     "says": "Every failure that must raise an alarm was seen raising one"},
    {"id": "vouched-journeys", "kind": "vouched_min", "min": 0.90,
     "says": "At least 90% of simulated customers who would finish travel only through proven cells"},
    {"id": "unknown-band", "kind": "band_max", "max": 0.10,
     "says": "Unproven cells could move the completion rate by no more than 10 points"},
    {"id": "no-endless-loops", "kind": "timeouts_max", "max": 0,
     "says": "No simulated customer is left going round in circles"},
    {"id": "map-matches-product", "kind": "drift_max", "max": 0,
     "says": "Every screen in the product is on the map"},
    {"id": "behaviour-evidence", "kind": "policy_evidence_min", "min": 0.50,
     "says": "At least half of simulated decisions rest on Jev or observed behaviour, not a guess"},
]


def validate_bar(raw):
    """Problems in a world's own bar, as a list of strings."""
    bar = raw.get("bar")
    if bar is None:
        return []
    if not isinstance(bar, dict):
        return ["bar must be an object"]
    gates = bar.get("gates")
    if gates is None:
        return []
    if not isinstance(gates, list) or not gates:
        return ["bar.gates must be a non-empty list"]
    out, seen = [], set()
    for g in gates:
        if not isinstance(g, dict) or not isinstance(g.get("id"), str) or g.get("kind") not in KINDS:
            out.append(f"bar gate {g!r}: needs an id and a kind from {', '.join(KINDS)}")
            continue
        if g["id"] in seen:
            out.append(f"bar gate {g['id']}: id used twice")
        seen.add(g["id"])
        out += [f"bar gate {g['id']}: {p}" for p in _param_problems(g)]
    return out


def _num(x):
    import math
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _whole(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _param_problems(g):
    """What a gate needs, so no setting can make it pass without measuring anything."""
    from .world import RANKS
    k, out = g["kind"], []
    if k in ("no_defects", "all_proven"):
        r = g.get("ranks")
        if not isinstance(r, list) or not r or not all(x in RANKS for x in r):
            out.append(f"ranks must be a non-empty list from {', '.join(RANKS)}")
    if k == "all_proven" and not (_whole(g.get("min_passes", 1)) and g.get("min_passes", 1) >= 1):
        out.append("min_passes must be a whole number of 1 or more")
    if k in ("vouched_min", "policy_evidence_min") and not (_num(g.get("min")) and 0 < g["min"] <= 1):
        out.append("min must be a share above 0 and at most 1")
    if k == "band_max" and not (_num(g.get("max")) and 0 <= g["max"] < 1):
        out.append("max must be a share of 0 or more and below 1")
    if k in ("timeouts_max", "drift_max") and not (_whole(g.get("max")) and g["max"] >= 0):
        out.append("max must be a whole number of 0 or more")
    return out


def _text(kind, value, need):
    """The gate's measurement in plain words, so no reader has to decode a decimal."""
    if value is None:
        return "not measured"
    if kind in ("vouched_min", "policy_evidence_min"):
        return f"{100 * value:.1f}% now, needs {100 * need:.0f}% or more"
    if kind == "band_max":
        return f"{100 * value:.1f} points now, needs {100 * need:.0f} or fewer"
    if kind == "all_proven":
        return f"{value} proven; each needs {need} pass{'' if need == 1 else 'es'} on this commit"
    if kind == "no_defects":
        return f"{value} known broken, needs 0"
    if kind == "timeouts_max":
        return f"{value} stuck in a loop, needs {need} or fewer"
    return f"{value} screens off the map, needs {need} or fewer"


def _g(gate, result, value, need, detail=""):
    return {"id": gate["id"], "kind": gate["kind"], "says": gate.get("says", ""), "result": result,
            "value": value, "need": need, "detail": detail, "text": _text(gate["kind"], value, need)}


def evaluate(world, table, sim=None, drift=None):
    """Evaluate every gate. Returns {"gates": [...], "passed": n, "total": n, "met": bool}."""
    gates = (world.raw.get("bar") or {}).get("gates") or DEFAULT_GATES
    cells = world.cells
    out = []
    for gate in gates:
        kind = gate["kind"]
        ranks = set(gate.get("ranks", []))
        scope = [c for c, op in cells.items() if op.prove and op.rank in ranks]
        if kind == "no_defects":
            bad = [c for c in scope if _proof.status_of(table, c) in ("defect", "gap")]
            if not scope:
                out.append(_g(gate, "UNKNOWN", None, 0,
                              "the map marks no cell with this rank; rank the cells first"))
            else:
                out.append(_g(gate, "FAIL" if bad else "PASS", len(bad), 0, ", ".join(bad[:8])))
        elif kind == "all_proven":
            need = int(gate.get("min_passes", 1))
            short = [c for c in scope if not (_proof.status_of(table, c) == "proven"
                                              and table[c]["passes"] >= need)]
            if not scope:
                out.append(_g(gate, "UNKNOWN", None, need,
                              "the map marks no cell with this rank; rank the cells first"))
            else:
                out.append(_g(gate, "FAIL" if short else "PASS", f"{len(scope) - len(short)} of {len(scope)}",
                              need, ", ".join(short[:8])))
        elif sim is None and kind in ("vouched_min", "band_max", "timeouts_max", "policy_evidence_min"):
            out.append(_g(gate, "UNKNOWN", None, gate.get("min", gate.get("max")), "no simulation was run"))
        elif kind == "vouched_min":
            v = sim["vouched"]["share"]
            out.append(_g(gate, "PASS" if v >= gate["min"] else "FAIL", round(v, 4), gate["min"]))
        elif kind == "band_max":
            v = sim["band"]["width"]
            out.append(_g(gate, "PASS" if v <= gate["max"] else "FAIL", round(v, 4), gate["max"]))
        elif kind == "timeouts_max":
            v = max(s["timeout"] for s in sim["scenarios"].values())
            out.append(_g(gate, "PASS" if v <= gate["max"] else "FAIL", v, gate["max"]))
        elif kind == "policy_evidence_min":
            v = 1.0 - sim["policy_sources"]["prior"] if sim["policy_sources"]["steps"] else 0.0
            out.append(_g(gate, "PASS" if v >= gate["min"] else "FAIL", round(v, 4), gate["min"]))
        elif kind == "drift_max":
            if drift is None or not drift.get("surfaces"):
                out.append(_g(gate, "UNKNOWN", None, gate["max"], "the map has not been compared with the product"
                              if drift is None else "the list of product screens was empty"))
            else:
                v = len(drift["unmapped"])
                out.append(_g(gate, "PASS" if v <= gate["max"] else "FAIL", v, gate["max"],
                              ", ".join(drift["unmapped"][:8])))
    passed = sum(g["result"] == "PASS" for g in out)
    return {"gates": out, "passed": passed, "total": len(out), "met": passed == len(out)}


def _norm(surface):
    """/jobs/[jobId]/ -> /jobs/[] so that parameter names never cause a mismatch."""
    import re
    return re.sub(r"\[[^/\]]*\]", "[]", surface.rstrip("/")) or "/"


def drift(world, surfaces):
    """Compare the product's real surfaces with the ones the map names.

    A surface on the map may end in * to cover everything beneath it. Parameter segments such
    as [id] match whatever the product calls them.
    """
    mapped = sorted({s for row in world.surfaces for s in row})
    exact = {_norm(m) for m in mapped if not m.endswith("*")}
    under = [_norm(m[:-1]) for m in mapped if m.endswith("*")]
    unmapped = []
    for s in surfaces:
        n = _norm(s)
        if n not in exact and not any(n == u or n.startswith(u.rstrip("/") + "/") for u in under):
            unmapped.append(s)
    return {"surfaces": len(surfaces), "mapped": len(surfaces) - len(unmapped),
            "unmapped": sorted(unmapped), "map_surfaces": len(mapped)}


def next_routes(app_dir):
    """List the page routes of a Next.js app directory (app router), as URL patterns."""
    import os
    routes = set()
    for root, dirs, files in os.walk(app_dir):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".next") and not d.startswith("_")]
        if not any(f.split(".")[0] == "page" and f.rsplit(".", 1)[-1] in ("tsx", "jsx", "ts", "js", "mdx")
                   for f in files):
            continue
        parts = []
        for seg in os.path.relpath(root, app_dir).split(os.sep):
            if seg in (".", "") or (seg.startswith("(") and seg.endswith(")")) or seg.startswith("@"):
                continue
            parts.append(seg)
        routes.add("/" + "/".join(parts))
    return sorted(routes)
