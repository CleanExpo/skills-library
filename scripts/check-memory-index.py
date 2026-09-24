#!/usr/bin/env python3
"""Fail when the memory index can manufacture a fact that no memory file claims.

Written 2026-09-22 after this exact defect reached the founder as a false statement:

    MEMORY.md carried
        NEVER [Railway list_variables] · NEVER [DO apps-get-info] — both dump ~40 live secrets
    Two vendors, two incidents sixteen days apart, two tickets, two counts -- compressed
    onto one line with ONE number and ONE adjective. Both linked files are individually
    correct. The compression is where the false fact was born, and a later session read
    the packed line and told the founder ~73 credentials "are still live".

Three failure modes, each a separate check, because a check that tests two things at once
is the same defect this script exists to catch.

  A. TRUNCATION   The index is read with a byte cap. Over it, the tail is silently
                  dropped -- entries exist, are linked, and are invisible.
  B. FUSION       One entry making one claim about two or more things. Detected by a
                  plural quantifier attached to a multi-link entry, or by a single entry
                  carrying two different ticket IDs or two different dates.
  C. DANGLING     A pointer to a file that is not there.

Run:   python3 ~/.claude/scripts/check-memory-index.py
Prove it can fail:  python3 ~/.claude/scripts/check-memory-index.py --self-test
"""
from __future__ import annotations

import os
import re
import sys
import tempfile

INDEX = os.path.expanduser(
    "~/.claude/projects/-Users-phillmcgurk/memory/MEMORY.md"
)

# The reader's byte cap. Past this the tail is dropped with no error anywhere.
READ_LIMIT = 24_400

LINK = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
TICKET = re.compile(r"\b[A-Z]{2,5}-\d{3,5}\b")
DATE = re.compile(r"\b\d{2}/\d{2}(?:/\d{4})?\b")

# Words that make one claim cover several things. This is the fusion tell: the entry
# links two memories and then says something about "both" of them.
PLURAL = re.compile(r"\b(both|each|either|all (?:three|four|of them)|they|these)\b", re.I)

# Naming a RELATION between two tickets is one fact about an ordered pair, which is
# legitimate ("UNI-2567 must merge before UNI-2523"). Fusion is one MEASUREMENT --
# a count, a date, an adjective -- stretched across two unrelated incidents.
# Refined 2026-09-22 after the first real run flagged exactly that legitimate pair.
RELATION = re.compile(
    r"\b(before|after|fixes|fixed by|blocks|blocked by|causes|caused by|supersedes|"
    r"superseded by|depends on|duplicate of|reverts|precedes|then)\b|→|->",
    re.I,
)


def entries(line: str) -> list[str]:
    """One bullet holds several entries separated by ' · '."""
    return [e.strip() for e in line.split(" · ") if e.strip()]


def check_truncation(text: str) -> list[str]:
    n = len(text.encode())
    if n <= READ_LIMIT:
        return []
    # Name what is actually being lost, not just the number.
    cut = text.encode()[READ_LIMIT:].decode("utf-8", "ignore")
    lost = len([l for l in cut.splitlines() if l.strip()])
    return [
        f"TRUNCATION: index is {n} bytes, cap is {READ_LIMIT}. "
        f"{n - READ_LIMIT} bytes past the cap are dropped on every read "
        f"({lost} entries at the tail are invisible)."
    ]


def check_fusion(text: str) -> list[str]:
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.startswith("- "):
            continue

        # LINE level first. The historical defect put its fused hook at the END of a
        # bullet holding several " · " entries, so a per-entry scan walked straight
        # past it -- the fusion was the thing that SPANNED the entries. Caught by
        # scripts/test_check_memory_index.py replaying the real line, 2026-09-22.
        line_links = LINK.findall(line)
        line_hook = LINK.sub("", line)
        if len(line_links) > 1 and PLURAL.search(line_hook):
            word = PLURAL.search(line_hook).group(0)
            out.append(
                f"FUSION line {lineno}: the bullet links {len(line_links)} memories and "
                f'then says "{word}" about them. One claim per memory.\n'
                f"    {line[:140]}"
            )

        for e in entries(line):
            links = LINK.findall(e)
            hook = LINK.sub("", e)
            tickets = sorted(set(TICKET.findall(e)))
            dates = sorted(set(DATE.findall(e)))

            if len(links) > 1 and PLURAL.search(hook) and len(line_links) == len(links):
                word = PLURAL.search(hook).group(0)
                out.append(
                    f"FUSION line {lineno}: one entry links {len(links)} memories and then "
                    f'says "{word}" about them. Give each its own claim.\n'
                    f"    {e[:120]}"
                )
            if len(tickets) > 1 and not RELATION.search(e):
                out.append(
                    f"FUSION line {lineno}: one entry carries {len(tickets)} tickets "
                    f"({', '.join(tickets)}). Separate incidents need separate entries.\n"
                    f"    {e[:120]}"
                )
            if len(dates) > 1:
                out.append(
                    f"FUSION line {lineno}: one entry carries {len(dates)} dates "
                    f"({', '.join(dates)}). Separate incidents need separate entries.\n"
                    f"    {e[:120]}"
                )
    return out


