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
  G. CATALOG-STALE       skills/README.md links a skill that is not in the tree.
  H. CATALOG-MISSING     a checked skill has no README.md catalog line (CATALOG-ABSENT when
                         README.md itself is missing). See catalog_findings().

A skill vendored from Pi-Dev-Ops (`vendor` lines in scripts/vendored-skills.txt) is the
upstream's to edit: changing the copy here is the drift check-skill-portability exists to
catch. An over-cap vendored entry point is therefore printed as VENDORED-OVER-CAP with the
upstream path and does not fail this guard; it fails nothing until it is fixed upstream and
re-vendored, so the line stays in every run.

Exit 0 when clean, 1 with one line per offender. `--self-test` proves it can fire.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill_scan

CAP = 500
# Soft caps from CLAUDE.md section 5: warnings, never failures. A listing is
# len(description) + len(when_to_use), the same string CAP measures; a body is every line of
# SKILL.md. 600 and 200 themselves pass. GitHub keeps 10 warning annotations per step.
SOFT_CHARS, SOFT_LINES, ANNOTATION_LIMIT = 600, 200, 10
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


def scan_skills(skills: Path, manifest: Path | None = None) -> "skill_scan.Scan":
    declared = skill_scan.declared_links(manifest) if manifest else set()
    return skill_scan.scan_top(skills, declared, skip_names=frozenset(SKIP_DIRS))


def read_exceptions(path: Path | None) -> dict[str, str]:
    """`<skill>  # one-line reason` lines. An exception without a reason is ignored on purpose."""
    out: dict[str, str] = {}
    if path and path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^([a-z0-9][a-z0-9:_-]*)\s+#\s*(\S.*)$", line.strip())
            if m:
                out[m.group(1)] = m.group(2)
    return out


def soft_overages(scan: "skill_scan.Scan", upstream: dict[str, str]) -> list[dict]:
    rows = []
    for d in scan.dirs:
        f = d / "SKILL.md"
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        fm = frontmatter(text) or {}
        chars = len(fm.get("description", "")) + len(fm.get("when_to_use", ""))
        lines = len(text.splitlines())
        if chars > SOFT_CHARS or lines > SOFT_LINES:
            rows.append({"name": d.name, "chars": chars, "lines": lines, "vendored": d.name in upstream})
    return rows


def soft_report(rows: list[dict], exceptions: dict[str, str], env: dict[str, str]) -> tuple[list[str], list[str], list[str]]:
    """-> (stdout lines, step-summary lines, failures). Over-cap skills warn; a stale exception fails."""
    excepted = [r for r in rows if r["name"] in exceptions]
    shown = [r for r in rows if r["name"] not in exceptions]
    owned = [r for r in shown if not r["vendored"]]
    failures = [f"SOFT-CAP-EXCEPTION-STALE {n}: listed in the exceptions file but not over a soft cap; delete the line"
                for n in sorted(set(exceptions) - {r["name"] for r in rows})]

    def what(r: dict) -> str:
        bits = []
        if r["chars"] > SOFT_CHARS:
            bits.append(f"{r['chars']} chars (cap {SOFT_CHARS})")
        if r["lines"] > SOFT_LINES:
            bits.append(f"{r['lines']} lines (cap {SOFT_LINES})")
        return ", ".join(bits)

    out = [f"SOFT-CAP {r['name']}: {what(r)}" + (" [vendored: fix upstream]" if r["vendored"] else "") for r in shown]
    if env.get("GITHUB_ACTIONS"):
        room = ANNOTATION_LIMIT - 1 if len(owned) > ANNOTATION_LIMIT else len(owned)
        out += [f"::warning file=skills/{r['name']}/SKILL.md::{what(r)}" for r in owned[:room]]
        if len(owned) > room:
            out.append(f"::warning::{len(owned) - room} more over soft cap, see step summary")
    out.append(f"soft caps: {len(rows)} over ({len(owned)} owned, {len(shown) - len(owned)} vendored, "
               f"{len(excepted)} excepted)")
    summary = []
    if env.get("GITHUB_STEP_SUMMARY") and rows:
        summary = ["| skill | listing chars | lines | status |", "|---|---|---|---|"]
        summary += [f"| {r['name']} | {r['chars']} | {r['lines']} | "
                    f"{'excepted' if r['name'] in exceptions else 'vendored' if r['vendored'] else 'owned'} |" for r in rows]
    return out, summary, failures


def check(skills: Path, manifest: Path | None = None, scan: "skill_scan.Scan | None" = None) -> tuple[list[str], list[str]]:
    """-> (failures, upstream-only notes)."""
    scan = scan or scan_skills(skills, manifest)
    findings: list[str] = list(scan.problems())
    notes: list[str] = []
    upstream = vendored(manifest) if manifest else {}
    entry_points = set(routed_names(skills / "index.md")) | GATES
    for row in malformed_rows(skills / "index.md"):
        findings.append(f"ROW-MALFORMED {row[:80]}: router table lines must be `| intent | skill |`")
    for row in unnamed_rows(skills / "index.md"):
        findings.append(f"ROW-NO-SKILL {row[:80]}: a router row or group names no skill in backticks")
    for name in dict.fromkeys(routed_names(skills / "index.md")):
        if not (skills / name / "SKILL.md").exists():
            findings.append(f"ROW-CANONICAL-MISSING {name}: index.md routes to a skill that is not in skills/")
    for d in scan.dirs:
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


