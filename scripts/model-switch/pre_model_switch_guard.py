#!/usr/bin/env python3
"""PreModelSwitch guard: require confirmation before leaving the Opus family.

Claude Code sends this event only for source in (command, picker, sdk).
Automatic fallback (source "auto") and session resume (source "resume") are
NOT routed here - they reach PostModelSwitch only, which cannot block.
So this guard covers deliberate switches, never silent ones.

Contract (Claude Code 2.1.251):
  stdin  JSON: from_model, to_model, requested_model, source, context_tokens,
               prompt_cache_warm, cache_ttl, estimated_cache_write_usd, pricing
  stdout JSON: hookSpecificOutput.permissionDecision = allow | deny | ask
  exit 0 with no stdout -> switch proceeds with built-in behaviour

"ask" is deliberate: an interactive session gets a confirm dialog, a headless
session refuses instead. One rule covers attended and unattended runs.
"""
import json
import os
import sys
from datetime import datetime

KEEP_FAMILY = os.environ.get("CLAUDE_KEEP_MODEL_FAMILY", "opus")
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
    warm = data.get("prompt_cache_warm")
    tokens = data.get("context_tokens")
    usd = data.get("estimated_cache_write_usd")

    stamp = datetime.now().isoformat(timespec="seconds")
    log("%s\tPRE\t%s\t%s -> %s\tcache_warm=%s\ttokens=%s\trecache_usd=%s"
        % (stamp, src, frm, to, warm, tokens, usd))

    if KEEP_FAMILY in to.lower():
        return 0

    reason = (
        "Leaving the %s family: %s -> %s (source: %s). "
        "Re-caching %s tokens costs about $%s. Confirm this is intended."
        % (KEEP_FAMILY, frm, to, src, tokens, usd)
    )
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreModelSwitch",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }
    }))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # never wedge a session on a guard bug
        sys.stderr.write("pre_model_switch_guard: %s\n" % exc)
        sys.exit(1)
