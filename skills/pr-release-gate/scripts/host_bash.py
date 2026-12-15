"""How a bash command line is run on Windows: which bash.exe, and how the command reaches it.
The one owner for the gate, the affected-test runner and the CI mirror (UNI-4022). On macOS
and Linux nothing here is used. Stdlib only, so every gate script can load it.
"""
from __future__ import annotations

import ntpath
import os
import re
from typing import Callable, Mapping


def windows_bash(environ: Mapping[str, str] | None = None,
                 is_file: Callable[[str], bool] = os.path.isfile) -> str | None:
    """`<Git>\\bin\\bash.exe` of a Git for Windows install, from PATH and then Program Files,
    or None. The caller refuses on None.

    It looks for the install (cmd\\git.exe beside bin\\bash.exe), not for a bash.exe: a bare
    `bash` on Windows can be the WSL launcher in System32 or WindowsApps, which runs the command
    inside Linux, where this machine's C: paths and programs do not exist. bin\\bash.exe is the
    one that also puts Git's own tools (cat, grep) on PATH.

    Only a PATH entry with a drive or share and a full path is used: the gate runs inside the
    repository it checks, so a relative entry would let that repository supply the bash."""
    env = os.environ if environ is None else environ
    roots = []
    for entry in env.get("PATH", "").split(";"):
        folder = entry.strip().strip('"')
        drive, rest = ntpath.splitdrive(folder)
        if drive and rest.startswith(("\\", "/")):
            parent = ntpath.dirname(ntpath.normpath(folder))  # <Git>\cmd, <Git>\bin
            roots += [parent, ntpath.dirname(parent)]         # <Git>\usr\bin, <Git>\mingw64\bin
    roots += [ntpath.join(env.get(name) or default, "Git") for name, default in
              (("ProgramFiles", r"C:\Program Files"),
               ("ProgramFiles(x86)", r"C:\Program Files (x86)"))]
    for root in roots:
        bash = ntpath.join(root, "bin", "bash.exe")
        if is_file(bash) and is_file(ntpath.join(root, "cmd", "git.exe")):
            return bash
    return None


def windows_command_word(command: str) -> str:
    """`command` as a `bash -c` word that Windows cannot change on the way.

    A Windows program gets one command-line string and splits it again itself. Git Bash also
    expands braces and wildcards in a word with no quotes and halves a double backslash:
    `exit${IFS}3` arrived as `exit$IFS3` and exited 0, so a failing check passed. Here every
    character outside a plain set travels as \\xHH inside eval $'...', and bash restores the
    exact bytes. The space after `eval` makes Python quote the word, so nothing is expanded."""
    if "\0" in command:
        raise ValueError("a command cannot contain a NUL character")
    coded = re.sub(rb"[^A-Za-z0-9 /._:,=@%+-]", lambda m: b"\\x%02x" % m.group()[0],
                   command.encode("utf-8"))
    return f"eval $'{coded.decode('ascii')}'"