# "name/SKILL.md" and "./name/SKILL.md" are the same link; the name is captured without "./".
CATALOG_LINK_RE = re.compile(r"\]\((?:\./)?([A-Za-z0-9_.-]+)/SKILL\.md\)")


def catalog_findings(readme: Path, scan: "skill_scan.Scan", declared: set[str]) -> list[str]:
    """README.md is the catalog place of the 2-place rule (skills/CLAUDE.md); index.md, the
    other place, is checked above. Nothing compared the catalog with the tree, so on
    10/12/2026 it still listed senior-harness, deleted in #54, and missed three live skills.

      CATALOG-STALE    README.md links <name>/SKILL.md, and there is no such skill and no
                       declared link of that name (declared links are text files on Windows).
      CATALOG-MISSING  a skill directory this scan examines has no README.md catalog line.
    Both use the scan's skip policy, so quarantined buckets are never required in the catalog.
    """
    listed = list(dict.fromkeys(CATALOG_LINK_RE.findall(readme.read_text(encoding="utf-8"))))
    out = [f"CATALOG-STALE {name}: README.md lists a skill that is not in skills/"
           for name in listed
           if name not in declared and not (readme.parent / name / "SKILL.md").exists()]
    present = set(listed)
    out += [f"CATALOG-MISSING {d.name}: a skill with no README.md catalog line (2-place rule)"
            for d in scan.dirs if (d / "SKILL.md").exists() and d.name not in present]
    return out


def catalog_selftest() -> list[str]:
    """Plant two stale catalog lines (bare and ./ spelling) and one uncatalogued skill; a
    listed declared link, a skill listed with a ./ link, an uncatalogued quarantined skill and
    a clean listed skill must stay quiet."""
    with tempfile.TemporaryDirectory() as tmp:
        skills = Path(tmp)
        for name in ("good", "dotted", "orphan", "personal"):
            (skills / name).mkdir()
            (skills / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: ok\n---\n", encoding="utf-8")
        (skills / "README.md").write_text(
            "- [good](good/SKILL.md) - fine\n- [ghost](ghost/SKILL.md) - deleted\n"
            "- [dotted](./dotted/SKILL.md) - fine, ./ spelling\n"
            "- [ghost2](./ghost2/SKILL.md) - deleted, ./ spelling\n"
            "- [linked](linked/SKILL.md) - a declared machine-local link\n", encoding="utf-8")
        manifest = skills / "vendored-skills.txt"
        manifest.write_text("unportable skills/linked ../../x  # machine-local\n", encoding="utf-8")
        scan = scan_skills(skills, manifest)
        got = sorted(catalog_findings(skills / "README.md", scan, skill_scan.declared_links(manifest)))
        want = ["CATALOG-MISSING orphan", "CATALOG-STALE ghost", "CATALOG-STALE ghost2"]
        if sorted(" ".join(g.split(" ")[:2]).rstrip(":") for g in got) != want:
            return [f"catalog: expected {want}, got {got}"]
    return []


def selftest() -> int:
    bad = catalog_selftest()
    if bad:
        print("SELFTEST FAIL: " + "; ".join(bad))
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        skills = Path(tmp)

        def mk(name: str, fm: str) -> None:
            (skills / name).mkdir()
            (skills / name / "SKILL.md").write_text(fm + "\n# body\n", encoding="utf-8")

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
            '| Intent-looking data row | `ghost-intent` |\n', encoding="utf-8")
        manifest = skills / "vendored-skills.txt"
        manifest.write_text("vendor skills/long-vendored skills/long-vendored\n", encoding="utf-8")
        got, notes = check(skills, manifest)
        classes = sorted(g.split(" ")[0] for g in got)
        want = ["EMPTY-DESCRIPTION", "ENTRY-POINT-OVER-CAP", "ENTRY-POINT-OVER-CAP", "ENTRY-POINT-OVER-CAP", "NAME-MISMATCH", "ROW-CANONICAL-MISSING", "ROW-CANONICAL-MISSING", "ROW-CANONICAL-MISSING", "ROW-CANONICAL-MISSING", "ROW-CANONICAL-MISSING", "ROW-MALFORMED", "ROW-MALFORMED", "ROW-NO-SKILL"]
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
        if sorted(n.split(" ")[1].rstrip(":") for n in notes) != ["long-vendored"]:
            print(f"SELFTEST FAIL: expected a note for long-vendored only, got {notes}")
            return 1
        if not any(g.startswith("ROW-CANONICAL-MISSING senior-harness:") for g in got):
            print("SELFTEST FAIL: a router row naming the retired senior-harness was not failed\n" + "\n".join(got))
            return 1
    bad = soft_selftest()
    if bad:
        print("SELFTEST FAIL: " + "; ".join(bad))
        return 1
    if skill_scan.self_test():
        return 1
    print("SELFTEST OK: 4 planted offenders fired, the clean skill did not, the vendored one was noted not failed, "
          "soft caps and the skip policy behave")
    return 0


