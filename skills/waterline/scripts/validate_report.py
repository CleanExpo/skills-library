#!/usr/bin/env python3
"""Validate a challenge report against challenge-schema.json. Exit 0 = valid.

    validate_report.py <schema.json> <report.json>

WHY THIS EXISTS AS A FILE. challenge.sh's pass boundary is "the challenger returned a
report that satisfies the schema". Two weaker spellings of that check have already been
caught in review: `json.load()` alone (`{}` parses, and anchor.py reads absent
blocking_findings as zero findings), then required-key PRESENCE alone (a payload with all
six keys but `verdict: "NOT-A-VERDICT"` and `blocking_findings: {}` still cleared). Both
minted the zero-anchored-findings clearance the gate exists to withhold. The lesson is
that a partial validator reads exactly like a real one from the outside, so the contract
is enforced once, here, against the schema file itself.

Deliberately not `jsonschema`: this repo's scripts are stdlib-only, and a challenge round
must not fail because a machine is missing a package. Supports precisely the constructs
challenge-schema.json uses — type, required, properties, additionalProperties, items,
enum — and REFUSES a schema containing anything else rather than ignoring it, because a
keyword silently skipped is how a validator stops validating.

Prints one line of errors on stderr; prints nothing when valid.
"""

from __future__ import annotations

import json
import sys

KNOWN = {"type", "required", "properties", "additionalProperties", "items", "enum"}

CHECK = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    # bool is a subclass of int in Python; `true` is not an integer here.
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
}


def check_schema(schema, path="schema") -> list[str]:
    """Walk the WHOLE schema up front and refuse any keyword this validator does not
    implement.

    Deliberately separate from validate(). Checking keywords during validation only
    inspects the branches the document happens to reach, so an unsupported keyword under
    `items` went unnoticed whenever the array was empty — the schema looked enforced and
    was not. The schema is a fixed, tiny file; walk all of it, always.
    """
    if not isinstance(schema, dict):
        return [f"{path}: schema node is not an object"]
    errs = [f"{path}: unsupported keyword(s) {sorted(set(schema) - KNOWN)} — this "
            f"validator would silently skip them, so it refuses instead"] \
        if set(schema) - KNOWN else []
    if schema.get("type") not in (None, *CHECK):
        errs.append(f"{path}: unsupported type {schema['type']!r}")
    for k, sub in schema.get("properties", {}).items():
        errs += check_schema(sub, f"{path}.properties.{k}")
    if "items" in schema:
        errs += check_schema(schema["items"], f"{path}.items")
    return errs


def validate(node, schema, path="report") -> list[str]:
    errs: list[str] = []
    t = schema.get("type")
    if t and not CHECK[t](node):
        return [f"{path}: expected {t}, got {type(node).__name__}"]

    if "enum" in schema and node not in schema["enum"]:
        errs.append(f"{path}: {node!r} is not one of {schema['enum']}")

    if t == "object":
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in node:
                errs.append(f"{path}.{k}: required key missing")
        if schema.get("additionalProperties") is False:
            for k in node:
                if k not in props:
                    errs.append(f"{path}.{k}: unexpected key")
        for k, sub in props.items():
            if k in node:
                errs += validate(node[k], sub, f"{path}.{k}")

    if t == "array" and "items" in schema:
        for i, v in enumerate(node):
            errs += validate(v, schema["items"], f"{path}[{i}]")

    return errs


def main() -> int:
    try:
        schema = json.load(open(sys.argv[1]))
        report = json.load(open(sys.argv[2]))
    except (OSError, json.JSONDecodeError, IndexError) as e:
        print(f"unreadable: {e}", file=sys.stderr)
        return 2

    errs = check_schema(schema) or validate(report, schema)
    if errs:
        # ONE line, always. The caller embeds this in a `CLASS=NO_VERDICT reason=...`
        # line that it parses by line, and error text quotes attacker-chosen JSON keys —
        # a key containing a newline was demonstrated injecting a second, forged
        # `CLASS=VERDICT` line. Collapsing all whitespace closes that, at the source.
        print(" ".join("; ".join(errs[:6]).split())[:400], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
