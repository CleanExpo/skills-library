#!/usr/bin/env python3
"""Every skill's listing line is loaded into context on every turn. This checks the lines.

Claude Code puts `name` + `description` (+ `when_to_use`) of every skill into the system
prompt, cut at 1,536 characters each and dropped least-used-first when the listing runs
over budget. Measured 18/09/2026 on the MacBook: 75 fully-listed skills cost ~7,300 tokens
a turn, the twelve longest descriptions ~2,240 of that, and seven skills listed with no
description at all (Claude Code then uses the first line of the body, whatever it is).

What this decides, per SKILL.md under skills/ (deprecated/, in-progress/, personal/ and
symlinks skipped):

  A. EMPTY-DESCRIPTION   no frontmatter, or `description` is blank.
  B. NAME-MISMATCH       frontmatter `name` differs from the directory name. For a personal
                         skill `name` is only the label in the listing while the command
                         is the directory, so the model reads a name it cannot invoke.
  C. ENTRY-POINT-OVER-CAP  a router entry point (any name an index.md table row routes to)
                         or a standing gate has description + when_to_use over CAP chars.
                         Entry points are always fully listed; their trigger phrases live
                         in index.md, which `skill_shelf.mjs find` indexes, so the
                         description only needs the key use case, first.
  D. ROW-CANONICAL-MISSING  an index.md table row routes to a skill that is not in the tree.
  E. ROW-NO-SKILL        an index.md table row, or one of its " · " groups, names no skill
                         in backticks, so every other check here would silently skip it.
  F. ROW-MALFORMED       a line inside the router table (header to first blank line) is not
                         a canonical `| intent | skill |` row. Markdown also renders rows
                         without outer pipes, which every reader here would skip; one
                         enforced shape closes that whole class.

A skill vendored from Pi-Dev-Ops (`vendor` lines in scripts/vendored-skills.txt) is the
upstream's to edit: changing the copy here is the drift check-skill-portability exists to
catch. An over-cap vendored entry point is therefore printed as VENDORED-OVER-CAP with the
upstream path and does not fail this guard; it fails nothing until it is fixed upstream and
re-vendored, so the line stays in every run.

Exit 0 when clean, 1 with one line per offender. `--self-test` proves it can fire.
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

CAP = 500
# Routed skills whose one canonical home is another repo, linked in per machine and
# gitignored here on purpose. senior-harness: founder ruling 26/08/2026, .gitignore records
# why a tracked copy would run every tool call ungoverned. Noted, never failed.
CANONICAL_ELSEWHERE = {"senior-harness": "Pi-Dev-Ops skills/senior-harness"}
SKIP_DIRS = {"deprecated", "in-progress", "personal", "node_modules", ".git"}
GATES = {
    "merge-gate", "task-completion-gate", "dead-checks", "supabase-write-gate",
    "claim-verifier", "adversarial-review", "spec-development",
}
SEPARATOR_RE = re.compile(r"^\|(\s*:?-+:?\s*\|)+$")
NAME_RE = re.compile(r"`([a-z0-9][a-z0-9:_-]*)`")


def frontmatter(text: str) -> dict[str, str] | None:
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end < 0:
        return None
    out: dict[str, str] = {}
    lines = text[3:end].split("\n")
    i = 0
    while i < len(lines):
        m = re.match(r"^([\w-]+):\s*(.*)$", lines[i])
        if not m:
            i += 1
            continue
        key, val = m.group(1), m.group(2).strip()
        if val in (">", "|", ">-", "|-", ">+", "|+"):
            block = []
            i += 1
            while i < len(lines) and (lines[i].startswith(" ") or lines[i] == ""):
                block.append(lines[i].strip())
                i += 1
            out[key] = " ".join(b for b in block if b)
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        out[key] = val
        i += 1
    return out


def split_cells(line: str) -> list[str]:
    """Markdown table cells; `\\|` inside a cell is a literal pipe, not a column break.
    A naive split lost the impeccable row (audit\\|critique\\|polish\\|craft), so its
    895-char description escaped the cap (round-2 reviewer finding, 18/09/2026)."""
    return [c.replace("\0", "|").strip() for c in line.replace("\\|", "\0").split("|")]


def table_body(index_md: Path) -> tuple[list[str], bool]:
    """The ONE reading of the router table every check uses: the header is the first
    `| Intent` line only, the delimiter is exempt only straight after it, and every later
    line up to the first blank line is a body row. Returns (body, delimiter_present).
    Rows that merely start like the header or the delimiter are body rows (round-7 and
    round-9 reviewer findings, 29/09/2026)."""
    if not index_md.exists():
        return [], True
    lines = index_md.read_text(encoding="utf-8").split("\n")
    start = next((i for i, line in enumerate(lines) if line.startswith("| Intent")), None)
    if start is None:
        return [], True
    has_delim = start + 1 < len(lines) and bool(SEPARATOR_RE.match(lines[start + 1].strip()))
    body = []
    for line in lines[start + (2 if has_delim else 1):]:
        if not line.strip():
            break
        body.append(line)
    return body, has_delim


def malformed_rows(index_md: Path) -> list[str]:
    """Body lines that are not a canonical `| intent | skill |` row, plus a missing delimiter."""
    body, has_delim = table_body(index_md)
    bad = [] if has_delim else ["<no table delimiter after the header>"]
    return bad + [line.strip() for line in body
                  if not (line.startswith("| ") and line.rstrip().endswith("|") and len(split_cells(line)) >= 4)]


def unnamed_rows(index_md: Path) -> list[str]:
    """Table body rows whose skill cell, or any " · " group of it, has no backticked name."""
    bad = []
    for line in table_body(index_md)[0]:
        cells = split_cells(line)
        if len(cells) >= 4 and not all(NAME_RE.search(g) for g in cells[2].split(" · ")):
            bad.append(line.strip())
    return bad


def routed_names(index_md: Path) -> list[str]:
    """Every backticked name in every table row's skill cell. A row can route several
    skills (`x` · `y`), and a name in any position must exist, not only the first."""
    names = []
    for line in table_body(index_md)[0]:
        cells = split_cells(line)
        if len(cells) >= 4:
            names.extend(m.group(1) for m in NAME_RE.finditer(cells[2]))
    return names



def vendored(manifest: Path) -> dict[str, str]:
    """skill name -> upstream path, from `vendor skills/<name> <upstream-path>` lines."""
    out: dict[str, str] = {}
    if not manifest.exists():
        return out
    for line in manifest.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "vendor" and parts[1].startswith("skills/"):
            out[parts[1].split("/", 1)[1]] = parts[2]
    return out


def check(skills: Path, manifest: Path | None = None) -> tuple[list[str], list[str]]:
    """-> (failures, upstream-only notes)."""
    findings: list[str] = []
    notes: list[str] = []
    upstream = vendored(manifest) if manifest else {}
    entry_points = set(routed_names(skills / "index.md")) | GATES
    for row in malformed_rows(skills / "index.md"):
        findings.append(f"ROW-MALFORMED {row[:80]}: router table lines must be `| intent | skill |`")
    for row in unnamed_rows(skills / "index.md"):
        findings.append(f"ROW-NO-SKILL {row[:80]}: a router row or group names no skill in backticks")
    for name in dict.fromkeys(routed_names(skills / "index.md")):
        if not (skills / name / "SKILL.md").exists() and name in CANONICAL_ELSEWHERE:
            notes.append(f"CANONICAL-ELSEWHERE {name}: linked from {CANONICAL_ELSEWHERE[name]}, not tracked here")
        elif not (skills / name / "SKILL.md").exists():
            findings.append(f"ROW-CANONICAL-MISSING {name}: index.md routes to a skill that is not in skills/")
    for d in sorted(skills.iterdir()):
        if d.name in SKIP_DIRS or d.is_symlink() or not d.is_dir():
            continue
        f = d / "SKILL.md"
        if not f.exists():
            continue
        fm = frontmatter(f.read_text(encoding="utf-8", errors="replace"))
        if fm is None or not fm.get("description", "").strip():
            findings.append(f"EMPTY-DESCRIPTION {d.name}: SKILL.md lists with no description")
            continue
        if fm.get("name") and fm["name"] != d.name:
            findings.append(f"NAME-MISMATCH {d.name}: frontmatter name is '{fm['name']}'")
        if d.name in entry_points:
            n = len(fm["description"]) + len(fm.get("when_to_use", ""))
            if n > CAP and d.name in upstream:
                notes.append(f"VENDORED-OVER-CAP {d.name}: {n} chars, cap {CAP}; fix in Pi-Dev-Ops {upstream[d.name]} and re-vendor")
            elif n > CAP:
                findings.append(f"ENTRY-POINT-OVER-CAP {d.name}: {n} chars, cap {CAP} (key use case first; phrases belong in index.md)")
    return findings, notes


def selftest() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        skills = Path(tmp)

        def mk(name: str, fm: str) -> None:
            (skills / name).mkdir()
            (skills / name / "SKILL.md").write_text(fm + "\n# body\n")

        mk("good", "---\nname: good\ndescription: Short and fine.\n---")
        mk("blank", "---\nname: blank\ndescription:\n---")
        mk("renamed", "---\nname: other\ndescription: ok\n---")
        mk("long-entry", "---\nname: long-entry\ndescription: >\n  " + ("word " * 120).strip() + "\n---")
        mk("long-vendored", "---\nname: long-vendored\ndescription: " + ("word " * 120).strip() + "\n---")
        # A row whose phrase cell holds an escaped pipe (like the real impeccable row): a naive
        # split on "|" loses its canonical and the over-cap skill silently escapes the cap.
        mk("long-second", "---\nname: long-second\ndescription: " + ("word " * 120).strip() + "\n---")
        mk("piped-entry", "---\nname: piped-entry\ndescription: " + ("word " * 120).strip() + "\n---")
        (skills / "index.md").write_text(
            '| Intent | Skill |\n|---|---|\n| "x" | `long-entry` |\n| "v" | `long-vendored` |\n'
            '| "/p audit\\|critique\\|polish" / "make it bolder" | `piped-entry` |\n| "y" | `ghost` |\n| "z" | `senior-harness` |\n'
            '| "w" · /ghost-second | `good` · `ghost-second` |\n'
            '| "s" · "t" | `good` · `long-second` |\n'
            '| "u" | plain-name |\n'
            '"pipeless" | `ghost-pipe`\n'
            '|--- "sep-prefixed" | `ghost-sep` |\n'
            '| Intent-looking data row | `ghost-intent` |\n')
        manifest = skills / "vendored-skills.txt"
        manifest.write_text("vendor skills/long-vendored skills/long-vendored\n")
        got, notes = check(skills, manifest)
        classes = sorted(g.split(" ")[0] for g in got)
        want = ["EMPTY-DESCRIPTION", "ENTRY-POINT-OVER-CAP", "ENTRY-POINT-OVER-CAP", "ENTRY-POINT-OVER-CAP", "NAME-MISMATCH", "ROW-CANONICAL-MISSING", "ROW-CANONICAL-MISSING", "ROW-CANONICAL-MISSING", "ROW-CANONICAL-MISSING", "ROW-MALFORMED", "ROW-MALFORMED", "ROW-NO-SKILL"]
        if classes != want:
            print(f"SELFTEST FAIL: expected {want}, got {classes}\n" + "\n".join(got))
            return 1
        if not any(g.startswith("ENTRY-POINT-OVER-CAP long-second") for g in got):
            print("SELFTEST FAIL: an over-cap skill in a row's second group escaped the cap\n" + "\n".join(got))
            return 1
        if not any(g.startswith("ENTRY-POINT-OVER-CAP piped-entry") for g in got):
            print("SELFTEST FAIL: the escaped-pipe row's over-cap skill escaped the cap\n" + "\n".join(got))
            return 1
        if any("good" in g for g in got):
            print("SELFTEST FAIL: the clean skill was flagged")
            return 1
        if sorted(n.split(" ")[1].rstrip(":") for n in notes) != ["long-vendored", "senior-harness"]:
            print(f"SELFTEST FAIL: expected notes for long-vendored and senior-harness only, got {notes}")
            return 1
        print("SELFTEST OK: 4 planted offenders fired, the clean skill did not, the vendored one was noted not failed")
        return 0


def main() -> int:
    if "--self-test" in sys.argv or "--selftest" in sys.argv:
        return selftest()
    repo = Path(__file__).resolve().parent.parent
    root = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else repo / "skills"
    findings, notes = check(root, repo / "scripts" / "vendored-skills.txt")
    total = sum(1 for d in root.iterdir() if d.is_dir() and not d.is_symlink() and (d / "SKILL.md").exists())
    for line in findings + notes:
        print(line)
    print(f"{total} skills checked, {len(findings)} listing defect(s), {len(notes)} vendored over cap (upstream's to fix)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