def soft_selftest() -> list[str]:
    """Literal lengths, never the checker's own counting, so a boundary cannot drift with the code."""
    bad: list[str] = []

    def skill(root: Path, name: str, desc_len: int, total_lines: int, trailing_newline: bool = True) -> None:
        (root / name).mkdir()
        head = ["---", f"name: {name}", "description: " + "a" * desc_len, "---"]
        text = "\n".join(head + ["x"] * (total_lines - len(head)))
        (root / name / "SKILL.md").write_text(text + ("\n" if trailing_newline else ""), encoding="utf-8")

    def over(rows: list[dict]) -> list[str]:
        return sorted(r["name"] for r in rows)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        skill(root, "c600", 600, 10)
        skill(root, "c601", 601, 10)
        skill(root, "l200", 10, 200)
        skill(root, "l201", 10, 201)
        skill(root, "l200-nonl", 10, 200, trailing_newline=False)
        scan = scan_skills(root)
        rows = soft_overages(scan, {})
        if over(rows) != ["c601", "l201"]:
            bad.append(f"boundaries: 600 chars and 200 lines must pass, 601 and 201 must warn; got {over(rows)}")
        findings, _ = check(root, None, scan)
        if findings:
            bad.append(f"a soft-cap overage must not fail the run, got {findings}")
        out, _, fails = soft_report(rows, {"c601": "kept on purpose"}, {})
        if any("c601" in line for line in out if line.startswith("SOFT-CAP")) or fails:
            bad.append("an exception must suppress its warning")
        if "1 excepted" not in out[-1]:
            bad.append(f"the summary must count the excepted skill, got {out[-1]!r}")
        _, _, fails = soft_report(rows, {"gone": "no longer over"}, {})
        if not any(f.startswith("SOFT-CAP-EXCEPTION-STALE gone") for f in fails):
            bad.append("a stale exception must be reported")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for i in range(12):
            skill(root, f"over-{i:02d}", 700, 10)
        rows = soft_overages(scan_skills(root), {})
        env = {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": "x"}
        out, summary, _ = soft_report(rows, {}, env)
        annotations = [line for line in out if line.startswith("::warning")]
        if len(annotations) != ANNOTATION_LIMIT or "3 more over soft cap" not in annotations[-1]:
            bad.append(f"12 overages must give exactly {ANNOTATION_LIMIT} annotations ending in a count, got {len(annotations)}")
        if len(summary) != 2 + 12 or "12 over" not in out[-1]:
            bad.append("the step summary must list every overage and the count line must say 12")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for n in ("aaa-link", "zzz-bad"):
            (root / n).mkdir()
        (root / "zzz-bad" / "SKILL.md").write_text("---\nname: zzz-bad\n---\n", encoding="utf-8")
        denied = PermissionError(13, "Access is denied", None, 5)

        def isdir_fault(p):
            if Path(p).name == "aaa-link":
                raise denied
            return skill_scan._is_dir(p)

        scan = skill_scan.scan_top(root, {"aaa-link"}, islink=lambda p: Path(p).name == "aaa-link", isdir=isdir_fault)
        findings, _ = check(root, None, scan)
        if not any(f.startswith("EMPTY-DESCRIPTION zzz-bad") for f in findings):
            bad.append("a fault on the first entry stopped the scan; the violation after it was lost")
        if scan.summary() != "checked=1 skipped=1 failed=0":
            bad.append(f"skip accounting wrong: {scan.summary()}")
    return bad


def main() -> int:
    if "--self-test" in sys.argv or "--selftest" in sys.argv:
        return selftest()
    repo = Path(__file__).resolve().parent.parent
    root = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else repo / "skills"
    manifest = repo / "scripts" / "vendored-skills.txt"
    scan = scan_skills(root, manifest)
    findings, notes = check(root, manifest, scan)
    readme = root / "README.md"
    if readme.exists():
        findings += catalog_findings(readme, scan, skill_scan.declared_links(manifest))
    else:
        findings.append(f"CATALOG-ABSENT {readme}: the catalog the 2-place rule names does not exist")
    total = sum(1 for d in scan.dirs if (d / "SKILL.md").exists())
    exceptions = read_exceptions(repo / "scripts" / "skill-soft-cap-exceptions.txt")
    out, summary, stale = soft_report(soft_overages(scan, vendored(manifest)), exceptions, dict(os.environ))
    findings += stale
    for line in scan.skipped + findings + notes + out:
        print(line)
    if summary and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write("\n".join(summary) + "\n")
    print(f"{total} skills checked, {len(findings)} listing defect(s), {len(notes)} vendored over cap (upstream's to fix)")
    print(scan.summary())
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
