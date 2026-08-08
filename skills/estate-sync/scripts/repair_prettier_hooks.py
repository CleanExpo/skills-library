#!/usr/bin/env python3
"""Repair unguarded post-edit Prettier hooks in .codex/hooks.json.

THE DEFECT THIS FIXES. A PostToolUse Write|Edit hook of the form

    npx prettier --write "$CLAUDE_FILE_PATH" 2>/dev/null || true

does not format one file when CLAUDE_FILE_PATH is unset, empty, or names a
directory — prettier walks the tree instead. `2>/dev/null || true` swallows
every trace, so the only symptom is a working tree that has quietly grown
~1,345 modified tracked files. Reproduced 2026-07-29 against a scratch
directory: with the variable unset, both a top-level and a NESTED file were
reformatted.

Worse than the diff size: a `git add -A` commits all of it, and two independent
reviews of the RA-7090 branch ran against a tree that may have been reformatted
underneath them.

WHY IT LIVES HERE. `.codex/` is gitignored in every repo that has one, so the
fix cannot travel in a commit. This is the "wired is not synced" class from
AGENTS.md: the hook is machine-local, so the repair must be INSTALLED by
bootstrap, not assumed present.

Idempotent: a hooks file already carrying the guard is left untouched.
Exit 0 always — a repair failure must never fail bootstrap.
"""
import json
import os
import stat
import sys
from pathlib import Path

# The guard: run only when the variable is non-empty AND names a regular file.
# -f closes the directory case as well as unset/empty. `|| true` stays INSIDE
# so a prettier failure still cannot fail the edit.
GUARDED = (
    'if [ -n "$CLAUDE_FILE_PATH" ] && [ -f "$CLAUDE_FILE_PATH" ]; then '
    'npx prettier --write "$CLAUDE_FILE_PATH" 2>/dev/null || true; fi'
)

# Search roots. Depth-limited so this stays fast on a large home directory.
ROOTS = [Path.home(), Path.home() / "Developer"]
MAX_DEPTH = 3


def find_hook_files():
    seen = set()
    for root in ROOTS:
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            depth = len(Path(dirpath).parts) - base_depth
            if depth >= MAX_DEPTH:
                dirnames[:] = []
                continue
            # Never descend into these — slow and never relevant.
            dirnames[:] = [
                d
                for d in dirnames
                if d not in {"node_modules", ".git", ".next", "dist", "build"}
            ]
            if ".codex" in dirnames:
                candidate = Path(dirpath) / ".codex" / "hooks.json"
                if candidate.is_file() and candidate not in seen:
                    seen.add(candidate)
                    yield candidate


def needs_repair(cmd):
    """An unguarded prettier --write on the file-path variable."""
    if not isinstance(cmd, str):
        return False
    if "prettier" not in cmd or "CLAUDE_FILE_PATH" not in cmd:
        return False
    # Already guarded (any form that tests the variable before running).
    if "-f \"$CLAUDE_FILE_PATH\"" in cmd or "-f $CLAUDE_FILE_PATH" in cmd:
        return False
    return "--write" in cmd


def repair(path):
    # Repair the file the path actually RESOLVES to. `tmp.replace(path)` swaps the
    # symlink itself for a regular file, so the link got a guarded copy, the script
    # printed success, and the canonical file every other tool reads stayed
    # unguarded — a false green. Reproduced 2026-08-08:
    #     link is still a symlink : False
    #     link command guarded    : True     <- reported success
    #     CANONICAL still UNGUARDED: True    <- the actual defect
    # Resolving first fixes the real file and leaves the link a link.
    target = path.resolve() if path.is_symlink() else path
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as err:
        print(f"note: {target} did not parse, left untouched ({err})")
        return 0
    # Identity captured at read time. Everything below is a read-modify-write, so a
    # writer landing in that gap would otherwise be silently clobbered by our stale
    # pre-image (reproduced: a marker written before replace vanished).
    try:
        st = target.stat()
        pre = (st.st_mtime_ns, st.st_size)
        mode = stat.S_IMODE(st.st_mode)
    except OSError as err:
        print(f"note: {target} could not be stat'd, left untouched ({err})")
        return 0
    changed = 0
    # Every level is shape-checked. A hooks.json can be VALID JSON and still not match
    # the schema — an entry that is a string made `(entry or {}).get` raise
    # AttributeError, which aborted the entire scan (Codex P1 #2, reproduced
    # 2026-08-08). Skipping a malformed entry is right: this script's job is to remove
    # one specific defect, not to validate someone else's hooks file.
    hooks_root = data.get("hooks") if isinstance(data, dict) else None
    for event, entries in (hooks_root or {}).items() if isinstance(hooks_root, dict) else ():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for hook in entry.get("hooks") or []:
                if not isinstance(hook, dict):
                    continue
                if needs_repair(hook.get("command")):
                    hook["command"] = GUARDED
                    changed += 1
    if not changed:
        return 0
    # Write via a temp file beside the target, then replace, so an interrupted
    # write cannot leave a malformed hooks.json — which would be ignored
    # wholesale and silently disable EVERY hook in it.
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    json.loads(tmp.read_text(encoding="utf-8"))  # parse-check before replacing

    # Re-check identity immediately before the swap. Narrow but real: losing another
    # process's edit to a hooks file silently disables whatever it just configured.
    # Skipping is the safe outcome — the next bootstrap run repairs it.
    try:
        now = target.stat()
    except OSError as err:
        tmp.unlink(missing_ok=True)
        print(f"note: {target} vanished mid-repair, left untouched ({err})")
        return 0
    if (now.st_mtime_ns, now.st_size) != pre:
        tmp.unlink(missing_ok=True)
        print(f"note: {target} changed while being repaired — NOT overwriting; "
              f"re-run bootstrap to retry")
        return 0

    # Preserve the original mode. os.replace takes the temp file's permissions, so
    # 0600 and 0444 both silently became 0644 — the second turns a read-only hooks
    # file writable, which is a permission downgrade nobody asked for.
    try:
        os.chmod(tmp, mode)
    except OSError as err:
        print(f"note: could not preserve mode {oct(mode)} on {target} ({err})")

    tmp.replace(target)
    print(f"repaired unguarded prettier hook: {target} ({changed} command(s))")
    return changed


def main():
    total = 0
    files = 0
    failed = 0
    # Fault-isolate PER FILE. Without this, one unexpected error aborted the whole
    # scan and the __main__ wrapper below converted that abort into exit 0 — so
    # bootstrap reported success while every file after the bad one was never even
    # looked at. Fail-open is deliberate here (a repair must never break bootstrap),
    # but SILENT fail-open was the defect. One bad file now costs exactly that file.
    for path in find_hook_files():
        files += 1
        try:
            total += repair(path)
        except Exception as err:  # noqa: BLE001 — one file must not end the scan
            failed += 1
            print(f"note: {path} could not be repaired, scan continues ({type(err).__name__}: {err})")
    if total:
        print(f"prettier-hook-guard: repaired {total} command(s) across {files} file(s)")
    if failed:
        # Loud on purpose: a skipped file is a file still carrying the defect.
        print(f"prettier-hook-guard: {failed} of {files} file(s) FAILED and were left unrepaired")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as err:  # never fail bootstrap
        print(f"note: prettier-hook-guard skipped ({err})")
        sys.exit(0)
