#!/usr/bin/env python3
"""Validate the Finishing Engine question bank and label schema.

Exit 0 when every rule holds; exit 1 naming each breach. --self-test proves the
checker fails on a broken bank (a check never seen to fail is not a control).
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

REFS = Path(__file__).resolve().parent.parent / "references"
TYPES = {"yes_no", "choice", "score"}
REQUIRED = ("id", "element_type", "question", "type", "options", "clauseRef", "source", "evidence_needed")


def check(bank: list, schema: dict) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()
    for i, q in enumerate(bank):
        where = q.get("id", f"#{i}")
        for key in REQUIRED:
            if key not in q:
                errors.append(f"{where}: missing {key}")
        if q.get("id") in seen:
            errors.append(f"{where}: duplicate id")
        seen.add(q.get("id"))
        if q.get("type") not in TYPES:
            errors.append(f"{where}: type must be one of {sorted(TYPES)}")
        opts = q.get("options")
        if not isinstance(opts, list) or len(opts) < 2:
            errors.append(f"{where}: needs at least two options")
        ref = q.get("clauseRef")
        if ref is not None and (not isinstance(ref, str) or "§" not in ref):
            errors.append(f"{where}: clauseRef must be null or a cited clause containing §")
    req = set(schema.get("required", []))
    props = schema.get("properties", {})
    if "pii_redacted" not in req or props.get("pii_redacted", {}).get("const") is not True:
        errors.append("schema: pii_redacted must be required and const true")
    if "storage" not in req or props.get("storage", {}).get("const") != "local":
        errors.append("schema: storage must be required and const 'local'")
    return errors


def load() -> tuple[list, dict]:
    bank = json.loads((REFS / "question-bank-v0.json").read_text())
    schema = json.loads((REFS / "label-schema-v0.json").read_text())
    return bank, schema


def self_test() -> int:
    bank, schema = load()
    if check(bank, schema):
        print("SELF-TEST FAILED: the real bank should pass first")
        return 1
    broken_bank = copy.deepcopy(bank)
    broken_bank[0]["type"] = "free_text"
    broken_bank[1]["clauseRef"] = "made up"
    broken_schema = copy.deepcopy(schema)
    broken_schema["properties"]["storage"]["const"] = "cloud"
    found = check(broken_bank, broken_schema)
    if len(found) < 3:
        print(f"SELF-TEST FAILED: expected 3 breaches, got {found}")
        return 1
    print("self-test ok: checker fails on a broken bank and schema")
    return 0


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    bank, schema = load()
    errors = check(bank, schema)
    for e in errors:
        print(f"FAIL {e}")
    print(f"{len(bank)} questions, {sum(q.get('clauseRef') is not None for q in bank)} cited, {len(errors)} breach(es)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
