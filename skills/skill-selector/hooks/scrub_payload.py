#!/usr/bin/env python3
"""Turn a captured Claude Code hook payload into a committable fixture.

Every leaf value becomes a typed placeholder ("<str>", "<int>", "<float>", "<bool>",
"<null>"). Only key names and the values of hook_event_name and tool_name stay
literal, so the fixture keeps the payload's shape and nothing captured at run time
(session id, paths, prompt ids, skill names, error text) can reach the repository.

Usage: scrub_payload.py <captured.json> > fixture.json
Exit 2 if the input is not one JSON object.
"""
import json
import sys

LITERAL = {"hook_event_name", "tool_name"}


def placeholder(v):
    if v is None:
        return "<null>"
    if isinstance(v, bool):
        return "<bool>"
    if isinstance(v, int):
        return "<int>"
    if isinstance(v, float):
        return "<float>"
    return "<str>"


def scrub(v):
    if isinstance(v, dict):
        return {k: scrub(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        return [scrub(x) for x in v]
    return placeholder(v)


def scrub_payload(data):
    """Top-level hook_event_name and tool_name keep their string values; all else is typed."""
    out = scrub(data)
    for k in LITERAL:
        if isinstance(data.get(k), str):
            out[k] = data[k]
    return out


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("usage: scrub_payload.py <captured.json>\n")
        return 2
    try:
        with open(argv[1], encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        sys.stderr.write("scrub_payload: input is not readable JSON\n")
        return 2
    if not isinstance(data, dict):
        sys.stderr.write("scrub_payload: input is not a JSON object\n")
        return 2
    sys.stdout.write(json.dumps(scrub_payload(data), indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
