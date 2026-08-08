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
import unicodedata


def norm(s: str) -> str:
    """Collapse whitespace and strip quote-style noise so cosmetic differences
    between what the model echoed and what the diff holds do not matter."""
    s = s.replace("‘", "'").replace("’", "'")
    s = s.replace("“", '"').replace("”", '"')
    s = s.replace("‑", "-").replace("–", "-").replace("—", "-")
    # Canonical composition, both sides. A reviewer quoting the NFC spelling of
    # `café_call` failed against a diff line holding the canonically equivalent NFD
    # spelling — visually and semantically the same text, one accepted, one discarded
    # unread (review 2026-08-09, P1). Normalising here covers both directions, because
    # every comparison in this file goes through norm().
    s = unicodedata.normalize("NFC", s)
    return re.sub(r"\s+", " ", s).strip()


_C_ESCAPE = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11,
             '"': 0x22, "\\": 0x5C}


def _unquote(tok: str) -> str:
    """Undo git's C-quoting of a path containing spaces or non-ASCII bytes.

    Git escapes each BYTE outside printable ASCII as a three-digit octal, so a UTF-8
    path arrives as a byte sequence, not as characters. The first implementation ran
    `unicode_escape`, which decodes those octals to Latin-1 code points: `caf\\303\\251.py`
    became `cafÃ©.py`, the index key never matched the real path, and a genuine finding
    on that file was rejected unread (review 2026-08-09, P1). Decode to bytes first,
    then decode the bytes as UTF-8 — the encoding git itself assumes.
    """
    if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
        body, out, i = tok[1:-1], bytearray(), 0
        while i < len(body):
            ch = body[i]
            if ch != "\\" or i + 1 >= len(body):
                out.extend(ch.encode("utf-8"))
                i += 1
                continue
            nxt = body[i + 1]
            octal = body[i + 1:i + 4]
            if len(octal) == 3 and all(c in "01234567" for c in octal):
                out.append(int(octal, 8))
                i += 4
            elif nxt in _C_ESCAPE:
                out.append(_C_ESCAPE[nxt])
                i += 2
            else:  # unknown escape: keep the escaped character literally
                out.extend(nxt.encode("utf-8"))
                i += 2
        # surrogateescape, not strict: a path that is not valid UTF-8 is still a path,
        # and must round-trip to a key rather than raise and drop the file.
        return out.decode("utf-8", "surrogateescape")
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


# SPECIFICITY, and nothing more. This rule exists only to kill degenerate quotes —
# "a", "}", "()", "  " — that name nothing at all. Every attempt to make it carry more
# weight has produced a false REJECT, which is the direction that erases real findings:
# first a 12-character floor (killed `os.system(`), then a required 3-character
# identifier COMPONENT, which killed `fs.rm(`, `db.tx(` and `io.cp(` — exact, complete
# member calls whose longest component is two characters (review 2026-08-09, P1).
#
# The work of rejecting fabricated fragments belongs to the boundary rule below, which
# does it structurally rather than by counting. This rule only has to clear the floor.
#
# "three characters including a letter" was too low: `s =` passed (review 2026-08-09,
# P1) — three characters, one letter, and evidence of nothing. Counting the IDENTIFIER
# characters instead of all characters keeps every legitimate citation that motivated
# the relaxation (`fs.rm(` has four: f, s, r, m) and drops the degenerate ones.
_LETTER = re.compile(r"[^\W\d_]")
# ZWNJ (U+200C) and ZWJ (U+200D) are IdentifierPart characters in JavaScript, so
# `dangerous` sitting in front of one inside `dangerous<ZWNJ>_call` was NOT at a token
# boundary — but `\w` does not match them, so the fabricated fragment was accepted
# (review 2026-08-09, P1). Same class as the combining-mark hole, different code point.
# Written as escapes on purpose: these characters are invisible in a diff.
_JOINERS = "\u200c\u200d"


def _is_word_char(ch: str) -> bool:
    """True when `ch` can occur INSIDE an identifier.

    Three consecutive reviews found a hole here, each a character class the previous
    rule had not thought of: `\\w` misses combining marks (U+0301), then it misses
    ZWNJ/ZWJ, then it misses U+00B7 MIDDLE DOT and U+203F UNDERTIE. Enumerating the
    exceptions was always going to lose that game — every round found another code
    point, and the ones it found were the ones a reviewer happened to try.

    So stop enumerating and ASK. `("a" + ch).isidentifier()` is Unicode's own
    ID_Continue judgement, which already covers letters, digits, underscore, marks,
    connector punctuation and Other_ID_Continue. Only ZWNJ and ZWJ need adding: they
    are IdentifierPart in JavaScript but not in Python.
    """
    return ("a" + ch).isidentifier() or ch in _JOINERS


def _is_specific(quoted: str) -> bool:
    """True when `quoted` names enough to be evidence at all."""
    ident = [c for c in quoted if _is_word_char(c)]
    return len(ident) >= 3 and bool(_LETTER.search(quoted))


def _fragment_anchors(quoted: str, line: str) -> bool:
    """True when `quoted` occurs in `line` ON TOKEN BOUNDARIES.

    A bare `in` test accepted arbitrary slices of a longer identifier: against
    `dangerous_call()` the fragments "dan", "ger" and "call" each satisfied the
    identifier rule and the substring test, so a fabricated citation could be made
    to look mechanically anchored (review 2026-08-09, P1). Requiring the fragment's
    own leading/trailing WORD characters to sit on a token boundary rejects all
    three, while `os.system(`, `dangerous_call` and `system` — the specific
    citations a reviewer legitimately gives — still anchor.

    Every occurrence is tried, not just the first: a fragment may sit mid-identifier
    once and on a boundary later in the same line.
    """
    start = line.find(quoted)
    while start != -1:
        end = start + len(quoted)
        left_ok = not (_is_word_char(quoted[0]) and start > 0
                       and _is_word_char(line[start - 1]))
        right_ok = not (_is_word_char(quoted[-1]) and end < len(line)
                        and _is_word_char(line[end]))
        if left_ok and right_ok:
            return True
        start = line.find(quoted, start + 1)
    return False


def anchors(quoted: str, lines: list[str]) -> bool:
    """True when `quoted` is real evidence about a line in this file's post-image."""
    if any(quoted == norm(l) for l in lines):
        return True  # a whole-line match is always evidence, however short
    if not _is_specific(quoted):
        return False  # a fragment that names nothing proves nothing
    return any(_fragment_anchors(quoted, norm(l)) for l in lines)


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
        elif not _is_specific(quoted):
            unanchored.append((i, sev, path,
                               "quoted_line names nothing (needs 3+ characters including a "
                               "letter) and matches no line exactly — quote the expression "
                               "or the whole line"))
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
