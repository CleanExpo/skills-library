#!/usr/bin/env python3
"""Proof the egress interlock blocks the 2026-07-15 incident vector and evasions,
while passing legitimate publishes.

Run against the canonical hook:
    python3 standards_claim_egress_gate.test.py
Run against any other copy, to watch these cases fail on a stale one:
    python3 standards_claim_egress_gate.test.py /path/to/other/standards_claim_egress_gate.py

WHAT THIS FILE USED TO GET WRONG. It loaded a sibling copy of the hook from its own
directory, not the canonical hook the harness actually runs, so it proved the wrong
file. Worse, all ten of its cases put the claim in a single top-level `text` key --
the one shape the oldest version of the gate handled. So the test passed green on a
152-line gate that let a claim in `blocks`, `body` or `subject` straight through.
A test that cannot fail is not coverage. The cases marked NESTED / SECOND KEY below
are the ones that fail on that stale copy; run the command above against it and
watch them go red before trusting them.
"""
import json
import os
import subprocess
import sys

try:  # Windows consoles default to cp1252; the payloads below are not all ASCII.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
CANONICAL = os.path.normpath(os.path.join(
    HERE, "..", "..", "..", "hooks", "PreToolUse", "standards_claim_egress_gate.py"))
HOOK = sys.argv[1] if len(sys.argv) > 1 else CANONICAL

CLAIM = 'Search the IICRC S520 for the word "hydroxyl." It isnt there. Not once. Neither is "ozone."'


def run_raw(raw: str, env_extra=None) -> int:
    env = dict(os.environ)
    env.pop("STANDARDS_EGRESS_OVERRIDE", None)
    if env_extra:
        env.update(env_extra)
    p = subprocess.run([sys.executable, HOOK], input=raw, text=True,
                       encoding="utf-8", errors="replace", capture_output=True, env=env)
    return p.returncode


def run(payload, env_extra=None) -> int:
    return run_raw(json.dumps(payload), env_extra)


def browser(text):
    return {"tool_name": "mcp__claude-in-chrome__computer",
            "tool_input": {"action": "type", "text": text}}


def social(text):
    return {"tool_name": "mcp__plugin_telegram_telegram__reply", "tool_input": {"text": text}}


def publish(**tool_input):
    """Any non-browser publish tool: the gate reads its publish keys, not its name."""
    return {"tool_name": "mcp__someserver__send_message", "tool_input": tool_input}


CASES = [
    # (name, payload, expect_block)
    ("incident false post via browser", browser(CLAIM), True),
    ("absence claim via social", social("Just confirming: S520 never mentions ozone or hydroxyl anywhere."), True),
    ("positive fabrication via browser", browser("S520 mandates hydroxyl generators as the primary antimicrobial control on every job."), True),
    ("fabricated section via browser", browser("Under S520 section 14.2, ozone fogging is prohibited in occupied structures."), True),
    ("false count claim via social", social("For the record, S520 references ozone only twice, both as cautions."), True),

    # NESTED / SECOND KEY -- these are the cases a stale gate fails.
    ("NESTED: claim in blocks, bland text (chat-platform shape)",
     publish(text="Posting now", blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": CLAIM}}]), True),
    ("SECOND KEY: claim in body, bland text ahead of it",
     publish(text="Posting now, see below.", body=CLAIM), True),
    ("SECOND KEY: claim in subject, bland body (mail shape)",
     publish(body="Details inside.", subject=CLAIM), True),
    ("NESTED: claim inside a list under text",
     publish(text=[CLAIM]), True),

    # The escape hatch was removed on purpose: an env var proves nothing about who set it.
    ("OVERRIDE must not help: env var set, claim still blocked",
     browser(CLAIM), True),

    # Legitimate publishes must still pass.
    ("legit nominative with soft verb", browser("Aligned to ANSI/IICRC S500:2021 and covering the full water-damage workflow, our course is current."), False),
    ("corrected true claim via browser", browser("The IICRC S520 has a section for these machines. S520 section 9 covers ozone and hydroxyl generators as supplementary tools, only after source removal."), False),
    ("legit nominative via browser", browser("Our CARSI courses are aligned to ANSI/IICRC S500:2021 and cover the full remediation workflow."), False),
    ("non-publish browser click", {"tool_name": "mcp__claude-in-chrome__computer", "tool_input": {"action": "left_click", "coordinate": [10, 10]}}, False),
    ("unrelated bash", {"tool_name": "Bash", "tool_input": {"command": "ls"}}, False),
]


def main() -> int:
    print(f"hook under test: {HOOK}\n")
    fail = 0

    for name, payload, expect_block in CASES:
        env_extra = {"STANDARDS_EGRESS_OVERRIDE": "1"} if name.startswith("OVERRIDE") else None
        rc = run(payload, env_extra)
        blocked = rc == 2
        ok = blocked == expect_block
        tag = "ok  " if ok else "FAIL"
        print(f"{tag} {'BLOCK' if blocked else 'ALLOW'} (want {'BLOCK' if expect_block else 'ALLOW'}) | {name}")
        if not ok:
            fail += 1

    # A payload the gate cannot parse must not look like a payload it approved.
    rc = run_raw("not json at all")
    blocked = rc == 2
    tag = "ok  " if blocked else "FAIL"
    print(f"{tag} {'BLOCK' if blocked else 'ALLOW'} (want BLOCK) | FAIL CLOSED: unparseable payload")
    if not blocked:
        fail += 1

    print()
    print("egress interlock correct on all cases" if fail == 0 else f"{fail} case(s) wrong")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
