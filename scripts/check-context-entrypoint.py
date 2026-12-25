#!/usr/bin/env python3
"""Bounded checks for the compact instruction entry point; no inference or config reads."""
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import sys

BASE = "b1c374d5e1d1ff99a3379008483d9ad6e46c8824"
# Founder ruling, 10/12/2026 (UNI-3834): the loaded instruction closure may not grow past its
# size on main at 889a083d. An addition must be paid for by a cut. Lower this number when a
# cut lands; never raise it without a founder ruling.
SIZE_CAP = 40577
TICKET = re.compile(r"[A-Z][A-Z0-9]+-\d+")


def unapproved_removals(old_text, new_text, approved):
    """Lines of old_text missing from new_text that no ticketed approval names."""
    have = set(new_text.split("\n"))
    allowed = {e.get("line") for e in approved
               if isinstance(e, dict) and isinstance(e.get("ticket"), str) and TICKET.fullmatch(e["ticket"])}
    return [line for line in old_text.split("\n") if line not in have and line not in allowed]
GUARDS = {
    "release trigger": "skills/pr-release-gate/SKILL.md",
    "independent review": "independent non-builder review",
    "exact commit": "exact final commit",
    "no hook bypass": "--no-verify",
    "no receipt bypass": "PR_RELEASE_GATE_HUMAN_OVERRIDE",
    "remote checks": "GitHub itself must run the exact pushed SHA",
    "default merge": "Default: human merge only",
    "ratified exception": "UG-AUTONOMY-001",
    "privacy": "Secrets stay outside transcripts and source",
    "metered boundary": "zero-incremental-spend tasks prohibit metered fallback",
    "evidence": "UNPROVEN, never PASS",
    "source precedence": "Current user instructions take precedence",
    "dirty work": "Preserve unrelated dirty files",
    "Done import": "@rules/done-gate.md",
    "Done boundaries": "integrity-invalid contracts permit read-only recon",
    "activation boundary": "Never auto-execute activation/ratification",
    "branch deletion boundary": "branch deletes",
    "forcing hook authority": "founder's explicit Bash permission rule",
    "known-fact trigger": "2nd Brain lookup before broad Grep",
    "multi-model rule": "Sweep with two or more families before every verdict round",
    "act, do not hand over": "Do an allowed next step in the same turn",
}
DONE_GUARDS = ("only two", "Nothing lifts this gate", "Every session must run",
               "ENFORCEMENT_UNPROVEN", "process the builder cannot edit", "UNPROVEN")
IMPORT = re.compile(r"(?:^|\s)@([A-Za-z0-9_./-]+\.md)(?=\s|$)", re.M)

def guarded_bytes(path, root, errors):
    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            errors.append("instruction import escapes repository")
            return None
        info = resolved.stat()
        if not stat.S_ISREG(info.st_mode):
            errors.append("instruction is not a regular file")
            return None
        if info.st_size > 131072:
            errors.append("oversized instruction")
            return None
        with resolved.open("rb") as stream:
            data = stream.read(131073)
        if len(data) > 131072:
            errors.append("oversized instruction")
            return None
        data.decode("utf-8")
        return data
    except (OSError, UnicodeError, RuntimeError):
        errors.append("missing or unreadable instruction")
        return None

def loaded_files(root):
    root = Path(root).resolve()
    pending = [root / "CLAUDE.md"] + list((root / "rules").glob("**/*.md"))
    seen, errors = {}, []
    while pending:
        p = pending.pop()
        try:
            resolved = p.resolve()
        except (OSError, RuntimeError):
            errors.append("missing or unreadable instruction")
            continue
        if resolved in seen:
            continue
        data = guarded_bytes(p, root, errors)
        if data is None:
            continue
        body = data.decode("utf-8")
        seen[resolved] = data
        for match in IMPORT.finditer(body):
            pending.append(p.parent / match.group(1))
    return seen, errors

def check(root, compare=True):
    root = Path(root).resolve()
    files, errors = loaded_files(root)
    body = files.get((root / "CLAUDE.md").resolve(), b"").decode("utf-8")
    for label, phrase in GUARDS.items():
        if phrase not in body:
            errors.append("missing guard: " + label)
    done = root / "rules/done-gate.md"
    text = files.get(done.resolve(), b"").decode("utf-8")
    for phrase in DONE_GUARDS:
        if phrase not in text:
            errors.append("missing completion invariant")
    if 'C:/Program Files/Python311' in text:
        errors.append("Windows-only completion command")
    if "@skills/index.md" in body or "@communication-contract.md" in body:
        errors.append("unconditional broad or missing import")
    reference = root / "skills/context-cockpit/references/operating-procedures.md"
    if guarded_bytes(reference, root, errors) is None:
        errors.append("conditional operating reference missing")
    moved = root / "skills/context-cockpit/references/anthropic-adoption-20260923.md"
    moved_data = guarded_bytes(moved, root, errors)
    if moved_data is None or (root / "rules/anthropic-prompting-adoption.md").exists():
        errors.append("historical adoption remains automatically loaded or is lost")
    total = sum(len(b) for b in files.values())
    if total > SIZE_CAP:
        errors.append("persistent instruction bytes exceed the size cap")
    baseline = None
    if compare:
        originals = {}
        for path in ["CLAUDE.md", "rules/done-gate.md", "rules/anthropic-prompting-adoption.md", "skills/index.md"]:
            p = subprocess.run(["git", "show", BASE + ":" + path], cwd=root,
                               capture_output=True, timeout=15, check=False)
            if p.returncode:
                errors.append("baseline unavailable: " + path)
            else:
                originals[path] = p.stdout
        if len(originals) == 4:
            baseline = sum(map(len, originals.values()))
            if moved_data is not None and moved_data != originals["rules/anthropic-prompting-adoption.md"]:
                errors.append("historical decision record changed during move")
    return {"errors": errors, "loaded_unique_files": len(files), "bytes": total, "size_cap": SIZE_CAP,
            "baseline_tracked_bytes": baseline, "estimated_tokens_chars_div_4":
            sum(len(x.decode("utf-8")) for x in files.values()) / 4,
            "measurement": "repository instruction closure; excludes machine-local rules, tools and history",
            "sha256": {str(p.relative_to(root)): hashlib.sha256(b).hexdigest() for p,b in files.items()}}

if __name__ == "__main__":
    result = check(Path(__file__).resolve().parents[1])
    print(json.dumps(result, indent=2))
    sys.exit(bool(result["errors"]))
