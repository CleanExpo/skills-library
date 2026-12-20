#!/usr/bin/env python3
"""Seed docs/journeys/journeys.json from an inventory, one DRAFT journey per app area.

Every page and API route lands in exactly one draft journey, grouped by the first part of
its path (/jobs/new and /api/jobs/[id] both land in "jobs"), so the coverage list starts
complete. Drafts have no steps, and matrix.py treats a journey with no steps as UNTESTED,
so a scaffold can never be mistaken for proof. A person or lane then writes real steps
area by area and removes "draft".

Usage:
  scaffold.py --inventory docs/journeys/inventory.json --out docs/journeys/journeys.json [--app NAME]
  scaffold.py --self-test
Exit: 0 written; 2 bad input; refuses to overwrite an existing journeys file.
"""
import argparse, json, re, sys, tempfile
from collections import defaultdict
from pathlib import Path


def area(route: str) -> str:
    parts = [p for p in route.split("/") if p and not p.startswith(("[", "("))]
    if parts and parts[0] == "api":
        parts = parts[1:]
    return re.sub(r"[^a-z0-9-]", "-", parts[0].lower()) if parts else "home"


def scaffold(inv: dict, app: str) -> dict:
    groups = defaultdict(lambda: {"pages": set(), "api_routes": set()})
    for a in inv["apps"]:
        for p in a.get("pages", []):
            groups[area(p["route"])]["pages"].add(p["route"])
        for r in a.get("api_routes", []):
            groups[area(r["route"])]["api_routes"].add(r["route"])
    roles = sorted({r for a in inv["apps"] for r in a.get("roles", [])})
    return {
        "app": app,
        "health_url": "TODO: the production URL that reports the deployed commit",
        "roles": [{"id": r.lower(), "login": {"url": "/login", "env_user": f"AUDIT_{r.upper()}_EMAIL",
                                              "env_pass": f"AUDIT_{r.upper()}_PASSWORD"}} for r in roles],
        "journeys": [{"id": f"area-{k}", "title": f"Draft: everything a customer does in {k}", "draft": True,
                      "steps": [], "covers": {"pages": sorted(v["pages"]), "api_routes": sorted(v["api_routes"])}}
                     for k, v in sorted(groups.items())],
    }


def self_test() -> int:
    inv = {"apps": [{"roles": ["ADMIN"], "pages": [{"route": "/"}, {"route": "/jobs/[id]"}, {"route": "/(m)/pricing"}],
                     "api_routes": [{"route": "/api/jobs"}, {"route": "/api/[x]/y"}]}]}
    j = scaffold(inv, "t")
    ids = {x["id"]: x for x in j["journeys"]}
    covered = sum(len(x["covers"]["pages"]) + len(x["covers"]["api_routes"]) for x in j["journeys"])
    checks = [
        ("page and api of one area share a journey", ids["area-jobs"]["covers"] == {"pages": ["/jobs/[id]"], "api_routes": ["/api/jobs"]}),
        ("route groups and params skipped", "area-pricing" in ids and "area-y" in ids),
        ("root page lands in home", ids["area-home"]["covers"]["pages"] == ["/"]),
        ("everything covered exactly once", covered == 5),
        ("every journey is a draft with no steps", all(x["draft"] and x["steps"] == [] for x in j["journeys"])),
    ]
    ok = True
    for name, good in checks:
        print(("PASS " if good else "FAIL ") + name); ok &= good
    return 0 if ok else 1


def main() -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--inventory"); a.add_argument("--out"); a.add_argument("--app"); a.add_argument("--self-test", action="store_true")
    x = a.parse_args()
    if x.self_test:
        return self_test()
    if not (x.inventory and x.out):
        a.print_usage(); return 2
    out = Path(x.out)
    if out.exists():
        print(f"{out} exists; not overwriting written journeys", file=sys.stderr); return 2
    inv = json.loads(Path(x.inventory).read_text())
    j = scaffold(inv, x.app or inv.get("repo", "app"))
    out.parent.mkdir(parents=True, exist_ok=True); out.write_text(json.dumps(j, indent=1) + "\n")
    print(f"{len(j['journeys'])} draft journeys written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
