#!/usr/bin/env python3
"""Check business briefs, and an ad-angle set against its brief.

  check_angles.py --briefs          every brief in briefs/ is valid
  check_angles.py ANGLES.json       one angle set (exit 0 pass, 1 refused, 2 could not check)

A first filter, like a spelling check. It finds the listed faults and nothing else, so a clean result never
means the copy is true or may be published.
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
ROUTED = ("carsi", "colosseum", "restoreassist")
COPY_FIELDS = ("headline", "body", "cta")
TEXT_FIELDS = ("audience", *COPY_FIELDS, "hypothesis", "stop_rule")
# While an offer is closed the call to action must be one the brief lists. These catch the rest of the copy.
SALES = ("buy", "buy now", "purchase", "subscri*", "pay", "paid", "order a", "order your", "order now", "order today",
         "sign up", "signup", "free trial", "start free", "get started", "add to cart", "checkout", "price",
         "discount", "available now", "on sale", "for sale", "$", "@")
WEB_ADDRESS = re.compile(r"https?:|www\.|[a-z0-9]\.[a-z]{2,}")
# Allow-list: an unusual character could hide inside a banned word, so it refuses the text instead.
ALLOWED_CHARS = re.compile(r"[\t\r\n\x20-\x7e\u2018\u2019\u201c\u201d\u2013\u2026]*\Z")


# The whole shape of both files. A wrong type, a missing key or an unknown key makes the input unusable,
# so no later line has to guess what a value meant. A key ending in ? may be left out.
BRIEF_SHAPE = {
    "business": str, "offer_open": bool, "required_line": str, "banned": {str: str}, "allowed_ctas?": [str],
    "claims": [{"id": str, "text": str, "number_lines": [str], "rung": str, "source": str, "checked": str,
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


def readings(text: str) -> tuple[str, str]:
    """Letters and digits only, read two ways: punctuation as a space (free:trial) and as nothing (check-out)."""
    text = flat(text)
    joined = re.sub(r"(?<=[a-z0-9])[^a-z0-9\s]+(?=[a-z0-9])", "", text)
    # Dotted initials are one word wherever they end, so R.T.O.-approved reads as rto approved.
    spaced = re.sub(r"\b[a-z](?:\.[a-z])+\b", lambda found: found.group().replace(".", ""), text)
    return tuple(" ".join(re.findall(r"[a-z0-9]+", t)) for t in (spaced, joined))


def has_words(text: str) -> bool:
    return re.search(r"[a-z]", flat(text)) is not None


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
    """Whole-phrase match in any ordinary form, whatever punctuation sits in or between the words."""
    if phrase in ("$", "@"):
        return phrase in text
    words = " ?".join(word_forms(p) for p in re.findall(r"[a-z0-9]+\*?", flat(phrase)))
    return bool(words) and any(re.search(rf"\b{words}\b", reading) for reading in readings(text))


def numbers(text: str) -> set[str]:
    return {n.rstrip(".,:") for n in re.findall(r"\$?\d[\d.,:]*", flat(text))}


def sentences(text: str) -> list[str]:
    """Split only after . ! or ?, because a line can wrap in the middle of a sentence."""
    parts = re.split(r"(?<=[.!?])[\"'\u2018\u2019\u201c\u201d)\]]*\s+", text)
    return [flat(p).strip("\"'\u201c\u201d").rstrip(".!?") for p in parts if p.strip()]


def wording_faults(text: str, words: dict[str, str], closed: bool) -> list[str]:
    faults = []
    if not ALLOWED_CHARS.match(text):
        faults.append("contains a character outside the allowed set: use plain letters and punctuation")
    faults += [f"says {w!r} ({why})" for w, why in words.items() if has_phrase(text, w)]
    if closed and WEB_ADDRESS.search(flat(text)):
        faults.append("has a web address (or a full stop with no space after it), and the offer is not open for sale")
    return faults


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
    if [line for line in lines[:fences[0]] if line.startswith("#")][-1:] != [HEADINGS[-1]]:
        raise Unusable(f"{slug}: the json block belongs under {HEADINGS[-1]}")
    for heading in HEADINGS[:-1]:
        after = [line for line in lines[lines.index(heading) + 1:] if line.strip()]
        if not after or after[0].startswith("#"):
            raise Unusable(f"{slug}: nothing is written under {heading}")
    rules = read_json("\n".join(lines[fences[0] + 1:fences[1]]), slug)
    check_shape(rules, BRIEF_SHAPE, slug)
    if rules["business"].lower() != slug or [x for x in lines if x.startswith("# ")] != [f"# {rules['business']}"]:
        raise Unusable(f"{slug}: the file name, the title and the business must be the same name")
    state = "open." if rules["offer_open"] else "not open for sale."
    if [x.startswith(f"**Status:** {state}") for x in lines if x.startswith("**Status:**")] != [True]:
        raise Unusable(f"{slug}: the page needs one status line, and offer_open says it is {state}")
    if not rules["banned"] or not all(has_phrase(w.replace("*", ""), w) for w in rules["banned"]):
        raise Unusable(f"{slug}: banned words are missing, or one could never match")
    closed = not rules["offer_open"]
    sales = {w: "the offer is not open for sale" for w in SALES} if closed else {}
    ctas = rules.setdefault("allowed_ctas", [])
    if closed and not ctas:
        raise Unusable(f"{slug}: a closed offer must list its allowed_ctas")
    line = rules["required_line"]
    for text, words in [(c, {**rules["banned"], **sales}) for c in ctas] + ([(line, sales)] if line else []):
        faults = wording_faults(text, words, closed)
        if faults or not has_words(text):
            raise Unusable(f"{slug}: {text!r} breaks the brief's own rules: {'; '.join(faults) or 'no words'}")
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
        for line in claim["number_lines"]:
            if not has_words(line) or not numbers(line) or len(sentences(line)) != 1:
                raise Unusable(f"{slug}: {name} number line {line!r} must be one sentence with a number in it")
            # The claim text owns every number, so changing it there makes an old line unusable.
            if not numbers(line) <= numbers(claim["text"]):
                raise Unusable(f"{slug}: {name} number line {line!r} has a number the claim does not")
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
    for x, y in zip(readings(a), readings(b)):
        one, two = set(x.split()), set(y.split())
        if x.replace(" ", "") == y.replace(" ", "") or len(one & two) >= 0.6 * len(one | two):
            return True
    return False


def check_set(data: dict, rules: dict, today: dt.date) -> list[str]:
    """Every reason to refuse this angle set. An empty list is a pass."""
    check_shape(data, SET_SHAPE, "angle file")
    if data["brief"] != rules["business"].lower():
        raise Unusable(f"angle file is for {data['brief']!r}, but these rules are for {rules['business']}")
    problems: list[str] = []
    angles = data["angles"]
    if not has_words(data["offer"]):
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
    closed = not rules["offer_open"]
    sales = {w: "the offer is not open for sale" for w in SALES} if closed else {}
    banned = {**rules["banned"], **sales}

    def allowed_lines(where: str, cited: list[str]) -> list[str]:
        """The sentences with numbers that the cited claims carry. Records every claim that cannot be relied on."""
        found: list[str] = []
        for name in dict.fromkeys(cited):
            claim = claims.get(name)
            if claim is None:
                problems.append(f"{where}: claim {name!r} is not in the brief")
                continue
            if today > claim["due"]:
                problems.append(f"{where}: claim {name} was due for a recheck on {claim['due']}")
            found += [sentence for line in claim["number_lines"] for sentence in sentences(line)]
        return found

    general = allowed_lines("offer", data.get("offer_claims", []))
    footer = data.get("footer", "")
    # The required line may use banned words to deny them ("not a final report"). Every other rule still applies.
    copy = [("offer", data["offer"], general, banned),
            ("footer", footer, general, sales if footer == rules["required_line"] else banned)]
    for number, angle in enumerate(angles, 1):
        where = f"angle {number} ({angle['lens']})"
        for field in TEXT_FIELDS:
            if not has_words(angle[field]):
                problems.append(f"{where}: {field} is empty")
        if not angle["claims"]:
            problems.append(f"{where}: cites no claim")
        lines = allowed_lines(where, angle["claims"])
        if closed and angle["cta"] not in rules["allowed_ctas"]:
            problems.append(f"{where} cta: is not one the brief allows while the offer is not open")
        copy += [(f"{where} {f}", angle[f], lines, banned) for f in COPY_FIELDS]
        # Read as one ad too, so a phrase cannot hide across two parts of it.
        parts = [data["offer"], *(angle[f] for f in COPY_FIELDS)]
        if footer != rules["required_line"]:
            parts.append(footer)
        problems += [f"{where} as a whole: {fault}" for fault in wording_faults(" ".join(parts), banned, closed)]

    for where, text, lines, words in copy:
        problems += [f"{where}: {fault}" for fault in wording_faults(text, words, closed)]
        problems += [f"{where}: {sentence!r} has a number, and is not a number line of a cited claim"
                     for sentence in sentences(text) if re.search(r"\d", sentence) and sentence not in lines]
    for i, a in enumerate(angles):
        for j in range(i + 1, len(angles)):
            b = angles[j]
            for name, fields in (("headline", ("headline",)), ("body", ("body",)), ("whole ad", ("headline", "body"))):
                if similar(*(" ".join(x[f] for f in fields) for x in (a, b))):
                    problems.append(f"angles {i + 1} and {j + 1}: {name} is nearly the same")
    return problems


def main(argv: list[str], today: dt.date | None = None) -> int:
    today = today or dt.date.today()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if len(argv) != 1 or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    try:
        if argv[0] == "--briefs":
            names = sorted(p.stem for p in BRIEFS.glob("*.md"))
            absent = [name for name in ROUTED if name not in names]
            if absent:
                raise Unusable(f"no brief for {', '.join(absent)}")
            for name in names:
                rules = load_brief(name, today=today)
                overdue = [c["id"] for c in rules["claims"] if today > c["due"]]
                if overdue:
                    print(f"RECHECK FIRST: {name} claims {', '.join(overdue)} are past their date. Do not use them.")
                print(f"ok: {name} ({len(rules['claims'])} claims, "
                      f"{'open' if rules['offer_open'] else 'NOT OPEN FOR SALE'})")
            return 0
        try:
            text = Path(argv[0]).read_text(encoding="utf-8")
        except (OSError, ValueError) as err:
            raise Unusable(f"could not read {argv[0]}: {err}") from err
        data = read_json(text, "angle file")
        check_shape(data, SET_SHAPE, "angle file")
        rules = load_brief(data["brief"], today=today)
        problems = check_set(data, rules, today)
    except Unusable as err:
        print(f"COULD NOT CHECK: {err}")
        return 2
    if problems:
        print(f"REFUSED: {len(problems)} problem(s)")
        print("\n".join(f"- {p}" for p in problems))
        return 1
    print("NO LISTED FAULT FOUND in 12 angles. A person still checks that the words are true, and publishing "
          "needs Phill's yes on the exact words.")
    if not rules["offer_open"]:
        print("DRAFT ONLY: this offer is not open for sale.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
