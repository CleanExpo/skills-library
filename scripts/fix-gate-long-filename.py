#!/usr/bin/env python3
"""Fix two faults in cloud_secrets_gate.py that block ordinary work.

Evidence (~/.claude/logs/cloud-secrets-gate.jsonl, 24/09/2026): 23 GATE_ERROR events
were OSError(63, 'File name too long'), and 18 of those failed closed.

1. A heredoc line split on whitespace becomes a "path" too long for the OS to look up.
   Path.is_dir()/is_file() raise OSError on it instead of returning False, so the gate
   crashed. A name the OS cannot look up cannot be a credential file, so False is the
   true answer. The fix routes the three bare checks through _exists_as(), which
   catches that. holds_live_credentials() already catches OSError the same way.
2. On a crash, "credential-adjacent" was decided by a substring test,
   any(v in command for v in CLI_ALLOW). "op" matches inside ordinary words, so nearly
   every crash blocked. The fix uses CLI_WORD, the word-boundary matcher this file
   already defines for the same purpose. ".env" stays a substring test.

Idempotent. Pass --target to rehearse on a copy first; with no flag it edits the live gate
and keeps a timestamped backup beside it.
"""
import argparse
import datetime
import pathlib
import shutil
import sys

LIVE = pathlib.Path.home() / ".claude/hooks/PreToolUse/cloud_secrets_gate.py"

HELPER = '''def _exists_as(p: Path, kind: str) -> bool:
    """is_dir()/is_file() that answers False instead of raising.

    A heredoc line split on whitespace yields tokens like a 2,000-character Python
    line containing a `/`. Path.is_dir() on that raises OSError(63, 'File name too
    long') rather than returning False, and the crash failed closed on ordinary
    work: 23 GATE_ERRORs in the audit log by 24/09/2026, blocking three agents in one
    day. A name the OS cannot even look up cannot be a file holding credentials, so
    False is the true answer here, not a loosening.
    """
    try:
        return p.is_dir() if kind == "dir" else p.is_file()
    except (OSError, ValueError):
        return False


'''

EDITS = [
    ("            if p.is_dir():\n                out.append(p)\n    for t in toks:",
     "            if _exists_as(p, \"dir\"):\n                out.append(p)\n    for t in toks:"),
    ("            p = Path(raw)\n            if p.is_dir():\n                out.append(p)\n    return out[:8]",
     "            p = Path(raw)\n            if _exists_as(p, \"dir\"):\n                out.append(p)\n    return out[:8]"),
    ("                if extra.is_file() and extra not in out:",
     "                if _exists_as(extra, \"file\") and extra not in out:"),
    ("            adjacent = any(v in command for v in CLI_ALLOW) or \".env\" in command",
     "            # Word match, not substring: `any(v in command ...)` found \"op\" inside\n"
     "            # ordinary words, so nearly every crash counted as adjacent and blocked.\n"
     "            adjacent = bool(CLI_WORD.search(command)) or \".env\" in command"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=pathlib.Path, default=LIVE)
    target = ap.parse_args().target
    src = target.read_text()
    out = src
    if "def _exists_as(" not in out:
        anchor = "def holds_live_credentials(path: Path) -> str | None:"
        if out.count(anchor) != 1:
            print(f"anchor not found exactly once in {target}", file=sys.stderr)
            return 1
        out = out.replace(anchor, HELPER + anchor)
    for old, new in EDITS:
        if new in out:
            continue
        if out.count(old) != 1:
            print(f"expected text not found exactly once: {old[:60]!r}", file=sys.stderr)
            return 1
        out = out.replace(old, new)
    if out == src:
        print(f"already applied: {target}")
        return 0
    if target == LIVE:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(target, target.with_name(f"{target.name}.bak-{stamp}"))
    target.write_text(out)
    compile(out, str(target), "exec")
    print(f"applied to {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
