"""The one owner of where a mirror test keeps the mirror's state (UNI-3647 part 1).

    import ci_mirror as mirror
    import mirror_state

Importing this moves ci_mirror.STATE (logs, step times, locks, the queue) into a throwaway
folder that goes when the process ends. A test that starts the mirror in another process passes
env=mirror_state.child_env(), which points that process at the same folder. test_mirror_state.py
refuses a test file here that does neither.
"""
from __future__ import annotations

import atexit
import os
import shutil
import site
import sys
import tempfile
from pathlib import Path

import ci_mirror

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "hooks" / "lib"))
from user_home import home_env  # noqa: E402

# Not a ci-mirror-* name: the mirror's own stale sweep must never take it for one of its own.
HOME = Path(tempfile.mkdtemp(prefix="mirror-test-home-")).resolve()
STATE = HOME / ".local" / "state" / "pr-release-gate" / "ci-mirror"
STATE.mkdir(parents=True)
# A run with no stamp lists and clears this machine's real temp folders. This one has just swept.
(STATE / ".last-sweep").touch()
ci_mirror.STATE = STATE


def _remove(owner: int = os.getpid()) -> None:
    if os.getpid() == owner:  # a forked child also runs this when it ends
        shutil.rmtree(HOME, ignore_errors=True)


atexit.register(_remove)


def child_env(**extra: str) -> dict[str, str]:
    """The environment for a child that runs the mirror: the same state folder, and no sweep."""
    return {**os.environ, **home_env(HOME), "CI_MIRROR_STALE_HOURS": "0",
            "PYTHONUSERBASE": site.getuserbase(),  # a moved home hides the user's own packages (yaml)
            **extra}
