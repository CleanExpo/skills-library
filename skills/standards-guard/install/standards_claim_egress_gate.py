#!/usr/bin/env python3
"""PreToolUse egress interlock — standards-claim gate (2026-07-15 incident).

THE FAILURE. A CARSI brand post nearly published "Search the IICRC S520 for the
word 'hydroxyl' — it isn't there. Not once. Neither is 'ozone'." FALSE: S520:2024
§9.1.7 "Ozone Gas and Other Antimicrobial Devices" names both. It came from a web
scrape, was self-tagged unverified, and the orchestrator stripped that caveat.

WHY A HOOK, NOT A DOCUMENT. Every softer control (CI regex, skill checklists,
memory) either guards a surface the failure bypassed (repo files vs a browser
composer) or is prose the orchestrator can rewrite away. This gate inspects the
ACTUAL content of a publish tool-call at the moment it fires, mechanically, and
FAILS CLOSED — the orchestrator's intent is irrelevant. It is the egress interlock
the adversarial review named as the only real fix.

CONTRACT. Reads the tool-call JSON on stdin. If the outgoing content makes a
standards claim that is an ABSENCE claim, or asserts content without citing a
section that exists in the licensed index, it BLOCKS (exit 2). A verified,
section-cited claim passes. A human override is an explicit, logged decision
(set STANDARDS_EGRESS_OVERRIDE=1 for one action) — never a silent strip.

SCOPE (honest). Guards agent-driven publish tool-calls on this harness: the
claude-in-chrome browser composer (the incident vector) and social/publish MCPs.
It does not police a human posting by hand (not the risk) or a publish primitive
outside the matcher. Ships cross-machine via install-standards-egress-gate.py.
"""
from __future__ import annotations
import json
import os
import re
import sys

# Licensed section index — top-level sections that EXIST (mirror of the owner's
# LICENSED standards, RestoreAssist lib/standards/s520-sections.ts / s500).
VALID_SECTIONS = {
    "S520": set(str(n) for n in range(1, 14)),   # §1–13
    "S500": set(str(n) for n in range(1, 15)),   # §1–14
}

STD_STRICT = re.compile(r"\b(?:ANSI/)?(?:IICRC[\s-]*)?S\s?5\d0\b|\bthe standard\b", re.I)
SEARCH_GIMMICK = re.compile(r"\bsearch(?:ing)?\s+(?:the\s+)?(?:ANSI/)?(?:IICRC[\s-]*)?S\s?5\d0\b[^.\n]{0,30}\bfor\b", re.I)
CLAIM_VERB = re.compile(
    r"\b(?:mention|contain|say|state|reference|address|cover|include|list|require|mandate|prohibit|ban|forbid|permit|allow|specif|stipulate|dictate|define|treat|classif|omit|lack|ignore|exclude)(?:s|es|ed|d|ing|y|ies)?\b"
    r"|\bis\s+silent\b|\bdoes\s*n['o]t\b|\bdoesn'?t\b|\bnever\b|\bno\s+(?:mention|reference|occurrence)\b|\bzero\b|\bonly\s+(?:once|twice|\d)\b|\bout\s+of\s+scope\b",
    re.I,
)
ABSENCE = re.compile(
    r"\b(?:does\s*n['o]t|doesn'?t|do\s*n['o]t|don'?t|never|is\s+silent|are\s+silent|no\s+(?:mention|reference|occurrence|instance)|zero\s+(?:mention|reference|occurrence|instance)|not\s+(?:found|mentioned|present|listed|referenced)\s+in|nowhere\s+in|out\s+of\s+scope|isn'?t\s+(?:there|in\b)|not\s+a\s+single)\b",
    re.I,
)
SECTION_CITE = re.compile(r"(?:§|section)\s?(\d{1,2})(?:\.\d+)*", re.I)
# STRONG assertion of regulatory content — unambiguously claims what the standard
# itself requires/prohibits/says. Soft verbs (cover/include/reference/treat/list)
# are excluded: they appear in legit nominative copy ("aligned to S500 and covering
# the workflow") and would false-positive the uncited-claim rule at the egress moment.
STRONG_ASSERT = re.compile(
    r"\b(?:require|mandate|prohibit|forbid|ban|permit|allow|specif|stipulate|dictate)(?:s|es|ed|d|ing|y|ies)?\b|\b(?:states?|says?)\s+that\b",
    re.I,
)
# A numeric/count assertion about the standard ("references it only twice",
# "mentions X 3 times") is a false-positive-count evasion — block if uncited.
COUNT_CLAIM = re.compile(r"\b(?:only\s+)?(?:once|twice|\d+\s+times?)\b|\bonly\s+\d+\b", re.I)


