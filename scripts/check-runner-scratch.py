#!/usr/bin/env python3
"""Fail in seconds, with one plain line, when the Mac Mini has no approved drive (UNI-3629).

On 28/11/2026 the Mini stopped seeing /Volumes/Storage Unit. The required `checks` job
ran for thirteen minutes and then failed in every suite that starts the CI mirror, on
every pull request, with a traceback that named no cause a reader could act on.

This asks the mirror's own rule, `ci_mirror.scratch_root()`, before any suite runs. The
rule lives there and only there; this file never restates it. On any machine that is not
the Mini the rule does not apply and this exits 0.

    python3 scripts/check-runner-scratch.py              # exit 1 only on a Mini with no approved drive
    python3 scripts/check-runner-scratch.py --self-test  # prove the check can fail
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "pr-release-gate" / "scripts"))
import ci_mirror as mirror  # noqa: E402

MINI = "Phills-Mac-mini"


def check(hostname: str | None = None) -> tuple[int, str]:
    """(exit code, the one line to print)."""
    try:
        root = mirror.scratch_root(hostname=hostname)
    except RuntimeError as e:
        return 1, (f"::error::runner drive missing: {e}. Nothing in this pull request "
                   "caused this; mount either approved drive on the Mac Mini and re-run.")
    if not mirror.is_mac_mini(hostname):
        return 0, "runner drives: not the Mac Mini, so its drive rule does not apply here"
    if root:
        return 0, f"runner drives: Mac Mini scratch goes to {root}"
    return 0, ("runner drives: an approved drive is mounted but this account cannot use "
               "it; Mac Mini scratch goes to this account's temp folder")


class _Planted:
    """A Mini whose two drive paths are folders under a temp dir, with the operating
    system's answer about which volume is mounted at each supplied by the control."""

    def __init__(self, ssd_uuid: str | None = None, unit_uuid: str | None = None,
                 unit_folder: bool = False):
        self.ssd_uuid, self.unit_uuid = ssd_uuid, unit_uuid
        # A mounted unit has a folder; `unit_folder` leaves one behind with nothing mounted.
        self.unit_folder = unit_folder or unit_uuid is not None

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="runner-scratch-selftest-"))
        self.saved = (mirror.FAST_VOLUME, mirror.STORAGE_UNIT, mirror.volume_uuid)
        mirror.FAST_VOLUME = self.tmp / "Mini Mini 2T Storage"
        mirror.STORAGE_UNIT = self.tmp / "Storage Unit"
        mirror.volume_uuid = {mirror.FAST_VOLUME: self.ssd_uuid,
                              mirror.STORAGE_UNIT: self.unit_uuid}.get
        if self.unit_folder:
            (mirror.STORAGE_UNIT / ".migration").mkdir(parents=True)
            (mirror.STORAGE_UNIT / ".migration" / "VOLUME-UUID").write_text(mirror.MINI_VOLUME_UUID)
        mirror._answers.clear()
        return self

    def __exit__(self, *exc):
        mirror.FAST_VOLUME, mirror.STORAGE_UNIT, mirror.volume_uuid = self.saved
        mirror._answers.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


def self_test() -> int:
    failed = 0

    def control(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failed
        failed += not ok
        print(f"  {'held  ' if ok else 'BROKEN'}  {name}" + (f"\n          {detail}" if not ok else ""))

    with _Planted() as p:
        code, line = check(MINI)
        control("a Mini with neither approved drive mounted fails",
                code == 1 and line.startswith("::error::runner drive missing"), line)
        control("the failure is one line that names both drives",
                "\n" not in line and str(p.tmp / "Mini Mini 2T Storage") in line
                and str(p.tmp / "Storage Unit") in line, line)
    with _Planted(ssd_uuid="00000000-0000-0000-0000-000000000000"):
        code, line = check(MINI)
        control("another disk carrying the SSD's name does not pass", code == 1, line)
    with _Planted(ssd_uuid=mirror.FAST_VOLUME_UUID):
        code, line = check(MINI)
        control("a Mini with only the approved SSD mounted passes", code == 0, line)
    with _Planted(unit_uuid=mirror.MINI_VOLUME_UUID):
        code, line = check(MINI)
        control("a Mini with only the Storage Unit mounted passes", code == 0, line)
    with _Planted(unit_folder=True):
        code, line = check(MINI)
        control("a folder with the unit's name and marker, nothing mounted, fails", code == 1, line)
    with _Planted():
        code, line = check("github-hosted-runner")
        control("a machine that is not the Mini passes with no drive at all", code == 0, line)

    print("\nself-test: " + ("all controls held" if not failed else f"{failed} BROKEN"))
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    code, line = check()
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
