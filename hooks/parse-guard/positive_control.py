#!/usr/bin/env python3
"""positive_control.py — refuse to trust a miss from a matcher that cannot hit.

THE DEFECT THIS CLOSES
----------------------
The sibling `parse_guard.py` catches a file that will not parse. This catches
the other half, which is the more expensive one because it produces no error at
all. Four instances in a single session, 2026-09-16:

  * a regex counting ruff findings per directory returned 0 everywhere, because
    ruff 0.15 prints `--> path:line` and the pattern expected `path:line`. Zero
    findings from a broken pattern looks exactly like a clean repo.
  * a hand-rolled TOML reader reported "2 dependencies" against an actual 14.
  * a grep for collection errors matched 130 lines, because it matched the word
    "error" inside test NAMES.
  * an AST scan reported 22 tests asserting nothing; the assertions were one
    level down inside a helper, and the real number was near zero.

None of those raised. Each produced a confident number that was wrong, and each
would have died instantly against one input whose answer was known in advance.

THE RULE
--------
A matcher must prove it can return a hit before any miss it reports is believed.
Three lines, once, at the top of the throwaway script:

    from positive_control import trusted_matcher, trusted_count
    rx = trusted_matcher(r"^(.+\\.py):(\\d+):", must_match="a/b.py:12: F401 x")
    n  = trusted_count("ruff findings", found, control_found)

This is a convention with a helper, not an automatic gate — nothing can detect
an arbitrary script's intent. What it does is make the disciplined version
shorter to write than the undisciplined one.

    python3 positive_control.py --selftest
"""
from __future__ import annotations

import re
import sys


class ControlFailed(AssertionError):
    """The check could not find a case whose answer was known in advance."""


def trusted_matcher(pattern: str, must_match: str, label: str = "") -> re.Pattern:
    """Compile `pattern`, but only return it once it has matched `must_match`.

    `must_match` is a sample you KNOW the pattern should hit — ideally one line
    of the real output, pasted. A pattern that fails here would have reported
    every subsequent miss as a clean result.
    """
    rx = re.compile(pattern)
    if not rx.search(must_match):
        raise ControlFailed(
            f"{label or 'matcher'}: pattern {pattern!r} does not match its own "
            f"control sample {must_match!r}. Every 'no matches' it reports would "
            f"be a lie about the data rather than a fact about it."
        )
    return rx


def trusted_count(label: str, result, control) -> int:
    """Return len(result) only when `control` proved the search can find things.

    Use when the search is a function rather than a pattern: run it once over an
    input you know contains a hit, pass that as `control`.
    """
    if not control:
        raise ControlFailed(
            f"{label}: the control case returned nothing, so this search cannot "
            f"be shown to work. A result of {len(result or [])} is unusable — it "
            f"is indistinguishable from a broken query."
        )
    return len(result or [])


def trusted_absence(label: str, result, control) -> bool:
    """True only for an absence the search has earned the right to report."""
    if not control:
        raise ControlFailed(
            f"{label}: cannot report absence — the control case found nothing "
            f"either, so the search itself is unproven."
        )
    return not result


def selftest() -> int:
    ok = True

    # RED: the real 2026-09-16 failure. ruff 0.15 prints an arrow prefix, so the
    # naive pattern matches nothing and every directory reads as clean.
    try:
        trusted_matcher(r"^[^ ]+\.py:\d+", must_match="  --> swarm/foo.py:12:5: F401",
                        label="ruff-concise")
        print("FAIL: the known-bad pattern was accepted")
        ok = False
    except ControlFailed:
        print("ok  known-bad pattern rejected")

    # GREEN: the corrected pattern is accepted against the same sample.
    try:
        rx = trusted_matcher(r"[^ ]+\.py:\d+", must_match="  --> swarm/foo.py:12:5: F401",
                             label="ruff-concise")
        assert rx.search("  --> a/b.py:1:1: F401")
        print("ok  corrected pattern accepted")
    except ControlFailed:
        print("FAIL: the corrected pattern was rejected")
        ok = False

    for fn, name in ((trusted_count, "trusted_count"), (trusted_absence, "trusted_absence")):
        try:
            fn(name, [], [])
            print(f"FAIL: {name} accepted an unproven search")
            ok = False
        except ControlFailed:
            print(f"ok  {name} refuses an unproven search")

    if trusted_count("proven", [1, 2, 3], ["control hit"]) != 3:
        print("FAIL: trusted_count miscounted a proven search")
        ok = False
    else:
        print("ok  proven search counts normally")

    if not trusted_absence("proven", [], ["control hit"]):
        print("FAIL: a proven, genuinely empty search was not reported as absence")
        ok = False
    else:
        print("ok  proven empty search reports absence")

    print("SELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(selftest() if "--selftest" in sys.argv else 0)
