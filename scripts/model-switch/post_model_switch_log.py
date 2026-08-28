#!/usr/bin/env python3
"""PostModelSwitch recorder: make every model change visible, including the
ones nothing else can see.

This is the only event that observes source "auto" (automatic fallback or
other programmatic change) and "resume" (model restored while resuming a
session). PreModelSwitch never sees those, so a silent downgrade can be
recorded here but not blocked anywhere.

Contract (Claude Code 2.1.251):
  stdin  JSON: from_model, to_model, requested_model, source, context_tokens,
               prompt_cache_warm, cache_ttl, estimated_cache_write_usd, pricing
  stdout JSON: hookSpecificOutput.additionalContext reaches the model on the
               next request the new model serves
"""
import json
import os
import sys
from datetime import datetime

SILENT_SOURCES = ("auto", "resume")
LOG = os.path.join(os.path.expanduser("~"), ".claude", "logs", "model-switches.log")


def log(line):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def main():
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    data = json.loads(raw) if raw.strip() else {}

    frm = str(data.get("from_model") or "?")
    to = str(data.get("to_model") or "?")
    src = str(data.get("source") or "?")
    tokens = data.get("context_tokens")
    usd = data.get("estimated_cache_write_usd")

    stamp = datetime.now().isoformat(timespec="seconds")
    log("%s\tPOST\t%s\t%s -> %s\ttokens=%s\trecache_usd=%s"
        % (stamp, src, frm, to, tokens, usd))

    note = "Model changed: %s -> %s (source: %s)." % (frm, to, src)
    if src in SILENT_SOURCES:
        note += (" This was not a requested switch. Tell the user you are now"
                 " running on %s before continuing." % to)

    print(json.dumps({
        "systemMessage": note,
        "hookSpecificOutput": {
            "hookEventName": "PostModelSwitch",
            "additionalContext": note,
        }
    }))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # never wedge a session on a recorder bug
        sys.stderr.write("post_model_switch_log: %s\n" % exc)
        sys.exit(1)
