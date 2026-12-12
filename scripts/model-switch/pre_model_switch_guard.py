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

"ask" is deliberate for the terminal (source command or picker): an interactive
session gets a confirm dialog.

The desktop app sends its switches as source "sdk" and cannot show that dialog,
so an "ask" there was a silent refusal: every switch off Opus failed, including
the move to Sonnet the founder wanted (UNI-3630, 29/11/2026). From "sdk" the
guard now decides outright: a target in an approved family is allowed, any other
non-Opus target is denied with a reason the app can display. Approved families
default to "sonnet" (founder approval, 12/12/2026) and can be widened with
CLAUDE_SDK_APPROVED_FAMILIES, a comma-separated list.
"""
import json
import os
import re
import sys
from datetime import datetime

KEEP_FAMILY = os.environ.get("CLAUDE_KEEP_MODEL_FAMILY", "opus")
SDK_APPROVED = [f.strip().lower() for f in
                os.environ.get("CLAUDE_SDK_APPROVED_FAMILIES", "sonnet").split(",")
                if f.strip()]
# A Claude model id names its family as the component after "claude-":
# claude-sonnet-5-5, claude-sonnet-5-5[1m]. Matching that component, not any
# substring, keeps ids such as claude-not-sonnet-5-5 out of the approved list.
MODEL_FAMILY = re.compile(r"^claude-([a-z]+)(?:[-\[]|$)")
LOG = os.path.join(os.path.expanduser("~"), ".claude", "logs", "model-switches.log")


def log(line):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def decide(decision, reason):
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreModelSwitch",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }))
    return 0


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

    if src == "sdk":
        raw_to = data.get("to_model")
        if not isinstance(raw_to, str) or not raw_to.strip():
            return decide("deny", "The app sent no usable model id (%s); "
                                  "switch refused (UNI-3630)." % to)
        match = MODEL_FAMILY.match(raw_to.strip().lower())
        family = match.group(1) if match else None
        if family == KEEP_FAMILY or family in SDK_APPROVED:
            return decide("allow", "Approved switch from the app: %s -> %s." % (frm, to))
        allowed = " or ".join([KEEP_FAMILY] + SDK_APPROVED)
        return decide("deny", "The app may switch only to %s models; %s is not approved "
                              "(UNI-3630). Use the terminal to confirm another model."
                              % (allowed, to))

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
