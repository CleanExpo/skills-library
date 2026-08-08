#!/usr/bin/env python3
"""Reject reviewer findings whose quoted_line does not exist in the diff.

A blocking finding must anchor to a line that literally appears in the unified
diff, under the file it names. Anything else is an unanchored claim and cannot
block a release.

Usage:  verify_citations.py <reviewer.json> <diff.txt>
Exit 0 = every blocking finding is anchored. Exit 2 = at least one is not.
"""
from __future__ import annotations

import json
import re
import sys


def norm(s: str) -> str:
    """Collapse whitespace and strip quote-style noise so cosmetic differences
    between what the model echoed and what the diff holds do not matter."""
    s = s.replace("‘", "'").replace("’", "'")
    s = s.replace("“", '"').replace("”", '"')
    s = s.replace("‑", "-").replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip()


def _unquote(tok: str) -> str:
    """Undo git's C-quoting of a path containing spaces or non-ASCII bytes."""
    if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
        try:
            return tok[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape")
        except Exception:  # noqa: BLE001 — a weird path must not kill the parse
            return tok[1:-1]
    return tok


def _header_paths(line: str) -> list[str]:
    """Extract the paths named by any `diff ...` header, quoted or not.

    Handles `diff --git a/x b/x`, `diff --git "a/has space.py" "b/has space.py"`, and
    the combined forms `diff --cc <path>` / `diff --combined <path>`. Returning [] means
    "unparsable", which the caller treats as a hard file boundary.

    Quoted paths previously matched no branch at all, so such a file could never anchor
    ANY finding — a total false-reject on real changed files (review 2026-08-09).
    """
    if line.startswith(("diff --cc ", "diff --combined ")):
        raw = line.split(" ", 2)[2].strip()
        return [_unquote(raw)] if raw else []
    if not line.startswith("diff --git "):
        return []
    # Tokenise the remainder into quoted or bare paths.
    toks = re.findall(r'"(?:[^"\\]|\\.)*"|\S+', line[len("diff --git "):])
    paths = [re.sub(r"^[ab]/", "", _unquote(t)) for t in toks]
    return paths if len(paths) >= 2 else []


def diff_index(diff_text: str) -> dict[str, list[str]]:
    """Map each file path in the diff to the lines that EXIST AFTER the change —
    additions and context only.

    Removed lines are excluded deliberately. Round 7 quoted a `-` line
    ("CARSI is an Australian IICRC-aligned...") and reported it as a live defect,
    when the diff was the commit that DELETED it. A quote is only evidence about
    the head if the line survives at the head.

    Header lines are identified by POSITION, not by prefix. Matching on prefix
    discarded real added source: a line whose own text begins `+++` is encoded in the
    hunk as `++++...`, which `startswith("+++")` swallowed — and with a one-line file
    that emptied the whole index, so a genuine finding was rejected as unanchored and,
    per this gate's contract, discarded unread. Reproduced 2026-08-08 (Codex P1 #3).
    After a `@@` hunk header every line is content, so prefixes stop being ambiguous.
    """
    files: dict[str, list[str]] = {}
    current: list[str] | None = None
    markers = 0  # marker columns in the current hunk; 0 == not inside a hunk
    for line in diff_text.splitlines():
        if line.startswith("diff "):
            paths = _header_paths(line)
            if paths:
                for p in paths:
                    files.setdefault(p, [])
                current = files[paths[-1]]  # post-image path is last
            else:
                # A header shape we cannot parse. Drop the previous file rather than
                # folding this one's lines into it — misattribution is the
                # false-ACCEPT direction for a rejection tool.
                current = None
            markers = 0
            continue
        if current is None:
            continue
        if line.startswith("@@"):
            # `@@` = 1 marker column; `@@@` = 2 (a combined/merge diff, `diff --cc`).
            # Treating a combined hunk as ordinary shifted every line by one column
            # and left its content attributed to the previous file.
            markers = len(line) - len(line.lstrip("@")) - 1
            markers = max(markers, 1)
            continue
        if not markers:
            continue  # still in this file's header block
        prefix, content = line[:markers], line[markers:]
        # A line survives into the post-image when no parent marks it removed.
        if prefix and all(c in "+ " for c in prefix):
            current.append(content)
    return files


# A substring quote must NAME something. The single character "a" once anchored
# against `dangerous_call()` and passed as evidence, which is the opposite of what this
# script proves. The first fix was a 12-character floor, but a raw length cliff is the
# wrong instrument: it rejected `os.system(` — 10 characters and about as specific a
# citation as a reviewer can give (review 2026-08-09). Specificity, not length: a
# fragment anchors when it contains an identifier of at least three characters, so
# `os.system(` qualifies via `system` while "a", "}", "()" and "  " do not.
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def anchors(quoted: str, lines: list[str]) -> bool:
    """True when `quoted` is real evidence about a line in this file's post-image."""
    if any(quoted == norm(l) for l in lines):
        return True  # a whole-line match is always evidence, however short
    if not _IDENTIFIER.search(quoted):
        return False  # a fragment that names nothing proves nothing
    return any(quoted in norm(l) for l in lines)


def resolve(path: str, files: dict[str, list[str]]) -> list[str] | None:
    if path in files:
        return files[path]
    # tolerate a leading a/ or b/, or a path the model shortened to a suffix
    stripped = re.sub(r"^[ab]/", "", path)
    if stripped in files:
        return files[stripped]
    matches = [v for k, v in files.items() if k.endswith("/" + stripped) or stripped.endswith("/" + k)]
    return matches[0] if len(matches) == 1 else None


def main() -> int:
    report = json.load(open(sys.argv[1], encoding="utf-8"))
    files = diff_index(open(sys.argv[2], encoding="utf-8", errors="replace").read())

    findings = report.get("blocking_findings") or []
    if not findings:
        print("No blocking findings to anchor.")
        return 0

    unanchored = []
    for i, f in enumerate(findings, 1):
        path = (f.get("file") or "").strip()
        quoted = norm(f.get("quoted_line") or "")
        sev = f.get("severity", "?")
        lines = resolve(path, files)

        if not quoted:
            unanchored.append((i, sev, path, "no quoted_line supplied"))
            continue
        if lines is None:
            unanchored.append((i, sev, path, "file does not appear in the diff"))
            continue
        if anchors(quoted, lines):
            print(f"  ANCHORED   [{sev}] {path}: {quoted[:70]}")
        elif not _IDENTIFIER.search(quoted):
            unanchored.append((i, sev, path,
                               "quoted_line names nothing (no identifier of 3+ characters) and "
                               "matches no line exactly — quote the expression or the whole line"))
        else:
            unanchored.append((i, sev, path, "quoted_line is absent from that file's diff"))

    if unanchored:
        print()
        print(f"REJECTED {len(unanchored)} of {len(findings)} blocking finding(s) as unanchored:")
        for i, sev, path, why in unanchored:
            print(f"  #{i} [{sev}] {path} — {why}")
        return 2

    print(f"\nAll {len(findings)} blocking finding(s) anchored to real diff lines.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
