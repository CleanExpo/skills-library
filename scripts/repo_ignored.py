"""One rule for "which files under a folder does git ignore in this checkout".

Why one place (repeated-finding rule, 28/11/2026, UNI-3609): two estate checks went red on
the release receipt for the same kind of reason, each reading a file that exists only on one
MacBook and ships in no clone (a retired gitignored hook; 25 gitignored arkcli skill folders
and a gitignored symlink). Each check first grew its own copy of the git call. A rule copied
twice drifts twice, so both now call this.

ignored_under(root, subdir) -> the paths (relative to root, posix) that
`git ls-files --others --ignored --exclude-standard -- <subdir>` reports: untracked AND
ignored. A tracked file is never in the set (tracked paths are never "others"), so nothing
that ships in a clone can be skipped by a caller. Outside a git checkout, when git is absent,
fails or times out, the set is EMPTY: callers then see every file on disk, which fails
towards reporting, never towards silence.
"""
from __future__ import annotations

import subprocess
from pathlib import Path


def ignored_under(root: Path, subdir: str, timeout: float = 30.0) -> set[str]:
    try:
        r = subprocess.run(["git", "ls-files", "--others", "--ignored", "--exclude-standard", "--", subdir],
                           cwd=root, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return set()
    if r.returncode != 0:
        return set()
    return {line for line in r.stdout.split("\n") if line}