def which_standard(text: str):
    m = re.search(r"\bS\s?5(\d)0\b", text, re.I)
    return f"S5{m.group(1)}0" if m else None


def evaluate_line(text: str):
    if not STD_STRICT.search(text):
        return None
    if SEARCH_GIMMICK.search(text):
        return ('The "search the standard for the word X" framing is banned (2026-07-15) — '
                "it invites an unprovable absence claim.")
    if not CLAIM_VERB.search(text):
        return None
    if ABSENCE.search(text):
        return ("ABSENCE claim about a standard is banned — absence cannot be verified from a "
                "table-of-contents index. State what the standard DOES say, cited by section.")
    cite = SECTION_CITE.search(text)
    std = which_standard(text)
    asserts = bool(STRONG_ASSERT.search(text) or COUNT_CLAIM.search(text))
    if cite:
        top = str(int(cite.group(1)))  # normalise §09 -> "9"
        if std and std in VALID_SECTIONS:
            if top not in VALID_SECTIONS[std]:
                return (f"Cited section §{cite.group(1)} does not exist in {std} — a fabricated "
                        "section is worse than the original error. Verify against the licensed index.")
        elif asserts:
            # cite present but no verifiable standard (unnamed, or unsupported like S540)
            return ("A cited section could not be verified — name the standard (S500/S520) and cite "
                    "a section that exists in the licensed index. An unverifiable citation is the 2026-07-15 failure.")
        return None
    if asserts:
        return ("A claim about what a standard requires/prohibits/says (or how many times it "
                "mentions something) must cite a section (§x[.x]) verified against the licensed "
                "index — an uncited assertion is the 2026-07-15 failure.")
    return None


def extract_publish_text(tool_name: str, tool_input: dict) -> str:
    if not isinstance(tool_input, dict):
        return ""
    # claude-in-chrome browser composer: a `type` action carries the post text.
    if tool_name.endswith("__computer"):
        if str(tool_input.get("action", "")).lower() != "type":
            return ""
        return str(tool_input.get("text", ""))
    # social / publish MCPs: content lives under a handful of common keys.
    for k in ("text", "message", "content", "body", "status", "caption", "post", "comment"):
        v = tool_input.get(k)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0  # can't parse — don't wedge unrelated tools
    tool_name = payload.get("tool_name", "")
    tool_input = payload.get("tool_input", {}) or {}

    text = extract_publish_text(tool_name, tool_input)
    if not text or len(text) < 20:
        return 0  # not a substantive publish payload

    findings = [f for f in (evaluate_line(ln) for ln in text.splitlines()) if f]
    if not findings:
        return 0

    if os.environ.get("STANDARDS_EGRESS_OVERRIDE") == "1":
        sys.stderr.write("standards-egress-gate: OVERRIDE used (human sign-off) — allowing.\n")
        return 0

    sys.stderr.write(
        "\n⛔ standards-claim egress interlock — BLOCKED (2026-07-15 incident)\n\n"
        "This publish contains an unverified claim about an IICRC standard:\n  - "
        + "\n  - ".join(dict.fromkeys(findings))
        + "\n\nBefore publishing brand copy about a standard:\n"
        "  1. Verify against the LICENSED index (RestoreAssist lib/standards/*.ts + Drive RAG), never a scrape.\n"
        "  2. ABSENCE claims are banned; positive claims must cite a section that exists.\n"
        "  3. Get human sign-off (this is an L2 / irreversible-reputation action).\n"
        "Reword and retry, or for an approved claim set STANDARDS_EGRESS_OVERRIDE=1 for one action.\n"
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
