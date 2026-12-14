"""The one cross-platform whole-file lock for this library. Call it; never copy it.

Every script that needs "one holder at a time" takes its lock here. Before this file, each
locker imported fcntl directly, so it could not even be imported on Windows (board_outbox.py,
the hand-off claim), or it carried its own msvcrt copy (ci_mirror.py, the release gate's
ledger lock). Copies drift; one owner does not.

What every caller gets, on every platform:
- one holder at a time, per open handle;
- the operating system drops the lock when its holder dies, however it dies;
- try_lock() never waits; lock() waits as long as it takes.

POSIX uses flock(2). Windows has no flock, so it uses msvcrt.locking on ONE byte far past
any real content (LOCK_BYTE). Windows locks are mandatory, not advisory: a reader of a
locked region gets an error. Locking byte 0 would make a live holder's file unreadable.
Windows has no shared lock mode (LK_RLCK is documented as the same call as LK_LOCK), so
try_lock_shared() is exclusive there. It is only used to ask "is the holder alive?".

A handle is either an int file descriptor or an object with fileno() (an open file).
The file position is put back after a Windows lock call, so a caller's next read or
write lands where it expected.
"""
import errno
import os
import time

if os.name == "posix":
    import fcntl
else:
    import msvcrt

LOCK_BYTE = 1 << 30
# msvcrt.locking(LK_NBLCK) reports "held by another" as EACCES; LK_LOCK gives up with
# EDEADLOCK. flock reports it as EWOULDBLOCK (EAGAIN on some systems).
_WINDOWS_BUSY = {errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)}
POLL_SECONDS = 0.05


def _fd(handle) -> int:
    return handle if isinstance(handle, int) else handle.fileno()


def _at_lock_byte(handle, call) -> None:
    """Run `call(fd)` with the file position on LOCK_BYTE, then put the position back."""
    fd = _fd(handle)
    if isinstance(handle, int):
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        os.lseek(fd, LOCK_BYTE, os.SEEK_SET)
        try:
            call(fd)
        finally:
            os.lseek(fd, pos, os.SEEK_SET)
        return
    pos = handle.tell()  # tell() flushes a buffered writer, so the position is the real one
    handle.seek(LOCK_BYTE)
    try:
        call(fd)
    finally:
        handle.seek(pos)


def try_lock(handle) -> bool:
    """Take an exclusive lock without waiting. True: this process now holds it.
    False: another live holder has it. Any other error (for example a filesystem with no
    locking) is raised, because waiting cannot fix it."""
    if os.name == "posix":
        try:
            fcntl.flock(_fd(handle), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    try:
        _at_lock_byte(handle, lambda fd: msvcrt.locking(fd, msvcrt.LK_NBLCK, 1))
    except OSError as exc:
        if exc.errno in _WINDOWS_BUSY:
            return False
        raise
    return True


def try_lock_shared(handle) -> bool:
    """try_lock, but shared where the platform has a shared mode (POSIX). Exclusive on
    Windows. Use it only to ask whether a holder is still alive, never to exclude anyone."""
    if os.name == "posix":
        try:
            fcntl.flock(_fd(handle), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    return try_lock(handle)


def lock(handle) -> None:
    """Take an exclusive lock, waiting for as long as it takes."""
    if os.name == "posix":
        fcntl.flock(_fd(handle), fcntl.LOCK_EX)
        return
    while not try_lock(handle):
        time.sleep(POLL_SECONDS)


def unlock(handle) -> None:
    """Release a lock this handle holds. Closing the handle also releases it."""
    if os.name == "posix":
        fcntl.flock(_fd(handle), fcntl.LOCK_UN)
        return
    _at_lock_byte(handle, lambda fd: msvcrt.locking(fd, msvcrt.LK_UNLCK, 1))
