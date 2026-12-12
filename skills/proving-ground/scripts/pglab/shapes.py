"""Shared readers and shape checks for JSON the tool does not trust.

One owner for the rules every module repeats: how a JSON file is read (a name given twice is
refused, never silently last-wins), how one is written, what counts as text, an object, a whole
number, a finite number or a share, and the clock. Every value read from a world, a ledger, a
policy, an answers file or any other source file goes through here, so a wrong type can never
count as evidence.
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import math
import os
import tempfile


def strict_object(pairs):
    """JSON object hook: a name given twice is refused, never silently last-wins."""
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"the name {k!r} appears twice in one object")
        out[k] = v
    return out


def loads(data):
    """Parse JSON text (or bytes) with the strict duplicate-name hook."""
    return json.loads(data, object_pairs_hook=strict_object)


def load_json_bytes(path):
    """Read a JSON file once. Returns (parsed value, sha256 of the bytes on disk).

    Raises OSError if the file cannot be read and ValueError if it is not strict UTF-8 JSON.
    """
    with open(path, "rb") as f:
        blob = f.read()
    text = blob.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")    # as a text-mode read does
    return loads(text), hashlib.sha256(blob).hexdigest()


def _new_file_mode():
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


_NEW_FILE_MODE = _new_file_mode()


def _mode_for(path):
    """Keep the mode of the file being replaced; a new file gets the usual mode."""
    try:
        return os.stat(path).st_mode & 0o7777
    except FileNotFoundError:
        return _NEW_FILE_MODE


def ready_to_save(*paths):
    """Refuse, before anything is written, a save that could only fail: a target that is a folder,
    or a folder to write in that does not exist. A command checks every file it will save first,
    so the common failures leave every file as it was."""
    for path in paths:
        if os.path.isdir(path):
            raise IsADirectoryError(f"{path} is a folder, not a file; it was not saved")
        if not os.path.isdir(os.path.dirname(os.path.abspath(path))):
            raise FileNotFoundError(f"the folder for {path} does not exist; it was not saved")


def save(path, obj, sort_keys=False):
    """Save one JSON file all or nothing (see save_bytes). Two files can never be swapped in one
    step, so a command saves its files one at a time in a fixed order: copies the readers check
    against the main file first, the main file at one commit point, reports for people last. A
    failure after the commit point names what was saved."""
    save_text(path, json.dumps(obj, indent=1, sort_keys=sort_keys) + "\n")


def save_text(path, text):
    save_bytes(path, text.encode("utf-8"))


_journals = []


@contextlib.contextmanager
def recording():
    """Collect every path this tool publishes or makes (through save_bytes and make_folders) while
    the block runs. A command that has to undo its own partial work removes exactly these and
    nothing else: it never deletes what it cannot show it created."""
    log = []
    _journals.append(log)
    try:
        yield log
    finally:
        _journals.remove(log)


def _record(path):
    for log in _journals:
        log.append(os.path.abspath(path))


def make_folders(path):
    """Like os.makedirs(path, exist_ok=True), recording each folder it makes."""
    path = os.path.abspath(path)
    missing = []
    while not os.path.isdir(path):
        missing.append(path)
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    for folder in reversed(missing):
        try:
            os.mkdir(folder)
        except FileExistsError:
            if not os.path.isdir(folder):
                raise
            continue
        _record(folder)


def save_bytes(path, data):
    """The one place this tool writes a file. Nothing else opens a file for writing (a test reads
    every module to hold that), so the rules below cover every file the tool leaves behind.

    The bytes go to a new file beside the target with a name no one can guess, created only if
    nothing is there (mkstemp opens it O_EXCL): a fixed name such as "<path>.tmp" could already
    be a link to another file, and the save would overwrite that file. The new file then gets the
    usual mode and is moved into place in one step (os.replace), which replaces a link at the
    target itself rather than writing through it. On any failure only the new file is removed.
    """
    ready_to_save(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", suffix=".tmp",
                               dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())           # on disk before it takes the target's name
        os.chmod(tmp, _mode_for(path))     # mkstemp makes 0600
        os.replace(tmp, path)
        _record(path)                      # the moment it is published, before anything can fail
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    _sync_folder(os.path.dirname(os.path.abspath(path)))


def _sync_folder(folder):
    """Flush the folder entry so the rename survives a power cut. The file is already in place, so
    a platform that cannot open a folder this way (Windows) skips it rather than call a finished
    save a failure."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- reading untrusted values
def text(x):
    """A non-blank string, stripped; anything else is ''."""
    return x.strip() if isinstance(x, str) and x.strip() else ""


def items(x):
    """The dict entries of a list; anything else is []."""
    return [d for d in x if isinstance(d, dict)] if isinstance(x, list) else []


def obj(x):
    return x if isinstance(x, dict) else {}


# The largest number read from any file. Far above any weight, share, count or price a map or a
# record holds, and small enough that adding or multiplying a group of them stays finite: Python's
# JSON reader accepts 1e308 and 10**400, and a sum of two 1e308 weights is infinity.
LIMIT = 1e12


def whole(x):
    """A whole number from a source file, no larger than LIMIT. True and False are not counts,
    though Python's bool is an int; every count or code read from a record goes through here."""
    return isinstance(x, int) and not isinstance(x, bool) and -LIMIT <= x <= LIMIT


def count(x):
    """A whole count of 1 or more."""
    return whole(x) and x >= 1


def number(x):
    """A finite number (never a bool) no larger than LIMIT. Python's JSON reader accepts NaN,
    Infinity, 1e308 and 10**400, so every number from a file is checked here: a nan weight once
    passed the map check and the simulation printed a figure built on it. The range is checked
    before anything converts the number, so a huge integer is refused, not an OverflowError."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return False
    return -LIMIT <= x <= LIMIT if isinstance(x, int) else math.isfinite(x) and -LIMIT <= x <= LIMIT


def nonneg(x):
    """A finite number of 0 or more."""
    return number(x) and x >= 0


def share(x):
    """A finite number from 0 to 1."""
    return number(x) and 0 <= x <= 1
