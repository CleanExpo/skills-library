"""Repository path identity: the one owner of "are these the same file?" (UNI-3950).

Every reader that compares a repository path calls this module; none copies it. A path
is the exact string Git names, byte for byte: no strip, no Unicode normalisation, no
case folding, no `a/` or `b/` prefix handling, no suffix matching. Any difference makes
it a different path, which a reader treats as an unknown file, never as a match.

Why: readers that tidied paths before comparing them merged distinct files. `.strip()`
made ` one.py` and `one.py` one file, so a blocking finding quoting a line of one was
anchored under the other (review 15/12/2026, UNI-3950-D7-01).
"""
from __future__ import annotations


def path_key(path) -> str:
    """The comparison key of a repository path: the path itself, unchanged."""
    if not isinstance(path, str):
        raise ValueError(f"a repository path must be a string, not {type(path).__name__}")
    return path


def same_path(a, b) -> bool:
    return path_key(a) == path_key(b)


def git_diff(*args: str) -> list[str]:
    """The `git diff` arguments every B2 and recorder reader uses to list or show a change.

    --ignore-submodules=none overrides both the candidate's own .gitmodules (`ignore =
    all`) and any diff.ignoreSubmodules in Git config. Without it a changed submodule
    pointer vanished from B2's changed list, its patch and the recorder's changed set at
    once, so the change shipped with nobody shown it (PR 438 thread, 15/12/2026).
    """
    return ["diff", "--ignore-submodules=none", *args]


def nul_paths(raw: bytes) -> list[str]:
    """Paths from Git's NUL-delimited (-z) output, as strict UTF-8."""
    if raw and not raw.endswith(b"\0"):
        raise ValueError("Git path list is not NUL-terminated")
    return [path_key(p.decode("utf-8")) for p in raw.split(b"\0")[:-1]]
