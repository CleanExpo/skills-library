#!/usr/bin/env python3
"""SessionStart hook: put Phill's house doctrine in front of every session.

WHY THIS EXISTS. Phill, 23/10/2026: "I dont want Claudes Designs, and Model
Knowledge.. I need our thoughts and patterns to be running this project and all
my projects." The 2nd Brain wiki held those patterns, but nothing made a
session read them, so every run started from model defaults. This hook injects
the doctrine page once per session start (and again after compaction), the way
Lovable keeps its "Knowledge" always in context.

FAIL LOUD. A missing or unreadable doctrine must never look like an empty one:
the session is told the doctrine is UNAVAILABLE and where it looked.
"""
import json
import os
import sys

DEFAULT_PATH = os.path.join(
    os.path.expanduser("~"), "2nd Brain", "2nd Brain", "Wiki", "nexus-doctrine.md"
)
# Kept under Lovable's 10,000-character knowledge field; a bigger file is
# truncated with a visible marker, never silently.
MAX_CHARS = 10000


def build_context(path):
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        return (
            "NEXUS DOCTRINE UNAVAILABLE: could not read %s (%s). Do not treat "
            "this as an empty doctrine. Tell Phill the doctrine did not load, "
            "and ground creative or product work in the project's 2nd Brain "
            "wiki page before using model defaults." % (path, exc.__class__.__name__)
        )
    if not text.strip():
        return "NEXUS DOCTRINE UNAVAILABLE: %s is empty." % path
    note = ""
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS]
        note = "\n[DOCTRINE TRUNCATED at %d characters; read %s for the rest]" % (
            MAX_CHARS,
            path,
        )
    return (
        "# Nexus doctrine (Phill's own rules; these override model defaults)\n"
        "Source: %s\n\n%s%s" % (path, text, note)
    )


def main():
    path = os.environ.get("NEXUS_DOCTRINE_PATH", DEFAULT_PATH)
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": build_context(path),
        }
    }
    sys.stdout.write(json.dumps(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())
