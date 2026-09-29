#!/usr/bin/env python3
"""A skill naming a retired model tells an agent to call something that no longer answers.

WHY. Step 6 of the skill-router plan (29/09/2026): skills are loaded into context on demand,
so a stale one costs tokens AND steers the agent wrong. This is the first, deterministic slice
of the weekly freshness loop: it reads every file under skills/ for a model ID that a provider
has shut down, as listed in scripts/retired-models.txt.

  - An ID whose shutdown date has passed FAILS, unless scripts/skill-freshness-manifest.txt
    declares that exact file + ID with a reason (a history note, say, rather than advice).
  - An ID with a shutdown date still ahead is printed as a WARNING and does not fail. On its
    shutdown day it starts failing, which is the point: the weekly loop fixes it first.
  - A manifest line that no longer matches anything also fails, so the baseline only shrinks.

The retired list is copied by hand from each provider's deprecations page and every line names
its source, so it can be re-fetched. No ID is ever added from memory.

    python3 scripts/check-skill-freshness.py              # the gate
    python3 scripts/check-skill-freshness.py --self-test  # prove the check can fail

Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RETIRED = ROOT / "scripts" / "retired-models.txt"
MANIFEST = ROOT / "scripts" / "skill-freshness-manifest.txt"
RETIRED_RX = re.compile(r"^(\S+)\s+#\s*retired (\d\d/\d\d/\d{4}) source=(https://\S+)$")
DECL_RX = re.compile(r"^(\S+)\s+(\S+)\s+#\s*\S.*$")


def parse_retired(path: Path) -> tuple[dict[str, dt.date], list[str]]:
    ids, errors = {}, []
    for n, line in enumerate(path.read_text("utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        m = RETIRED_RX.match(line.strip())
        if not m:
            errors.append(f"{path.name}:{n}: needs '<id>  # retired dd/mm/yyyy source=https://…'")
            continue
        ids[m.group(1)] = dt.datetime.strptime(m.group(2), "%d/%m/%Y").date()
    return ids, errors


def parse_manifest(path: Path) -> tuple[set[tuple[str, str]], list[str]]:
    declared, errors = set(), []
    if not path.exists():
        return declared, errors
    for n, line in enumerate(path.read_text("utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        m = DECL_RX.match(line.strip())
        if not m:
            errors.append(f"{path.name}:{n}: needs '<file> <model id>  # reason'")
            continue
        declared.add((m.group(1), m.group(2)))
    return declared, errors


def matcher(ids) -> re.Pattern:
    # Longest first, so gpt-4-turbo is reported as itself and not as gpt-4. The edges stop
    # gpt-4 matching inside gpt-4o, gpt-4.1 or anthropic.claude-… (a partner's own schedule).
    alts = "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True))
    return re.compile(r"(?<![\w.-])(" + alts + r")(?![\w.-]*\w)")


def scan(skills: Path, ids) -> set[tuple[str, str]]:
    found, rx = set(), matcher(ids)
    for path in sorted(skills.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text("utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        rel = path.relative_to(skills.parent).as_posix()
        found.update((rel, m.group(1)) for m in rx.finditer(text))
    return found


def check(root: Path, today: dt.date) -> tuple[list[str], list[str]]:
    ids, errors = parse_retired(root / "scripts" / RETIRED.name)
    declared, manifest_errors = parse_manifest(root / "scripts" / MANIFEST.name)
    errors += manifest_errors
    if not ids:
        return errors + ["the retired-model list is empty, so a clean scan would mean nothing"], []
    found = scan(root / "skills", ids)
    warnings = []
    for rel, mid in sorted(found):
        if ids[mid] > today:
            warnings.append(f"{rel}: {mid} shuts down {ids[mid]:%d/%m/%Y}")
        elif (rel, mid) not in declared:
            errors.append(f"{rel}: names {mid}, retired {ids[mid]:%d/%m/%Y}")
    errors += [f"manifest declares {rel} {mid} but it is no longer there: delete the line"
               for rel, mid in sorted(declared - found)]
    return errors, warnings


def self_test() -> int:
    failed = []

    def expect(name, ok):
        print(("ok   " if ok else "FAIL ") + name)
        if not ok:
            failed.append(name)

    today = dt.date(2026, 9, 29)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "scripts").mkdir()
        (root / "skills" / "a").mkdir(parents=True)
        (root / "scripts" / RETIRED.name).write_text(
            "old-1  # retired 01/01/2025 source=https://example.com/d\n"
            "gpt-4  # retired 23/10/2026 source=https://example.com/d\n")
        doc = root / "skills" / "a" / "SKILL.md"
        doc.write_text("Use `old-1` here.\n")
        errors, _ = check(root, today)
        expect("a retired ID fails", any("names old-1" in e for e in errors))
        (root / "scripts" / MANIFEST.name).write_text("skills/a/SKILL.md old-1  # history note\n")
        expect("a declared retired ID passes", check(root, today) == ([], []))
        (root / "scripts" / MANIFEST.name).write_text("skills/a/SKILL.md old-1\n")
        expect("a declaration without a reason fails", any("reason" in e for e in check(root, today)[0]))
        doc.write_text("Nothing here.\n")
        (root / "scripts" / MANIFEST.name).write_text("skills/a/SKILL.md old-1  # history note\n")
        expect("a declaration that matches nothing fails",
               any("no longer there" in e for e in check(root, today)[0]))
        (root / "scripts" / MANIFEST.name).write_text("")
        doc.write_text("gpt-4o, gpt-4.1, gpt-4-32k and old-10 are not the retired IDs.\n")
        expect("longer names are not matched", check(root, today) == ([], []))
        doc.write_text("Call gpt-4.\n")
        errors, warnings = check(root, today)
        expect("an announced shutdown only warns before its date", not errors and len(warnings) == 1)
        expect("and fails on its date", any("names gpt-4" in e for e in check(root, dt.date(2026, 10, 23))[0]))
        (root / "scripts" / RETIRED.name).write_text("old-1  # gone\n")
        expect("a retired line with no date or source fails", any("retired dd" in e for e in check(root, today)[0]))
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["--self-test"]:
        return self_test()
    errors, warnings = check(ROOT, dt.date.today())
    for w in warnings:
        print("WARNING", w)
    for e in errors:
        print("FAIL", e)
    print(f"skill freshness: {len(errors)} failing, {len(warnings)} warning")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
