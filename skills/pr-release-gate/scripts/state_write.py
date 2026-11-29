#!/usr/bin/env python3
"""The one owner of every write the PR shepherd makes to its state folder (UNI-3575).

WHY: three review rounds found the same kind of fault in different places: a state write
that can fail was not checked, so a failure read as success (a full or read-only disk
turned into a wrapper that exited 0, and an outbox that lost held cards). The design fix is
that nothing writes state except through here, and here every step is checked:

  write to a temp file in the same folder, fsync it, os.replace it over the target.

An OSError at any step leaves the old file exactly as it was, removes the temp file, and
(on the command line) prints ONE stderr line naming the file and errno and exits 1.
Callers must look at the exit status; pr_shepherd_all.sh does, for every call.

CLI:
  state_write.py replace PATH        new content from stdin
  state_write.py append PATH TEXT    adds TEXT and a newline
  state_write.py remove PATH         unlink; a missing file is fine
  state_write.py probe DIR           mkdir -p DIR, write and remove a file in it
Library: write_atomic(path, data, mode=0o600), append_atomic(path, data), remove(path), probe(dir).
"""
from __future__ import annotations

import os
import sys
import time


def _require_writable(path: str) -> None:
    """os.replace ignores a read-only target. The owner marked it read-only, so refuse."""
    if os.path.lexists(path) and not os.path.isdir(path) and not os.access(path, os.W_OK):
        raise PermissionError(13, os.strerror(13), path)


def _write_fd(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while len(view):
        view = view[os.write(fd, view):]


def write_atomic(path, data: bytes, mode: int = 0o600) -> None:
    path = os.fspath(path)
    _require_writable(path)
    folder = os.path.dirname(path) or "."
    tmp = os.path.join(folder, f".{os.path.basename(path)}.{os.getpid()}.{time.time_ns()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        try:
            _write_fd(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_atomic(path, data: bytes) -> None:
    path = os.fspath(path)
    try:
        with open(path, "rb") as f:
            old = f.read()
    except FileNotFoundError:
        old = b""
    write_atomic(path, old + data)


def remove(path) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def probe(folder) -> None:
    folder = os.fspath(folder)
    os.makedirs(folder, exist_ok=True)
    name = os.path.join(folder, f".probe.{os.getpid()}")
    write_atomic(name, b"probe\n")
    os.unlink(name)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] not in ("replace", "append", "remove", "probe"):
        print("usage: state_write.py replace|append|remove|probe PATH [TEXT]", file=sys.stderr)
        return 2
    verb, path = argv[0], argv[1]
    try:
        if verb == "replace":
            write_atomic(path, sys.stdin.buffer.read())
        elif verb == "append":
            append_atomic(path, (" ".join(argv[2:]) + "\n").encode())
        elif verb == "remove":
            remove(path)
        else:
            probe(path)
    except OSError as exc:
        print(f"state_write: cannot {verb} {path}: errno {exc.errno} ({os.strerror(exc.errno or 0)})",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
