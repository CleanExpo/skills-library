#!/usr/bin/env python3
"""Lightweight existing UserPromptSubmit hook: route design work to real SDA QA.

No network calls, generated files, model credits, or blanket stop hooks.
Only emits extra context for design/visual/media prompts.
"""
import json
import re
import sys

PATTERN = re.compile(
    r"\b(?:SDA|UX|UI|visual|design|website|webpage|landing page|"
    r"business card|animation|motion design|video|render|playwright|"
    r"brand film|prototype|interface|screenshots?)\b", re.I
)
CONTEXT = (
    "SDA VISUAL QUALITY REQUIREMENT: existing visual-qa and design-approve "
    "skills on this MacBook now require real Playwright Chromium mobile/tablet/"
    "desktop screenshots, actual-video frame inspection when relevant, "
    "frozen SHA-256 baselines, substantive visual critique and a different "
    "independent challenger. Do NOT equate a green technical test with polished "
    "design. Before public or commercial design approval, run "
    "~/.claude/skills/visual-qa/scripts/sda_evidence_gate.py "
    "<evidence-dir>/SDA_EVIDENCE_MANIFEST.json --release; HOLD without "
    "real approvals, verified rights and exact-version founder acceptance. "
    "Current overlay is MacBook-local until canonical skills-library sync."
)


def route(payload):
    prompt = payload.get("prompt", payload.get("user_prompt", ""))
    if isinstance(prompt, str) and PATTERN.search(prompt[:12000]):
        return {"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": CONTEXT}}
    return None


def main():
    try:
        data = json.load(sys.stdin)
        if isinstance(data, dict):
            result = route(data)
            if result:
                print(json.dumps(result))
    except (ValueError, OSError):
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
