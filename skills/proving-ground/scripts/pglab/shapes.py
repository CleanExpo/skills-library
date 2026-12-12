"""Shared readers and shape checks for JSON the tool does not trust.

One owner for the rules every module repeats: how a JSON file is read (a name given twice is
refused, never silently last-wins), how one is written, what counts as text, an object, a whole
number, a finite number or a share, and the clock. Every value read from a world, a ledger, a
policy, an answers file or any other source file goes through here, so a wrong type can never
count as evidence.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import math
import os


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


def dump_json(obj, path, sort_keys=False):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, sort_keys=sort_keys)
        f.write("\n")


def publish(*files):
    """Save several JSON files as one step: all of them or none.

    Each entry is (path, obj) or (path, obj, sort_keys). Every file is first written beside its
    target; only when all are written are they moved into place, so a command that cannot write
    one of its outputs changes none of them and can truthfully say it did not run. Every command
    that saves state goes through here, never through a run of separate writes.
    """
    staged = []
    try:
        for path, obj, *sort_keys in files:
            if os.path.isdir(path):
                raise IsADirectoryError(f"{path} is a folder, not a file; nothing was written")
            tmp = f"{path}.tmp"
            staged.append(tmp)
            dump_json(obj, tmp, sort_keys=bool(sort_keys and sort_keys[0]))
    except BaseException:
        for tmp in staged:
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise
    for tmp, (path, *_rest) in zip(staged, files):
        os.replace(tmp, path)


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
