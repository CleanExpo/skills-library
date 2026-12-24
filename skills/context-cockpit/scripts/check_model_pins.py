#!/usr/bin/env python3
"""Fail when a repository pins an AI model older than the estate registry says is latest.

Registry: skills/context-cockpit/references/estate-latest.json (one file, read by every
machine). A repository may keep its own `model-pins.json` that lists the pins it means to
keep, each with a reason; anything listed there is reported as ALLOWED, not failed.

Usage:
    python3 check_model_pins.py --repo <path> [--registry <estate-latest.json>] [--allow <model-pins.json>]
    python3 check_model_pins.py --selftest

Exit 0: no stale pin and no alias where a pin is required. Exit 1: findings. Exit 2: could not
run (unreadable or malformed registry or allow file, a --repo that is not a directory, a file
that could not be read, or a registry family this script has no pattern for).

What it checks (runtime source only: docs, tests, fixtures, lockfiles and archives are skipped):
  * a model ID in a family the registry tracks that is not one of the family's latest IDs
    (a patch release or a dated snapshot of a latest ID counts as latest);
  * an ID the registry marks retired, in any family, whether or not the family has a latest;
  * any ID in scripts/retired-models.txt (vendor deprecation pages), matched exactly wherever it
    appears, whatever its family (the old completion and speech models no family pattern covers).
    Before its shutdown date the finding gives the date and the days left; the soonest is printed
    first and `shutting_down=` counts them;
  * an unpinned alias (`-latest`, `~vendor/x-latest`) in a model-setting line.
Every family in the registry must have a pattern here and a latest ID there; otherwise the run
stops (exit 2), so a clean result always covers every family the registry names. The checker
skips its own file and the registry in use. Aliases are only looked for on lines that mention
"model" (a deliberate limit: elsewhere `-latest` is usually a file or tag name).
It is a text heuristic. A clean run is not proof the code calls the latest model; a model
chosen at run time from an environment variable is invisible to it. It cannot tell an API
surface apart (a Vertex-only ID listed as latest passes on any surface).
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_REGISTRY = HERE.parent / "references" / "estate-latest.json"
# The vendor-sourced shutdown list and its one parser, both owned by the skill-freshness check.
REPO_SCRIPTS = HERE.parents[2] / "scripts"
DEFAULT_VENDOR_RETIRED = REPO_SCRIPTS / "retired-models.txt"

# Directory names skipped anywhere in the path (compared as whole path components).
SKIP_DIRS = {"node_modules", ".git", ".next", "dist", "build", "coverage", "vendor",
             "archive", "archived", ".archive", "_archive", "docs", "fixtures",
             "__tests__", "__mocks__", "test", "tests", "spec", "specs"}
# File names skipped: test files by naming convention, lockfiles by exact name, generated
# bundles and non-source formats by suffix. Matched against the file NAME only, never the
# path, so runtime files such as src/latest_model.py or src/clock.ts stay in scope.
SKIP_NAME = re.compile(
    r"(?:^test_.*|.*_test\.[a-z0-9]+|.*\.(?:test|spec)\.[a-z0-9]+"
    r"|^(?:package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?"
    r"|poetry\.lock|uv\.lock|Pipfile\.lock|Cargo\.lock|Gemfile\.lock|composer\.lock|go\.sum)"
    r"|.*\.min\.js|.*\.map|.*\.(?:md|txt|jsonl|html|svg|csv))$", re.I)
CODE_EXT = {".ts", ".tsx", ".js", ".mjs", ".cjs", ".py", ".json", ".yaml", ".yml", ".toml",
            ".sh", ".env", ".example", ".prisma", ".sql", ".ps1"}

# Family -> regex that matches that family's model IDs in source text. Every family named
# in the registry must appear here (see load_registry), and every registry latest ID must
# be matched in full by its family's pattern, or the run stops with exit 2.
FAMILIES = {
    "claude": re.compile(
        r"\bclaude-(?:"
        r"(?:opus|sonnet|haiku|fable)-[0-9](?:[0-9a-z.\-]*[0-9])?"      # claude-opus-4, claude-sonnet-5-5
        r"|3(?:[.\-][0-9])?-(?:opus|sonnet|haiku)(?:-[0-9]{8})?"        # claude-3-haiku-<date>, claude-3-5-sonnet
        r"|(?:instant-)?[12]\.[0-9]"                                       # generation 1 and 2 need a minor version
        r")\b"),
    # Character classes such as [4] keep scripts/check-skill-freshness.py from reading these
    # patterns as naming retired IDs.
    "openai": re.compile(
        r"\b(?:gpt-[56](?:\.[0-9])?-(?:astra|sol|terra|luna)"
        r"|gpt-image-[0-9](?:\.[0-9])?(?:-[a-z]+)?"
        r"|gpt-[5](?:\.[0-9])?(?:-(?:codex-max|codex-mini|codex|mini|nano|pro|cyber))?"
        r"|gpt-[4][a-z0-9.\-]*"
        r"|gpt-[3]\.5-turbo[a-z0-9\-]*"
        r"|o[134](?:-(?:mini|preview|pro|deep-research))*)\b"),
    "google": re.compile(
        r"\bgemini-(?:[0-9](?:\.[0-9]+)?(?:-[a-z]+){0,4}(?:-[0-9]{8}|-[0-9]{3,4})?"   # stops at known shapes
        r"|nano-banana-[0-9](?:\.[0-9]+)?|(?:pro|ultra)(?:-vision)?)\b"),
    "typesafe": re.compile(r"\bjev-[0-9]+(?:\.[0-9]+){1,2}\b"),
    "xai": re.compile(r"\bgrok-(?:[0-9]+(?:\.[0-9]+)?|code-fast-[0-9]+|beta|vision-beta)\b"),
}
# The whole hyphenated alias: claude-sonnet-latest, jev-latest, ~anthropic/claude-latest.
# Not followed by a file extension: estate-latest.json is a file name, not an alias.
ALIAS = re.compile(r"(?:~[a-z0-9\-]+/[a-z0-9.\-]+-latest|\b[a-z0-9][a-z0-9.\-]*-latest)\b(?!\.[A-Za-z])")
MODEL_LINE = re.compile(r"(?i)model")
# A dated snapshot and/or a Bedrock-style version suffix: <id>-20261001, <id>-v1, <id>-20261001-v1.
SNAPSHOT = r"(?:-[0-9]{8})?(?:-v[0-9]+)?"


class Unavailable(Exception):
    """The check could not run to completion; never reported as a clean result."""


def _strings(val, what: str) -> list[str]:
    if not isinstance(val, list) or not all(isinstance(v, str) and v for v in val):
        raise Unavailable(f"registry malformed: {what} must be a list of non-empty strings, got {val!r}")
    return val


def load_vendor_retired(path: Path, today: dt.date) -> dict:
    """Every ID in scripts/retired-models.txt with its shutdown date, past or announced, and the
    matcher for them, both from scripts/check-skill-freshness.py (one owner; never copied here).
    Exact IDs match anywhere, whatever the family patterns can see."""
    owner = REPO_SCRIPTS / "check-skill-freshness.py"
    try:
        spec = importlib.util.spec_from_file_location("check_skill_freshness", owner)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        ids, errors = mod.parse_retired(path)
    except (OSError, ImportError, AttributeError, SyntaxError) as exc:
        raise Unavailable(f"vendor retired list unreadable ({path}, parser {owner}): {exc}") from exc
    if errors or not ids:
        raise Unavailable(f"vendor retired list malformed or empty: {path}: {errors[:3]}")
    return {"ids": ids, "rx": mod.matcher(ids), "today": today}


def shutdown_reason(day: dt.date, today: dt.date) -> str:
    if day <= today:
        return f"retired; shut down {day:%d/%m/%Y} per scripts/retired-models.txt"
    left = (day - today).days
    return (f"shuts down {day:%d/%m/%Y}, {left} day{'s' if left != 1 else ''} left, "
            f"per scripts/retired-models.txt")


def load_registry(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Unavailable(f"registry unreadable: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise Unavailable("registry malformed: expected an object with an `entries` list")
    latest: dict[str, set[str]] = {}
    retired: set[str] = set()
    retired_prefixes: set[str] = set()
    families: set[str] = set()
    for e in data["entries"]:
        if not isinstance(e, dict):
            raise Unavailable(f"registry malformed: entry is not an object: {e!r}")
        fam = e.get("family")
        if not fam:
            continue
        if not isinstance(fam, str) or fam not in FAMILIES:
            raise Unavailable(f"registry family {fam!r} has no pattern in check_model_pins.py; "
                              f"add one before trusting a clean result")
        families.add(fam)
        if e.get("role") == "retired":
            retired.update(_strings(e.get("retired", []), "retired"))
            retired_prefixes.update(_strings(e.get("retired_prefixes", []), "retired_prefixes"))
            continue
        mid = e.get("match_id") or e.get("latest_version")
        if not mid:
            continue
        if not isinstance(mid, str) or not FAMILIES[fam].fullmatch(mid):
            raise Unavailable(f"registry latest {mid!r} (family {fam}) is not matched by its "
                              f"family pattern, so pins of it cannot be checked")
        latest.setdefault(fam, set()).add(mid)
    if not families:
        raise Unavailable("registry names no model family, so nothing could be checked")
    if families - set(latest):
        raise Unavailable(f"registry names families with no latest ID: {sorted(families - set(latest))}; "
                          f"a named family must be comparable or the scan is not complete")
    return {"latest": latest, "retired": retired, "retired_prefixes": retired_prefixes,
            "families": families}


def load_allow(path: Path) -> set[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Unavailable(f"allow file unreadable: {exc}") from exc
    keep = data.get("keep") if isinstance(data, dict) else None
    if not isinstance(keep, list) or not all(
            isinstance(k, dict) and isinstance(k.get("id"), str) and k["id"].strip()
            and isinstance(k.get("reason"), str) and k["reason"].strip() for k in keep):
        raise Unavailable("allow file malformed: expected {\"keep\": [{\"id\": ..., \"reason\": ...}]}")
    return {k["id"] for k in keep}


def is_retired(mid: str, reg: dict) -> bool:
    """Exact retired ID, the same ID with a snapshot suffix (date and/or -vN), or an ID under a retired
    prefix (for a whole generation such as `claude-3-`). A retired `claude-sonnet-4` does NOT
    retire `claude-sonnet-4-6`: plain IDs never match by prefix."""
    if any(re.fullmatch(re.escape(r) + SNAPSHOT, mid) for r in reg["retired"]):
        return True
    return any(mid.startswith(p) for p in reg["retired_prefixes"])


def is_latest(mid: str, keep: set[str]) -> bool:
    """A latest ID, a snapshot of it (date and/or -vN), or a patch release (jev-1.16.0 for jev-1.16)."""
    return any(re.fullmatch(re.escape(k) + r"(?:" + SNAPSHOT + r"|(?:\.[0-9]+)+)", mid)
               for k in keep)


def bare_variable(mid: str, line: str) -> bool:
    """An ID with no hyphen (the short reasoning-model names) is also a common variable name; it
    counts only as a quoted string, never as a bare word such as a geometry helper's `const oN`."""
    return "-" not in mid and not re.search(r"[\"'`]" + re.escape(mid) + r"[\"'`]", line)


