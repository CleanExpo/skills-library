"""What a file's mode reads back as after os.chmod, on this operating system.

Tests that check a file is private (0600) or keeps its mode must compare against this,
never against a literal. On Windows os.chmod sets only the read-only flag, and os.stat
reports a regular file as 0o666 (writable) or 0o444 (read-only), so a literal 0o600
reads back as 0o666 (438) and the check fails on every Windows machine while proving
nothing about the code. File privacy on Windows comes from the profile folder's access
list, not from mode bits.

The rule lives here once. Before it, two suites (pr-shepherd, proving-ground) each
asserted the POSIX literal.
"""
import os
import stat


def effective(mode: int, directory: bool = False) -> int:
    """The permission bits os.stat reports after os.chmod(path, mode), or os.mkdir(path, mode),
    for a regular file or (directory=True) a folder. Windows reports a folder as 0o777, or
    0o555 when its read-only flag is set."""
    if os.name == "posix":
        return mode & 0o777
    if directory:
        return 0o777 if mode & stat.S_IWUSR else 0o555
    return 0o666 if mode & stat.S_IWUSR else 0o444


def of(path) -> int:
    """The rwx permission bits of `path` as os.stat reports them (`& 0o777`, as the checks
    this replaced did: a setgid bit inherited from a parent folder is not a privacy fault).
    Limit: on Windows a file named .exe, .bat, .cmd or .com reads back as 0o777, so
    effective() holds for other regular files only."""
    return os.stat(path).st_mode & 0o777
