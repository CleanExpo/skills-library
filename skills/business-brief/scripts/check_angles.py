#!/usr/bin/env python3
"""Check business briefs, and an ad-angle set against its brief.

  check_angles.py --briefs          every brief in briefs/ is valid
  check_angles.py ANGLES.json       one angle set (exit 0 pass, 1 refused, 2 could not check)

A pass covers wording only. It never means the copy may be published.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

BRIEFS = Path(__file__).resolve().parent.parent / "briefs"
LENSES = ("pain", "time", "clarity", "proof", "gap", "risk", "handover",
          "comparison", "objection", "moment", "role", "limits")
RUNGS = {"PROVEN", "SHOWN", "STATED"}
HEADINGS = ("## Who it is", "## Who it helps", "## The offer", "## How it talks",
            "## Never say", "## Machine rules")
COPY_FIELDS = ("headline", "body", "cta")
TEXT_FIELDS = ("audience", *COPY_FIELDS, "hypothesis", "stop_rule")
# While an offer is closed the call to action must be one the brief lists. These catch the rest of the copy.
SALES = ("buy", "purchase", "subscri*", "pay", "paid", "order a", "order your", "order now", "order today",
         "sign up", "signup", "free trial", "start free", "get started", "add to cart", "checkout", "price",
         "discount", "available now", "on sale", "for sale", "$", "@")
WEB_ADDRESS = re.compile(r"https?:|www\.|[a-z0-9]\.[a-z]{2,}")
# Joined to a figure, these change what it says: $20 is not $20/month, and not $20 USD.
UNIT_BEFORE = re.compile(r"\b(?:usd|us|nzd|nz|cad|sgd|gbp|eur)\s*\Z")
UNIT_AFTER = re.compile(r"\s*(?:/|(?:per|a|an|each|every)\s+(?:hour|day|week|fortnight|month|quarter|year|user|person|"
                        r"job|seat)\b|(?:hourly|daily|weekly|fortnightly|monthly|quarterly|yearly|annually)\b|"
                        r"(?:usd|us|nzd|nz|cad|sgd|gbp|eur)\b)")
# Allow-list: an unusual character could hide inside a banned word, so it refuses the text instead.
ALLOWED_CHARS = re.compile(r"[\n\x20-\x7e\u2018\u2019\u201c\u201d\u2013\u2026]*\Z")


# The whole shape of both files. A wrong type, a missing key or an unknown key makes the input unusable,
# so no later line has to guess what a value meant. A key ending in ? may be left out.
BRIEF_SHAPE = {
    "business": str, "offer_open": bool, "required_line": str, "banned": {str: str}, "allowed_ctas?": [str],
    "claims": [{"id": str, "text": str, "figures": [str], "rung": str, "source": str, "checked": str,
                "recheck_days": int}],
}
SET_SHAPE = {
    "brief": str, "offer": str, "offer_claims?": [str], "footer?": str, "test_first": [str],
    "angles": [{"lens": str, "claims": [str], **{field: str for field in TEXT_FIELDS}}],
}


class Unusable(Exception):
    """The input cannot be checked, which is never a pass."""


def flat(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-")
    return re.sub(r"\s+", " ", text).strip().lower()


def plain(text: str) -> str:
    """Letters and digits only, so quotes, asterisks, dashes and full stops cannot split a phrase."""
    return " ".join(re.findall(r"[a-z0-9]+", flat(text)))


def read_json(text: str, where: str) -> object:
    """The one JSON reader. A repeated key is refused, because Python would silently keep only the last."""
    def once(pairs: list) -> dict:
        keys = [key for key, _ in pairs]
        repeated = sorted({key for key in keys if keys.count(key) > 1})
        if repeated:
            raise Unusable(f"{where}: repeated key {', '.join(map(repr, repeated))}")
        return dict(pairs)
    try:
        return json.loads(text, object_pairs_hook=once)
    except (ValueError, RecursionError) as err:
        raise Unusable(f"{where}: not valid JSON ({type(err).__name__})") from err


def check_shape(value: object, shape: object, where: str) -> None:
    if isinstance(shape, list):
        if not isinstance(value, list):
            raise Unusable(f"{where}: must be a list")
        for number, item in enumerate(value, 1):
            check_shape(item, shape[0], f"{where} {number}")
    elif isinstance(shape, dict):
        if not isinstance(value, dict):
            raise Unusable(f"{where}: must be an object")
        if str in shape:
            for key, item in value.items():
                check_shape(item, shape[str], f"{where} {key!r}")
            return
        kinds = {key.rstrip("?"): kind for key, kind in shape.items()}
        wrong = [k for k in shape if not k.endswith("?") and k not in value] + [k for k in value if k not in kinds]
        if wrong:
            raise Unusable(f"{where}: missing or unknown key {', '.join(map(repr, wrong))}")
        for key, item in value.items():
            check_shape(item, kinds[key], f"{where} {key}")
    elif type(value) is not shape:
        raise Unusable(f"{where}: must be {shape.__name__}, not {type(value).__name__}")


def word_forms(word: str) -> str:
    """A pattern for one listed word and its ordinary endings, so a list never has to name each one."""
    stem = word.rstrip("*")
    if len(stem) < 2 or not stem.isalpha():
        return re.escape(stem) + ("[a-z0-9]*" if word.endswith("*") else "")
    if stem.endswith("s") and not stem.endswith("ss") and not word.endswith("*"):
        stem = stem[:-1]
    forms = [stem + ("[a-z0-9]*" if word.endswith("*") else "(?:es|s|ed|d|ing)?"), stem + stem[-1] + "(?:ed|ing)"]
    if stem.endswith("e"):
        forms.append(stem[:-1] + "ing")
    if stem.endswith("y"):
        forms.append(stem[:-1] + "(?:ies|ied)")
    return "(?:" + "|".join(forms) + ")"


def has_phrase(text: str, phrase: str) -> bool:
    """Whole-phrase match in any ordinary form, whatever punctuation sits between the words."""
    if phrase in ("$", "@"):
        return phrase in text
    words = [word_forms(p) for p in re.split(r"[\s-]+", flat(phrase))]
    return re.search(r"\b" + " ".join(words) + r"\b", plain(text)) is not None


def take_out(text: str, figure: str) -> str:
    """The text without this figure. Only a whole figure is taken: 15 days is not part of 115 days."""
    text = flat(text)

    def swap(found: re.Match) -> str:
        joined = UNIT_BEFORE.search(text[:found.start()]) or UNIT_AFTER.match(text[found.end():])
        return found.group() if joined else " "
    return re.sub(r"(?<![a-z0-9$.,:/-])" + re.escape(flat(figure)) + r"(?![a-z0-9%]|[.,:]\d)", swap, text)


def loose_digits(text: str, figures: list[str]) -> bool:
    """True when a digit is left once every figure the cited claims allow is taken out."""
    for figure in sorted(figures, key=len, reverse=True):
        text = take_out(text, figure)
    return re.search(r"\d", text) is not None


def load_brief(slug: str, folder: Path = BRIEFS, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    if not re.fullmatch(r"[a-z0-9-]+", slug or ""):
        raise Unusable(f"brief name {slug!r} is not a plain name")
    try:
        page = (folder / f"{slug}.md").read_text(encoding="utf-8")
    except FileNotFoundError as err:
        raise Unusable(f"no brief called {slug!r}") from err
    except (OSError, ValueError) as err:
        raise Unusable(f"{slug}: could not read the brief ({err})") from err
    lines = page.splitlines()
    wrong = [h for h in HEADINGS if lines.count(h) != 1]
    if wrong:
        raise Unusable(f"{slug}: needs this heading once: {', '.join(wrong)}")
    fences = [i for i, line in enumerate(lines) if line.lstrip().startswith(("```", "~~~"))]
    if len(fences) != 2 or lines[fences[0]] != "```json" or lines[fences[1]] != "```":
        raise Unusable(f"{slug}: needs exactly one json block and no other")
    if fences[0] < lines.index(HEADINGS[-1]):
        raise Unusable(f"{slug}: the json block belongs under {HEADINGS[-1]}")
    rules = read_json("\n".join(lines[fences[0] + 1:fences[1]]), slug)
    check_shape(rules, BRIEF_SHAPE, slug)
    if rules["business"].lower() != slug or lines[0] != f"# {rules['business']}":
        raise Unusable(f"{slug}: the file name, the title and the business must be the same name")
    if not rules["banned"] or not all(w.strip() for w in rules["banned"]):
        raise Unusable(f"{slug}: no banned words listed")
    ctas = rules.setdefault("allowed_ctas", [])
    if not all(c.strip() for c in ctas) or not (ctas or rules["offer_open"]):
        raise Unusable(f"{slug}: a closed offer must list its allowed_ctas")
    if not rules["claims"]:
        raise Unusable(f"{slug}: no claims listed")
    seen = set()
    for claim in rules["claims"]:
        name = claim["id"]
        if not name.strip() or name in seen:
            raise Unusable(f"{slug}: claim id missing or repeated: {name!r}")
        seen.add(name)
        if claim["rung"] not in RUNGS:
            raise Unusable(f"{slug}: {name} has rung {claim['rung']!r}")
        if not claim["text"].strip() or not claim["source"].strip():
            raise Unusable(f"{slug}: {name} needs text and a source")
        # The claim text is the only owner of a quantity: a figure is a piece of it, so none can go stale.
        for figure in claim["figures"]:
            if not re.search(r"[a-z]", flat(figure)):
                raise Unusable(f"{slug}: {name} figure {figure!r} needs its unit, such as 15 days")
            if take_out(claim["text"], figure) == flat(claim["text"]):
                raise Unusable(f"{slug}: {name} figure {figure!r} is not in the claim's text, word for word")
        if loose_digits(claim["text"], claim["figures"]):
            raise Unusable(f"{slug}: {name} has a number that its figures do not list")
        try:
            checked = dt.date.fromisoformat(claim["checked"])
            claim["due"] = checked + dt.timedelta(days=claim["recheck_days"])
        except (ValueError, OverflowError) as err:
            raise Unusable(f"{slug}: {name} needs a real checked date and recheck_days") from err
        if claim["recheck_days"] < 1:
            raise Unusable(f"{slug}: {name} recheck_days must be 1 or more")
        if checked > today:
            raise Unusable(f"{slug}: {name} says it was checked in the future")
    return rules


def similar(a: str, b: str) -> bool:
    x, y = (set(plain(t.replace("'", "").replace("\u2019", "")).split()) for t in (a, b))
    return len(x & y) >= 0.6 * len(x | y)


def check_set(data: dict, rules: dict, today: dt.date) -> list[str]:
    """Every reason to refuse this angle set. An empty list is a pass."""
    check_shape(data, SET_SHAPE, "angle file")
    if data["brief"] != rules["business"].lower():
        raise Unusable(f"angle file is for {data['brief']!r}, but these rules are for {rules['business']}")
    problems: list[str] = []
    angles = data["angles"]
    if not data["offer"].strip():
        problems.append("offer: name the one offer")
    lenses = [a["lens"] for a in angles]
    for lens in LENSES:
        if lenses.count(lens) != 1:
            problems.append(f"lens {lens}: used {lenses.count(lens)} times, needs exactly 1")
    problems += [f"lens {x!r}: not one of the twelve" for x in lenses if x not in LENSES]
    first = data["test_first"]
    if len(first) != 3 or len(set(first)) != 3 or not set(first) <= set(LENSES):
        problems.append("test_first: name three different lenses")
    if rules["required_line"] and data.get("footer", "") != rules["required_line"]:
        problems.append("footer: must be the brief's required line, word for word")

    claims = {c["id"]: c for c in rules["claims"]}
    sales = {} if rules["offer_open"] else {w: "the offer is not open for sale" for w in SALES}
    banned = {**rules["banned"], **sales}

    def allowed_figures(where: str, cited: list[str]) -> list[str]:
        """The figures the cited claims carry. Records every claim that cannot be relied on."""
        found: list[str] = []
        for name in cited:
            claim = claims.get(name)
            if claim is None:
                problems.append(f"{where}: claim {name!r} is not in the brief")
                continue
            if today > claim["due"]:
                problems.append(f"{where}: claim {name} was due for a recheck on {claim['due']}")
            found += claim["figures"]
        return found

    general = allowed_figures("offer", data.get("offer_claims", []))
    footer = data.get("footer", "")
    # The required line may use banned words to deny them ("not a final report"). Every other rule still applies.
    copy = [("offer", data["offer"], general, banned),
            ("footer", footer, general, sales if footer == rules["required_line"] else banned)]
    for number, angle in enumerate(angles, 1):
        where = f"angle {number} ({angle['lens']})"
        for field in TEXT_FIELDS:
            if not re.search(r"[a-z]", flat(angle[field])):
                problems.append(f"{where}: {field} is empty")
        if not angle["claims"]:
            problems.append(f"{where}: cites no claim")
        figures = allowed_figures(where, angle["claims"])
        if not rules["offer_open"] and angle["cta"] not in rules["allowed_ctas"]:
            problems.append(f"{where} cta: is not one the brief allows while the offer is not open")
        copy += [(f"{where} {f}", angle[f], figures, banned) for f in COPY_FIELDS]
        # Read as one ad too, so a phrase or a rate cannot hide across two fields.
        copy.append((f"{where} as a whole", " ".join(angle[f] for f in COPY_FIELDS), figures, banned))

    for where, text, figures, words in copy:
        if not ALLOWED_CHARS.match(text):
            problems.append(f"{where}: contains a character outside the allowed set")
        problems += [f"{where}: says {w!r} ({why})" for w, why in words.items() if has_phrase(text, w)]
        if not rules["offer_open"] and WEB_ADDRESS.search(flat(text)):
            problems.append(f"{where}: has a web address (or a full stop with no space after it), "
                            "and the offer is not open for sale")
        if loose_digits(text, figures):
            problems.append(f"{where}: has a number that no cited claim allows in those words")
    for i, a in enumerate(angles):
        for j in range(i + 1, len(angles)):
            b = angles[j]
            for name, fields in (("headline", ("headline",)), ("body", ("body",)), ("whole ad", ("headline", "body"))):
                if similar(*(" ".join(x[f] for f in fields) for x in (a, b))):
                    problems.append(f"angles {i + 1} and {j + 1}: {name} is nearly the same")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    try:
        if argv[0] == "--briefs":
            names = sorted(p.stem for p in BRIEFS.glob("*.md"))
            if not names:
                raise Unusable("no briefs found")
            for name in names:
                rules = load_brief(name)
                print(f"ok: {name} ({len(rules['claims'])} claims, "
                      f"{'open' if rules['offer_open'] else 'NOT OPEN FOR SALE'})")
            return 0
        try:
            text = Path(argv[0]).read_text(encoding="utf-8")
        except (OSError, ValueError) as err:
            raise Unusable(f"could not read {argv[0]}: {err}") from err
        data = read_json(text, "angle file")
        check_shape(data, SET_SHAPE, "angle file")
        rules = load_brief(data["brief"])
        problems = check_set(data, rules, dt.date.today())
    except Unusable as err:
        print(f"COULD NOT CHECK: {err}")
        return 2
    if problems:
        print(f"REFUSED: {len(problems)} problem(s)")
        print("\n".join(f"- {p}" for p in problems))
        return 1
    print("WORDING PASSED: 12 angles. Not permission to publish: that needs Phill's yes on the exact words.")
    if not rules["offer_open"]:
        print("DRAFT ONLY: this offer is not open for sale.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
