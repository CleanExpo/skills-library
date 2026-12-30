#!/usr/bin/env python3
"""Validate the standards register. Exit 0 = valid, 1 = invalid. --self-test proves it fails on broken input."""
import json, sys, copy, pathlib
REQ = ["id","family","title","publisher","edition","jurisdiction","licence","governs","source_url","verified_on","edition_status","cited_in_restoreassist"]
STATUS = {"VERIFIED","UNVERIFIED","CODE-RECORDED","FOUNDER-RULED","PLACEHOLDER"}
DEFAULT = pathlib.Path(__file__).resolve().parent.parent / "references" / "standards-register-v0.json"

def errors(doc):
    out, seen = [], set()
    if not doc.get("sourcing_rule"): out.append("missing sourcing_rule")
    ents = doc.get("entries") or []
    if not ents: out.append("no entries")
    for i, e in enumerate(ents):
        tag = e.get("id", f"#{i}")
        for k in REQ:
            if k not in e: out.append(f"{tag}: missing {k}")
        if tag in seen: out.append(f"{tag}: duplicate id")
        seen.add(tag)
        if e.get("jurisdiction") not in ("AU","NZ","both"): out.append(f"{tag}: bad jurisdiction")
        st = e.get("edition_status")
        if st not in STATUS: out.append(f"{tag}: bad edition_status")
        if st == "VERIFIED" and not e.get("verified_on"): out.append(f"{tag}: VERIFIED without verified_on")
        if st != "VERIFIED" and e.get("verified_on"): out.append(f"{tag}: verified_on set but not VERIFIED")
        if not str(e.get("source_url","")).startswith("https://"): out.append(f"{tag}: source_url not https")
        lic = str(e.get("licence",""))
        if lic.startswith("paid") and "clause numbers only" not in lic: out.append(f"{tag}: paid entry lacks clause-only rule")
        if not e.get("governs"): out.append(f"{tag}: governs empty")
        if "text" in e or "excerpt" in e: out.append(f"{tag}: stores standard text")
    ids = {e.get("id") for e in ents}
    for need in ("iicrc-s500","carsi-course-material"):
        if need not in ids: out.append(f"missing required entry {need}")
    s500 = next((e for e in ents if e.get("id")=="iicrc-s500"), {})
    if "2021" in str(s500.get("edition","")): out.append("iicrc-s500: edition must be S500:2025 (founder ruling)")
    return out

def self_test(doc):
    cases = {
      "missing field": lambda d: d["entries"][0].pop("licence"),
      "duplicate id": lambda d: d["entries"].append(copy.deepcopy(d["entries"][0])),
      "S500:2021": lambda d: d["entries"][0].__setitem__("edition","S500:2021"),
      "stored text": lambda d: d["entries"][1].__setitem__("text","..."),
      "verified without date": lambda d: d["entries"][1].update(edition_status="VERIFIED", verified_on=None),
      "no CARSI": lambda d: d.__setitem__("entries",[e for e in d["entries"] if e["id"]!="carsi-course-material"]),
    }
    assert not errors(doc), "baseline register must be valid"
    for name, mut in cases.items():
        d = copy.deepcopy(doc); mut(d)
        if not errors(d): print(f"SELF-TEST FAIL: {name} not caught"); return 1
    print(f"self-test ok: {len(cases)} broken registers rejected"); return 0

if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--self-test"]
    doc = json.load(open(args[0] if args else DEFAULT))
    if "--self-test" in sys.argv: sys.exit(self_test(doc))
    errs = errors(doc)
    for x in errs: print("ERROR", x)
    print(f"{len(doc.get('entries',[]))} entries, {len(errs)} errors")
    sys.exit(1 if errs else 0)
