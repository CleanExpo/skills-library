#!/usr/bin/env python3
# TRD v1.1. Local-only, no network, no dependencies, no files modified during sessions.
import json, re, sys
MODE = sys.argv[1] if len(sys.argv) > 1 else "session"
SESSION = (
    "TRD GLOBAL ACTIVE: For real data, research, reports, scopes, reviews, measurements, training, "
    "standards or fact authentication, follow ~/.trd/GLOBAL_TRD_POLICY.md and "
    "trd-truth-research-deliver. No invented facts/citations; verify primary sources, flag gaps. "
    "Do not claim Claude/JEV or gate passed unless real reviews/receipts exist."
)
PROMPT = (
    "TRD FACTUAL VERIFICATION TRIGGER: Separate OBSERVED/DOCUMENTED/CALCULATED from INFERRED/"
    "ESTIMATED/UNVERIFIED. Inspect originals, authority, provenance, publication/effective dates, "
    "independence and contradictions; verify arithmetic and units. For critical scopes, reports, "
    "compliance or technical training, seek independent Claude and JEV review, and require a trusted "
    "TRD gate PASS before describing material as independently verified or releasing it as verified. "
    "When integrations or evidence are missing, HOLD and state the gap; never invent data."
)
PATTERN = re.compile(
    r"\b(?:truth|authenticat(?:e|ion|ed)|real[ -]?(?:world[ -]?)?data|actual (?:data|results|figures)|"
    r"verify|verified|verification|fact[ -]?check|cross[ -]?referenc|source(?:s|d)?|citat(?:ion|ions|e)|"
    r"research|audit|report(?:s|ing)?|scope(?:s| of work)?|assessment|review(?:s)?|training|"
    r"evidence|standard(?:s)?|regulat(?:ion|ions|ory)|compliance|legal|medical|clinical|"
    r"measurement(?:s)?|reading(?:s)?|moisture|psychrometric|scientific|insuran(?:ce|cer)|"
    r"price(?:s|ing)?|market data|revenue|ROI|statistics|attribut(?:ion|e)|prove|proof)\b",
    re.IGNORECASE,
)
def main():
    try:
        raw=sys.stdin.read(200000)
        item=json.loads(raw) if raw.strip() else {}
        if not isinstance(item,dict):item={}
    except Exception:item={}
    if MODE=="session":
        print(SESSION)
        return
    prompt=str(item.get("prompt",item.get("user_prompt","")))
    if PATTERN.search(prompt[:150000]):
        print(PROMPT)
if __name__=="__main__":main()
