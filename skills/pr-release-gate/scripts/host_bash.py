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
    """bin\\bash.exe of Git for Windows, from the folders its installer uses, or None. The
    caller refuses on None.

    PATH is never read. The gate runs inside the repository it checks, and that project's own
    tool folders (.venv\\Scripts, node_modules\\.bin) are often on PATH, so PATH would let the
    project supply the bash that judges it. A bare `bash` can also be the WSL launcher, which
    runs the command inside Linux, where this machine's C: paths do not exist. Named limit: a
    Git installed anywhere else is not found, and the run is refused.

    bin\\bash.exe, not usr\\bin\\bash.exe: only the first puts Git's own tools on PATH."""
    env = os.environ if environ is None else environ
    # The default is for an environment that passes no ProgramFiles on, as clean_env.py's does.
    for base, below in ((env.get("ProgramFiles") or r"C:\Program Files", "Git"),
                        (env.get("ProgramW6432") or "", "Git"),
                        (env.get("ProgramFiles(x86)") or r"C:\Program Files (x86)", "Git"),
                        (env.get("LOCALAPPDATA") or "", r"Programs\Git")):
        drive, rest = ntpath.splitdrive(base)
        if not drive or not rest.startswith(("\\", "/")):
            continue  # a relative folder would be looked up inside the repository being checked
        root = ntpath.join(base, below)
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
