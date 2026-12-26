#!/usr/bin/env python3
"""Strip personal details before anything is stored or sent to a model.

Local only: stdlib, no network. Founder rule 17/12/2026: training data never
leaves Phill's server, and personal details are removed first.

  redact.py text  < in.txt            > out.txt   (report on stderr)
  redact.py json  < record.json       > out.json  (report on stderr)
  redact.py image IN OUT --faces-checked          (strips EXIF; needs Pillow)
  redact.py --self-test

Names are caught in named fields (client_name, insured, ...) and after a label
in free text ("Client: ..."). An unlabelled name inside a sentence is NOT
caught: review free-text notes before they enter the training set.

Extra reference patterns: env FINISHING_ENGINE_REF_PATTERNS, regexes joined by
"||" (e.g. "DRQ-\\d{4,}||WO\\d{6}"). The report lists counts per placeholder
type, never the values that were removed.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter

NAME_KEYS = re.compile(
    r"(client|contact|customer|insured|tenant|owner|occupant|policy_?holder|landlord|"
    r"first_?name|last_?name|full_?name|surname|signed_?by|signatory)",
    re.I,
)
NAME_EXACT = {"name"}
GPS_KEYS = re.compile(r"^(lat|latitude|lng|lon|long|longitude)$", re.I)

STREET_TYPES = (
    r"St|Street|Rd|Road|Ave|Avenue|Dr|Drive|Ct|Court|Pl|Place|Cres|Crescent|Pde|Parade|"
    r"Tce|Terrace|Hwy|Highway|Ln|Lane|Way|Cl|Close|Blvd|Boulevard|Cct|Circuit|Gr|Grove|"
    r"Esp|Esplanade|Sq|Square"
)
AU_STATES = r"QLD|NSW|VIC|ACT|TAS|SA|WA|NT"

LABELLED_NAME = re.compile(
    r"\b((?:Client|Contact|Customer|Insured|Tenant|Owner|Homeowner|Occupant|Policyholder|Landlord|"
    r"Name|Attn|Signed by)\s*[:\-]\s*)((?:Mr|Mrs|Ms|Miss|Dr)\.?\s+)?[A-Z][A-Za-z'’-]+(?:\s+[A-Z][A-Za-z'’-]+){0,3}"
)

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")),
    # Street address: optional unit/lot, number, words, street type, optional
    # suburb + state + postcode, or NZ suburb/city + 4-digit postcode.
    (
        "ADDRESS",
        re.compile(
            rf"\b(?:(?:Unit|U|Lot|Shop|Suite|Apt)\s*\d+[A-Za-z]?\s*[,/]?\s*)?"
            rf"\d+[A-Za-z]?(?:\s*[-/]\s*\d+[A-Za-z]?)?\s+"
            rf"(?:[A-Z][A-Za-z'’-]+\s+){{1,3}}(?:{STREET_TYPES})\b\.?"
            rf"(?:,?\s+(?:[A-Z][A-Za-z'’-]+\s+){{0,3}}(?:(?:{AU_STATES})\s+\d{{4}}|\d{{4}}))?",
        ),
    ),
    ("ADDRESS", re.compile(rf"\b(?:[A-Z][A-Za-z'’-]+\s+){{1,3}}(?:{AU_STATES})\s+\d{{4}}\b")),
    ("ABN", re.compile(r"\b(?:ABN|NZBN)[:\s]*[\d ]{9,16}\d\b", re.I)),
    ("ABN", re.compile(r"\b\d{2}\s?\d{3}\s?\d{3}\s?\d{3}\b")),
    ("ABN", re.compile(r"\b94\d{11}\b")),
    # Phones: AU +61 / 0x, NZ +64 / 02x mobiles and landlines.
    ("PHONE", re.compile(r"(?<![\w])(?:\+?61\s?|0)[2-478](?:[\s-]?\d){8}(?![\d])")),
    ("PHONE", re.compile(r"(?<![\w])(?:\+?64\s?|0)(?:2\d|[3-9])(?:[\s-]?\d){6,8}(?![\d])")),
    ("PHONE", re.compile(r"(?<![\w])(?:13|1300|1800)(?:[\s-]?\d){4,6}(?![\d])")),
    (
        "CLAIM_REF",
        re.compile(r"\b(?:claim|policy|job|ref|reference|invoice|PO)\s*(?:no\.?|number|#)?[:\s#-]*[A-Z0-9][A-Z0-9/-]{3,}\b", re.I),
    ),
]
GPS_PAIR = re.compile(r"(-?\d{1,3}\.\d{3,})\s*,\s*(-?\d{1,3}\.\d{3,})")


def _ref_patterns() -> list[tuple[str, re.Pattern[str]]]:
    raw = os.environ.get("FINISHING_ENGINE_REF_PATTERNS", "").strip()
    return [("CLAIM_REF", re.compile(p)) for p in raw.split("||") if p.strip()]


def redact_text(text: str, report: Counter) -> str:
    def gps(m: re.Match[str]) -> str:
        report["GPS~"] += 1
        return f"[GPS~{float(m.group(1)):.2f},{float(m.group(2)):.2f}]"

    text = GPS_PAIR.sub(gps, text)

    def name(m: re.Match[str]) -> str:
        report["NAME"] += 1
        return f"{m.group(1)}[NAME]"

    text = LABELLED_NAME.sub(name, text)
    for kind, pat in PATTERNS + _ref_patterns():
        text, n = pat.subn(f"[{kind}]", text)
        report[kind] += n
    return text


def redact_obj(obj, report: Counter, key: str = ""):
    if isinstance(obj, dict):
        return {k: redact_obj(v, report, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_obj(v, report, key) for v in obj]
    if isinstance(obj, str):
        if key and (NAME_KEYS.search(key) or key.lower() in NAME_EXACT) and obj.strip():
            report["NAME"] += 1
            return "[NAME]"
        return redact_text(obj, report)
    if isinstance(obj, (int, float)) and not isinstance(obj, bool) and key and GPS_KEYS.match(key):
        report["GPS~"] += 1
        return round(float(obj), 2)
    return obj


def redact_image(src: str, dst: str, faces_checked: bool) -> Counter:
    if not faces_checked:
        raise SystemExit("REFUSED: image redaction cannot blur faces; check for faces and pass --faces-checked")
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        raise SystemExit("REFUSED: Pillow not installed, so EXIF GPS and owner tags cannot be stripped")
    report: Counter = Counter()
    with Image.open(src) as im:
        exif = im.getexif()
        if len(exif):
            report["EXIF_TAGS"] += len(exif)
        clean = Image.new(im.mode, im.size)
        clean.paste(im)
        clean.save(dst)
    return report


def _print_report(report: Counter) -> None:
    print(json.dumps({"replaced": dict(sorted((k, v) for k, v in report.items() if v))}), file=sys.stderr)


FIXTURE = (
    "Client: Jane Citizen, 1 Example St, Sampletown QLD 4000. Unit 2/14 Sample Road, "
    "Testville NSW 2000. Call 0400 000 000 or +61 7 0000 0000, NZ +64 21 000 0000, "
    "email jane@example.com. Claim no. CLM-000123, ABN 00 000 000 000. "
    "Readings at -27.470123, 153.021456. Drywall 18% WME."
)
LEAKS = ["Jane", "Example St", "Sample Road", "Sampletown", "0400 000 000", "+61 7 0000 0000",
         "+64 21 000 0000", "jane@example.com", "CLM-000123", "00 000 000 000", "-27.470123"]


def self_test() -> int:
    report: Counter = Counter()
    record = {"client_name": "Jane Citizen", "notes": FIXTURE, "lat": -27.470123, "lng": 153.021456,
              "material": "drywall", "reading": 18}
    out = json.dumps(redact_obj(record, report))
    leaked = [s for s in LEAKS if s in out]
    if leaked:
        print(f"SELF-TEST FAILED: left in {leaked}")
        return 1
    if "18% WME" not in out or "drywall" not in out:
        print("SELF-TEST FAILED: removed non-personal job data")
        return 1
    # Positive control: an unredacted copy must be caught by the same leak check.
    if not [s for s in LEAKS if s in json.dumps(record)]:
        print("SELF-TEST FAILED: leak check cannot see a leak")
        return 1
    try:
        redact_image("missing.jpg", "out.jpg", faces_checked=False)
        print("SELF-TEST FAILED: image accepted without --faces-checked")
        return 1
    except SystemExit:
        pass
    print(f"self-test ok: {sum(report.values())} replacements, no fixture value left, image refused unchecked")
    return 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    if not argv:
        print(__doc__)
        return 2
    report: Counter = Counter()
    mode = argv[0]
    if mode == "text":
        sys.stdout.write(redact_text(sys.stdin.read(), report))
    elif mode == "json":
        json.dump(redact_obj(json.load(sys.stdin), report), sys.stdout, ensure_ascii=False, indent=2)
    elif mode == "image" and len(argv) >= 3:
        report = redact_image(argv[1], argv[2], "--faces-checked" in argv)
    else:
        print(__doc__)
        return 2
    _print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
