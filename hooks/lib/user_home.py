"""Where this user's home folder is: one answer for every installer (UNI-3643).

A test that sends an installer to a throwaway home has to say so in two names. macOS and Linux read
HOME. Windows Python ignores HOME and reads USERPROFILE. A test that set HOME only was safe on a Mac
and changed the real ~/.claude/settings.json on a Windows PC: enforcement-loop (17/08/2026),
phone gate (15/10/2026), release gate (30/11/2026). Each time that one test was corrected.

So the rule now sits in front of the write, where no test can forget it. On Windows, when HOME names
one folder and Windows names another, nobody can say which was meant, and user_home() stops the
program. hooks/lib/test_user_home.py finds every installer and checks that it stops.

On macOS and Linux USERPROFILE means nothing, so it is not read. (WSL can carry the Windows value.)
"""
from __future__ import annotations

import os

WINDOWS = os.name == "nt"
REFUSED = "refused, nothing written: HOME and the Windows profile are two different folders"


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def user_home() -> str:
    """The home folder, or stop. Call it before anything is read or written."""
    profile = os.environ.get("USERPROFILE") if WINDOWS else None
    profile = profile or os.path.expanduser("~")
    named = os.environ.get("HOME")
    if WINDOWS and named and not _same(named, profile):
        raise SystemExit(f"{REFUSED}.\n  HOME:    {named}\n  profile: {profile}\n"
                         "Point both at the same folder, or unset HOME. A test: use home_env().")
    return profile


def home_env(folder) -> dict[str, str]:
    """For a test: the names that move the home folder, on every system, together."""
    return {"HOME": str(folder), "USERPROFILE": str(folder)}
