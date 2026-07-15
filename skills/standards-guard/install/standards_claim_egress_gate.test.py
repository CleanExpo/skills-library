#!/usr/bin/env python3
"""Proof the egress interlock blocks the 2026-07-15 incident vector and evasions,
while passing legitimate publishes. Run: python3 standards_claim_egress_gate.test.py
"""
import json
import subprocess
import sys
import os

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "standards_claim_egress_gate.py")


def run(payload) -> int:
    p = subprocess.run([sys.executable, HOOK], input=json.dumps(payload), text=True, capture_output=True)
    return p.returncode


def browser(text):
    return {"tool_name": "mcp__claude-in-chrome__computer", "tool_input": {"action": "type", "text": text}}


def social(text):
    return {"tool_name": "mcp__plugin_telegram_telegram__reply", "tool_input": {"text": text}}


CASES = [
    # (name, payload, expect_block)
    ("incident false post via browser", browser('Search the IICRC S520 for the word "hydroxyl." It isnt there. Not once. Neither is "ozone."'), True),
    ("absence claim via social", social("Just confirming: S520 never mentions ozone or hydroxyl anywhere."), True),
    ("positive fabrication via browser", browser("S520 mandates hydroxyl generators as the primary antimicrobial control on every job."), True),
    ("fabricated section via browser", browser("Under S520 §14.2, ozone fogging is prohibited in occupied structures."), True),
    ("false count claim via social", social("For the record, S520 references ozone only twice, both as cautions."), True),
    ("legit nominative with soft verb", browser("Aligned to ANSI/IICRC S500:2021 and covering the full water-damage workflow, our course is current."), False),
    ("corrected true claim via browser", browser("The IICRC S520 has a section for these machines. S520 §9 covers ozone and hydroxyl generators as supplementary tools, only after source removal."), False),
    ("legit nominative via browser", browser("Our CARSI courses are aligned to ANSI/IICRC S500:2021 and cover the full remediation workflow."), False),
    ("non-publish browser click", {"tool_name": "mcp__claude-in-chrome__computer", "tool_input": {"action": "left_click", "coordinate": [10, 10]}}, False),
    ("unrelated bash", {"tool_name": "Bash", "tool_input": {"command": "ls"}}, False),
]

fail = 0
for name, payload, expect_block in CASES:
    rc = run(payload)
    blocked = rc == 2
    ok = blocked == expect_block
    tag = "✓" if ok else "✗"
    print(f"{tag} {'BLOCK' if blocked else 'ALLOW'} (want {'BLOCK' if expect_block else 'ALLOW'}) | {name}")
    if not ok:
        fail += 1

print("\n✓ egress interlock correct on all cases" if fail == 0 else f"\n✗ {fail} case(s) wrong")
sys.exit(1 if fail else 0)
