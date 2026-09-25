#!/usr/bin/env python3
"""Controls for check-memory-index.py.

The checker guards the memory index against three ways it can manufacture a fact no
memory file claims. These controls guard the CHECKER: each one replays a defect that
actually reached the founder, and asserts the check fires on it.

The index itself lives outside this repo and is gitignored, so nothing here reads it.
Every case is a fixture, so this suite means the same thing on any machine.

    python3 scripts/test_check_memory_index.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location(
    "cmi", os.path.join(HERE, "check-memory-index.py")
)
cmi = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cmi)


def kinds_for(body: str, extra_files: tuple[str, ...] = (),
              archived: tuple[str, ...] = ()) -> set[str]:
    """Run the checker over one fixture line and return the problem kinds it raised."""
    with tempfile.TemporaryDirectory() as d:
        for name in extra_files:
            open(os.path.join(d, name), "w").close()
        if archived:
            os.makedirs(os.path.join(d, "archive"), exist_ok=True)
            for name in archived:
                open(os.path.join(d, "archive", name), "w").close()
        path = os.path.join(d, "MEMORY.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body + "\n")
        return {p.split()[0].rstrip(":") for p in cmi.run(path)}


REAL = ("a.md", "b.md")

CASES: list[tuple[str, str, tuple[str, ...], str | None]] = [
    # --- the defect that caused this, replayed verbatim in shape -------------------
    (
        "THE REAL ONE: one hook, two vendors, one number",
        "- **NEVER** [Railway list_variables](a.md) · **NEVER** [DO apps-get-info](b.md) "
        "— both dump ~40 live secrets",
        REAL,
        "FUSION",
    ),
    (
        "its inverse: the same two links, each carrying its own count and ticket",
        "- **NEVER** [Railway list_variables = 33 PDO secrets 04/09, UNI-2655](a.md) · "
        "**NEVER** [DO apps-get-info = ~40 RA secrets 20/09, RA-7588](b.md)",
        REAL,
        None,
    ),
    # --- fusion, the other two shapes ---------------------------------------------
    ("two unrelated tickets in one entry", "- [x](a.md) — RA-7588 and UNI-2655", REAL, "FUSION"),
    ("two unrelated dates in one entry", "- [x](a.md) — 04/09 and 20/09", REAL, "FUSION"),
    # --- the refinement, and proof it did not blunt the check ---------------------
    (
        "a stated RELATION between two tickets is one fact, allowed",
        "- [UNI-2567 before UNI-2523](a.md)",
        REAL,
        None,
    ),
    (
        "the same two tickets with no relation still fires",
        "- [UNI-2567 and UNI-2523](a.md)",
        REAL,
        "FUSION",
    ),
    # --- dangling ------------------------------------------------------------------
    ("a pointer to a file that is not there", "- [x](no-such-memory.md)", (), "DANGLING"),
    ("a pointer that resolves", "- [x](a.md)", REAL, None),
]


def main() -> int:
    failures = 0

    for name, body, files, expect in CASES:
        got = kinds_for(body, files)
        ok = (expect in got) if expect else (not got)
        print(f"{'ok  ' if ok else 'FAIL'}  {name}"
              f"{'' if ok else f'  (expected {expect!r}, got {sorted(got) or None})'}")
        failures += 0 if ok else 1

    # Truncation is size-driven, so it gets its own case rather than a fixture line.
    over = "- [x](a.md)\n" * 3000
    fired = "TRUNCATION" in kinds_for(over.rstrip(), REAL)
    print(f"{'ok  ' if fired else 'FAIL'}  an index past the byte cap is reported, not silent")
    failures += 0 if fired else 1

    under = "- [x](a.md)"
    quiet = "TRUNCATION" not in kinds_for(under, REAL)
    print(f"{'ok  ' if quiet else 'FAIL'}  an index under the cap is not reported")
    failures += 0 if quiet else 1

    # Retiring a note is a decision. A pointer that still reaches it, or a file
    # archived while the index still claims it, hides that decision.
    arc_cases = [
        ("an index pointing into archive/ is reported",
         "- [x](archive/gone.md)", (), ("gone.md",), True),
        ("a note archived while still indexed is reported",
         "- [x](gone.md)", (), ("gone.md",), True),
        ("an archive that nothing points at is quiet",
         "- [x](a.md)", REAL, ("gone.md",), False),
    ]
    for name, body, files, arc, expect in arc_cases:
        fired = "ARCHIVE" in kinds_for(body, files, arc)
        ok = fired is expect
        print(f"{'ok  ' if ok else 'FAIL'}  {name}")
        failures += 0 if ok else 1

    # The checker ships its own self-test. If that cannot fail, neither can this suite.
    st = cmi.self_test()
    print(f"{'ok  ' if st == 0 else 'FAIL'}  the checker's own --self-test passes")
    failures += 0 if st == 0 else 1

    total = len(CASES) + 6
    print(f"\n{total - failures}/{total} controls passed")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
