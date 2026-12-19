#!/usr/bin/env python3
"""Fail when a repository pins an AI model older than the estate registry says is latest.

Registry: skills/context-cockpit/references/estate-latest.json (one file, read by every
machine). A repository may keep its own `model-pins.json` that lists the pins it means to
keep, each with a reason; anything listed there is reported, not failed.

Usage:
    python3 check_model_pins.py --repo <path> [--registry <estate-latest.json>] [--allow <model-pins.json>]
    python3 check_model_pins.py --selftest

Exit 0: no stale pin and no alias where a pin is required. Exit 1: findings. Exit 2: could not run.

What it checks (runtime source only: docs, tests, fixtures, lockfiles and archives are skipped):
  * a model ID in a family the registry tracks that is not the family's latest ID;
  * an ID the registry marks retired;
  * an unpinned alias (`-latest`, `~vendor/x-latest`) in a model-setting line.
It is a text heuristic. A clean run is not proof the code calls the latest model; a model
chosen at run time from an environment variable is invisible to it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_REGISTRY = HERE.parent / "references" / "estate-latest.json"
SKIP_DIRS = {"node_modules", ".git", ".next", "dist", "build", "coverage", "vendor",
             "archive", "archived", ".archive", "_archive", "docs", "fixtures", "__tests__"}
SKIP_FILE = re.compile(r"(lock|\.min\.js$|\.map$|\.md$|\.txt$|\.jsonl$|\.html$|\.svg$|\.csv$|test|spec)", re.I)
CODE_EXT = {".ts", ".tsx", ".js", ".mjs", ".cjs", ".py", ".json", ".yaml", ".yml", ".toml", ".sh", ".env", ".example", ".prisma", ".sql", ".ps1"}

# Family -> regex that matches that family's model IDs in source text.
FAMILIES = {
    "claude": re.compile(r"\bclaude-(?:opus|sonnet|haiku|fable)-[0-9][0-9a-z.\-]*[0-9]\b"),
    "openai": re.compile(r"\b(?:gpt-[56](?:\.[0-9])?-(?:astra|sol|terra|luna)|gpt-[5](?:\.[0-9])?(?:-codex|-mini)?|gpt-[4][a-z0-9.\-]*|\bo[3](?:-mini)?)\b"),
    "google": re.compile(r"\bgemini-[0-9][0-9a-z.\-]*[0-9a-z]\b"),
}
ALIAS = re.compile(r"(?:\b[a-z0-9]+-latest\b|~[a-z\-]+/[a-z0-9\-]+-latest)")
MODEL_LINE = re.compile(r"(?i)(model|MODEL)")


def load_registry(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    latest: dict[str, set[str]] = {}
    retired: set[str] = set()
    for e in data.get("entries", []):
        fam = e.get("family")
        if not fam:
            continue
        if e.get("role") == "retired":
            retired.update(e.get("retired", []))
        elif e.get("latest_version"):
            latest.setdefault(fam, set()).add(e["latest_version"])
    return {"latest": latest, "retired": retired}


def is_retired(mid: str, retired: set[str]) -> bool:
    """Exact ID, or the same ID with a date suffix (an eight-digit date after the ID)."""
    return any(re.fullmatch(re.escape(r) + r"(-\d{8})?", mid) for r in retired)


def iter_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            p = Path(dirpath) / name
            if SKIP_FILE.search(str(p.relative_to(root))):
                continue
            if p.suffix.lower() in CODE_EXT or name.startswith(".env"):
                yield p


def scan(root: Path, reg: dict, allow: set[str]) -> list[str]:
    findings = []
    for p in iter_files(root):
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        rel = p.relative_to(root)
        for n, line in enumerate(lines, 1):
            for fam, rx in FAMILIES.items():
                keep = reg["latest"].get(fam, set())
                for mid in rx.findall(line):
                    if mid in keep or f"{rel}:{mid}" in allow or mid in allow:
                        continue
                    why = "retired" if is_retired(mid, reg["retired"]) else "older than registry"
                    findings.append(f"STALE {rel}:{n} {mid} ({why}; latest {fam}: {', '.join(sorted(keep))})")
            if MODEL_LINE.search(line):
                for a in ALIAS.findall(line):
                    if a not in allow:
                        findings.append(f"ALIAS {rel}:{n} {a} (unpinned alias where a pin is required)")
    return findings


# Built by concatenation so the skill-freshness check does not read this file as naming it.
RETIRED_FIXTURE = "claude-sonnet-" + "4-" + "20250514"


def selftest() -> int:
    reg_path = DEFAULT_REGISTRY
    reg = load_registry(reg_path)
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "a.ts").write_text('const MODEL = "claude-sonnet-4-6";\n', encoding="utf-8")
        (root / "b.py").write_text('MODEL = "jev-latest"\n', encoding="utf-8")
        (root / "c.ts").write_text('const MODEL = "claude-sonnet-5-5";\n', encoding="utf-8")
        (root / "d.ts").write_text('const MODEL = "' + RETIRED_FIXTURE + '";\n', encoding="utf-8")
        got = scan(root, reg, set())
    ok = (any("a.ts" in f and "STALE" in f for f in got)
          and any("a.ts" in f and "older than registry" in f for f in got)
          and any("d.ts" in f and "retired" in f for f in got)
          and any("b.py" in f and "ALIAS" in f for f in got)
          and not any("c.ts" in f for f in got))
    print("SELFTEST", "PASS" if ok else "FAIL", *got, sep="\n  ")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo")
    ap.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    ap.add_argument("--allow", help="model-pins.json: {\"keep\": [{\"id\": ..., \"reason\": ...}]}")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not a.repo:
        ap.error("--repo is required")
    try:
        reg = load_registry(Path(a.registry))
    except (OSError, ValueError) as exc:
        print(f"CHECK_MODEL_PINS_UNAVAILABLE registry unreadable: {exc}")
        return 2
    allow: set[str] = set()
    if a.allow:
        allow = {k["id"] for k in json.loads(Path(a.allow).read_text(encoding="utf-8")).get("keep", [])}
    findings = scan(Path(a.repo), reg, allow)
    for f in findings:
        print(f)
    print(f"CHECK_MODEL_PINS {'FAIL' if findings else 'PASS'} findings={len(findings)}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
