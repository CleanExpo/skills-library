#!/usr/bin/env python3
"""LIVE AND PROVEN sign-off gate for full-journey-audit.

Exit codes: 0 = signed off, 1 = not proven (failures listed), 2 = all proven except BLOCKED-EXTERNAL items.
Usage: signoff_gate.py <coverage-matrix.json> [--report]
"""
import json
import os
import sys

VERIFIERS = ("claude", "cursor")
VIEWPORTS = {"desktop", "tablet", "mobile"}


def check(matrix_path):
    base = os.path.dirname(os.path.abspath(matrix_path))
    with open(matrix_path) as f:
        m = json.load(f)
    fails = []
    prod = m.get("production") or {}
    sha, url = prod.get("sha"), prod.get("url")
    if not sha or not url:
        fails.append("production.sha and production.url are required")
    if not prod.get("sha_source"):
        fails.append("production.sha_source missing (read the SHA from the deployment, not memory)")
    journeys = m.get("journeys") or []
    if not journeys:
        fails.append("no journeys in matrix")
    proven = 0
    for j in journeys:
        jid = j.get("id", "?")
        jf = []
        v = j.get("verdicts") or {}
        for who in VERIFIERS:
            d = v.get(who)
            if not d:
                jf.append(f"no {who} verdict")
                continue
            if d.get("result") != "PASS":
                jf.append(f"{who} verdict is {d.get('result')}")
            if d.get("sha") != sha:
                jf.append(f"{who} tested sha {d.get('sha')} not production {sha}")
            if d.get("url") != url:
                jf.append(f"{who} tested {d.get('url')} not production {url}")
            if who == "cursor":
                mdl = str(d.get("model") or "").strip().lower()
                if not mdl or mdl in ("auto", "default", "unknown"):
                    jf.append("cursor model not named (auto/default can route to a Claude model)")
                elif "claude" in mdl or "anthropic" in mdl or "opus" in mdl or "sonnet" in mdl:
                    jf.append(f"cursor ran {d.get('model')}: Claude checking Claude is self-approval")
            ev = d.get("evidence") or []
            if not ev:
                jf.append(f"{who} gave no evidence")
            for p in ev:
                fp = os.path.join(base, p)
                if not os.path.isfile(fp) or os.path.getsize(fp) == 0:
                    jf.append(f"{who} evidence missing or empty: {p}")
        vps = set(j.get("viewports") or [])
        if not VIEWPORTS <= vps and not j.get("viewports_waiver"):
            jf.append(f"viewports missing {sorted(VIEWPORTS - vps)}")
        hs = j.get("handoffs") or []
        if not hs:
            jf.append("no data handoffs traced")
        for h in hs:
            if h.get("status") != "proven":
                jf.append(f"handoff {h.get('from')}->{h.get('to')} is {h.get('status')}")
        if not j.get("roles"):
            jf.append("no roles listed")
        if jf:
            fails += [f"[{jid}] {x}" for x in jf]
        else:
            proven += 1
    for d in m.get("defects") or []:
        did = d.get("id", "?")
        st = d.get("status")
        if st not in ("fixed", "wontfix-approved"):
            fails.append(f"[defect {did}] status {st}")
        if st == "wontfix-approved" and d.get("severity") in ("P0", "P1"):
            fails.append(f"[defect {did}] {d.get('severity')} cannot be wontfix")
        if st == "fixed":
            if not d.get("verified_by") or d.get("verified_by") == d.get("fixed_by"):
                fails.append(f"[defect {did}] fixed_by {d.get('fixed_by')} cannot verify its own fix")
            if not d.get("regression_test"):
                fails.append(f"[defect {did}] no regression test")
    for x in m.get("disagreements") or []:
        if not x.get("resolved_by") or not x.get("outcome"):
            fails.append(f"[disagreement {x.get('journey')}] not resolved by a repro test")
    blocked = m.get("blocked_external") or []
    return fails, blocked, proven, len(journeys)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    fails, blocked, proven, total = check(argv[1])
    print(f"proven ratio: {proven}/{total}")
    for f in fails:
        print("FAIL", f)
    for b in blocked:
        print("BLOCKED-EXTERNAL", b.get("item"), "| needs:", b.get("needs"))
    if fails:
        print("RESULT: NOT PROVEN")
        return 1
    if blocked:
        print("RESULT: PROVEN EXCEPT BLOCKED-EXTERNAL")
        return 2
    print("RESULT: LIVE AND PROVEN")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