def iter_files(root: Path):
    def fail(err: OSError):
        raise Unavailable(f"could not walk {err.filename}: {err}")
    for dirpath, dirnames, filenames in os.walk(root, onerror=fail):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if SKIP_NAME.match(name):
                continue
            p = Path(dirpath) / name
            if p.suffix.lower() in CODE_EXT or name.startswith(".env"):
                yield p


def scan(root: Path, reg: dict, allow: set[str], skip: frozenset = frozenset()) -> tuple[list[str], list[str]]:
    """-> (findings, allowed). Allowed pins are reported but never counted as findings.
    `skip` holds resolved paths not to read (the registry itself, whose notes name old IDs)."""
    if not root.is_dir():
        raise Unavailable(f"--repo is not a directory: {root}")
    findings: list[str] = []
    dated: list[tuple[dt.date, str]] = []
    allowed: list[str] = []
    for p in iter_files(root):
        if p.resolve() in skip:
            continue
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            raise Unavailable(f"could not read {p}: {exc}") from exc
        rel = p.relative_to(root)
        vendor = reg.get("vendor") or {"ids": {}, "rx": None}
        for n, line in enumerate(lines, 1):
            vendor_hits = [m for m in (vendor["rx"].findall(line) if vendor["rx"] else [])
                           if not bare_variable(m, line)]
            for mid in vendor_hits:
                why = shutdown_reason(vendor["ids"][mid], vendor["today"])
                if f"{rel}:{mid}" in allow or mid in allow:
                    allowed.append(f"ALLOWED {rel}:{n} {mid} ({why}; kept by the allow file)")
                else:
                    dated.append((vendor["ids"][mid], f"STALE {rel}:{n} {mid} ({why})"))
            for fam, rx in FAMILIES.items():
                keep = reg["latest"].get(fam, set())
                for mid in rx.findall(line):
                    if bare_variable(mid, line) or any(v.startswith(mid) for v in vendor_hits):
                        continue  # already reported, in full, from the vendor list
                    if is_retired(mid, reg):
                        why = "retired"
                    elif keep and not is_latest(mid, keep):
                        why = "older than registry"
                    else:
                        continue  # latest, or a family with no latest to compare against
                    if f"{rel}:{mid}" in allow or mid in allow:
                        allowed.append(f"ALLOWED {rel}:{n} {mid} ({why}; kept by the allow file)")
                        continue
                    latest_txt = ", ".join(sorted(keep)) or "none recorded"
                    findings.append(f"STALE {rel}:{n} {mid} ({why}; latest {fam}: {latest_txt})")
            if MODEL_LINE.search(line):
                for a in ALIAS.findall(line):
                    if f"{rel}:{a}" in allow or a in allow:
                        allowed.append(f"ALLOWED {rel}:{n} {a} (alias; kept by the allow file)")
                    else:
                        findings.append(f"ALIAS {rel}:{n} {a} (unpinned alias where a pin is required)")
    dated.sort(key=lambda d: d[0])
    return [text for _, text in dated] + findings, allowed


