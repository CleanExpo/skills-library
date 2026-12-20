#!/usr/bin/env python3
"""Coverage matrix and the LIVE AND PROVEN verdict.

Reads the app's journeys file plus one results file per testing lane and decides, per
journey, whether it is LIVE AND PROVEN. The rule is fixed here so no lane can relax it:

  A journey is PROVEN only when at least two lanes from DIFFERENT vendors each passed it
  on every required viewport (desktop, tablet, mobile), against production, on the same
  commit, and that commit equals the live SHA the production health URL reported.
  One lane passing alone is never enough, and a builder lane can never be the only pass.

Other states: DISAGREE (one lane passed, another failed: resolve by a reproducible
re-run, never by vote), FAIL, PARTIAL (some viewports or only one vendor), UNTESTED,
and BLOCKED (a lane recorded a genuine external blocker, with its reason).

It also lists inventory pages, API routes and forms that no journey covers.

Usage:
  matrix.py --journeys docs/journeys/journeys.json --results docs/journeys/results \
            [--inventory docs/journeys/inventory.json] [--live-sha <sha>] [--out docs/journeys/MATRIX.md]
  matrix.py --self-test
Exit: 0 only when every in-scope journey is PROVEN and nothing in the inventory is
uncovered; 1 otherwise; 2 bad input.
"""
from __future__ import annotations
import argparse, json, sys, tempfile
from pathlib import Path

VIEWPORTS = ("desktop", "tablet", "mobile")

def load(p: Path):
    return json.loads(p.read_text())

def verdict(jid: str, lanes: list[dict], live_sha: str | None) -> tuple[str, str]:
    by_vendor: dict[str, set[str]] = {}
    fails, blocked = [], []
    shas = set()
    for L in lanes:
        if L.get("environment") != "production":
            continue
        rows = [r for r in L.get("journeys", []) if r.get("id") == jid]
        for r in rows:
            if r.get("status") == "pass" and r.get("evidence"):
                by_vendor.setdefault(L["vendor"], set()).add(r.get("viewport"))
                shas.add(L.get("sha"))
            elif r.get("status") == "fail":
                fails.append(f"{L['lane']}:{r.get('viewport')}")
            elif r.get("status") == "blocked":
                blocked.append(f"{L['lane']}: {r.get('notes','no reason given')}")
    full = [v for v, vps in by_vendor.items() if set(VIEWPORTS) <= vps]
    if fails and by_vendor:
        return "DISAGREE", "pass and fail on the same journey: " + ", ".join(fails)
    if fails:
        return "FAIL", ", ".join(fails)
    if blocked and not full:
        return "BLOCKED", "; ".join(blocked)
    if not by_vendor:
        return "UNTESTED", "no production pass with evidence"
    if len(full) < 2:
        return "PARTIAL", f"full passes from {len(full)} vendor(s) {sorted(full)}; needs 2 different vendors on all of {', '.join(VIEWPORTS)}"
    if len(shas) != 1:
        return "PARTIAL", f"lanes tested different commits {sorted(shas)}"
    sha = shas.pop()
    if not live_sha or not sha or not live_sha.startswith(sha[:7]) and not sha.startswith(live_sha[:7]):
        return "PARTIAL", f"tested {sha} but live is {live_sha or 'UNKNOWN'}"
    return "PROVEN", f"{', '.join(sorted(full))} on {sha[:7]}"

def build(journeys: dict, lanes: list[dict], inventory: dict | None, live_sha: str | None):
    rows = []
    for j in journeys.get("journeys", []):
        if j.get("out_of_scope"):
            rows.append((j["id"], j.get("title", ""), "OUT OF SCOPE", j["out_of_scope"])); continue
        if j.get("draft") or not j.get("steps"):
            # A journey with no steps passes trivially; that is not proof of anything.
            rows.append((j["id"], j.get("title", ""), "UNTESTED", "journey has no steps yet (draft)")); continue
        s, why = verdict(j["id"], lanes, live_sha)
        rows.append((j["id"], j.get("title", ""), s, why))
    covered_pages = {c for j in journeys.get("journeys", []) for c in j.get("covers", {}).get("pages", [])}
    covered_apis = {c for j in journeys.get("journeys", []) for c in j.get("covers", {}).get("api_routes", [])}
    uncovered = []
    for app in (inventory or {}).get("apps", []):
        for p in app.get("pages", []):
            if p["route"] not in covered_pages:
                uncovered.append(("page", app["app"], p["route"]))
        for a in app.get("api_routes", []):
            if a["route"] not in covered_apis:
                uncovered.append(("api", app["app"], a["route"]))
    return rows, uncovered

