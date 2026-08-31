#!/usr/bin/env python3
"""Proves the phone approval gate fails CLOSED on a payload it cannot read.

Before this guard, read_hook_payload() returned {} for empty stdin and
{"_raw": ...} for malformed stdin. pretooluse_gate then read tool_name as
"unknown", tier_classifier put "unknown" below GATE_TIER, and the call was
auto-allowed with `tier-gate: L2 auto-allowed (non-bash tool: unknown)` on
stderr and exit 0. An approval gate permitted a payload it never parsed.
Found by independent review 2026-08-29.

Every case asserts on the gate's EXIT CODE, and the permit case is present on
purpose: if the gate only ever blocked, the block cases would prove nothing.
Run: python hooks/phone/test_payload_gate.py
"""
import json
import subprocess
import sys
import pathlib

GATE = pathlib.Path(__file__).resolve().parent / "pretooluse_gate.py"
BLOCK, PERMIT = 2, 0


def run(stdin_text):
    r = subprocess.run([sys.executable, str(GATE)], input=stdin_text,
                       text=True, capture_output=True, timeout=60)
    return r.returncode, (r.stderr or "")


CASES = [
    ("malformed JSON",        "{not-json",             BLOCK),
    ("empty stdin",           "",                      BLOCK),
    ("whitespace only",       "   \n  ",               BLOCK),
    ("valid JSON, not object", "[1, 2, 3]",            BLOCK),
    ("valid JSON string",     '"just a string"',       BLOCK),
    # Must still permit ordinary work, or the gate gets switched off.
    ("benign bash call",      json.dumps({"session_id": "t", "tool_name": "Bash",
                                          "tool_input": {"command": "ls"}}), PERMIT),
]

failures = []
blocks = permits = 0
for name, stdin_text, want in CASES:
    rc, err = run(stdin_text)
    if rc == BLOCK:
        blocks += 1
    if rc == PERMIT:
        permits += 1
    ok = rc == want
    if not ok:
        failures.append(f"{name}: expected {want}, got {rc} -- stderr={err.strip()[:160]!r}")
    print(f"{'OK ' if ok else 'BAD'} {'BLOCK' if rc == BLOCK else 'PERMIT' if rc == PERMIT else rc}"
          f" (want {'BLOCK' if want == BLOCK else 'PERMIT'}) | {name}")

# A blocked call must SAY why. A silent block is as opaque as a silent pass.
rc, err = run("{not-json")
if "unreadable" not in err.lower():
    failures.append("the block was silent: stderr never said the payload was unreadable")

if not blocks:
    failures.append("the gate never blocked -- these controls prove nothing")
if not permits:
    failures.append("the gate never permitted -- it would just be switched off")

for f in failures:
    print("FAIL " + f)
print(f"{len(CASES) - len([f for f in failures if ': expected' in f])}/{len(CASES)} cases correct "
      f"({permits} permits and {blocks} blocks observed)")
sys.exit(1 if failures else 0)