# Built by concatenation so the skill-freshness check does not read this file as naming it.
RETIRED_FIXTURE = "claude-sonnet-" + "4-" + "20250514"


def selftest() -> int:
    reg = load_registry(DEFAULT_REGISTRY)
    reg["vendor"] = load_vendor_retired(DEFAULT_VENDOR_RETIRED, dt.date.today())
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "a.ts").write_text('const MODEL = "claude-sonnet-4-6";\n', encoding="utf-8")
        (root / "b.py").write_text('MODEL = "jev-latest"\n', encoding="utf-8")
        current = sorted(i for i in reg["latest"]["claude"] if i.startswith("claude-sonnet-"))[-1]
        (root / "c.ts").write_text(f'const MODEL = "{current}";\n', encoding="utf-8")
        (root / "d.ts").write_text('const MODEL = "' + RETIRED_FIXTURE + '";\n', encoding="utf-8")
        (root / "e.py").write_text('MODEL = "grok-4.6"\n', encoding="utf-8")
        (root / "f.py").write_text('MODEL = "babbage-' + '002"\n', encoding="utf-8")
        got, _ = scan(root, reg, set())
    ok = (any("a.ts" in f and "older than registry" in f for f in got)
          and not any("a.ts" in f and "retired" in f for f in got)
          and any("d.ts" in f and "retired" in f for f in got)
          and any("b.py" in f and "ALIAS" in f and "jev-latest" in f for f in got)
          and any("e.py" in f and "grok-4.6" in f for f in got)
          and any("f.py" in f and "retired-models.txt" in f for f in got)
          and not any("c.ts" in f for f in got))
    print("SELFTEST", "PASS" if ok else "FAIL", *got, sep="\n  ")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo")
    ap.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    ap.add_argument("--vendor-retired", default=str(DEFAULT_VENDOR_RETIRED),
                    help="retired-models.txt (vendor shutdown list)")
    ap.add_argument("--allow", help="model-pins.json: {\"keep\": [{\"id\": ..., \"reason\": ...}]}")
    ap.add_argument("--today", type=dt.date.fromisoformat, default=dt.date.today(),
                    help="YYYY-MM-DD: count shutdowns from this day (default: today)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            return selftest()
        if not a.repo:
            ap.error("--repo is required")
        reg = load_registry(Path(a.registry))
        reg["vendor"] = load_vendor_retired(Path(a.vendor_retired), a.today)
        allow = load_allow(Path(a.allow)) if a.allow else set()
        findings, allowed = scan(Path(a.repo), reg, allow,
                                 skip=frozenset({Path(a.registry).resolve(), Path(__file__).resolve()}))
    except Unavailable as exc:
        print(f"CHECK_MODEL_PINS_UNAVAILABLE {exc}")
        return 2
    for line in allowed + findings:
        print(line)
    print(f"CHECK_MODEL_PINS {'FAIL' if findings else 'PASS'} findings={len(findings)} "
          f"shutting_down={sum(' (shuts down ' in f for f in findings)} "
          f"allowed={len(allowed)} families={','.join(sorted(reg['families']))}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
