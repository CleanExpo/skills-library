"""The one owner of feeding stdin to a child process in the release-gate scripts.

Why (04/12/2026): text-mode stdin (text=True, universal_newlines=True, encoding= or
errors=) lets Python rewrite what the child reads. On Windows every "\\n" becomes "\\r\\n"
and the text is encoded with the Windows code page. `git update-ref --stdin` then refused
its first line ("expected SP but got: ?", exit 128), so every workflow job with an
actions/checkout step failed in the CI mirror and `pr_release_gate.py issue` could never
pass from a Windows PC. The same bytes sent as bytes exit 0.

So a gate script never passes `input=` to subprocess itself. It calls run() here, which
sends the data as UTF-8 bytes exactly as given, on every platform. Output comes back as
text by default, decoded as UTF-8 with the same newline translation text mode applies, so
callers read stdout and stderr as before.

tests/test_stdin_bytes.py fails if a gate script feeds stdin any other way.
"""
from __future__ import annotations

import subprocess

TEXT_MODE_KEYS = ("text", "universal_newlines", "encoding", "errors")


def run(cmd, data, *, runner=None, decode: bool = True, **kwargs):
    """Run `cmd` with `data` on its stdin as exact bytes; str is encoded as UTF-8.

    With decode=True (the default) stdout and stderr that came back as bytes are returned
    as str: UTF-8, undecodable bytes replaced, "\\r\\n" and "\\r" read as "\\n". With
    decode=False they are left as bytes. Text-mode options are refused: they are the fault
    this module exists to prevent."""
    bad = [key for key in TEXT_MODE_KEYS if key in kwargs]
    if bad:
        raise TypeError(f"stdin_bytes.run sends bytes; text-mode option(s) refused: {bad}")
    if isinstance(data, str):
        payload = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray, memoryview)):
        payload = bytes(data)
    else:
        raise TypeError(f"stdin_bytes.run needs str or bytes, got {type(data).__name__}")
    # Looked up at call time, not bound as a default: a test that replaces subprocess.run
    # must still intercept the call (test_codex_receives_contract.py reads the brief there).
    proc = (runner or subprocess.run)(cmd, input=payload, **kwargs)
    if decode:
        proc.stdout = _text(proc.stdout)
        proc.stderr = _text(proc.stderr)
    return proc


def fed_text(kwargs) -> str:
    """What a replaced subprocess.run received on stdin, decoded as UTF-8 text.

    The one reader of this module's wire format, for test fakes: a fake that read
    kwargs["input"] itself silently depended on text mode, and nine tests broke when the
    feed became bytes (04/12/2026). This refuses anything but bytes, so a fake also fails
    if a caller ever feeds stdin in text mode again."""
    data = kwargs.get("input")
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError(f"stdin was fed as {type(data).__name__}, not bytes")
    return bytes(data).decode("utf-8")


def _text(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    return value
