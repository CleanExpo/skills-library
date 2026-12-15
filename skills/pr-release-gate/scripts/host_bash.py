"""Which bash.exe runs a command on Windows. The one owner for the gate, the affected-test
runner and the CI mirror (UNI-4022); on macOS and Linux nothing here is used.

A bare `bash` on Windows can start `C:\\Windows\\System32\\bash.exe` (or the WindowsApps
alias), the WSL launcher: it runs the command inside Linux, where this machine's C: paths and
programs do not exist. Stdlib only, so every gate script can load it.
"""
from __future__ import annotations

import ntpath
import os
from typing import Callable, Mapping

LAUNCHER_FOLDERS = ("\\system32\\", "\\sysnative\\", "\\windowsapps\\")


def windows_bash(environ: Mapping[str, str] | None = None,
                 is_file: Callable[[str], bool] = os.path.isfile) -> str | None:
    """The full path of a native bash.exe, from PATH and then the Git for Windows folders, or
    None. The caller refuses on None.

    Only a PATH entry with a drive or share and a full path is searched. shutil.which is not
    used: on Windows it can look in the current folder first, and the gate runs inside the
    repository it is checking."""
    env = os.environ if environ is None else environ
    folders = [entry.strip().strip('"') for entry in env.get("PATH", "").split(";")]
    folders += [ntpath.join(env.get(name) or default, "Git", "bin") for name, default in
                (("ProgramFiles", r"C:\Program Files"),
                 ("ProgramFiles(x86)", r"C:\Program Files (x86)"))]
    for folder in folders:
        drive, rest = ntpath.splitdrive(folder)
        if not drive or not rest.startswith(("\\", "/")):
            continue
        found = ntpath.normpath(ntpath.join(folder, "bash.exe"))
        if any(part in found.lower() for part in LAUNCHER_FOLDERS):
            continue
        if is_file(found):
            return found
    return None
