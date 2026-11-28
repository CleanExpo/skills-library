#!/usr/bin/env python3
"""Every hook has a register row; every tool-call row names the shared block log.

    python3 scripts/check-control-register.py
    python3 scripts/check-control-register.py --settings ~/.claude/settings.json

Allow-list, not a search for known names: every hook-shaped file under hooks/ (.py .sh .js
.mjs, not a test, not an installer) must be a row in hooks/control-register.json or be named
in its "not_hooks" with a reason. A new hook with no row fails, so no control is added
without its owner, incident, platform replacement and block log being written down.

A row that refuses tool calls and lives in this repo must say "shared" for block_log. Whether
its hook really writes the log is NOT judged here from the source text (review of 7f1da655: a
run_logged call inside a function nothing calls passed such a check). hooks/lib/test_block_log.py
reads this register, runs every such row's hook on a refusal and requires one log line naming it;
a row it has no refusal for fails there. With --settings, every command a host registers must
name some row's file by its whole file name (not a substring: not_a_real_x.py is not x.py); an
unnamed one is reported (the register is behind that host).

NAMED LIMIT K4 (08/11/2026): only files under hooks/ are listed, and a row's `refuses` label is
trusted. A blocker labelled `refuses: none`, or one outside hooks/ with no row, is not caught.
The log is a measurement; the fix is a wrapper runner that logs every hook (see the register's
named_limits).

Exit codes: 0 ok; 1 a finding (each printed).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "hooks" / "control-register.json"
FIELDS = ("id", "path", "event", "refuses", "registered_on_pc", "owner", "incident",
          "platform_replacement", "block_log", "status")
SUFFIXES = {".py", ".sh", ".js", ".mjs", ".ps1", ".psm1"}


def _ignored_by_git(root: Path) -> set[str]:
    """Paths under hooks/ that git ignores in this checkout (a retired hook kept on one disk,
    an editor backup). They ship in no clone, so they are nobody's control. Outside a git
    checkout, or if git fails, nothing is ignored: the walk then sees every file."""
    try:
        p = subprocess.run(["git", "ls-files", "--others", "--ignored", "--exclude-standard",
                            "--", "hooks"], cwd=root, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return set()
    return set(p.stdout.split("\n")) - {""} if p.returncode == 0 else set()


def hook_files(root: Path) -> list[str]:
    out, ignored = [], _ignored_by_git(root)
    for p in (root / "hooks").rglob("*"):
        rel = p.relative_to(root).as_posix()
        if not p.is_file() or p.suffix not in SUFFIXES or "__pycache__" in rel:
            continue
        if p.name.startswith("test_") or "/install/" in rel or "/tests/" in rel:
            continue
        if rel in ignored:
            continue
        out.append(rel)
    return sorted(out)


sys.path.insert(0, str(ROOT / "hooks" / "lib"))
from block_log import program_of  # noqa: E402  (one rule for a safe program name)
_PLAIN_NAME = re.compile(r"[A-Za-z0-9._+-]{1,64}")


_INTERPRETERS = re.compile(r"(?:env|python[\d.]*|py|node|bash|sh|zsh|pwsh|powershell)(?:\.exe)?",
                           re.IGNORECASE)


def _script_in_position(cmd: str) -> str:
    """The file name of the script the command runs, chosen by POSITION, never by shape: after
    any leading `env` and interpreter words, the next word. A flag before it (whose value could be
    anything) or an unparsable command gives `-` (Codex review of 84ef115b: picking every word with
    a .py suffix printed `--token sentinel.py`)."""
    try:
        words = shlex.split(cmd, posix=False)
    except ValueError:
        return "-"
    for word in words:
        name = re.split(r"[\\/]", word.strip("\"'"))[-1]
        if word.startswith("-"):
            return "-"
        if _INTERPRETERS.fullmatch(name):
            continue
        return name if Path(name).suffix in SUFFIXES and _PLAIN_NAME.fullmatch(name) else "-"
    return "-"


def _safe_label(cmd: str) -> str:
    """How an unregistered host command is named in a report: no argument text (Codex reviews of
    dcaa6fa5 and 84ef115b: argument text reached CI output). The program's file name by the block
    log's rule (hooks/lib/block_log.py), the script it runs (by position), and a digest."""
    digest = hashlib.sha256(cmd.encode("utf-8", "replace")).hexdigest()[:12]
    return f"program={program_of(cmd)} script={_script_in_position(cmd)} sha256={digest}"


def check(root: Path, settings: Path | None = None) -> list[str]:
    try:
        reg = json.loads((root / "hooks" / "control-register.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"hooks/control-register.json unreadable: {exc}"]
    rows, problems = reg.get("controls") or [], []
    not_hooks = reg.get("not_hooks") or {}
    seen = set()
    for i, r in enumerate(rows):
        rid = r.get("id") or f"row {i + 1}"
        if rid in seen:
            problems.append(f"{rid}: duplicate id")
        seen.add(rid)
        for f in FIELDS:
            if not str(r.get(f) or "").strip():
                problems.append(f"{rid}: empty field {f!r}")
        path = root / str(r.get("path"))
        if r.get("in_repo") is False and path.is_file():
            problems.append(f"{rid}: in_repo is false but {r.get('path')!r} is in this repo")
        if r.get("in_repo") is True:
            if not path.is_file():
                problems.append(f"{rid}: path {r.get('path')!r} does not exist")
            elif str(r.get("refuses", "")).startswith("tool-call"):
                if not str(r.get("block_log", "")).startswith("shared"):
                    problems.append(f"{rid}: refuses tool calls but block_log is not 'shared'")
        elif r.get("in_repo") is not False:
            problems.append(f"{rid}: in_repo must be true or false")
    for rel, why in not_hooks.items():
        if not (root / rel).is_file():
            problems.append(f"not_hooks: {rel} does not exist")
        if not str(why).strip():
            problems.append(f"not_hooks: {rel} has no reason")
    covered = {r.get("path") for r in rows} | set(not_hooks)
    for rel in hook_files(root):
        if rel not in covered:
            problems.append(f"{rel}: hook file with no register row and no not_hooks entry")
    if settings is not None:
        names = [Path(str(r.get("path")).split(":")[-1].strip()).name for r in rows]
        data = json.loads(settings.read_text(encoding="utf-8"))
        for event, groups in (data.get("hooks") or {}).items():
            for g in groups:
                for h in g.get("hooks", []):
                    cmd = " ".join([str(h.get("command", ""))] + [str(a) for a in h.get("args", [])])
                    # whole file names only: split on spaces and quotes, keep each piece's last
                    # path part. A path with spaces still ends in the hook's own file name.
                    words = {re.split(r"[\\/]", w)[-1] for w in re.split(r"[\s\"']+", cmd) if w}
                    if not any(n and n in words for n in names):
                        problems.append(f"{settings}: {event} runs a program with no row: "
                                        f"{_safe_label(cmd)}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--settings", type=Path)
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    problems = check(a.root, a.settings)
    for p in problems:
        print(p)
    if not problems:
        print("ok: every hook has a register row; every tool-call row names the shared block log (hooks/lib/test_block_log.py proves each writes it)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