def check_dangling(text: str, base: str) -> list[str]:
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for label, target in LINK.findall(line):
            if target.startswith(("http", "#")):
                continue
            if not os.path.exists(os.path.join(base, target)):
                out.append(f"DANGLING line {lineno}: {target} does not exist ({label[:40]})")
    return out


def check_archive(text: str, base: str) -> list[str]:
    """An archived note must be out of the index, and the index must not point into
    archive/. Retiring a memory is a decision; a pointer that still reaches it, or a
    file that is archived while the index still claims it, hides that decision."""
    arc = os.path.join(base, "archive")
    if not os.path.isdir(arc):
        return []
    out = []
    archived = {f for f in os.listdir(arc) if f.endswith(".md")}
    for lineno, line in enumerate(text.splitlines(), 1):
        for _, target in LINK.findall(line):
            name = os.path.basename(target)
            if target.startswith("archive/"):
                out.append(
                    f"ARCHIVE line {lineno}: index points into archive/ ({target}). "
                    f"An archived note is retired; it does not keep an index line."
                )
            elif name in archived and not os.path.exists(os.path.join(base, target)):
                out.append(
                    f"ARCHIVE line {lineno}: {target} is archived but still indexed."
                )
    return out


def run(path: str) -> list[str]:
    text = open(path, encoding="utf-8").read()
    base = os.path.dirname(os.path.abspath(path))
    return (check_truncation(text) + check_fusion(text)
            + check_dangling(text, base) + check_archive(text, base))


def self_test() -> int:
    """Prove each check FIRES on the defect it names, and stays quiet without it.

    A check nobody has watched fail is not a check.
    """
    cases = [
        (
            "fusion / plural over two links",
            "- **NEVER** [a](railway-list-variables-dumps-secret-values.md) · x",
            None,
        ),
        (
            "fusion / the real historical defect",
            "- [a](railway-list-variables-dumps-secret-values.md) "
            "[b](do-apps-get-info-dumps-every-secret.md) — both dump ~40 live secrets",
            "FUSION",
        ),
        (
            "fusion / two tickets in one entry",
            "- [a](railway-list-variables-dumps-secret-values.md) — RA-7588 and UNI-2655",
            "FUSION",
        ),
        (
            "two tickets joined by a RELATION is allowed",
            "- [UNI-2567 before UNI-2523](railway-list-variables-dumps-secret-values.md)",
            None,
        ),
        (
            "...but the same two tickets with no relation still fires",
            "- [UNI-2567 and UNI-2523](railway-list-variables-dumps-secret-values.md)",
            "FUSION",
        ),
        (
            "fusion / two dates in one entry",
            "- [a](railway-list-variables-dumps-secret-values.md) — 04/09 and 20/09",
            "FUSION",
        ),
        (
            "dangling pointer",
            "- [a](definitely-not-a-real-memory-xyz.md)",
            "DANGLING",
        ),
        (
            "clean entry",
            "- [a](railway-list-variables-dumps-secret-values.md) — 33 PDO secrets 04/09, UNI-2655",
            None,
        ),
    ]
    # A fixture folder, never the real memory folder: the self-test must mean the same thing
    # on a machine with no memory (a CI runner has none; 25/09/2026 it crashed there).
    memdir = tempfile.mkdtemp(prefix="memory-index-selftest-")
    for real in ("railway-list-variables-dumps-secret-values.md",
                 "do-apps-get-info-dumps-every-secret.md"):
        open(os.path.join(memdir, real), "w").close()
    failures = 0
    for name, body, expect in cases:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".md", dir=memdir, delete=False, encoding="utf-8"
        ) as fh:
            fh.write(body + "\n")
            tmp = fh.name
        try:
            found = run(tmp)
        finally:
            os.unlink(tmp)
        kinds = {f.split()[0].rstrip(":") for f in found}
        if expect is None:
            ok = not found
        else:
            ok = expect in kinds
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}"
              f"{'' if ok else '  -> got ' + (str(sorted(kinds)) or 'nothing')}")
        failures += 0 if ok else 1

    # truncation is size-driven, so test it on its own
    big = "- [a](railway-list-variables-dumps-secret-values.md)\n" * 900
    with tempfile.NamedTemporaryFile(
        "w", suffix=".md", dir=memdir, delete=False, encoding="utf-8"
    ) as fh:
        fh.write(big)
        tmp = fh.name
    try:
        trunc_fires = any(f.startswith("TRUNCATION") for f in run(tmp))
    finally:
        os.unlink(tmp)
    print(f"  {'ok  ' if trunc_fires else 'FAIL'}  truncation / index over the byte cap")
    failures += 0 if trunc_fires else 1

    print(f"\nself-test: {'PASS' if not failures else str(failures) + ' CHECK(S) CANNOT FAIL'}")
    return 0 if not failures else 1


def main() -> int:
    if "--self-test" in sys.argv:
        print("self-test: does each check fire on the defect it names?")
        return self_test()

    path = INDEX
    problems = run(path)
    size = len(open(path, encoding="utf-8").read().encode())
    links = len(LINK.findall(open(path, encoding="utf-8").read()))
    print(f"{path}\n  {size} bytes (cap {READ_LIMIT}), {links} pointers")
    if not problems:
        print("  OK -- nothing truncated, nothing fused, nothing dangling")
        return 0
    print(f"\n{len(problems)} problem(s):\n")
    for p in problems:
        print("  " + p)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
