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
    ("customer", "customer or personal data"),
    ("personal", "customer or personal data"),
    ("pii", "customer or personal data"),
)


SCRIPTS_REPO_DIR = "skills/pr-release-gate/scripts"
# Every script a GitHub workflow runs to judge a PR (auto-merge and the tier gate). A PR that
# changes one of them, or anything they import, is changing its own judge: Tier 1.
ENTRY_POINTS = ("auto_merge.py", "tier_gate.py")


def reserved_names(scripts_dir: Path | None = None) -> set[str]:
    """Every top-level module name the auto-merge decision imports, local or not (json, glob,
    pr_merge_ready, ...), lower-cased. A file or folder in the scripts directory with one of
    these names would be loaded by the decision in place of the real module (UNI-3547:
    machinery_paths alone protected only files that already exist, so a new `glob.py` beside
    receipt_autopublish.py classified Tier 2 and then ran inside the decision job)."""
    import ast
    base = scripts_dir or Path(__file__).resolve().parent
    names = set()
    for rel in machinery_paths(base):
        tree = ast.parse((base / rel.rsplit("/", 1)[1]).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0].lower() for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names.add(node.module.split(".")[0].lower())
    names.update(p.rsplit("/", 1)[1].split(".")[0].lower() for p in machinery_paths(base))
    return names


def reserved_hit(path: str, reserved: set[str]) -> bool:
    """True for any path in the scripts directory whose first component (file or folder, any
    suffix, any case) carries a reserved module name."""
    prefix = SCRIPTS_REPO_DIR + "/"
    if not path.lower().startswith(prefix.lower()):
        return False
    first = path[len(prefix):].split("/", 1)[0]
    return first.split(".", 1)[0].lower() in reserved


def machinery_paths(scripts_dir: Path | None = None) -> set[str]:
    """Every local module the auto-merge decision loads, as repo paths: auto_merge.py and the
    whole closure of its same-directory imports (today tier_classify, pr_merge_ready,
    receipt_autopublish). Computed from the code, never listed by hand.

    A judge that a PR can change and then merge as Tier 2 has authorised itself (merge-lanes:
    a control cannot authorise itself). A hand-kept list missed pr_merge_ready.py and
    receipt_autopublish.py on the first review round (UNI-3547, Codex P1); this closure
    cannot drift from the imports. An unreadable or unparseable module raises Unparseable,
    so the whole PR is Tier 1."""
    import ast
    base = scripts_dir or Path(__file__).resolve().parent
    seen: set[str] = set()
    todo = list(ENTRY_POINTS)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        try:
            tree = ast.parse((base / name).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            raise Unparseable(f"cannot read the auto-merge module {name}: {exc}")
        for node in ast.walk(tree):
            mods = ([a.name for a in node.names] if isinstance(node, ast.Import)
                    else [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level
                    else [])
            for mod in mods:
                candidate = mod.split(".")[0] + ".py"
                if (base / candidate).is_file():
                    todo.append(candidate)
    return {f"{SCRIPTS_REPO_DIR}/{n}" for n in seen}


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


def classify(paths: object, tier1_list_text: str | None, scripts_dir: Path | None = None) -> dict:
    """{"tier": 1 or 2, "reasons": [...]}. Never raises for bad input: bad input is Tier 1.
    `scripts_dir` is where the running auto-merge code lives (default: beside this file)."""
    try:
        if not isinstance(paths, (list, tuple)) or not paths:
            raise Unparseable("no changed paths: nothing to classify")
        checked = [_check_path(p) for p in paths]
        globs = [(g, _glob_to_regex(g)) for g in parse_tier1_list(tier1_list_text)]
        reserved = reserved_names(scripts_dir)
    except Unparseable as exc:
        return {"tier": 1, "reasons": [f"unknown input: {exc}"]}
    reasons = []
    for path in checked:
        low = path.lower()
        if reserved_hit(path, reserved):
            reasons.append(f"{path}: a module name the auto-merge decision loads "
                           "(a judge cannot clear itself)")
            continue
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
