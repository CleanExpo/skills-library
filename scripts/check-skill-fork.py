#!/usr/bin/env python3
"""A heavy skill body, once invoked, stays in context for the whole session. Decide it.

Claude Code appends an invoked SKILL.md to the conversation and never removes it; after
compaction it re-attaches the first 5,000 tokens of each invoked skill (25,000 shared).
`context: fork` runs a skill in its own subagent instead, so its body never lands in the
main context. That only makes sense for a skill with explicit, self-contained instructions;
doctrine ("apply these rules while you work") has to stay inline.

This guard makes the choice explicit. Every SKILL.md at or over HEAVY bytes must either:

  - declare `context: fork` in its frontmatter, or
  - be named in scripts/skill-fork-manifest.txt with a reason it stays inline.

Anything else exits 1 with the offender named. A manifest entry for a skill that is no
longer heavy is reported as STALE so the file does not accrete. `--self-test` proves the
guard fires on a planted heavy, undeclared skill.
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

HEAVY = 16_000
SKIP_DIRS = {"deprecated", "in-progress", "personal", "node_modules", ".git"}


def frontmatter_value(text: str, key: str) -> str:
    if not text.startswith("---"):
        return ""
    end = text.find("\n---", 3)
    if end < 0:
        return ""
    m = re.search(rf"^{re.escape(key)}:\s*(.*)$", text[3:end], re.M)
    return m.group(1).strip().strip("\"'") if m else ""


def read_manifest(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, reason = line.partition(":")
        out[name.strip()] = reason.strip()
    return out


def check(skills: Path, manifest: Path) -> tuple[list[str], list[str]]:
    declared = read_manifest(manifest)
    findings, heavy_seen = [], set()
    for d in sorted(skills.iterdir()):
        f = d / "SKILL.md"
        if d.name in SKIP_DIRS or d.is_symlink() or not d.is_dir() or not f.exists():
            continue
        size = f.stat().st_size
        if size < HEAVY:
            continue
        heavy_seen.add(d.name)
        text = f.read_text(encoding="utf-8", errors="replace")
        if frontmatter_value(text, "context") == "fork":
            continue
        if d.name in declared and declared[d.name]:
            continue
        findings.append(f"HEAVY-UNDECLARED {d.name}: {size:,} bytes, no `context: fork` and no manifest reason")
    stale = [f"STALE-MANIFEST {n}: listed but not heavy any more" for n in declared if n not in heavy_seen]
    return findings, stale


def selftest() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        skills = Path(tmp) / "skills"
        manifest = Path(tmp) / "manifest.txt"

        def mk(name: str, fm: str, size: int) -> None:
            (skills / name).mkdir(parents=True)
            (skills / name / "SKILL.md").write_text(fm + "\n" + ("x" * size) + "\n")

        mk("heavy-undeclared", "---\nname: heavy-undeclared\ndescription: d\n---", HEAVY)
        mk("heavy-forked", "---\nname: heavy-forked\ndescription: d\ncontext: fork\n---", HEAVY)
        mk("heavy-listed", "---\nname: heavy-listed\ndescription: d\n---", HEAVY)
        mk("light", "---\nname: light\ndescription: d\n---", 10)
        manifest.write_text("heavy-listed: doctrine, stays inline\ngone: was heavy once\n")
        findings, stale = check(skills, manifest)
        if [f.split(" ")[1].rstrip(":") for f in findings] != ["heavy-undeclared"]:
            print(f"SELFTEST FAIL: expected only heavy-undeclared, got {findings}")
            return 1
        if [s.split(" ")[1].rstrip(":") for s in stale] != ["gone"]:
            print(f"SELFTEST FAIL: expected stale entry 'gone', got {stale}")
            return 1
        print("SELFTEST OK: the undeclared heavy skill fired; forked, listed and light did not; stale entry reported")
        return 0


def main() -> int:
    if "--self-test" in sys.argv or "--selftest" in sys.argv:
        return selftest()
    root = Path(__file__).resolve().parent.parent
    findings, stale = check(root / "skills", root / "scripts" / "skill-fork-manifest.txt")
    for line in findings + stale:
        print(line)
    print(f"{len(findings)} heavy skill(s) undeclared, {len(stale)} stale manifest entr{'y' if len(stale) == 1 else 'ies'}")
    return 1 if findings or stale else 0


if __name__ == "__main__":
    sys.exit(main())
