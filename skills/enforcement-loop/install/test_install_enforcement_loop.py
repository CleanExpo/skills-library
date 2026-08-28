#!/usr/bin/env python3
"""Tests for install-enforcement-loop.py — the sync-portable enforcement installer.

WHY THIS EXISTS. The installer is what guarantees the reviewer/veto loop exists
on a fresh machine (the 2026-07-16 failure: hooks/ is gitignored, so the loop
ran on the Mini and nowhere else). Until now the only evidence it worked was a
human running it by hand on two machines. That is not a gate — it is a memory.

Three properties, in ascending order of how much damage a regression does:

  T1 fresh-install   a machine MISSING the loop receives it, and gets wired
  T2 idempotent      a second run changes nothing (settings byte-identical)
  T3 copy-if-absent  an existing hook is NEVER overwritten   <-- SAFETY-CRITICAL

T3 is the one that protects the Mini's battle-tested hooks (8,300+ verdicts)
from being clobbered by a vendored baseline. If T3 ever goes red, the installer
has become capable of destroying the canonical machine's enforcement loop.

Stdlib only, no pytest — runs anywhere python3 does.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

INSTALLER = Path(__file__).parent / "install-enforcement-loop.py"

EXPECTED_FILES = {
    "discipline/reviewer.py",
    "discipline/decision_rights_matrix.py",
    "discipline/violation_log.py",
    "discipline/founder_voice_critique.py",
    "Stop/03_quality_gate.py",
}

EXPECTED_WIRING = {
    ("Stop", "03_quality_gate.py"),
    ("Stop", "violation_log.py"),
    ("UserPromptSubmit", "decision_rights_matrix.py"),
}

SENTINEL = "# SENTINEL — the Mini's battle-tested copy. Must survive.\n"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(home: Path, installer: Path = INSTALLER) -> tuple[int, str]:
    # USERPROFILE is set alongside HOME because the sandbox DID NOT HOLD ON
    # WINDOWS, and every run of this suite reverted the live hook install.
    #
    # install-enforcement-loop.py:31 resolves its target with
    # `os.path.expanduser("~")`. On POSIX that reads $HOME, so this sandbox
    # worked and the Mac Mini was never affected. On Windows expanduser prefers
    # USERPROFILE, so HOME was ignored, "~" resolved to the REAL profile, and
    # the installer wrote the repo's older hook copies straight over the live
    # ones in C:\Users\<user>\.claude\hooks.
    #
    # Measured 2026-08-17: selfproof 6/6 immediately before `handoff-loop.sh`,
    # 1/6 immediately after, three times. It is what silently reverted the
    # 15:31 install at 17:49 (co-timed with a /session-handoff gate run) and
    # again at 09:12Z. The test believed it was isolated; on one platform it was
    # writing to the real system it was meant to be testing a copy of.
    #
    # Do not remove either variable. HOME alone is a POSIX-only sandbox, and a
    # sandbox that holds on the machine you develop on and leaks on the machine
    # you deploy to is worse than none - it fails invisibly, and only there.
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
    r = subprocess.run(
        [sys.executable, str(installer)],
        env=env, capture_output=True, text=True, timeout=60,
    )
    return r.returncode, r.stdout + r.stderr


def _fresh_home(tmp: Path, settings: dict | None = None) -> Path:
    home = tmp / "home"
    (home / ".claude").mkdir(parents=True)
    if settings is not None:
        (home / ".claude" / "settings.json").write_text(json.dumps(settings))
    return home


def _wired(home: Path) -> set[tuple[str, str]]:
    s = json.loads((home / ".claude" / "settings.json").read_text())
    out = set()
    for event, groups in s.get("hooks", {}).items():
        for g in groups:
            for h in g.get("hooks", []):
                out.add((event, os.path.basename(h.get("command", "").split()[-1])))
    return out


def t1_fresh_install(tmp: Path) -> None:
    """A machine missing the loop receives every hook, and gets them wired."""
    home = _fresh_home(tmp, settings={})
    code, out = _run(home)
    assert code == 0, f"installer exited {code}: {out}"

    hooks = home / ".claude" / "hooks"
    for rel in EXPECTED_FILES:
        assert (hooks / rel).exists(), f"T1: {rel} not installed. out={out}"

    wired = _wired(home)
    missing = EXPECTED_WIRING - wired
    assert not missing, f"T1: not wired: {missing}. got={wired}"


def t2_idempotent(tmp: Path) -> None:
    """A second run is a no-op — settings byte-identical, nothing recopied."""
    home = _fresh_home(tmp, settings={})
    _run(home)
    settings = home / ".claude" / "settings.json"
    before = _sha(settings)

    code, out = _run(home)
    assert code == 0, f"T2: installer exited {code}: {out}"
    assert _sha(settings) == before, "T2: settings.json mutated on second run"
    assert "copied=none" in out, f"T2: expected copied=none, got: {out}"
    assert "already wired" in out, f"T2: expected already-wired, got: {out}"


def t3_copy_if_absent(tmp: Path) -> None:
    """SAFETY-CRITICAL. An existing hook is never overwritten.

    This is what stops a vendored baseline from clobbering the Mini's
    canonical, battle-tested loop.
    """
    home = _fresh_home(tmp, settings={})
    victim = home / ".claude" / "hooks" / "discipline" / "reviewer.py"
    victim.parent.mkdir(parents=True, exist_ok=True)
    victim.write_text(SENTINEL)

    code, out = _run(home)
    assert code == 0, f"T3: installer exited {code}: {out}"
    assert victim.read_text() == SENTINEL, (
        "T3 FAILED — installer OVERWROTE an existing hook. This would destroy "
        "the canonical machine's enforcement loop on next bootstrap."
    )


TESTS = (t1_fresh_install, t2_idempotent, t3_copy_if_absent)


def main() -> int:
    failures = []
    for t in TESTS:
        with tempfile.TemporaryDirectory() as d:
            try:
                t(Path(d))
                print(f"PASS  {t.__name__}")
            except AssertionError as e:
                print(f"FAIL  {t.__name__}: {e}")
                failures.append(t.__name__)
            except Exception as e:  # noqa: BLE001
                print(f"ERROR {t.__name__}: {type(e).__name__}: {e}")
                failures.append(t.__name__)
    print(f"\n{len(TESTS) - len(failures)}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
