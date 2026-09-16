#!/usr/bin/env python3
"""parse_guard.py — catch a scripted edit that left a file unparseable, at once.

THE DEFECT THIS CLOSES
----------------------
2026-09-16: a one-shot Python script applied 66 mechanical lint fixes across the
Pi-Dev-Ops tree. It deleted the only statement inside an `if` block (leaving
`if not prompt:` followed directly by `else:`), ate the closing paren on two
`with patch(...) as name` clauses, and a regex removed the wrong import line.
Fourteen files were left syntactically invalid. Nothing said so. The damage was
found minutes later by a ruff run, and cost a full repair pass to undo.

Every one of those was detectable the instant the file hit disk, by the four
lines that parse it. That is all this hook is.

WHAT IT CATCHES, AND WHAT IT DOES NOT
-------------------------------------
It catches UNPARSEABLE. It does not catch WRONG. A regex that matches nothing, a
parser that returns 2 when the answer is 14, a scan that misses assertions one
level down in a helper — every one of those produces a perfectly valid file, and
this hook will say nothing about them. That class is what `positive_control.py`
beside this file exists for. Claiming otherwise would make this hook the same
kind of false comfort it was written to prevent.

It is ADVISORY, not blocking. PostToolUse runs after the write has happened, so
there is nothing left to refuse; the value is that the next thing in the
transcript is the breakage, not a green run twenty steps later.

HOW IT DECIDES WHAT TO LOOK AT
------------------------------
Only files git already knows about as modified or newly added (`ls-files -mo
--exclude-standard`), whose mtime is inside WINDOW_S. That keeps it off
node_modules, build output and anything ignored, and stops it re-reporting a
file that was already broken before this session started — each (path, mtime)
is reported once, via a small seen-cache.

Fails OPEN on its own errors, never silently: an internal failure is recorded
through hook_failure so a guard that could not run never looks like one that
passed.

    python3 parse_guard.py --selftest     # red-first proof that it fires
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from hook_failure import record_failure
except Exception:  # noqa: BLE001
    def record_failure(hook, where, exc=None, note=None):  # type: ignore[misc]
        sys.stderr.write(f"[hook-failure:no-module] {hook} {where} {exc} {note}\n")

HOOK = "parse_guard"

#: Only consider files touched this recently. A scripted edit and the hook that
#: follows it are seconds apart; anything older is pre-existing state.
WINDOW_S = 180.0

SEEN_CACHE = os.path.expanduser("~/.claude/state/parse-guard-seen.json")

PARSERS = {".py": "python", ".json": "json", ".toml": "toml"}


def _parse_error(path: str) -> str | None:
    """Return a one-line reason the file will not parse, or None if it is fine."""
    kind = PARSERS.get(os.path.splitext(path)[1])
    if kind is None:
        return None
    try:
        raw = open(path, "r", encoding="utf-8").read()
    except (OSError, UnicodeDecodeError) as exc:
        return f"unreadable: {type(exc).__name__}"
    try:
        if kind == "python":
            ast.parse(raw, filename=path)
        elif kind == "json":
            json.loads(raw)
        elif kind == "toml":
            try:
                import tomllib  # noqa: PLC0415
            except ImportError:
                return None  # older interpreter: no opinion rather than a false one
            tomllib.loads(raw)
    except SyntaxError as exc:
        return f"line {exc.lineno}: {exc.msg}"
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {str(exc)[:120]}"
    return None


def candidates(root: str, now: float | None = None) -> list[str]:
    """Modified or newly added tracked-ish files touched inside the window."""
    now = time.time() if now is None else now
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files", "-mo", "--exclude-standard"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:  # noqa: BLE001
        return []
    if out.returncode != 0:
        return []
    found = []
    for rel in out.stdout.splitlines():
        if not rel or os.path.splitext(rel)[1] not in PARSERS:
            continue
        path = os.path.join(root, rel)
        try:
            if now - os.path.getmtime(path) <= WINDOW_S:
                found.append(path)
        except OSError:
            continue
    return found


def scan(root: str, now: float | None = None) -> list[tuple[str, str]]:
    """Every candidate that will not parse, as (path, reason)."""
    broken = []
    for path in candidates(root, now=now):
        reason = _parse_error(path)
        if reason:
            broken.append((path, reason))
    return broken


def _unreported(broken: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Drop anything already reported at this exact mtime. Never raises."""
    try:
        seen = json.loads(open(SEEN_CACHE, encoding="utf-8").read())
    except Exception:  # noqa: BLE001
        seen = {}
    fresh, updated = [], dict(seen)
    for path, reason in broken:
        try:
            stamp = str(os.path.getmtime(path))
        except OSError:
            stamp = "?"
        if seen.get(path) != stamp:
            fresh.append((path, reason))
            updated[path] = stamp
    try:
        os.makedirs(os.path.dirname(SEEN_CACHE), exist_ok=True)
        with open(SEEN_CACHE, "w", encoding="utf-8") as fh:
            json.dump(updated, fh)
    except Exception as exc:  # noqa: BLE001
        record_failure(HOOK, "seen-cache write", exc)
    return fresh


def message(broken: list[tuple[str, str]], root: str) -> str:
    lines = [
        "PARSE GUARD — a file you just wrote does not parse. Fix it before the "
        "next step; a later gate will only find it further from the cause.",
        "",
    ]
    for path, reason in broken:
        lines.append(f"  {os.path.relpath(path, root)} — {reason}")
    lines += [
        "",
        "This catches unparseable, not wrong. A script that edits should parse "
        "every file it writes and refuse to save one that does not.",
    ]
    return "\n".join(lines)


def main() -> int:
    try:
        raw = "" if sys.stdin.isatty() else sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        root = payload.get("cwd") or os.getcwd()
        broken = _unreported(scan(root))
        if not broken:
            return 0
        sys.stdout.write(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": message(broken, root),
            }
        }))
        sys.stdout.flush()
    except Exception as exc:  # noqa: BLE001 — fail open, but never silently
        record_failure(HOOK, "main", exc)
    return 0


def selftest() -> int:
    """RED FIRST. Prove the guard reports a planted defect before trusting a
    clean run. A detector that has never rejected anything is a file on disk."""
    import tempfile
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "-C", tmp, "init", "-q"], check=True,
                       capture_output=True)
        good = os.path.join(tmp, "good.py")
        bad = os.path.join(tmp, "bad.py")
        open(good, "w").write("x = 1\n")
        open(bad, "w").write("if x:\nelse:\n")          # the exact shape of the 2026-09-16 break
        broken = dict(scan(tmp))
        if bad not in broken:
            print("FAIL: planted syntax error was NOT reported — the guard is blind")
            ok = False
        else:
            print(f"ok  planted defect reported: {broken[bad]}")
        if good in broken:
            print("FAIL: a valid file was reported — the guard cries wolf")
            ok = False
        else:
            print("ok  valid file stayed silent")

        open(os.path.join(tmp, "bad.json"), "w").write("{nope}")
        if not any(p.endswith("bad.json") for p in dict(scan(tmp))):
            print("FAIL: invalid JSON was not reported")
            ok = False
        else:
            print("ok  invalid JSON reported")
    print("SELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(selftest() if "--selftest" in sys.argv else main())
