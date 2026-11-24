#!/usr/bin/env python3
"""Map a pull request's changed paths to Tier 1 or Tier 2. The one owner of that rule.

Founder ruling 24/11/2026 (R2): Tier 2 PRs (docs, tests, internal tooling and gate scripts,
page copy, look and layout, dependency bumps) may merge themselves once every required check
and `nexus/release-receipt` are green. Tier 1 PRs always wait for Phill: auth, sessions,
roles and permissions, tenancy and RLS, billing and payments, database migrations, customer
or personal data, secrets, and AI in insurance claims.

A path is Tier 1 if it matches a built-in pattern below, or a glob in the repository's own
committed list (`.github/tier1-paths.txt`, read from the BASE branch by the workflow, never
from the PR head, so a PR cannot reclassify itself). One Tier 1 path makes the whole PR
Tier 1.

Fail-safe: anything this script cannot read with certainty is Tier 1. That covers an empty
or missing path list, a missing or unreadable repo list, an absolute path, a `..` segment,
a control character, or a non-string entry. Over-matching is deliberate: a Tier 2 change
wrongly called Tier 1 waits for Phill, which is safe; the reverse merges unreviewed by him.

Usage:
  tier_classify.py --tier1-list .github/tier1-paths.txt --paths-file changed.txt
  (prints one JSON object: {"tier": 1|2, "reasons": [...]}; exit 0 either way, 2 on bad usage)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DEFAULT_LIST = ".github/tier1-paths.txt"

# Substrings of the lower-cased path. Each names a Tier 1 area from the ruling. Substring,
# not whole word, on purpose: "authz", "oauth", "sessions", "payments", "webhooks" and
# "policies" must all match, and a false match only costs a wait for Phill.
BUILTIN_PATTERNS: tuple[tuple[str, str], ...] = (
    ("migration", "database migration"),
    ("prisma", "database schema (prisma)"),
    ("schema.sql", "database schema"),
    ("auth", "auth"),
    ("session", "sessions"),
    ("login", "auth"),
    ("permission", "roles and permissions"),
    ("rbac", "roles and permissions"),
    ("role", "roles and permissions"),
    ("tenan", "tenancy"),
    ("rls", "row-level security"),
    ("polic", "security policy"),
    ("stripe", "payments"),
    ("billing", "billing"),
    ("payment", "payments"),
    ("invoice", "billing"),
    ("checkout", "payments"),
    ("webhook", "webhooks"),
    ("secret", "secrets"),
    ("credential", "secrets"),
    (".env", "secrets"),
    ("middleware", "request middleware"),
    ("supabase", "database and RLS"),
    ("claim", "AI in insurance claims"),
    ("insur", "AI in insurance claims"),
    ("personal", "customer or personal data"),
    ("pii", "customer or personal data"),
)


class Unparseable(ValueError):
    """Input this script cannot classify with certainty: the caller must treat it as Tier 1."""


def _glob_to_regex(glob: str) -> re.Pattern:
    """`**` crosses directories, `*` and `?` do not; a trailing `/` means everything under it."""
    if glob.endswith("/"):
        glob += "**"
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
            if glob.startswith("/", i):  # `a/**/b` also matches `a/b`
                out[-1] = "(?:.*/)?"
                i += 1
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    # Case-insensitive: a case-folding checkout (macOS, Windows) treats Auth/ and auth/ alike.
    return re.compile("".join(out) + r"\Z", re.IGNORECASE)


def parse_tier1_list(text: str | None) -> list[str]:
    """The repo's committed globs. None (file absent or unreadable) is Unparseable."""
    if text is None:
        raise Unparseable(f"no {DEFAULT_LIST} on the base branch: this repo has not opted in")
    globs = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("/") or "\x00" in line:
            raise Unparseable(f"bad line in {DEFAULT_LIST}: {raw!r}")
        globs.append(line)
    return globs


def _check_path(path: object) -> str:
    if not isinstance(path, str) or not path:
        raise Unparseable(f"changed path is not a non-empty string: {path!r}")
    if any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise Unparseable(f"changed path holds a control character: {path!r}")
    if path.startswith("/") or "\\" in path or ".." in path.split("/"):
        raise Unparseable(f"changed path is not a plain repo-relative path: {path!r}")
    return path


def classify(paths: object, tier1_list_text: str | None) -> dict:
    """{"tier": 1 or 2, "reasons": [...]}. Never raises for bad input: bad input is Tier 1."""
    try:
        if not isinstance(paths, (list, tuple)) or not paths:
            raise Unparseable("no changed paths: nothing to classify")
        checked = [_check_path(p) for p in paths]
        globs = [(g, _glob_to_regex(g)) for g in parse_tier1_list(tier1_list_text)]
    except Unparseable as exc:
        return {"tier": 1, "reasons": [f"unknown input: {exc}"]}
    reasons = []
    for path in checked:
        low = path.lower()
        for needle, area in BUILTIN_PATTERNS:
            if needle in low:
                reasons.append(f"{path}: {area} (built-in '{needle}')")
                break
        else:
            for glob, rx in globs:
                if rx.match(path):
                    reasons.append(f"{path}: listed in {DEFAULT_LIST} ('{glob}')")
                    break
    if reasons:
        return {"tier": 1, "reasons": reasons}
    return {"tier": 2, "reasons": [f"{len(checked)} path(s), none in a Tier 1 area"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tier1-list", required=True, help="the repo's tier1-paths.txt (base branch copy)")
    ap.add_argument("--paths-file", required=True, help="changed paths, one per line")
    args = ap.parse_args(argv)
    try:
        listed = Path(args.tier1_list).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        listed = None
    try:
        paths = [p for p in Path(args.paths_file).read_text(encoding="utf-8").split("\n") if p]
    except (OSError, UnicodeDecodeError):
        paths = None
    print(json.dumps(classify(paths, listed)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
