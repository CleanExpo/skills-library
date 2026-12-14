"""Copy the gate's scripts into a temp home in the same layout as the release copy.

The gate's scripts load shared helpers (hooks/lib/file_lock.py and others) from
<root>/hooks/lib, three folders above each script. A fixture that copied only the scripts
folder broke that import (UNI-4019). release_copy.PATHS ships skills/pr-release-gate and
hooks/lib together; this mirrors it. One owner: every test that copies the scripts uses it.
"""
import shutil
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "scripts"
HOOKS_LIB = TESTS.parents[2] / "hooks" / "lib"
_IGNORE = shutil.ignore_patterns("__pycache__", "*.bak*")


def copy_gate_scripts(home: Path) -> Path:
    """Copy scripts to <home>/skills/pr-release-gate/scripts and hooks/lib to <home>/hooks/lib.
    Returns the copied scripts folder."""
    scripts = home / "skills" / "pr-release-gate" / "scripts"
    shutil.copytree(SCRIPTS, scripts, ignore=_IGNORE)
    shutil.copytree(HOOKS_LIB, home / "hooks" / "lib", ignore=_IGNORE)
    return scripts
