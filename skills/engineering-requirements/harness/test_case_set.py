#!/usr/bin/env python3
"""The eng-concurrency case set grows only by new held-out cases (Phill, 27/10/2026).

The 27/10 diagnostic showed one-run noise (0.2) as large as the KEEP bar with 10 held-out cases, so the held-out set
grows to at least 30. The 24 cases frozen on 26/10 (sha 31849c98...) stay byte-for-byte, and so does their split:
candidate c1b was drafted against that set. Every new case is held out, from a source group no original case uses,
so nothing a candidate could have seen moves into the scored set.

  test_case_set.py               check the shipped case file; exit 0 = PASS
  test_case_set.py --self-check  plant a new case that reuses an original group and require check() to refuse it
"""
import copy, hashlib, json, os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
CASES = os.path.join(HERE, "cases", "eng-concurrency.json")
README = os.path.join(HERE, "cases", "README.md")
FROZEN = os.path.join(HERE, "cases", "eng-concurrency.frozen-20261026.json")   # the 26/10 file, kept verbatim
FROZEN_SHA = "31849c98f8083bdbf93bcad9a4b0c5dbda3e987902cb68d1f12ce23aa1223f69"
MIN_HELD_OUT = 30
# An identifier has an underscore, a dot, or joins two words (camelCase lowered still has no space and is long);
# PLAIN lists the everyday words the first draft used, which made the contamination guard fire on any candidate.
IDENT = re.compile(r"[_.]|^[a-z][a-z0-9]{7,}$")
PLAIN = {"spool", "sent", "record", "held", "body", "retry", "ingest", "truncate", "ending", "interrupt",
         "crash", "crashes", "mutable", "rejection", "reuse", "surviving"}


def check(data, old):
    old_ids = [d["id"] for d in old["defects"]]
    by_id = {d["id"]: d for d in data["defects"]}
    assert len(by_id) == len(data["defects"]), "duplicate case ids"
    for d in old["defects"]:   # the original 24 are unchanged, split included
        assert by_id.get(d["id"]) == d, "original case %s changed" % d["id"]
        assert data["inputs"].get(d["input"]) == old["inputs"][d["input"]], "original input %s changed" % d["input"]
    new = [d for d in data["defects"] if d["id"] not in old_ids]
    old_groups = {d["source_group"] for d in old["defects"]}
    groups = {d["source_group"] for d in new}
    assert not (groups & old_groups), "a new case reuses an original source group: %s" % sorted(groups & old_groups)
    for d in new:
        assert d.get("held_out") is True, "new case %s is not held out" % d["id"]
        assert d.get("expected_seat") == "eng-concurrency", d["id"]
        assert str(d.get("source", "")).strip(), "new case %s cites no source" % d["id"]
        assert d.get("input") in data["inputs"], "new case %s points at a missing input" % d["id"]
        assert "/private/tmp" not in d["source"], "new case %s cites a source that is lost on reboot" % d["id"]
        fixture = data["inputs"][d["input"]].lower()
        for t in d["must_include"]:   # a code identifier from the fixture, never an everyday word (27/10 contamination check)
            assert t.lower() in fixture, "new case %s must_include %r is not in its fixture" % (d["id"], t)
            assert IDENT.search(t) and t.lower() not in PLAIN, "new case %s must_include %r is not an identifier" % (d["id"], t)
    held = sum(1 for d in data["defects"] if d["held_out"])
    assert held >= MIN_HELD_OUT, "only %d held-out cases, need %d" % (held, MIN_HELD_OUT)
    return held, len(new)


def main():
    raw_frozen = open(FROZEN, "rb").read()
    assert hashlib.sha256(raw_frozen).hexdigest() == FROZEN_SHA, "the kept 26/10 file is not the frozen one"
    old = json.loads(raw_frozen)
    if "--self-check" in sys.argv:
        data = json.load(open(CASES))
        bad = copy.deepcopy(data)
        planted = dict(copy.deepcopy(next(d for d in bad["defects"] if d["id"] not in {o["id"] for o in old["defects"]})),
                       id="PLANTED", source_group=old["defects"][0]["source_group"])
        bad["defects"].append(planted)
        try:
            check(bad, old)
        except AssertionError:
            print("self-check: a reused original group is refused")
            return 0
        print("self-check FAILED: a new case reusing an original group was accepted")
        return 1
    raw = open(CASES, "rb").read()
    held, added = check(json.loads(raw), old)
    sha = hashlib.sha256(raw).hexdigest()
    assert sha in open(README).read(), "README does not record the case file's sha256 %s" % sha
    print("case set PASS: %d held out, %d new cases, sha %s" % (held, added, sha[:12]))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as e:
        print("case set FAIL: %s" % e)
        sys.exit(1)