def render(app: str, rows, uncovered, lanes, live_sha) -> str:
    n = len([r for r in rows if r[2] != "OUT OF SCOPE"]); p = sum(r[2] == "PROVEN" for r in rows)
    out = [f"# {app}: journey coverage matrix", "",
           f"**LIVE AND PROVEN: {p} of {n} journeys.** Uncovered inventory items: {len(uncovered)}. Live SHA: `{live_sha or 'UNKNOWN'}`.", "",
           "Lanes: " + ", ".join(f"{L['lane']} ({L['vendor']}, {L.get('environment')}, {str(L.get('sha'))[:7]})" for L in lanes) if lanes else "Lanes: none yet", "",
           "| Journey | What the customer does | Status | Why |", "|---|---|---|---|"]
    out += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    if uncovered:
        out += ["", f"## Not covered by any journey ({len(uncovered)})", "", "| Kind | App | Route |", "|---|---|---|"]
        out += [f"| {k} | {a} | `{r}` |" for k, a, r in uncovered[:500]]
    return "\n".join(out) + "\n"

def self_test() -> int:
    J = {"app": "t", "journeys": [{"id": "signup", "title": "Sign up", "steps": [{"goto": "/signup"}], "covers": {"pages": ["/signup"], "api_routes": ["/api/signup"]}},
                                  {"id": "pay", "title": "Pay"}]}
    ev = ["shot.png"]
    def lane(name, vendor, status="pass", env="production", sha="abc1234", vps=VIEWPORTS, jid="signup"):
        return {"lane": name, "vendor": vendor, "environment": env, "sha": sha,
                "journeys": [{"id": jid, "viewport": v, "status": status, "evidence": ev} for v in vps]}
    inv = {"apps": [{"app": ".", "pages": [{"route": "/signup"}, {"route": "/orphan"}], "api_routes": [{"route": "/api/signup"}]}]}
    cases = [
        ("two vendors, all viewports, live sha -> PROVEN", [lane("claude", "anthropic"), lane("cursor", "cursor")], "abc1234", "PROVEN"),
        ("one vendor twice is not independent", [lane("claude", "anthropic"), lane("claude-2", "anthropic")], "abc1234", "PARTIAL"),
        ("missing mobile -> PARTIAL", [lane("claude", "anthropic"), lane("cursor", "cursor", vps=("desktop", "tablet"))], "abc1234", "PARTIAL"),
        ("staging only does not count", [lane("claude", "anthropic", env="staging"), lane("cursor", "cursor", env="staging")], "abc1234", "UNTESTED"),
        ("tested sha not live -> PARTIAL", [lane("claude", "anthropic"), lane("cursor", "cursor")], "fff9999", "PARTIAL"),
        ("pass vs fail -> DISAGREE", [lane("claude", "anthropic"), lane("cursor", "cursor", status="fail")], "abc1234", "DISAGREE"),
        ("pass without evidence does not count", [dict(lane("claude", "anthropic"), journeys=[{"id": "signup", "viewport": v, "status": "pass", "evidence": []} for v in VIEWPORTS]), lane("cursor", "cursor")], "abc1234", "PARTIAL"),
    ]
    ok = True
    for name, lanes, live, want in cases:
        got = verdict("signup", lanes, live)[0]
        good = got == want; ok &= good
        print(("PASS " if good else "FAIL ") + f"{name} (got {got})")
    rows, unc = build(J, cases[0][1], inv, "abc1234")
    good = [u[2] for u in unc] == ["/orphan"] and dict((r[0], r[2]) for r in rows)["pay"] == "UNTESTED"
    print(("PASS " if good else "FAIL ") + "uncovered page and untested journey reported"); ok &= good
    E = {"app": "t", "journeys": [{"id": "empty", "title": "Scaffolded, no steps", "draft": True, "steps": []}]}
    both = [lane("claude", "anthropic", jid="empty"), lane("cursor", "cursor", jid="empty")]
    good = build(E, both, None, "abc1234")[0][0][2] == "UNTESTED"
    print(("PASS " if good else "FAIL ") + "empty journey passed by two vendors is still UNTESTED (positive control)"); ok &= good
    with tempfile.TemporaryDirectory() as d:
        dp = Path(d); (dp / "j.json").write_text(json.dumps(J)); (dp / "r").mkdir()
        for i, L in enumerate(cases[0][1]): (dp / "r" / f"{i}.json").write_text(json.dumps(L))
        rc = cli(["--journeys", str(dp / "j.json"), "--results", str(dp / "r"), "--live-sha", "abc1234"])
        good = rc == 1  # 'pay' untested, so the gate must stay shut
        print(("PASS " if good else "FAIL ") + "gate exits 1 while any journey is unproven"); ok &= good
    return 0 if ok else 1

def cli(argv) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--journeys"); ap.add_argument("--results"); ap.add_argument("--inventory")
    ap.add_argument("--live-sha"); ap.add_argument("--out"); ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if not a.journeys or not Path(a.journeys).is_file():
        ap.print_usage(sys.stderr); return 2
    J = load(Path(a.journeys))
    lanes = [load(p) for p in sorted(Path(a.results).glob("*.json"))] if a.results and Path(a.results).is_dir() else []
    inv = load(Path(a.inventory)) if a.inventory and Path(a.inventory).is_file() else None
    rows, unc = build(J, lanes, inv, a.live_sha)
    md = render(J.get("app", "app"), rows, unc, lanes, a.live_sha)
    if a.out:
        Path(a.out).write_text(md)
    else:
        print(md)
    proven = all(r[2] in ("PROVEN", "OUT OF SCOPE") for r in rows) and rows and not unc
    return 0 if proven else 1

if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
