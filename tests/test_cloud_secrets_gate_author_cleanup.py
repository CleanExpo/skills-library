#!/usr/bin/env python3
"""The author-name suite leaves nothing in the temporary folder (RA-8793).

On 01/12/2026 one MacBook held 166,501 `gate-author-f-*` folders:
test_cloud_secrets_gate_author.py made a folder for nearly every check and removed
none. This runs that suite in a child process whose temporary folder is new and empty,
then requires it to be empty again.

It counts what is left instead of reading the source, so a folder made a new way is
caught too. Limit: only the temporary folder handed to the child is watched; a file
written to a hard-coded path elsewhere is not seen.
"""
import os, subprocess, sys, tempfile
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks" / "lib"))
from user_home import home_env  # noqa: E402

SUITE = Path(__file__).resolve().parent / "test_cloud_secrets_gate_author.py"


def run_in_empty_temp(script):
    """Run `script` with an empty temporary folder: (result, names left in it)."""
    with tempfile.TemporaryDirectory(prefix="author-cleanup-") as tmp:
        # Importing the author suite points HOME at a scratch folder for the whole pytest
        # session, and a user-installed pytest is found through HOME. Hand the child the
        # import paths this process found at start, so it does not depend on HOME.
        env = dict(os.environ, TMPDIR=tmp, TMP=tmp, TEMP=tmp,
                   PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
        r = subprocess.run([sys.executable, str(script)], env=env, capture_output=True,
                           text=True, timeout=600)
        return r, sorted(os.listdir(tmp))


def test_a_planted_leftover_is_seen():
    # The check must be able to fire: a script that leaves one folder is reported.
    with tempfile.TemporaryDirectory(prefix="author-cleanup-plant-") as d:
        leaky = Path(d) / "leaky.py"
        leaky.write_text("import tempfile\ntempfile.mkdtemp(prefix='planted-')\n")
        r, left = run_in_empty_temp(leaky)
    assert r.returncode == 0, r.stderr
    assert len(left) == 1 and left[0].startswith("planted-"), left


def test_child_finds_pytest_after_home_is_changed():
    # The release gate runs the author suite and this guard in one pytest session, and
    # the author suite changes HOME at import. The child must still import pytest.
    # Both names move together (home_env): on Windows a child reads USERPROFILE, not HOME.
    # patch.dict puts every name back as it was when the block ends.
    with tempfile.TemporaryDirectory(prefix="author-cleanup-home-") as home, \
            mock.patch.dict(os.environ, home_env(home)):
        probe = Path(home) / "probe.py"
        probe.write_text("import pytest\n")
        r, _ = run_in_empty_temp(probe)
    assert r.returncode == 0, r.stderr[-3000:]


def test_author_suite_leaves_no_temporary_files():
    r, left = run_in_empty_temp(SUITE)
    # A suite that never ran leaves nothing behind either, so require a real pass.
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    assert " passed" in r.stdout, r.stdout[-3000:]
    assert not left, "%d left in the temporary folder, e.g. %s" % (len(left), left[:5])
    if " skipped" in r.stdout:
        pytest.skip("the author suite skipped checks: their cleanup is UNKNOWN")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
