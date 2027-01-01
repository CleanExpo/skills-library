#!/usr/bin/env python3
"""ci_mirror — run what GitHub will run on a pull request, locally, before anything is pushed.

WHY (founder, 19/09/2026): PR #782 reached Phill with a red "Smoke Surface Gate" after the
local gate reported 26/26 green. The local gate mirrored ONE workflow (ci.yml); ten other
pull_request workflows were never run before push. RestoreAssist carried the same gap as a
manual skill (ci-quality-parity) that sessions forgot to invoke. A subset that is chosen by
the session will always drift from the set GitHub enforces.

So this enumerates the set GitHub enforces, mechanically:

    every workflow whose `on:` includes pull_request / pull_request_target,
    whose branch and paths filters match this change,
    every job, every step.

Each step ends as exactly one of:
    PASS                     ran, exit 0
    FAIL                     ran and failed, OR could not be run and is not exempted
    SKIP-filter              GitHub would not run it for this change (paths/branches/if:)
    SKIP-setup               checkout / setup-* / cache / dependency install (provisioned locally),
                             and a step that only fetches the PR head commit already held here
    SKIP-exempt              listed in .github/ci-mirror.exempt.json WITH a reason
    SKIP-test-gap            exempted AND it runs tests; allowed only with "test_gap": true, counted
    UNAVAILABLE-host         declared `unavailable` on THIS host, with a reason; OR the step
                             (or the job's service containers) could not use Docker on
                             this host, whatever its exit code: no daemon answering, or
                             no docker client installed (host_tool_fault), every
                             later step of that job, and every job that needs that job.
                             NOT a pass and NOT a failure: this host cannot attempt it,
                             so nothing is known.
                             Any such step makes the whole run UNPROVEN-HOST, never PASS.
    SKIP-trigger             (retired 28/10/2026) push-only workflows that apply to this branch
                             are now mirrored like pull_request ones; push_unmirrored stays 0
    WARN-runtime             the pinned Node/Python is not installed here; later steps ran on
                             the local version, and the report names both

A step that cannot run here (a secret, a service container, a third-party action, an
expression this runner cannot resolve) is a FAIL until someone exempts it in writing.
Silence is never a pass.

Exempt and unavailable are different claims and the mirror keeps them apart. "Exempt"
says: this step is deliberately out of the mirror's scope, the run may still be green.
"Unavailable" says: THIS host cannot attempt it, so its outcome is unknown and no run
containing one can be green. Before 02/11/2026 only "exempt" existed, and the exempt
files were keyed by repository while their contents were host-specific -- so the global
Unite-Group file, written on a Mac, skipped `ci.yml :: mcp-windows` on the founder's
WINDOWS PC with the reason "it cannot run on macOS", while having no entry at all for
the one job that PC genuinely cannot run (a job inside a Playwright container image).
Both statements were wrong on the host that read them. The missing dimension was the
host, so entries now take an optional `host`.

THE ACCOUNT'S OWN FILES (UNI-3794). GitHub runs the checks as another account, which has
none of this one's installed files. On macOS each step runs under a sandbox that reports
the account home as absent apart from the checkout, the mirror's scratch and installed
toolchains (account_seal), so a test that depends on those files fails here too. The report's
`account_files` says whether that held; on macOS a seal that did not hold is
UNAVAILABLE-host, and on other systems it reads `not-sealed`.

    python3 ci_mirror.py [--repo DIR] [--base REF] [--json OUT]
Exit 0 only when the verdict is PASS: no step FAILed AND no step was unavailable here.
The JSON result is what pr_release_gate binds to the head.
"""
from __future__ import annotations

import argparse
import datetime
import glob
import hashlib
import json
import os
import posixpath
import platform
import plistlib
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import traceback
import stat
import tempfile
import time
import faulthandler
import threading
# `fcntl` lives only in CPython's POSIX branch, and importing it unconditionally was the
# whole reason this file could not be imported at all on Windows -- which took the release
# gate's own test suite down with it: 8 collection errors before a single test ran
# (02/11/2026, founder's PC). What the queue needs from flock is reproduced for Windows by
# `_try_lock`/`_lock` below; the machine-wide-lock comment there says how.
if os.name == "posix":
    import fcntl
else:
    import msvcrt
from pathlib import Path
from typing import NamedTuple

import yaml

# The one owner of feeding a child's stdin (bytes, never text mode). Its folder is put on
# sys.path here, not left to sys.path[0], because tests and the gate import this file by path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_bash as bash_finder  # noqa: E402
import stdin_bytes  # noqa: E402

STATE = Path.home() / ".local" / "state" / "pr-release-gate" / "ci-mirror"
EXEMPT_FILE = ".github/ci-mirror.exempt.json"
# Exemptions for repos whose tree we should not edit just to run a local mirror, keyed by
# owner__repo. Reviewed with this skill, same reason rule as the in-repo file.
GLOBAL_EXEMPT_DIR = Path(__file__).resolve().parent.parent / "ci-mirror-exempt"
SETUP_USES = ("actions/checkout", "actions/setup-node", "actions/setup-python", "actions/cache",
              "pnpm/action-setup", "actions/setup-java", "actions/setup-go", "astral-sh/setup-uv")
# Emulated through a per-run store (emulate_artifact_step), never skipped: a skipped pair
# leaves the downloading job without the build it needs (DR-NRPG smoke-tests, 15/10/2026).
ARTIFACT_USES = ("actions/upload-artifact", "actions/download-artifact")
SETUP_LINE = re.compile(
    r"^(npm (ci|install)|pnpm (install|i)\b|yarn( install)?$|corepack enable|"
    r"(python3? -m )?pip3? install|npx playwright install|pnpm exec playwright install|"
    r"python3? -m pip install|uv (sync|pip install)|echo\b|set -[a-z]+$|cd\b)")
EXPR = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
DEFAULT_SHELL = ["bash", "--noprofile", "--norc", "-eo", "pipefail"]
# GitHub runs a step with no `shell:` (at step, job or workflow level) as `bash -e {0}`:
# no pipefail. Only an explicit `shell: bash` adds --noprofile --norc -eo pipefail.
# 17/10/2026: NodeJS-Starter-V1's `x=$(echo "$c" | grep ... | head -5)` passed on GitHub
# and failed here, because grep finding nothing failed the whole pipeline.
UNSPECIFIED_SHELL = ["bash", "-e"]


class Unrunnable(Exception):
    """This step cannot be executed faithfully here."""


# Scratch directories (12/10/2026). Each job's empty HOME was a mkdtemp that nothing ever
# removed: 444 `ci-mirror-home-*` at ~1.1 GB each filled the Mac mini's internal disk, and
# this gate's own free-space floor then refused the D-028 release three times. Every
# scratch dir is now registered when made and removed when its job, or the run, ends --
# by exception, Ctrl-C, SIGTERM or SIGHUP. SIGKILL cannot be caught; sweep_stale() reclaims
# what one leaves behind the next time a mirror starts.
STORAGE_UNIT = Path("/Volumes/Storage Unit")
# The Mini's SSD (hot tier). Release work runs here, never on the USB Storage Unit: Playwright's
# launch from a browser copy on the Storage Unit exceeded 180 s (15/10/2026).
FAST_VOLUME = Path("/Volumes/Mini Mini 2T Storage")
MINI_VOLUME_UUID = "26197317-E479-4856-A823-11F9999EC1CD"
# The SSD's own volume UUID (mac-mini-external-storage skill, hot tier). A drive is approved
# by this, never by its name: a folder or another disk called the same is not the SSD.
FAST_VOLUME_UUID = "76BBC342-8EFB-4758-A917-2884994A95AB"
STALE_HOURS_ENV = "CI_MIRROR_STALE_HOURS"
DEFAULT_STALE_HOURS = 6.0
SWEEP_EVERY_S = 3600
# What this file names its scratch dirs, pid included since 12/10/2026 (group 1). The
# legacy shapes carry no pid; tempfile's random tail is always 8 of [a-z0-9_].
# exec- is the per-job Playwright copy on the internal disk (not the scratch volume).
# pr-gate-head-/pr-gate-merged- are pr_release_gate.py's clean checkouts (mirror_in_clean_checkout),
# pid included since 21/12/2026: a time-limit kill left ~9 GB of them in the Mini's temp folder
# (queue job 62). Only those two labels: pr-gate-minimax- belongs to independent_review.py.
# A pr-gate- folder is the gate's only when it also holds GATE_OWNER_FILE naming the same pid
# (review of e162def6: a name alone is not ownership, and a pid-less legacy name is never
# provably dead, so sweep_stale keeps both).
GATE_SCRATCH_PREFIX = "pr-gate-"
GATE_OWNER_FILE = ".pr-gate-owner"
SCRATCH_NAME = re.compile(r"(?:ci-mirror-(?:home-|job-|runner-temp-|rt-|timeout-|sudo-|artifacts-|venv-|exec-|origin-)?|pr-gate-(?:head|merged)-)(?:(\d+)-)?[a-z0-9_]{8}")
_scratch: list[str] = []
# Isolated browser copies must not live under /Volumes: launching a Chromium binary from a
# removable volume triggers TCC kTCCServiceSystemPolicyRemovableVolumes on every exec, and
# under load that saturated sandboxd (64-thread soft limit) and froze WindowServer on the
# Mini three times in the week of 03/11/2026. Scratch/worktrees/artifacts stay on the SSD;
# only the launched executables move. Override with CI_MIRROR_EXEC_ROOT; never a /Volumes path.
EXEC_ROOT_ENV = "CI_MIRROR_EXEC_ROOT"
EXEC_MIN_FREE_ENV = "CI_MIRROR_EXEC_MIN_FREE_GB"
DEFAULT_EXEC_MIN_FREE_GIB = 50.0
GIB = 1024 ** 3
DEFAULT_EXEC_CACHE = Path("Library/Caches/ci-mirror-executables")


# 11/12/2026, UNI-3859: a run sat 8 hours in os.open() on the scratch SSD, which had answered
# the start-up probe above and then stopped answering. Nothing in this file bounded the time
# between steps (only a step's own subprocess has a limit), so it waited forever and said
# nothing. This thread ends such a run as a named failure; a stall is never a pass.
STALL_ENV = "CI_MIRROR_STALL_S"
DEFAULT_STALL_S = 900.0
STALL_GRACE_S = 120.0
STALL_EXIT = 3


def stall_limit_s() -> float:
    raw = os.environ.get(STALL_ENV)
    if raw is None:
        return DEFAULT_STALL_S
    try:
        value = float(raw)
    except ValueError:
        value = float("nan")
    if not (value > 0 and value != float("inf")):
        print(f"ci_mirror: {STALL_ENV}={raw!r} is not a positive number; using {DEFAULT_STALL_S:g}s",
              file=sys.stderr)
        return DEFAULT_STALL_S
    return value


class StallWatchdog:
    """Unarmed until the first beat(), so a wait in the machine-wide queue is not a stall."""

    def __init__(self, stall_s: float, exit_fn=os._exit, poll_s: float | None = None):
        self.stall_s = stall_s
        self.exit_fn = exit_fn
        self.poll_s = poll_s if poll_s is not None else max(0.05, min(5.0, stall_s / 4))
        self.deadline: float | None = None
        self.phase = ""
        self.window = stall_s
        self._lock = threading.Lock()

    def beat(self, phase: str, allow_s: float | None = None) -> None:
        # A step's own timeout is passed as allow_s, so a long legitimate step is never
        # killed here; the step limit ends it, and this only covers what has no limit.
        window = max(self.stall_s, (allow_s + STALL_GRACE_S) if allow_s else 0.0)
        with self._lock:
            self.phase = phase
            self.deadline = time.monotonic() + window
            self.window = window

    def start(self) -> None:
        threading.Thread(target=self._watch, name="ci-mirror-stall-watchdog", daemon=True).start()

    def _watch(self) -> None:
        while True:
            time.sleep(self.poll_s)
            with self._lock:
                expired = self.deadline is not None and time.monotonic() > self.deadline
                phase, window = self.phase, self.window
            if expired:
                self.fire(phase, window)
                return

    def fire(self, phase: str, window: float) -> None:
        msg = (f"\nCI_MIRROR_STALLED no progress for {window:g}s during: {phase}. The scratch "
               "drive or a file the mirror uses is not answering. This is a FAILURE, never "
               "a pass; no report was written. Thread dump follows.\n")
        os.write(2, msg.encode())
        faulthandler.dump_traceback(file=2, all_threads=True)
        self.exit_fn(STALL_EXIT)


_watchdog: StallWatchdog | None = None


def start_watchdog(stall_s: float | None = None) -> StallWatchdog:
    global _watchdog
    _watchdog = StallWatchdog(stall_limit_s() if stall_s is None else stall_s)
    _watchdog.start()
    return _watchdog


def beat(phase: str, allow_s: float | None = None) -> None:
    if _watchdog is not None:
        _watchdog.beat(phase, allow_s)


# 30/10/2026: both external volumes stopped answering open() and stat() and every release
# gate run on the Mini hung here until something killed it at 900 s. A volume is now asked
# once per process, from a child that can be abandoned; one that does not answer within
# VOLUME_PROBE_S is treated as unusable. Absent or refusing (EACCES) still answers fast,
# so those keep their existing handling below.
VOLUME_PROBE_S = 5
_PROBE = "import os,sys\ntry:\n os.close(os.open(sys.argv[1], os.O_RDONLY)); os.listdir(sys.argv[1])\nexcept OSError: pass"
_answers: dict[str, bool] = {}


def volume_answers(volume: Path) -> bool:
    key = str(volume)
    if key not in _answers:
        p = subprocess.Popen([sys.executable, "-I", "-c", _PROBE, key], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            p.wait(timeout=VOLUME_PROBE_S)
            _answers[key] = True
        except subprocess.TimeoutExpired:
            p.kill()
            try:
                p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass  # stuck in the kernel; abandoned, never waited on again
            print(f"ci_mirror: {volume} did not answer in {VOLUME_PROBE_S}s; not using it",
                  file=sys.stderr)
            _answers[key] = False
    return _answers[key]


DISKUTIL = "/usr/sbin/diskutil"  # absolute: a launchd service's PATH need not include it
# An identity answer is reused for this long, so a run does not start diskutil (about 0.08 s
# a call) for every scratch dir. Named limit: a drive unmounted or swapped inside this
# window keeps its old answer until the window ends.
IDENTITY_TTL_S = 5
_now = time.monotonic
# diskutil gave no answer at all (not in time, not runnable, not a plist). Unknown is not
# "nothing is mounted there": under load the Mini's diskutil outlasts VOLUME_PROBE_S
# (UNI-3761). It equals no UUID, so it approves nothing.
UNANSWERED = object()
_uuids: dict[str, tuple[float, object]] = {}


def volume_uuid(volume: Path) -> object:
    """The UUID of the volume mounted AT `volume`, as macOS answered it less than
    IDENTITY_TTL_S ago; None when macOS answered with no such volume; UNANSWERED when it
    gave no answer. `diskutil` reads no file on the volume, so it still answers for one
    that is closed to this account or has stopped answering reads (29/11/2026). It
    describes the volume that CONTAINS a path, so the mount point it reports must be the
    path asked about: a folder left at the mount path on the internal disk must not borrow
    that disk's identity. Named limit: a diskutil that exits non-zero has answered."""
    key = str(volume)
    held = _uuids.get(key)
    if held is None or _now() - held[0] >= IDENTITY_TTL_S:
        uuid = None
        try:
            r = subprocess.run([DISKUTIL, "info", "-plist", key], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=VOLUME_PROBE_S)
            info = plistlib.loads(r.stdout) if r.returncode == 0 else {}
            if info.get("MountPoint") == key and isinstance(info.get("VolumeUUID"), str):
                uuid = info["VolumeUUID"]
        except Exception as e:  # no diskutil, no answer in time, not a plist
            uuid = UNANSWERED
            print(f"ci_mirror: diskutil gave no answer about {volume} ({type(e).__name__}); "
                  "which volume is there is unknown", file=sys.stderr)
        held = _uuids[key] = (_now(), uuid)
    return held[1]


def approved_drive(volume: Path, uuid: str) -> bool:
    """The one place that says "this approved drive is mounted", for both drives: macOS
    reports the drive's own volume UUID mounted exactly at that path. A name, a mount
    point or a marker file proves nothing about which drive it is (UNI-3629). False is
    "not proven", never "gone": only may_be_mounted() answers that."""
    return volume_uuid(volume) == uuid


MOUNT = "/sbin/mount"  # lists the kernel's mounts; asks nothing of any one volume
MOUNT_TABLE_S = 30


def mount_table_lists(volume: Path) -> bool | None:
    """Whether the mount table lists something mounted exactly at `volume`; None when the
    table cannot be read. It says that a volume is there, never which one."""
    try:
        r = subprocess.run([MOUNT], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=MOUNT_TABLE_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    # macOS prints `<device> on <mount point> (<options>)`.
    return any(line.partition(" on ")[2].rpartition(" (")[0] == str(volume)
               for line in r.stdout.decode("utf-8", "replace").splitlines())


def may_be_mounted(volume: Path, uuid: str) -> bool | None:
    """Asked only before a refusal: False when this drive is shown to be absent, None when
    nothing could say. When diskutil gave no answer the mount table is asked instead
    (UNI-3761). True here approves no use of the drive. Named limit: another disk mounted
    at an approved path while diskutil is silent counts as mounted; scratch_root() then
    returns None, so it is not handed that disk's path."""
    found = volume_uuid(volume)
    if found is UNANSWERED:
        return mount_table_lists(volume)
    return found == uuid


def is_mac_mini(hostname: str | None = None) -> bool:
    if "Mac-mini" in (socket.gethostname() if hostname is None else hostname):
        return True
    if not volume_answers(STORAGE_UNIT):
        return False
    try:
        return (STORAGE_UNIT / ".migration" / "VOLUME-UUID").read_text(encoding="utf-8").strip() == MINI_VOLUME_UUID
    except OSError:
        return False


def fast_scratch_root() -> str | None:
    """Directory for per-job scratch: the SSD's hot/ci-mirror-tmp when mounted and writable
    by this user, else None (callers then use the system temp dir, as before). The Mini's
    GitHub runner account can see the SSD but gets EPERM creating anything in it
    (22/10/2026). That refusal comes from macOS privacy controls, which os.access does
    not see, so the probe creates and removes a real directory."""
    if not volume_answers(FAST_VOLUME) or not approved_drive(FAST_VOLUME, FAST_VOLUME_UUID):
        return None
    root = FAST_VOLUME / "hot" / "ci-mirror-tmp"
    return str(root) if _creatable(root) else None


def _creatable(root: Path) -> bool:
    """True when this user can make (and remove) a directory under root. A real probe,
    because macOS privacy refusals (EPERM) are invisible to os.access."""
    try:
        root.mkdir(parents=True, exist_ok=True)
        os.rmdir(tempfile.mkdtemp(prefix="ci-mirror-probe-", dir=root))
    except OSError:
        return False
    return True
SETUP_LINE = re.compile(
    r"^(npm (ci|install)|pnpm (install|i)\b|yarn( install)?$|corepack enable|"
    r"(python3? -m )?pip3? install|npx playwright install|pnpm exec playwright install|"
    r"python3? -m pip install|uv (sync|pip install)|echo\b|set -[a-z]+$|cd\b)")
EXPR = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
DEFAULT_SHELL = ["bash", "--noprofile", "--norc", "-eo", "pipefail"]


def scratch_root(environ: dict | None = None, hostname: str | None = None) -> str | None:
    """Where scratch dirs go. None means tempfile's default, which honours TMPDIR.

    The Mac mini's internal disk holds macOS and applications only (mac-mini-external-
    storage skill). There TMPDIR counts only when it is on the Storage Unit: launchd gives
    every GUI-started process a TMPDIR in /var/folders, which is where 371 of the leaked
    homes were.

    This is the one place that decides, for both approved drives (UNI-3629). "Mounted"
    always means approved_drive():
      SSD mounted and writable by this account         -> the SSD
      else Storage Unit mounted and writable           -> the Storage Unit
      else either approved drive mounted but closed to
        this account, or not answering                 -> None (this account's temp dir)
      else diskutil silent about a drive whose path
        the mount table lists                          -> None (this account's temp dir)
      else diskutil silent and the table unreadable    -> RuntimeError "could not tell"
      else neither approved drive mounted              -> RuntimeError naming both
    Losing one drive while the other is mounted is not a refusal; having neither is,
    never a fall back to the internal disk."""
    environ = os.environ if environ is None else environ
    if not is_mac_mini(hostname):
        return None
    fast = fast_scratch_root()  # the SSD wins whenever it is mounted
    if fast:
        return fast
    unit_mounted = approved_drive(STORAGE_UNIT, MINI_VOLUME_UUID)
    if unit_mounted and volume_answers(STORAGE_UNIT):
        unit = os.path.realpath(STORAGE_UNIT)
        tmp = environ.get("TMPDIR")
        if tmp and os.path.isdir(tmp) and os.path.commonpath([unit, os.path.realpath(tmp)]) == unit:
            return os.path.normpath(tmp)
        root = STORAGE_UNIT / "ccw-agent" / "tmp"
        if _creatable(root):
            return str(root)
    # An approved drive that is mounted but closed to this account (the Mini's GitHub runner,
    # ghrunner, can create on neither, 22/10/2026) or not answering leaves this account's
    # temp dir as the only place it can write. Calling that "not mounted" would refuse every
    # run on the runner, which is what happened on 28/11/2026 when the Storage Unit dropped
    # off the Mini while the SSD stayed mounted.
    if unit_mounted:
        return None
    unknown = False
    for volume, uuid in ((FAST_VOLUME, FAST_VOLUME_UUID), (STORAGE_UNIT, MINI_VOLUME_UUID)):
        there = may_be_mounted(volume, uuid)
        if there:
            return None
        unknown = unknown or there is None
    found = ("could not tell whether either approved external drive is mounted" if unknown
             else "neither approved external drive is mounted")
    raise RuntimeError(f"this is the Mac mini but {found} ({FAST_VOLUME}, {STORAGE_UNIT}); "
                       "refusing to put ci-mirror scratch on the internal disk")


def under_volumes(path: Path | str) -> bool:
    """True when `path` is at or under /Volumes (macOS removable-volume mounts).

    Compared by resolved path components, not a string prefix: `/VolumesFoo` is not a
    match. Follows symlinks, so a cache dir that *looks* internal but resolves onto
    the SSD is refused too. Windows drive paths are not `/Volumes` and return False."""
    resolved = Path(os.path.expanduser(str(path))).resolve()
    parts = resolved.parts
    return len(parts) >= 2 and parts[0] == "/" and parts[1].lower() == "volumes"


def executables_root(environ: dict | None = None, platform: str | None = None,
                     home: Path | None = None) -> Path | None:
    """Where per-job isolated Playwright copies live, or None to use the job HOME.

    Darwin default: `~/Library/Caches/ci-mirror-executables` on the internal disk.
    `CI_MIRROR_EXEC_ROOT` overrides on every platform. Non-macOS without an override
    keeps the historical job-HOME copy. A path under `/Volumes` is not rewritten
    here; clone_browsers refuses it rather than falling back."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    home = Path.home() if home is None else Path(home)
    override = environ.get(EXEC_ROOT_ENV)
    if override:
        return Path(override).expanduser()
    if platform == "darwin":
        return home / DEFAULT_EXEC_CACHE
    return None


def scratch_dir(prefix: str, root: str | None = None) -> str:
    """A mkdtemp under `root`, else scratch_root(), named with this pid so sweep_stale() can
    tell a live run's dirs from a dead one's, and registered so discard_scratch() removes
    it. Signals are held from the mkdtemp until it is registered, so none can land in
    between and leave a dir that nothing knows to remove."""
    # A name sweep_stale cannot read is a dir nothing removes after a killed run: the
    # job venvs reached main-candidate that way (review of cabcba91). Refuse it here.
    if not SCRATCH_NAME.fullmatch(f"{prefix}{os.getpid()}-abcd1234"):
        raise ValueError(f"scratch prefix {prefix!r} is not one sweep_stale recognises "
                         "(SCRATCH_NAME); add it there")
    root = scratch_root() if root is None else root
    held = _block_cleanup_signals()
    try:
        path = tempfile.mkdtemp(prefix=f"{prefix}{os.getpid()}-", dir=root)
        _scratch.append(path)
    finally:
        _restore_signals(held)
    return path


# The signals that must end a run the way Ctrl-C does, by the names the platform defines.
# SIGHUP does not exist on Windows, and the hardcoded POSIX tuple that used to live in
# `install_signal_handlers` took the whole run down before it started: `AttributeError:
# module 'signal' has no attribute 'SIGHUP'` raised from main() on the founder's PC
# (02/11/2026), which is why no release receipt could be issued from that machine at all.
# Windows delivers SIGBREAK (Ctrl-Break); SIGINT keeps its own KeyboardInterrupt. SIGTERM
# exists on Windows but is never DELIVERED there -- it can only be raised in-process -- so
# it is registered for completeness and nothing depends on it arriving.
_CLEANUP_SIGNAL_NAMES = ("SIGTERM", "SIGHUP", "SIGBREAK")


def cleanup_signals() -> tuple:
    """The members of _CLEANUP_SIGNAL_NAMES this platform defines, in that order.
    POSIX: (SIGTERM, SIGHUP), exactly the pair this file has always used.
    Windows: (SIGTERM, SIGBREAK)."""
    return tuple(getattr(signal, name) for name in _CLEANUP_SIGNAL_NAMES
                 if hasattr(signal, name))


def _block_cleanup_signals():
    """Block the signals that would end the run, so one cannot land between creating a
    scratch dir and recording it -- which leaves a dir nothing knows to remove.

    Windows has no `pthread_sigmask`, so there this returns None and the window stays
    open: a Ctrl-Break arriving inside those few instructions can still leave a scratch
    dir nothing knows to remove, and `sweep_stale()` reclaims it on the next run. The set
    comes from `cleanup_signals()`, never a hardcoded POSIX tuple."""
    if not hasattr(signal, "pthread_sigmask"):
        return None
    return signal.pthread_sigmask(signal.SIG_BLOCK,
                                  {signal.SIGINT, *cleanup_signals()})


def _restore_signals(held) -> None:
    if held is not None:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)


def _rmtree(path: str) -> None:
    def retry(func, p, _exc):
        # A read-only directory (Go's module cache, some npm tarballs) refuses unlink of
        # its entries until it is writable. Never chmod above `path`, or through a link.
        try:
            if p != path:
                os.chmod(os.path.dirname(p), 0o700)
            if os.path.isdir(p) and not os.path.islink(p):
                os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:
        shutil.rmtree(path, onerror=retry)


def discard_scratch(since: int = 0) -> None:
    """Remove the scratch dirs registered after the first `since`, newest first, by the
    path recorded when each was made: never by a HOME a step may have changed (review of
    4915d44). One that survives is reported, not passed over in silence."""
    while len(_scratch) > since:
        path = _scratch.pop()
        if os.path.lexists(path):
            _rmtree(path)
        if os.path.lexists(path):
            print(f"ci_mirror: could not remove scratch dir {path}", file=sys.stderr)


def _win_pid_alive(pid: int) -> bool:
    """Whether `pid` exists, without going through os.kill.

    Measured on Python 3.13.14, Windows, 02/11/2026, because the first version of this
    comment asserted something false and the control caught it:

        os.kill(<live pid>, 0)  returns, and the process is still alive 5s later
        os.kill(<live pid>, 9)  the process dies, exit code 9
        os.kill(<dead pid>, 0)  raises OSError [WinError 87] The parameter is incorrect

    So signal 0 is special-cased and does NOT kill here. The defect is the third line:
    `_pid_alive` catches ProcessLookupError and PermissionError, and WinError 87 is neither,
    so a dead pid would raise out of a liveness check instead of answering False. `import
    fcntl` failing was the only reason that had never happened on this machine.

    This asks Windows directly rather than catching that OSError, because signal 0 taking a
    harmless path is an implementation detail, not a promise: the os.kill docs still say any
    other value "will cause the process to be unconditionally killed by the TerminateProcess
    API". Reading the queue must not depend on that special case holding, with another
    session's running mirror as the stake.

    A process that exited with code 259 reads as alive, because 259 is STILL_ACTIVE. That is
    the Windows counterpart of the pid reuse POSIX already lives with, and the queue survives
    both: the ticket lock, not this check, is what actually excludes."""
    import ctypes

    PROCESS_QUERY_LIMITED_INFORMATION, STILL_ACTIVE, ERROR_ACCESS_DENIED = 0x1000, 259, 5
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p  # a HANDLE truncates as the default c_int
    kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # Access denied means it exists and is not ours: the same answer PermissionError
        # gives on POSIX. Any other error means there is no such process.
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True  # it exists; we just could not read its exit code
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive(pid: int) -> bool:
    if os.name != "posix":
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# Absolute, as DISKUTIL is: macOS keeps lsof in /usr/sbin, which the scheduled reviewer's PATH
# lacks, so that job never found a bare `lsof` and removed no stale scratch dir (01/01/2027).
LSOF = ("/usr/sbin/lsof", "/usr/bin/lsof")


def open_paths() -> set[str] | None:
    """Every path a process of this user has open or as its cwd, per lsof. None when lsof
    cannot say: "could not look" is not "nothing is open"."""
    lsof = next((p for p in LSOF if os.access(p, os.X_OK)), "lsof")
    try:
        proc = subprocess.run([lsof, "-nP", "-w", "-Fn", "-u", str(os.getuid())],
                              capture_output=True, text=True, errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None  # a partial listing is not "nothing else is open" (review of e162def6)
    paths = {ln[1:] for ln in proc.stdout.splitlines() if ln.startswith("n/")}
    return paths or None


def _gate_owned(path: str, pid: str | None) -> bool:
    """Whether `path` is a pr_release_gate checkout folder: a pid in its name and the owner
    file the gate wrote naming that same pid. Anything else of that name is kept."""
    if not pid:
        return False
    try:
        with open(os.path.join(path, GATE_OWNER_FILE), encoding="ascii") as handle:
            return handle.read().strip() == pid
    except (OSError, ValueError):
        return False


def sweep_stale(roots: list[str], hours: float) -> list[str]:
    """Remove this file's scratch dirs, in `roots`, that a dead run left: older than
    `hours`, whose recorded pid (when the name carries one) is not alive, and that no
    process has open or as its cwd. Returns what it removed. When lsof cannot say what
    is open, nothing is removed."""
    cutoff = time.time() - hours * 3600
    stale = []
    for root in roots:
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for entry in entries:
            m = SCRATCH_NAME.fullmatch(entry.name)
            try:
                if not m or not entry.is_dir(follow_symlinks=False) or \
                        entry.stat(follow_symlinks=False).st_mtime > cutoff:
                    continue
            except OSError:
                continue
            if m.group(1) and _pid_alive(int(m.group(1))):
                continue
            if entry.name.startswith(GATE_SCRATCH_PREFIX) and not _gate_owned(entry.path, m.group(1)):
                continue
            stale.append(os.path.realpath(entry.path))  # lsof reports resolved paths
    if not stale:
        return []
    held = open_paths()
    if held is None:
        print(f"ci_mirror: lsof could not list open files, so {len(stale)} stale scratch "
              "dir(s) were left in place", file=sys.stderr)
        return []
    removed = []
    for path in stale:
        if any(h == path or h.startswith(path + os.sep) for h in held):
            continue
        _rmtree(path)
        if not os.path.lexists(path):
            removed.append(path)
    return removed


def sweep_roots() -> list[str]:
    """Everywhere this file's scratch dirs have been made: the scratch root, tempfile's
    default, /tmp (a nested mirror's step env carries no TMPDIR) and, on macOS, the
    per-user temp dir that GUI-started processes are given. Also the internal executable
    root, so a SIGKILL cannot leave Playwright copies on the internal disk the way the
    leaked HOMEs did (12/10/2026)."""
    candidates = [tempfile.gettempdir(), "/tmp"]
    if volume_answers(STORAGE_UNIT):
        candidates.append(str(STORAGE_UNIT / "ccw-agent" / "tmp"))
    try:
        candidates.insert(0, scratch_root())
    except RuntimeError:
        pass
    exec_root = executables_root()
    if exec_root is not None:
        candidates.append(str(exec_root))
    if sys.platform == "darwin":
        r = subprocess.run(["getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True)
        candidates.append(r.stdout.strip() if r.returncode == 0 else None)
    seen, roots = set(), []
    for c in candidates:
        if c and os.path.isdir(c) and os.path.realpath(c) not in seen:
            seen.add(os.path.realpath(c))
            roots.append(c)
    return roots


def sweep_at_start() -> None:
    """At most hourly, and not in a mirror a step started: its parent swept. Listing the
    Mini's shared temp dir took 25-55 s under load (12/10/2026), too much for every run."""
    if os.environ.get("CI_MIRROR_NESTED") == "1":
        return
    # 0 disables it, as 0 disables the disk floor; checked before the stamp, so a run
    # that did not sweep never postpones the next one that would.
    raw = os.environ.get(STALE_HOURS_ENV)
    try:
        hours = DEFAULT_STALE_HOURS if raw is None else float(raw)
    except ValueError:
        hours = float("nan")
    if hours == 0:
        return
    if not (hours == hours and 0 < hours < float("inf")):
        print(f"ci_mirror: {STALE_HOURS_ENV}={raw!r} is not a number of hours > 0 (0 "
              "disables); no stale scratch dirs swept", file=sys.stderr)
        return
    stamp = STATE / ".last-sweep"
    try:
        if time.time() - stamp.stat().st_mtime < SWEEP_EVERY_S:
            return
    except OSError:
        pass
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        stamp.touch()
    except OSError:
        pass
    try:
        removed = sweep_stale(sweep_roots(), hours)
    except Exception as exc:  # the sweep is housekeeping; it must never be why a run dies
        print(f"ci_mirror: stale scratch sweep failed: {exc!r}", file=sys.stderr)
        return
    if removed:
        print(f"ci_mirror: swept {len(removed)} stale scratch dir(s) older than {hours:g}h "
              f"left by dead runs, e.g. {removed[0]}", flush=True)


def install_signal_handlers() -> dict:
    """The cleanup signals end the run the way Ctrl-C does, as KeyboardInterrupt, so every
    `finally` runs: step groups reaped, scratch removed. By default they kill the process
    with no cleanup at all. A repeat is swallowed so it cannot cut that cleanup short (by
    a handler, not SIG_IGN, which a process spawned during cleanup would inherit).
    Returns the handlers it replaced."""
    sigs = cleanup_signals()

    def stop(signum, _frame):
        for s in sigs:
            signal.signal(s, lambda *_: None)
        raise KeyboardInterrupt(f"signal {signum}")
    return {s: signal.signal(s, stop) for s in sigs}


def restore_signal_handlers(old: dict) -> None:
    for s, handler in old.items():
        signal.signal(s, handler)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def glob_re(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + "$")


def filter_matches(patterns: list[str], candidates: list[str]) -> bool:
    """GitHub semantics: later patterns override earlier; `!` negates."""
    for cand in candidates:
        keep = False
        for pat in patterns:
            neg = pat.startswith("!")
            if glob_re(pat[1:] if neg else pat).match(cand):
                keep = not neg
        if keep:
            return True
    return False


def pr_trigger(wf: dict) -> dict | None:
    on = wf.get("on", wf.get(True))
    if isinstance(on, str):
        on = {on: None}
    if isinstance(on, list):
        on = {k: None for k in on}
    if not isinstance(on, dict):
        return None
    for key in ("pull_request", "pull_request_target"):
        if key in on:
            return on[key] or {}
    return None


def push_trigger(wf: dict) -> dict | None:
    """The workflow's `push` trigger, or None. Reads `on:` the same way pr_trigger does."""
    on = wf.get("on", wf.get(True))
    if isinstance(on, str):
        on = {on: None}
    if isinstance(on, list):
        on = {k: None for k in on}
    if not isinstance(on, dict) or "push" not in on:
        return None
    return on["push"] or {}


def push_applies(trig: dict, changed: list[str], branch: str) -> bool:
    """True when GitHub would run this push workflow for a push of `branch` changing `changed`."""
    if trig.get("branches") and not filter_matches(list(trig["branches"]), [branch]):
        return False
    if trig.get("branches-ignore") and filter_matches(list(trig["branches-ignore"]), [branch]):
        return False
    if (trig.get("tags") or trig.get("tags-ignore")) and not trig.get("branches"):
        return False  # a tags-only push trigger never fires for a branch push
    if trig.get("paths") and not filter_matches(list(trig["paths"]), changed):
        return False
    ignore = trig.get("paths-ignore")
    if ignore and changed and all(filter_matches(list(ignore), [c]) for c in changed):
        return False
    return True


def workflow_applies(trig: dict, changed: list[str], base_branch: str) -> str | None:
    """Return None when the workflow runs for this change, else the reason it would not."""
    branches = trig.get("branches")
    if branches and not filter_matches(list(branches), [base_branch]):
        return f"branches filter excludes {base_branch}"
    if trig.get("paths") and not filter_matches(list(trig["paths"]), changed):
        return "paths filter matches no changed file"
    ignore = trig.get("paths-ignore")
    if ignore and all(filter_matches(list(ignore), [c]) for c in changed):
        return "every changed file is paths-ignored"
    return None


_SHA_REF = re.compile(r"^[0-9a-f]{7,40}$", re.I)
# Statuses that mean the mirror actually attempted a step. SKIP-filter / SKIP-trigger
# rows are "GitHub would not run this for this event", not evidence that the applicable
# checks passed. A report holding only those must not read as PASS.
EXECUTED_STATUSES = frozenset({
    "PASS", "FAIL", "SKIP-setup", "SKIP-exempt", "SKIP-test-gap",
    "WARN-runtime", "UNAVAILABLE-host", "REFUSED-DISK", "CRASH",
})
# Installed-dependency and VCS directory *names* a GitHub `actions/checkout`
# workspace typically lacks. These are candidates only: a committed tree with
# the same name (vendor/, a tracked dist/) is still scanned. Recursive grep of
# `.` locally otherwise reads sample `password = '...'` strings in
# node_modules/@types (CARSI GP-689) and reports a secret GitHub never sees.
# `.git` is always excluded; it is never first-party source.
SCAN_EXCLUDE_DIRS = (
    "node_modules", ".git", ".venv", "venv", "dist", "build", ".next",
    "coverage", "vendor", "__pycache__", ".tox", ".mypy_cache", ".turbo",
)
SCAN_ALWAYS_EXCLUDE = frozenset({".git"})


def github_base_branch(root: Path, args_base: str) -> str:
    """The branch name GitHub puts in `github.base_ref`.

    `--base origin/main` is `main`. A raw commit SHA is a valid merge-base for
    `git diff`, but it is not a branch name: feeding it to `pull_request.branches`
    silently SKIP-filters every workflow that names `main` and the mirror can PASS
    with the applicable checks unrun. If the SHA is on origin/main (the usual
    merge-base), use `main` so SHA and branch bases select the same workflows.
    """
    raw = args_base.rstrip("/")
    token = raw.split("/", 1)[-1]
    sha_part = raw.split("/")[-1]
    if not _SHA_REF.fullmatch(sha_part):
        return token
    try:
        sha = git(root, "rev-parse", args_base)
    except subprocess.CalledProcessError:
        return token
    for ref in ("refs/remotes/origin/main", "refs/heads/main",
                "refs/remotes/origin/master", "refs/heads/master"):
        probe = subprocess.run(
            ["git", "-C", str(root), "merge-base", "--is-ancestor", sha, ref],
            capture_output=True, text=True)
        if probe.returncode == 0:
            return ref.rsplit("/", 1)[-1]
    return token


def apply_event_context(ctx: "Ctx", kind: str, branch: str) -> None:
    """Match GitHub's event fields to the trigger actually being mirrored.

    The runner used to stamp every workflow as `pull_request` / `refs/pull/0/merge`,
    even Unite-Group's push-only `ci.yml`. Jobs whose `if:` reads
    `github.event_name == 'push'` (or `github.ref == 'refs/heads/...'`) then SKIP-
    filter locally while GitHub runs them — the review-board / board-verifier class.
    """
    if kind == "push":
        ctx.values["github.event_name"] = "push"
        ctx.values["github.ref"] = f"refs/heads/{branch}"
    else:
        ctx.values["github.event_name"] = "pull_request"
        ctx.values["github.ref"] = "refs/pull/0/merge"


def needs_names(job: dict) -> list[str]:
    n = (job or {}).get("needs")
    if n is None:
        return []
    if isinstance(n, str):
        return [n]
    return [str(x) for x in n]


def jobs_in_need_order(jobs: dict) -> list[tuple[str, dict]]:
    """Job id/body pairs so `needs.X.outputs` is populated before a dependent runs."""
    remaining = {jid: (job or {}) for jid, job in (jobs or {}).items()}
    done: list[tuple[str, dict]] = []
    while remaining:
        ready = [jid for jid, job in remaining.items()
                 if all(n not in remaining for n in needs_names(job))]
        if not ready:
            ready = list(remaining)
        jid = ready[0]
        done.append((jid, remaining.pop(jid)))
    return done


def job_need_result(rows: list[dict]) -> str:
    """GitHub `needs.<id>.result` for the rows this job just recorded.

    An exemption means GitHub ran the job and we assume it succeeded. SKIP-exempt
    / SKIP-test-gap are therefore `success`, never `skipped`. Dependents then
    run; if they need outputs the exempted job did not produce, that is a false
    block, never a false pass.
    """
    if any(r["status"] == "FAIL" for r in rows):
        return "failure"
    if any(r["status"] == "UNAVAILABLE-host" for r in rows):
        return "failure"
    if any(r["status"] in ("PASS", "SKIP-setup", "WARN-runtime",
                           "SKIP-exempt", "SKIP-test-gap") for r in rows):
        return "success"
    return "skipped"


def record_job_need(ctx: "Ctx", job_id: str, job: dict, rows: list[dict]) -> None:
    result = job_need_result(rows)
    outs: dict[str, str] = {}
    if result != "skipped":
        for key, expr in ((job or {}).get("outputs") or {}).items():
            try:
                outs[str(key)] = ctx.sub(str(expr))
            except Unrunnable:
                outs[str(key)] = ""
    ctx.job_needs[job_id] = {"result": result, "outputs": outs,
                             "host_blocked": getattr(ctx, "host_blocked", None)}


def host_bash() -> str:
    """The bash a `run:` step should exec.

    On Windows, CreateProcess / list-form Popen finds `C:\\Windows\\System32\\bash.exe`
    (the WSL launcher) before Git Bash. That launcher cannot run GitHub steps; the
    containment tests already refuse it by path. host_bash.py owns the search, shared with
    the gate (UNI-4022).
    """
    if os.name != "nt":
        return "bash"
    found = bash_finder.windows_bash()
    if found:
        return found
    raise Unrunnable(
        "no Git Bash on this Windows host; System32/bash.exe is the WSL launcher "
        "and cannot run workflow steps. Install Git for Windows so Git\\bin\\bash.exe exists")


def venv_scripts_dir(venv: Path) -> Path:
    """Where a venv puts executables on this OS (`bin` on POSIX, `Scripts` on Windows)."""
    return venv / ("Scripts" if os.name == "nt" else "bin")


def venv_bindir(root: Path) -> Path:
    return venv_scripts_dir(root / ".venv")


def gitleaks_arch_ok(path: str) -> bool:
    """True when `path` is a real executable for this OS/arch, not a leftover foreign build."""
    try:
        out = subprocess.run(["file", "-b", path], capture_output=True, text=True, timeout=5)
        desc = (out.stdout or "").lower()
    except (OSError, subprocess.TimeoutExpired):
        desc = ""
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64")
    if sys.platform == "darwin":
        want = "arm64" if arm else "x86_64"
        return "mach-o" in desc and want in desc.replace("x86-64", "x86_64")
    if sys.platform.startswith("linux"):
        want = "arm64" if arm else "x86-64"
        return "elf" in desc and want in desc
    if sys.platform == "win32":
        return path.lower().endswith(".exe") or "pe32" in desc
    return False


def usable_native_gitleaks() -> str | None:
    """A gitleaks binary on PATH that can actually run on this host, or None."""
    found = shutil.which("gitleaks")
    if not found or not os.path.isfile(found):
        return None
    if not gitleaks_arch_ok(found):
        return None
    probe = subprocess.run([found, "version"], capture_output=True, text=True, timeout=10)
    if probe.returncode != 0:
        return None
    return found


def _host_is_linux_x64() -> bool:
    return sys.platform.startswith("linux") and platform.machine().lower() in ("x86_64", "amd64")


def adapt_gitleaks_fetch(script: str) -> str:
    """Keep the scan; do not execute a linux_x64 gitleaks blob on macOS/Windows.

    Unite-Group's branch gitleaks step curls `gitleaks_*_linux_x64.tar.gz` and
    sha256sums it. GitHub's ubuntu runner can run that binary; this host cannot.
    If a native gitleaks is on PATH, drop the foreign fetch and use it. If not,
    raise — a skipped secret scan is not a pass.
    """
    if "gitleaks" not in script or "linux_x64" not in script:
        return script
    if _host_is_linux_x64():
        return script
    native = usable_native_gitleaks()
    if native is None:
        raise Unrunnable(
            "workflow fetches linux_x64 gitleaks, which cannot run on "
            f"{sys.platform}/{platform.machine()}. Install a native gitleaks on PATH "
            "(skills/spm/scripts/provision_gitleaks.py on macOS/Linux) so the scan "
            "still runs here; this is not an exemption")
    replacement = (
        f"cp {shlex.quote(native)} \"$RUNNER_TEMP/gitleaks\"\n"
        "chmod +x \"$RUNNER_TEMP/gitleaks\"\n"
    )
    # A function, not a string: re reads backslashes in a string replacement as escapes, and a
    # Windows path such as C:\Users\... raised "bad escape \U" here (19/11/2026, UNI-3467 mirror).
    rewritten, n = re.subn(
        r"(?:curl|wget)\b[\s\S]*?\btar\b[^\n]*\bgitleaks[^\n]*\n",
        lambda _m: replacement, script, count=1)
    if n != 1:
        raise Unrunnable(
            "workflow fetches linux_x64 gitleaks on a non-Linux-x64 host, and the "
            "download/extract lines could not be rewritten faithfully; install a "
            "native gitleaks or exempt the exact step with a reason")
    return rewritten


def tracked_dir_names(root: Path) -> frozenset[str] | None:
    """Directory names that appear as a path component of any git-tracked file.

    None means the index could not be read: callers must fail closed (scan
    rather than skip). An empty frozenset means a readable repo with no
    tracked directories yet.
    """
    try:
        raw = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, text=True, check=False)
    except OSError:
        return None
    if raw.returncode != 0:
        return None
    names: set[str] = set()
    for rel in raw.stdout.split("\0"):
        if not rel:
            continue
        names.update(Path(rel.replace("\\", "/")).parts[:-1])
    return frozenset(names)


def scan_exclude_dirs(root: Path | None) -> tuple[str, ...]:
    """`--exclude-dir` names for a first-party secret scan of `root`.

    Untracked/installed trees (node_modules, .venv, untracked vendor/, …) are
    skipped so a local worktree does not fail a scan GitHub would pass.
    Any directory name that git tracks — including committed `vendor/` — is
    *not* excluded. If the index cannot be read, only `.git` is excluded:
    missing a committed secret is worse than a node_modules false positive.
    """
    always = tuple(d for d in SCAN_EXCLUDE_DIRS if d in SCAN_ALWAYS_EXCLUDE)
    if root is None:
        return always
    tracked = tracked_dir_names(root)
    if tracked is None:
        return always
    return tuple(
        d for d in SCAN_EXCLUDE_DIRS
        if d in SCAN_ALWAYS_EXCLUDE or d not in tracked
    )


def with_first_party_grep_scope(script: str, root: Path | None = None) -> str:
    """Stop recursive grep seeing installed dependency trees GitHub's checkout lacks.

    Committed trees whose names collide with those installed dirs (vendor/,
    dist/, …) stay in scope: the wrapper only passes `--exclude-dir` for
    names that are not git-tracked at `root`.
    """
    if not re.search(r"\bgrep\b", script):
        return script
    if not re.search(r"(?:^|\s)-(?:[A-Za-z]*[rR][A-Za-z]*|-recursive|-dereference-recursive)\b", script):
        return script
    flags = " ".join(f"--exclude-dir={d}" for d in scan_exclude_dirs(root))
    return "grep() { command grep " + flags + ' "$@"; }\n' + script


_EXPR_TOKEN = re.compile(
    r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<op>==|!=|&&|\|\||[!(),])"
    r"|(?P<name>[A-Za-z_][\w-]*(?:\.[A-Za-z_][\w-]*)*))")
# A string is a number for comparison only when it is a legal JSON number (Actions docs, "Expressions").
_EXPR_NUM = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")


def _expr_tokens(expr: str) -> list[tuple[str, str]]:
    toks: list[tuple[str, str]] = []
    pos = 0
    while expr[pos:].strip():
        m = _EXPR_TOKEN.match(expr, pos)
        if not m:
            raise Unrunnable(f"expression too complex to mirror: {expr}")
        kind = m.lastgroup
        toks.append((kind, m.group(kind)))
        pos = m.end()
    return toks


def _expr_number(v) -> float:
    if v is None:
        return 0.0
    if isinstance(v, (bool, float)):
        return float(v)
    if v == "":
        return 0.0
    return float(v) if _EXPR_NUM.fullmatch(v) else float("nan")


def _expr_truthy(v) -> bool:
    return not (v is None or v is False or v == "" or v != v or v == 0)


def _expr_equal(a, b) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return a.casefold() == b.casefold()
    if type(a) is type(b) and not isinstance(a, float):
        return a == b  # None == None, bool == bool
    return _expr_number(a) == _expr_number(b)


def _expr_render(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return "NaN" if v != v else str(int(v)) if v == int(v) else repr(v)
    return v


def _expr_format(args: list) -> str:
    """GitHub format(): {n} placeholders, {{ and }} escapes; anything malformed is refused."""
    if len(args) < 2 or not isinstance(args[0], str):
        raise Unrunnable("format() needs a string and at least one value to substitute")
    out: list[str] = []
    for m in re.finditer(r"\{\{|\}\}|\{(\d+)\}|[{}]|[^{}]+", args[0]):
        t = m.group(0)
        if m.group(1) is not None:
            if int(m.group(1)) + 1 >= len(args):
                raise Unrunnable(f"format() placeholder {t} has no argument")
            out.append(_expr_render(args[int(m.group(1)) + 1]))
        elif t in ("{", "}"):
            raise Unrunnable(f"format() string is malformed: {args[0]!r}")
        else:
            out.append({"{{": "{", "}}": "}"}.get(t, t))
    return "".join(out)


def eval_expression(expr: str, lookup) -> str:
    """Evaluate a GitHub Actions expression made only of string/true/false/null literals,
    context names, `==`, `!=`, `!`, `&&`, `||`, parentheses and format(). `&&`/`||` return an
    operand, not a bool, and an operand that is never reached is never looked up. Anything
    else (other functions, numbers, `<`, indexing, a context `lookup` cannot resolve, bad
    syntax) raises Unrunnable: the mirror never guesses a value. `lookup` must return the
    context value with its real type (str, bool, float or None): GitHub's falsy and equality
    rules depend on it, so a value flattened to a string would be judged wrongly.
    """
    toks = _expr_tokens(expr)
    state = {"i": 0}

    def fail():
        raise Unrunnable(f"expression too complex to mirror: {expr}")

    def peek():
        return toks[state["i"]] if state["i"] < len(toks) else (None, None)

    def take(want=None):
        tok = peek()
        if tok[0] is None or (want is not None and tok[1] != want):
            fail()
        state["i"] += 1
        return tok

    def parse_or(live):
        v = parse_and(live)
        while peek()[1] == "||":
            take()
            if live and _expr_truthy(v):
                parse_and(False)
            else:
                v = parse_and(live)
        return v

    def parse_and(live):
        v = parse_eq(live)
        while peek()[1] == "&&":
            take()
            if live and not _expr_truthy(v):
                parse_eq(False)
            else:
                v = parse_eq(live)
        return v

    def parse_eq(live):
        v = parse_not(live)
        while peek()[1] in ("==", "!="):
            op = take()[1]
            r = parse_not(live)
            if live:
                v = _expr_equal(v, r) == (op == "==")
        return v

    def parse_not(live):
        if peek()[1] == "!":
            take()
            v = parse_not(live)
            return (not _expr_truthy(v)) if live else None
        return parse_atom(live)

    def parse_atom(live):
        kind, text = take()
        if kind == "str":
            return text[1:-1].replace("''", "'")
        if text == "(":
            v = parse_or(live)
            take(")")
            return v
        if kind != "name":
            fail()
        low = text.lower()
        if peek()[1] == "(":
            if low != "format":
                raise Unrunnable(f"function {text}() is not mirrored: {expr}")
            take()
            args = [parse_or(live)]
            while peek()[1] == ",":
                take()
                args.append(parse_or(live))
            take(")")
            return _expr_format(args) if live else None
        if low in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[low]
        if re.match(r"(?:secrets|vars)\.", low):
            raise Unrunnable(f"needs a repository secret/variable: {expr}")
        return lookup(text) if live else None

    v = parse_or(True)
    if state["i"] != len(toks):
        fail()
    return _expr_render(v)


class Ctx:
    """Resolves `${{ }}` expressions the way a pull_request run would see them."""

    def __init__(self, root: Path, base: str, head: str, branch: str, base_branch: str):
        self.values = {
            "github.event_name": "pull_request", "github.sha": head, "github.head_ref": branch,
            "github.base_ref": base_branch, "github.ref": f"refs/pull/0/merge",
            "github.workspace": str(root), "github.event.pull_request.base.sha": base,
            "github.event.pull_request.head.sha": head,
            "github.event.pull_request.head.ref": branch,
            "github.event.pull_request.base.ref": base_branch, "runner.os": {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, "Linux"),
            "runner.environment": "self-hosted",  # local execution; github-hosted steps skip
            # runner.temp is fresh per run, as each GitHub job's is
            "runner.temp": scratch_dir("ci-mirror-runner-temp-"),
            "github.repository_owner": "CleanExpo",
        }
        slug = repo_slug(root).replace("__", "/")
        self.values.update({"github.repository": slug, "github.actor": "local-mirror",
                            "github.event.pull_request.head.repo.full_name": slug,
                            "github.event.pull_request.base.repo.full_name": slug})
        self.values.update(repo_variables(root))
        self.env: dict[str, str] = {}
        self.matrix: dict[str, object] = {}
        self.outputs: dict[str, dict[str, str]] = {}
        # needs.<job>.result / needs.<job>.outputs.* from jobs already mirrored.
        self.job_needs: dict[str, dict] = {}
        self.job_failed = False
        # What this host could not run in the current job (host_tool_fault), if anything.
        # Kept per job in job_needs, so a job that needs this one is not attempted either.
        self.host_blocked: str | None = None
        # Process groups this job's steps started; reaped when the job ends.
        self.step_groups: list[StepGroup] = []
        # Service host ports moved because this machine already listens on them: {wanted: used}.
        self.port_map: dict[int, int] = {}
        # Where upload-artifact puts files for this run's later download-artifact steps.
        self.artifact_store = Path(scratch_dir("ci-mirror-artifacts-"))
        # The fresh Python venv the current job runs in (check_runtime), if it pins Python.
        self.python_venv: Path | None = None

    def lookup(self, name: str) -> str:
        if name in self.values:
            return self.values[name]
        if name.startswith("env."):
            return self.env.get(name[4:], "")
        if name.startswith("matrix."):
            return str(self.matrix.get(name[7:], ""))
        m = re.fullmatch(r"steps\.([\w-]+)\.outputs\.([\w-]+)", name)
        if m:
            return self.outputs.get(m.group(1), {}).get(m.group(2), "")
        need = re.fullmatch(r"needs\.([\w-]+)\.result", name)
        if need:
            info = self.job_needs.get(need.group(1))
            if info is None:
                raise Unrunnable(f"needs.{need.group(1)}.result has no recorded job")
            return str(info["result"])
        need_out = re.fullmatch(r"needs\.([\w-]+)\.outputs\.([\w-]+)", name)
        if need_out:
            info = self.job_needs.get(need_out.group(1))
            if info is None:
                raise Unrunnable(f"needs.{need_out.group(1)}.outputs has no recorded job")
            return str(info.get("outputs", {}).get(need_out.group(2), ""))
        if name.startswith("vars."):
            if name in self.values or "vars.__listed__" in self.values:
                return self.values.get(name, "")
            raise Unrunnable(f"cannot resolve ${{{{ {name} }}}} locally")
        raise Unrunnable(f"cannot resolve ${{{{ {name} }}}} locally")

    def typed_lookup(self, name: str):
        """`lookup` with the value's real type, for the expression evaluator. Only matrix
        values can be non-strings; every other context here is text."""
        if name.startswith("matrix.") and name[7:] in self.matrix:
            v = self.matrix[name[7:]]
            if v is None or isinstance(v, (bool, str)):
                return v
            if isinstance(v, (int, float)):
                return float(v)
            raise Unrunnable(f"matrix value {name} is not a scalar: cannot evaluate it in an expression")
        return self.lookup(name)

    def sub(self, text: str) -> str:
        def one(m: re.Match) -> str:
            expr = m.group(1)
            fallback = re.fullmatch(r"([\w.-]+)\s*\|\|\s*'([^']*)'", expr)
            if fallback:
                name, literal = fallback.groups()
                if name.startswith("secrets."):
                    return literal
                try:
                    return self.lookup(name) or literal
                except Unrunnable:
                    return literal
            # `a || b` between two context names: GitHub takes a when it is non-empty. The
            # right side is only looked up when needed, so an unresolvable b still refuses
            # (review of 1039c340: receipt-verify.yml was exempted although both SHAs were here).
            either = re.fullmatch(r"([\w.-]+)\s*\|\|\s*([\w.-]+)", expr)
            if either and not re.search(r"\b(secrets|vars)\.", expr):
                return self.lookup(either.group(1)) or self.lookup(either.group(2))
            if expr.startswith("vars.") and (expr in self.values or "vars.__listed__" in self.values):
                return self.values.get(expr, "")
            if re.search(r"\b(secrets|vars)\.", expr):
                raise Unrunnable(f"needs a repository secret/variable: {expr}")
            if not re.fullmatch(r"[\w.-]+", expr):
                return eval_expression(expr, self.typed_lookup)
            return self.lookup(expr)
        return remap_ports(EXPR.sub(one, str(text)), self.port_map)

    def condition(self, cond) -> bool:
        """True when GitHub would run it. Unknown conditions run (a false red beats a false green)."""
        if cond is None:
            return not self.job_failed
        c = str(cond).strip()
        c = EXPR.sub(lambda m: m.group(1), c)
        # GitHub ANDs an implicit success() onto any condition with no status function.
        if not re.search(r"\b(always|success|failure|cancelled)\(\)", c) and self.job_failed:
            return False
        c = re.sub(r"\bfailure\(\)", str(self.job_failed), c)
        c = re.sub(r"\bcancelled\(\)", "False", c)
        c = re.sub(r"\bsuccess\(\)", str(not self.job_failed), c)
        def resolve(m: re.Match) -> str:
            try:
                return repr(self.lookup(m.group(0)))
            except Unrunnable:
                return m.group(0)
        c = re.sub(r"\b(?:github|steps|env|matrix|runner|needs|vars)(?:\.[\w-]+)+", resolve, c)
        c = c.replace("&&", " and ").replace("||", " or ").replace("!=", " __NE__ ")
        c = re.sub(r"!(?!=)", " not ", c).replace("__NE__", "!=")
        c = re.sub(r"\balways\(\)", "True", c)
        try:
            return bool(eval(c, {"__builtins__": {}}, {"true": True, "false": False}))
        except Exception:
            return True


def is_setup(step: dict) -> bool:
    uses = str(step.get("uses", ""))
    if uses:
        return uses.split("@")[0] in SETUP_USES
    lines = [ln.strip() for ln in str(step.get("run", "")).splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("#")]
    return bool(lines) and all(SETUP_LINE.match(ln) for ln in lines)


# A skipped setup line must match this whole, so nothing can ride along on it: a setup
# command ending at a word break, then words of plain characters or simply quoted ones
# (version pins such as 'PyYAML==6.0.2'). No operator, redirection, `$`, backtick,
# backslash, glob, brace or `#`, quoted or not. An allowlist, because each tokeniser
# tried (regex, then shlex) disagreed with bash somewhere (reviews of 9b530f3d, 728c302e).
_PLAIN_WORD = r"""(?:[\w./@=:,+%~^-]|\[[\w,-]+\]|'[\w./@=:,+%~^<>!*\[\] -]*'|"[\w./@=:,+%~^<>!*\[\] -]*")+"""
PLAIN_SETUP_LINE = re.compile(
    r"(?:(?:npm (?:ci|install)|pnpm (?:install|i)|yarn(?: install)?|corepack enable|"
    r"(?:python3? -m )?pip3? install|uv (?:sync|pip install)|"
    rf"(?:npx|pnpm exec) playwright install(?:-deps)?|echo)(?:[ \t]+{_PLAIN_WORD})*"
    rf"|cd[ \t]+{_PLAIN_WORD}|set -[abefhkmnptuvx]+)"  # one cd target; real set options only
    r"(?:[ \t]+#.*)?[ \t]*",  # a comment, which bash starts only at the start of a word
    re.ASCII)


def plain_setup(step: dict, ctx: "Ctx | None" = None) -> bool:
    """True when every line is a whole setup command and nothing else, so skipping the
    step drops nothing. SETUP_LINE checks only how a line starts: `install-deps && exit 1`
    passed as setup, and a job whose step fails on GitHub came out PASS (review of
    9b530f3d). Read after `${{ }}` substitution, as bash sees it."""
    run = str(step.get("run", ""))
    if ctx is not None:
        try:
            run = ctx.sub(run)
        except Unrunnable:
            pass  # the raw `${{` then fails the allowlist
    lines = logical_lines(run)
    if lines is None:
        return False
    for ln in lines:
        if ln and not ln.startswith("#") and not PLAIN_SETUP_LINE.fullmatch(ln):
            return False
    return is_setup(step)


# The one fetch a workflow makes of the PR head commit, as a closed list of exact strings
# (founder ruling 23/11/2026). The line is compared byte for byte and nothing is parsed, so
# text that bash or git would reject can never match. The ruled line is
#   git fetch --no-tags --depth=1 origin "$HEAD_SHA"
# (RestoreAssist migration-merge-gate.yml); the rest are the plain forms of it tested in
# test_ci_mirror_pr_head_fetch.py. Any other spelling runs as before.
_FETCH_HEAD_PREFIXES = ("git fetch ", "git fetch --no-tags ", "git fetch --depth=1 ",
                        "git fetch --no-tags --depth=1 ", "git fetch -q --depth 1 ")
_FETCH_HEAD_VAR_WORDS = ('"$HEAD_SHA"', "$HEAD_SHA", '"${HEAD_SHA}"', "${HEAD_SHA}")


def _fetch_head_lines(head: str) -> frozenset[str]:
    words = (*_FETCH_HEAD_VAR_WORDS, head, f"'{head}'", f'"{head}"')
    return frozenset(f"{p}origin {w}" for p in _FETCH_HEAD_PREFIXES for w in words)


# Environment names that change what git or bash does with the same text. The skip reads the
# EFFECTIVE env a real run would get (workflow, job, GITHUB_ENV and step), not the step alone
# (review of 41ab9c8a: job-level GIT_DIR failed the real fetch while the mirror said SKIP-setup).
# Named limit: a `git` placed earlier on PATH by another step is not detected.
_GIT_BASH_ENV = re.compile(r"(?:GIT_.*|BASH_ENV|ENV|SHELLOPTS|BASHOPTS|PS4|XDG_CONFIG_HOME"
                           r"|LD_.*|DYLD_.*)", re.IGNORECASE)


def fetches_present_head(step: dict, job: dict, wf: dict, root: Path, ctx: "Ctx",
                         job_env: dict | None = None) -> bool:
    """True when the step's ENTIRE command is one exact allow-listed `git fetch origin <PR head>` line and
    that commit is already in this repository. The release gate mirrors CI before the push,
    so origin cannot have the head yet and the fetch fails ("not our ref") on every release
    (RestoreAssist migration-merge-gate.yml, 22/11/2026). With the commit here, skipping
    drops nothing, the same reasoning as actions/checkout. Any other command, sha, ref or
    remote, or a head not present, is not matched and runs as before."""
    head = str(ctx.values.get("github.event.pull_request.head.sha", ""))
    if not re.fullmatch(r"[0-9a-f]{40}", head) or step.get("uses"):
        return False
    if step_shell(step, job, wf) not in (None, "bash") or step_dirs(step, job, wf, root, ctx) != [root]:
        return False
    env = step.get("env") or {}
    if any(_GIT_BASH_ENV.fullmatch(str(k)) for k in (*env, *(job_env or {}))):
        return False
    try:
        run = ctx.sub(str(step.get("run", "")))
        env = {k: ctx.sub(str(v)) for k, v in env.items()}
    except Unrunnable:
        return False
    lines = logical_lines(run)
    lines = [ln for ln in lines or [] if ln and not ln.startswith("#")]
    if len(lines) != 1 or lines[0] not in _fetch_head_lines(head):
        return False
    if "$" in lines[0] and env.get("HEAD_SHA") != head:
        return False
    return subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{head}^{{commit}}"],
                          capture_output=True).returncode == 0


def logical_lines(run: str) -> list[str] | None:
    """The lines bash reads, stripped, with a trailing-backslash continuation joined. None
    when the text holds a line break bash would not also see, or a continuation that a
    comment could swallow (bash ends a comment at the newline, a join would not)."""
    if re.search(r"[^\x20-\x7e\n\t]", run):
        return None
    out: list[str] = []
    pending = ""
    for raw in run.split("\n"):
        ln = raw.strip(" \t")
        if pending:
            ln = pending + " " + ln
            pending = ""
        if ln.endswith("\\"):
            if "#" in ln or "\\" in ln[:-1]:
                return None  # a comment may hide the join, or the backslash is not a lone one
            pending = ln[:-1].rstrip(" \t")
            continue
        out.append(ln)
    if pending:
        out.append(pending)
    return out


def repo_slug(root: Path) -> str:
    try:
        url = git(root, "remote", "get-url", "origin")
    except subprocess.CalledProcessError:
        return ""
    m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?$", url)
    return f"{m.group(1)}__{m.group(2)}" if m else ""


# An origin that is reached over the network, so a job's empty HOME holds no sign-in for it.
NETWORK_ORIGIN = re.compile(r"(?:https?|ssh|git)://|[\w.-]+@[\w.-]+:", re.IGNORECASE)
ORIGIN_REDIRECT = ".ci-mirror-origin.gitconfig"
# Whether GitHub's checkout leaves a working sign-in in the workspace root is read from the
# workflow's own text against what is listed here, never from what this mirror's expression
# evaluator makes of it. Anything not listed means no sign-in: a false red beats a false green.
# Every actions/checkout release whose `persist-credentials` defaults to true (from v2.0.0;
# v1 kept no sign-in), by tag and by the commit it names, read from
# `git ls-remote --tags https://github.com/actions/checkout` on 03/12/2026, an annotated tag by
# its `^{}` commit. Betas are left out. A commit pin of v1, a tag that does not exist and any
# release after this list all get no sign-in; add a new release here from that same listing.
CHECKOUT_RELEASES = {
    "v2": "0717577d45739eb3c851188b29f50ed6c0b2194e",
    "v2.0.0": "722adc63f1aa60a57ec37892e133b1d319cae598",
    "v2.1.0": "01aecccf739ca6ff86c0539fbc67a7a5007bbc81",
    "v2.1.1": "86f86b36ef15e6570752e7175f451a512eac206b",
    "v2.2.0": "aabbfeb2ce60b5bd82389903509092c4648a9713",
    "v2.3.0": "b4483adec309c0d01a5435c5e24eb40de5773ad9",
    "v2.3.1": "28c7f3d2b5162b5ddd3dfd9a45aa55eaf396478b",
    "v2.3.2": "2036a08e25fa78bbd946711a407b529a0a1204bf",
    "v2.3.3": "a81bbbf8298c0fa03ea29cdc473d45769f953675",
    "v2.3.4": "5a4ac9002d0be2fb38bd78e4b4dbde5606d7042f",
    "v2.3.5": "1e204e9a9253d643386038d443f96446fa156a97",
    "v2.4.0": "ec3a7ce113134d7a93b817d10a8272cb61118579",
    "v2.4.1": "f25a3a9f25bd5f4c5d77189cab02ff357b5aedeb",
    "v2.4.2": "7884fcad6b5d53d10323aee724dc68d8b9096a2e",
    "v2.5.0": "e2f20e631ae6d7dd3b768f56a5d2af784dd54791",
    "v2.6.0": "dc323e67f16fb5f7663d20ff7941f27f5809e9b6",
    "v2.7.0": "ee0669bd1cc54295c223e0bb666b733df41de1c5",
    "v2.8.0": "0717577d45739eb3c851188b29f50ed6c0b2194e",
    "v3": "a37ce9120846195fa4ece8f58b268e6043cb2f26",
    "v3.0.0": "a12a3943b4bdde767164f792f33f40b04645d846",
    "v3.0.1": "dcd71f646680f2efd8db4afa5ad64fdcba30e748",
    "v3.0.2": "2541b1294d2704b0964813337f33b291d3f8596b",
    "v3.1.0": "93ea575cb5d8a053eaa0ac8fa3b40d7e05a33cc8",
    "v3.2.0": "755da8c3cf115ac066823e79a1e1788f8940201b",
    "v3.3.0": "ac593985615ec2ede58e132d2e21d2b1cbd6127c",
    "v3.4.0": "24cb9080177205b6e8c946b17badbe402adc938f",
    "v3.5.0": "8f4b7f84864484a7bf31766abe9204da3cbe65b3",
    "v3.5.1": "83b7061638ee4956cf7545a6f7efe594e5ad0247",
    "v3.5.2": "8e5e7e5ab8b370d6c329ec480221332ada57f0ab",
    "v3.5.3": "c85c95e3d7251135ab7dc9ce3241c5835cc595a9",
    "v3.6.0": "f43a0e5ff2bd294095638e18286ca9a3d1956744",
    "v3.7.0": "a37ce9120846195fa4ece8f58b268e6043cb2f26",
    "v4": "11d5960a326750d5838078e36cf38b85af677262",
    "v4.0.0": "1e31de5234b9f8995739874a8ce0492dc87873e2",
    "v4.1.0": "8ade135a41bc03ea155e62e844d188df1ea18608",
    "v4.1.1": "b4ffde65f46336ab88eb53be808477a3936bae11",
    "v4.1.2": "9bb56186c3b09b4f86b1c65136769dd318469633",
    "v4.1.3": "1d96c772d19495a3b5c517cd2bc0cb401ea0529f",
    "v4.1.4": "0ad4b8fadaa221de15dcec353f45205ec38ea70b",
    "v4.1.5": "44c2b7a8a4ea60a981eaca3cf939b5f4305c123b",
    "v4.1.6": "a5ac7e51b41094c92402da3b24376905380afc29",
    "v4.1.7": "692973e3d937129bcbf40652eb9f2f61becf3332",
    "v4.2.0": "d632683dd7b4114ad314bca15554477dd762a938",
    "v4.2.1": "eef61447b9ff4aafe5dcd4e0bbf5d482be7e7871",
    "v4.2.2": "11bd71901bbe5b1630ceea73d27597364c9af683",
    "v4.3.0": "08eba0b27e820071cde6df949e0beb9ba4906955",
    "v4.3.1": "34e114876b0b11c390a56381ad16ebd13914f8d5",
    "v4.4.0": "11d5960a326750d5838078e36cf38b85af677262",
    "v5": "fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09",
    "v5.0.0": "08c6903cd8c0fde910a37f88322edcfb5dd907a8",
    "v5.0.1": "93cb6efe18208431cddfb8368fd83d5badbf9bfd",
    "v5.1.0": "fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09",
    "v6": "d23441a48e516b6c34aea4fa41551a30e30af803",
    "v6.0.0": "1af3b93b6815bc44a9784bd300feb67ff0d1eeb3",
    "v6.0.1": "8e8c483db84b4bee98b60c0593521ed34d9990e8",
    "v6.0.2": "de0fac2e4500dabe0009e67214ff5f5447ce83dd",
    "v6.0.3": "df4cb1c069e1874edd31b4311f1884172cec0e10",
    "v6.1.0": "d23441a48e516b6c34aea4fa41551a30e30af803",
    "v7": "3d3c42e5aac5ba805825da76410c181273ba90b1",
    "v7.0.0": "9c091bb21b7c1c1d1991bb908d89e4e9dddfe3e0",
    "v7.0.1": "3d3c42e5aac5ba805825da76410c181273ba90b1",
}
CHECKOUT_REFS = frozenset(CHECKOUT_RELEASES) | frozenset(CHECKOUT_RELEASES.values())
CHECKOUT_STEP_KEYS = frozenset({"name", "id", "uses", "with"})
OWN_TOKEN = ("${{ github.token }}", "${{ secrets.GITHUB_TOKEN }}")
COMMIT_UNDER_TEST = frozenset({"github.sha", "github.ref", "github.head_ref",
                               "github.event.pull_request.head.sha",
                               "github.event.pull_request.head.ref"})
CHECKOUT_FLAGS = ("clean", "fetch-tags", "show-progress", "set-safe-directory",
                  "sparse-checkout-cone-mode")
# Branches, remote-tracking refs, tags and every other ref are shared by every session on this
# machine, and the stand-in lets a step's fetch complete and write them. So a step may write
# only what is already there, or create a name that nobody had when it began. One rule for
# every namespace and for symbolic refs too. Git runs the hook with the ref locked, so a
# concurrent writer cannot slip between the test and the write.
REFS_AT_STEP_START = "refs-at-step-start"
SHARED_REF_GUARD = """#!/bin/sh
[ "$1" = prepared ] || exit 0
list="${0%/*}/refs-at-step-start"
while read -r old new ref; do
  case $ref in
    refs/bisect/*|refs/worktree/*|refs/rewritten/*) continue ;;  # this checkout's own names
    refs/*|main-worktree/*|worktrees/*) ;;  # shared, or another checkout's
    *) continue ;;  # HEAD and the other names of this checkout alone
  esac
  if now=$(git symbolic-ref -q "$ref"); then now="ref:$now"
  # the exact name only: `rev-parse` would read a missing refs/x as the branch refs/heads/refs/x
  else now=$(git show-ref --verify --hash "$ref" 2>/dev/null) || now=
  fi
  if [ -n "$now" ]; then
    [ "$now" = "$new" ] && continue  # writes what is already there
  else
    case $new in *[!0]*) ;; *) continue ;; esac  # removes what is already gone
    grep -qixF -- "$ref" "$list"  # any case: a Mac reads `casey` and `Casey` as one file
    [ $? = 1 ] && continue  # a name nobody had when this step began; no list means refuse
  fi
  echo "ci-mirror: refused to change, delete or bring back $ref, which every session on" \\
       "this machine shares; if another session moved it, run the gate again" >&2
  exit 1
done
exit 0
"""
# The first Git that runs that hook for symbolic refs too.
SYMBOLIC_GUARD_GIT = (2, 46)


def checkout_input_keeps_sign_in(name: str, value, own: str) -> bool:
    """True when this input, written like this, leaves the sign-in as checkout's default does."""
    text = "" if value is None else str(value).strip()
    text = EXPR.sub(lambda found: "${{ %s }}" % found.group(1), text)
    if name == "persist-credentials":
        # checkout wants the text TRUE. An unquoted value is refused, because the workflow
        # loader reads `yes` and `on` as true too and checkout does not.
        return isinstance(value, str) and text.upper() == "TRUE"
    terms = re.fullmatch(r"\$\{\{(.*)\}\}", text)
    allowed = {
        "token": text in OWN_TOKEN,
        "repository": text.lower() in ("", "${{ github.repository }}", own),
        "ref": not text or bool(terms) and all(
            term.strip() in COMMIT_UNDER_TEST for term in terms.group(1).split("||")),
        "fetch-depth": bool(re.fullmatch(r"\d+", text)),
        "submodules": text.lower() == "false",
        "lfs": text.lower() == "false",
        "sparse-checkout": True,
        **dict.fromkeys(CHECKOUT_FLAGS, text.lower() in ("true", "false")),
    }
    return allowed.get(name, False)


def job_token_reads_code(job: dict, wf: dict) -> bool:
    """A `permissions` block replaces the default, which can read the repository's code."""
    holder = job if "permissions" in job else wf
    if "permissions" not in holder:
        return True
    given = holder["permissions"]
    if isinstance(given, dict):
        return given.get("contents") in ("read", "write")
    return given in ("read-all", "write-all")


def is_checkout(uses: str) -> bool:
    """Whether GitHub runs actions/checkout for this `uses`. GitHub finds an action whatever
    the case of its owner and name, so any spelling counts: a checkout it cannot vouch for
    still replaces what the root held."""
    return uses.split("@")[0].strip().lower() == "actions/checkout"


def checkout_release_keeps_sign_in(uses: str) -> bool:
    """The one place that decides whether the checkout release a `uses` names leaves a
    sign-in: only `actions/checkout@<ref>`, written exactly so, with ref a tag or commit in
    CHECKOUT_RELEASES. Every other pin (v1's commits, an unknown tag, another spelling) is no."""
    action, at, ref = uses.partition("@")
    return action == "actions/checkout" and at == "@" and ref in CHECKOUT_REFS


CHECKOUT_ROOT, CHECKOUT_SUBFOLDER, CHECKOUT_ELSEWHERE = "root", "subfolder", "elsewhere"


def checkout_folder(with_: dict, root: Path) -> str:
    """The one place that decides which folder a checkout writes: the workspace root, a folder
    under it, or elsewhere (outside it, or not known). Only an absent `path`, or text that
    names the workspace, is the root. The workflow loader reads an unquoted `false`, `no`, `0`
    or a date as a bool, number or date; GitHub gives checkout that value as non-empty text
    with no `/`, a folder of that name under the workspace, so such a value is a subfolder and
    never the root (its exact spelling is not needed and is not guessed). Null, a list, a
    mapping, binary or an expression is elsewhere: not known, so never trusted as the root."""
    if "path" not in with_:
        return CHECKOUT_ROOT
    path = with_["path"]
    if isinstance(path, (bool, int, float, datetime.date)):
        return CHECKOUT_SUBFOLDER
    if not isinstance(path, str) or "${{" in path:
        return CHECKOUT_ELSEWHERE
    workspace = os.path.normpath(str(root))
    target = os.path.normpath(os.path.join(workspace, path.strip()))
    if target == workspace:
        return CHECKOUT_ROOT
    if target.startswith(workspace + os.sep):
        return CHECKOUT_SUBFOLDER
    return CHECKOUT_ELSEWHERE


def root_sign_in_after(step: dict, job: dict, wf: dict, root: Path, ctx: "Ctx") -> bool | None:
    """What this step leaves in the workspace root on GitHub. None: it is not a checkout of
    the root, so the root keeps what it had. True: this repository with a sign-in for origin.
    False: anything else, so an earlier sign-in is gone."""
    uses = str(step.get("uses", ""))
    if not is_checkout(uses):
        return None
    # Only a mapping holds inputs; `with:` left empty, `false`, `0` or a list is not one.
    with_ = step.get("with", {})
    if not isinstance(with_, dict):
        return False
    folder = checkout_folder(with_, root)
    if folder == CHECKOUT_SUBFOLDER:
        return None
    own = str(ctx.values["github.repository"]).lower()
    return (folder == CHECKOUT_ROOT
            and checkout_release_keeps_sign_in(uses)
            and set(step) <= CHECKOUT_STEP_KEYS
            and job_token_reads_code(job, wf)
            and all(checkout_input_keeps_sign_in(name, value, own)
                    for name, value in with_.items() if name != "path"))


def common_git_dir(root: Path) -> Path:
    """The git folder every worktree of this repository shares (objects and shared refs)."""
    common = Path(git(root, "rev-parse", "--git-common-dir"))
    return (common if common.is_absolute() else Path(root) / common).resolve()


def sync_stand_in(root: Path, stand_in: Path) -> None:
    """Make the stand-in's branches and tags exactly this repository's remote-tracking refs and
    tags, and give SHARED_REF_GUARD the names that exist now. Run before every step, so a step
    reads current values. One listing feeds both, so nothing the stand-in offers is missing
    from the guard's list."""
    listing = "--format=%(objectname) %(refname) %(symref)"
    present, wanted = set(), {}
    for line in git(root, "for-each-ref", listing).splitlines():
        sha, ref, *symbolic = line.split()
        present.add(ref)
        # a symbolic ref (origin/HEAD) only points at another ref in this list
        if not symbolic and ref.startswith(("refs/remotes/origin/", "refs/tags/")):
            wanted[re.sub(r"^refs/remotes/origin/", "refs/heads/", ref)] = sha
    # Git leaves a dangling symbolic ref out of that listing, but its file is there.
    refs = common_git_dir(root) / "refs"
    present.update(path.relative_to(refs.parent).as_posix() for path in refs.rglob("*")
                   if path.is_file() and path.suffix != ".lock")
    have = {}
    for line in git(stand_in, "for-each-ref", listing).splitlines():
        sha, ref = line.split()[:2]
        have[ref] = sha
    # Deletions first and on their own: a branch `a` may have been replaced by `a/b`.
    for commands in ([f"delete {ref}\n" for ref in have if ref not in wanted],
                     [f"update {ref} {sha}\n" for ref, sha in wanted.items()
                      if have.get(ref) != sha]):
        if commands:
            # Bytes, not text mode: on Windows text mode turned each line end into CR LF and
            # git refused the first line (expected SP but got: ?).
            stdin_bytes.run(["git", "-C", str(stand_in), "update-ref", "--stdin"],
                            "".join(commands), check=True, capture_output=True)
    # For SHARED_REF_GUARD: a listed ref that is missing later was deleted after this point.
    hooks = stand_in.parents[1] / "checkout-hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / REFS_AT_STEP_START).write_bytes("".join(f"{ref}\n" for ref in sorted(present)).encode())


def build_stand_in(root: Path, ctx: "Ctx", slug: str) -> Path:
    """A bare repository that answers as origin: this repository's objects (borrowed), its
    remote-tracking refs as origin's branches, its tags, and every push refused."""
    stand_in = Path(scratch_dir("ci-mirror-origin-")) / f"{slug}.git"
    subprocess.run(["git", "init", "-q", "--bare", str(stand_in)], check=True, capture_output=True)
    (stand_in / "objects" / "info").mkdir(parents=True, exist_ok=True)
    (stand_in / "objects" / "info" / "alternates").write_bytes(
        os.fsencode((common_git_dir(root) / "objects").as_posix()) + b"\n")
    sync_stand_in(root, stand_in)
    head = subprocess.run(["git", "-C", str(root), "symbolic-ref", "-q",
                           "refs/remotes/origin/HEAD"], capture_output=True, text=True).stdout.strip()
    default = head.replace("refs/remotes/origin/", "", 1) or ctx.values["github.base_ref"]
    git(stand_in, "symbolic-ref", "HEAD", f"refs/heads/{default}")
    hook = stand_in / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_bytes(b"#!/bin/sh\necho 'ci-mirror: the local stand-in for origin refuses "
                     b"every push' >&2\nexit 1\n")
    hook.chmod(0o755)
    git(stand_in, "config", "core.hooksPath", hook.parent.as_posix())
    return stand_in


def refresh_origin_stand_in(root: Path, ctx: "Ctx") -> None:
    if getattr(ctx, "origin_stand_in", None):
        try:
            sync_stand_in(root, ctx.origin_stand_in)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            raise Unrunnable(f"could not refresh the local stand-in for origin: {exc}") from exc


def redirect_checkout(root: Path, stand_in: Path, url: str) -> tuple[str, str]:
    """Write the settings that send this checkout's `url` to the stand-in and guard the shared
    refs. Returns the one git setting that applies them to this git directory only."""
    folder = stand_in.parents[1]  # the scratch folder the stand-in was built in
    guard = folder / "checkout-hooks" / "reference-transaction"
    guard.parent.mkdir(exist_ok=True)
    guard.write_bytes(SHARED_REF_GUARD.encode())
    guard.chmod(0o755)
    redirect = folder / ORIGIN_REDIRECT
    for key, value in ((f"url.{stand_in.as_posix()}.insteadOf", url),
                       # No push, not even a dry run: a push by URL goes to a folder that is
                       # not there, and one through `origin` runs a command that refuses.
                       (f"url.{folder.as_posix()}/ci-mirror-refuses-every-push.pushInsteadOf",
                        url),
                       ("remote.origin.receivepack",
                        "echo 'ci-mirror: every push is refused' >&2; false"),
                       # A fetch must not add or move refs/remotes/origin/HEAD.
                       ("remote.origin.followRemoteHEAD", "never"),
                       ("core.hooksPath", guard.parent.as_posix()),
                       # Housekeeping a fetch starts prunes loose refs, which the guard refuses.
                       ("maintenance.auto", "false"), ("gc.auto", "0")):
        git(root, "config", "--file", str(redirect), key, value)
    git_dir = git(root, "rev-parse", "--absolute-git-dir")
    pattern = re.sub(r"([\\*?\[])", r"\\\1", git_dir)  # a glob to git; match it literally
    return f"includeIf.gitdir:{pattern}.path", redirect.as_posix()


def answer_origin_reads(root: Path, ctx: "Ctx") -> str:
    """Do for this job what actions/checkout's persisted sign-in does on GitHub, without a
    credential: reads of origin from this checkout are answered by build_stand_in().

    On a runner, checkout leaves a token in the checkout, so a later `git fetch origin` works.
    Here each job has an empty HOME, so against a private repository those steps failed with
    `could not read Username` (UNI-3697). The host's sign-in is never given to a step: steps
    run the pull request's own code. Returns the note for the checkout step's row."""
    if not getattr(ctx, "origin_include", None):
        try:
            found = subprocess.run(
                ["git", "-C", str(root), "config", "--get", "remote.origin.url"],
                capture_output=True, text=True)
            url = found.stdout.strip()
            # No origin, a local path, or a URL that carries its own user: left as it is.
            if not NETWORK_ORIGIN.match(url) or re.match(r"https?://[^/]*@", url, re.IGNORECASE):
                return ""
            found = re.search(r"(\d+)\.(\d+)", git(root, "version"))
            if not found or tuple(map(int, found.groups())) < SYMBOLIC_GUARD_GIT:
                return ("origin is left unanswered: this Git is older than "
                        f"{'.'.join(map(str, SYMBOLIC_GUARD_GIT))}, which cannot guard this "
                        "repository's symbolic refs")
            slug = str(ctx.values["github.repository"]) or "local/origin"
            ctx.origin_stand_in = build_stand_in(root, ctx, slug)
            ctx.origin_include = redirect_checkout(root, ctx.origin_stand_in, url)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            raise Unrunnable("could not set up the local stand-in for origin that replaces "
                             f"checkout's sign-in: {exc}") from exc
    return ("origin reads in this job are answered from this repository's refs "
            "(no sign-in is given to a step); pushes are refused")


def follow_checkout(step: dict, job: dict, wf: dict, root: Path, ctx: "Ctx") -> str:
    """Record what a checkout step leaves in the workspace root, replacing what was there."""
    signed_in = root_sign_in_after(step, job, wf, root, ctx)
    if signed_in is None:
        return ""
    ctx.origin_signed_in = signed_in
    return answer_origin_reads(root, ctx) if signed_in else ""


JOB_HOME_PREFIX = "ci-mirror-home-"  # base_env's scratch HOME for each job


def place_checkout_sign_in(ctx: "Ctx") -> None:
    """The one place that decides where a checkout's sign-in lives for the job's steps: the
    job HOME's .gitconfig, which git reads by default, holding the includeIf that
    redirect_checkout() returned (scoped to this checkout's git directory). Written while
    the root is signed in, removed when a later checkout took the sign-in away. Run before
    every step, so the file says what the root holds now.

    Not the process environment (UNI-3742, 03/12/2026): a runner sets no GIT_CONFIG_*
    variable, and a step that refuses to run under one (Unite-Group's evidence collector)
    failed only here. Not the checkout's own .git/config either, where actions/checkout
    puts it on GitHub: the mirror runs in the real worktree, whose local config is the
    repository's shared .git/config, and nothing here may write that. The cost, named: a
    step that moves HOME or sets GIT_CONFIG_GLOBAL loses the redirect, so its origin read
    fails here though it passes on GitHub. A false red, never a false green."""
    include = getattr(ctx, "origin_include", None)
    if not include:
        return  # nothing was ever written, so nothing to add or take away
    home = getattr(ctx, "job_home", None)
    if not (home and os.path.basename(os.path.normpath(home)).startswith(JOB_HOME_PREFIX)
            and os.path.isdir(home) and not os.path.islink(home)):
        raise Unrunnable(f"no job HOME of the mirror's own to hold the checkout's sign-in "
                         f"(found {home!r}); the host's HOME is never written")
    config = os.path.join(home, ".gitconfig")
    # Steps run the pull request's code in this HOME, so one may have made .gitconfig a link
    # to a real file (review of 9705d302, P1). Never write through it: read the current file
    # without following a link, edit a private copy, and rename that over the name. A rename
    # replaces whatever is at the name and never writes where a link points.
    try:
        fd = os.open(config, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        current = b""
    except OSError as exc:  # ELOOP: a link; anything else: unreadable
        raise Unrunnable(f"the job HOME's .gitconfig is a link or unreadable ({exc}); the "
                         "checkout's sign-in is not written through it") from exc
    else:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise Unrunnable("the job HOME's .gitconfig is not a regular file; the "
                                 "checkout's sign-in is not written through it")
            current = fh.read()
    tmp_fd, tmp = tempfile.mkstemp(prefix=".gitconfig-", dir=home)
    try:
        with os.fdopen(tmp_fd, "wb") as fh:
            fh.write(current)
        if getattr(ctx, "origin_signed_in", False):
            command = ["git", "config", "--file", tmp, "--replace-all", include[0], include[1]]
        else:
            command = ["git", "config", "--file", tmp, "--unset-all", include[0]]
        done = subprocess.run(command, capture_output=True, text=True)
        # --unset-all exits 5 when the key is not there: already as wanted.
        if done.returncode and not (done.returncode == 5 and "--unset-all" in command):
            raise Unrunnable("could not record the checkout's sign-in in the job HOME: "
                             + (done.stderr or done.stdout or f"exit {done.returncode}").strip())
        os.replace(tmp, config)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def own_git_sign_in(ctx: "Ctx") -> tuple[list[str], dict]:
    """For the mirror's OWN git calls on the root (not a step's): the same includeIf as a
    --config-env argument, since such a call runs with the host's HOME. --config-env, not
    -c: git splits -c at the first `=`, and the checkout's path may hold one."""
    include = getattr(ctx, "origin_include", None)
    if not (include and getattr(ctx, "origin_signed_in", False)):
        return [], {}
    return ([f"--config-env={include[0]}=CI_MIRROR_ORIGIN_INCLUDE"],
            {"CI_MIRROR_ORIGIN_INCLUDE": include[1]})


def repo_variables(root: Path) -> dict[str, str]:
    """Repository Actions VARIABLES (vars.*), which are not secret. Workflows gate jobs on
    them (e.g. vars.E2E_ENABLED), so guessing them would run or skip the wrong jobs."""
    try:
        proc = subprocess.run(["gh", "variable", "list", "--json", "name,value"], cwd=root,
                              capture_output=True, text=True)
    except OSError:
        # gh not installed is the same answer as gh failing: the variables are unlisted
        # (no vars.__listed__ marker), never a crash of the whole run. UNI-3470.
        return {}
    if proc.returncode != 0:
        return {}
    found = {f"vars.{v['name']}": str(v.get("value", "")) for v in json.loads(proc.stdout or "[]")}
    found["vars.__listed__"] = "1"
    return found


NODE_INSTALL = re.compile(r"\b(npm (ci|install)|pnpm (install|i)\b|yarn( install)?\b)")


# Any step that installs Python packages. Broad on purpose: a job's venv is fresh, so a
# missed form leaves a package out and the job fails, as on a runner, never passes on a leftover.
PYTHON_INSTALL = re.compile(r"\b(?:pip[\d.]*|uv|poetry|pdm|pipenv)\b")
# pip itself: with no venv it installs into this machine's Python (uv/poetry/pdm use a
# project venv).
HOST_PIP = re.compile(r"\bpip[\d.]*\s+install\b")


def step_dirs(step: dict, job: dict, wf: dict, root: Path, ctx: "Ctx") -> list[Path]:
    """Every directory a run step works in, in order: its working-directory default, then
    each `cd`. All of them, because bash fails at the first one that is missing, whatever
    a later absolute `cd` reaches (review of 3b63c52b: only the last was checked)."""
    wd = step.get("working-directory") or ((job.get("defaults") or {}).get("run") or {}).get(
        "working-directory") or ((wf.get("defaults") or {}).get("run") or {}).get("working-directory")
    target = root / ctx.sub(wd) if wd else root
    dirs = [target]
    for line in str(step.get("run", "")).splitlines():
        m = re.match(r"\s*cd\s+(\S+)", line)
        if m:
            target = target / re.sub(r"""^(['"])(.*)\1$""", r"\2", m.group(1))
            dirs.append(target)
    return dirs


def step_dir(step: dict, job: dict, wf: dict, root: Path, ctx: "Ctx") -> Path:
    """The directory a run step ends up in."""
    return step_dirs(step, job, wf, root, ctx)[-1]


def dir_exists(path: Path) -> bool:
    try:  # a directory an earlier step made unsearchable raises; it is not usable either
        return path.is_dir()
    except OSError:
        return False


def needs_install(step: dict, job: dict, wf: dict, root: Path, ctx: "Ctx") -> bool:
    """A Node install step is skipped only when its directory already has node_modules;
    otherwise every later step in that package fails with 'command not found'. A Python
    install always runs when the job has its own venv (check_runtime): that venv is new."""
    run = str(step.get("run", ""))
    if getattr(ctx, "python_venv", None) is not None and PYTHON_INSTALL.search(run):
        return True
    if not NODE_INSTALL.search(run):
        return False
    return not dir_exists(step_dir(step, job, wf, root, ctx) / "node_modules")


def find_python(need: str, env: dict) -> str | None:
    """The interpreter a setup-python pin resolves to here: `python<pin>` on PATH, else a
    `python3` that reports the pin. None when neither exists; installing one is not the
    mirror's job."""
    exe = shutil.which(f"python{need}", path=env.get("PATH", ""))
    if exe:
        return exe
    for name in ("python3", "python"):
        exe = shutil.which(name, path=env.get("PATH", ""))
        if exe:
            out = subprocess.run([exe, "--version"], capture_output=True, text=True, env=env)
            version = (out.stdout or out.stderr).split()[-1] if (out.stdout or out.stderr) else ""
            if _version_matches(version, need):
                return exe
    return None


def fresh_venv(need: str, exe: str) -> Path:
    """A new, empty venv for one job, as a runner gives each job a fresh interpreter. Made
    in a scratch dir, so it is never inside a repository, never reused by another job or
    run, and removed with the rest of the run's scratch."""
    venv = Path(scratch_dir("ci-mirror-venv-")) / f"py{need}"
    # TMPDIR inside the scratch dir: ensurepip on 3.9 leaves a cacert.pem in TMPDIR.
    made = subprocess.run([exe, "-m", "venv", str(venv)], capture_output=True, text=True,
                          env={**os.environ, "TMPDIR": str(venv.parent)})
    if made.returncode != 0:
        raise Unrunnable(f"could not create a Python {need} venv with {exe}: "
                         f"{(made.stderr or made.stdout).strip()[-300:]}")
    return venv


def host_tokens(hostname: str | None = None, platform: str | None = None) -> list[str]:
    """What this machine answers to, lowercased: its sys.platform and its hostname."""
    return [(platform if platform is not None else sys.platform).lower(),
            (socket.gethostname() if hostname is None else hostname).lower()]


def host_matches(entry: dict, tokens: list[str] | None = None) -> bool:
    """Does this entry apply to the machine running the mirror?

    No `host` key means every host, which is what every entry written before
    02/11/2026 means and how they must keep behaving where they were written. A
    `host` of "darwin" or "win32" matches sys.platform; anything else is matched as a
    substring of the hostname, the same way is_mac_mini() already identifies the
    Mini. A list matches if ANY of its values does.
    """
    want = entry.get("host")
    if want is None:
        return True
    platform, hostname = (host_tokens() if tokens is None else tokens)[:2]
    for one in ([want] if isinstance(want, str) else list(want)):
        one = str(one).strip().lower()
        if one and (one == platform or one in hostname):
            return True
    return False


def load_exemptions(root: Path) -> list[dict]:
    """Every entry from both files that applies to THIS host, unavailable ones first.

    Unavailable comes first because it is the stronger, non-green claim: where a step
    is both exempt everywhere and unavailable here, "this host cannot attempt it" is
    the honest answer and must not be masked by a blanket exemption.

    An unknown key (a `host` read by a mirror too old to know the word) is ignored by
    that older mirror, which then applies the entry on every host -- exactly its
    behaviour today. So adding `host` to an existing file cannot change what an
    un-updated machine does with it.
    """
    entries: list[dict] = []
    for kind in ("unavailable", "exempt"):
        for path in (root / EXEMPT_FILE, GLOBAL_EXEMPT_DIR / f"{repo_slug(root)}.json"):
            if not path.is_file():
                continue
            for e in json.loads(path.read_text(encoding="utf-8")).get(kind, []):
                if not str(e.get("reason", "")).strip():
                    raise SystemExit(f"{path}: every {kind} entry needs a reason: {e}")
                if kind == "unavailable" and e.get("host") is None:
                    raise SystemExit(
                        f"{path}: every unavailable entry needs a `host` saying WHICH "
                        f"host cannot run it; without one it claims every machine "
                        f"cannot: {e}")
                if e.get("runner_os") and e["runner_os"] != {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, "Linux"):
                    continue
                if host_matches(e):
                    entries.append({**e, "kind": kind, "source": str(path)})
    return entries


def mirror_verdict(results: list[dict]) -> str:
    """FAIL, UNPROVEN-HOST or PASS, in that order of precedence.

    FAIL when any step failed, or when no step was actually attempted (a report of
    only SKIP-trigger / SKIP-filter rows mirrored nothing applicable and must not
    read as PASS — a SHA `--base` used to SKIP-filter every `branches: [main]`
    workflow and still exit 0). UNPROVEN-HOST when no step failed but at least one
    was declared unavailable on this host: its outcome is unknown, so the run is
    not green. pr_release_gate admits only "PASS", so an unavailable check can never
    be read as a passed one."""
    if any(r["status"] == "FAIL" for r in results):
        return "FAIL"
    if not any(r["status"] in EXECUTED_STATUSES for r in results):
        return "FAIL"
    if any(r["status"] == "UNAVAILABLE-host" for r in results):
        return "UNPROVEN-HOST"
    return "PASS"


REMOTE_ACTION = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_.-]+)+)@[A-Za-z0-9_./-]+")


def remote_action_path(text) -> str | None:
    """The path of a strictly formed REMOTE action reference (`owner/repo[/sub]@ref`), else None.

    An allow-list: local actions (`./x@y`), `docker://` references, text with no `@`, two
    `@`, spaces, `:` or `.`/`..` segments all give None, so they are only ever matched by
    exact text (RA-8310 review: splitting at the first `@` made two different local
    actions look alike)."""
    m = REMOTE_ACTION.fullmatch(text) if isinstance(text, str) else None
    if not m or any(seg in (".", "..") for seg in m.group(1).split("/")):
        return None
    return m.group(1)


def exemption_entry(exempts: list[dict], wf: str, job: str, step: str,
                    step_def: dict | None = None) -> dict | None:
    """The whole entry that exempts this step, or None.

    A step is matched by its name. An UNNAMED `uses:` step is named by its full `uses`
    text, version included, so a dependency bot re-pinning `@v3` to a commit hash would
    silently drop its exemption (RA-8310). For that case only, and only when BOTH the
    entry's step and the step's `uses` are strict remote action references
    (remote_action_path) with IDENTICAL paths, the entry matches at any version. Everything
    else stays an exact match. The entry is returned whole so `test_gap` and `kind` apply."""
    pinned = None if step_def is None or step_def.get("name") else \
        remote_action_path(step_def.get("uses"))
    for e in exempts:
        if e.get("workflow") != wf or e.get("job", "*") not in ("*", job):
            continue
        want = e.get("step", "*")
        if want in ("*", step):
            return e
        if pinned is not None and remote_action_path(want) == pinned:
            return e
    return None


def step_name(step: dict, index: int) -> str:
    """The name a step is recorded and exempted under; run_steps uses the same one."""
    return str(step.get("name") or step.get("uses") or f"step {index + 1}")


def unavailable_steps(exempts: list[dict], wf: str, job_id: str, job: dict) -> list[tuple[str, dict]]:
    """Every step of `job` that an `unavailable` entry for THIS host names, as (name, entry).

    The one place that answers "which of these steps can this host not attempt", so a
    job-level skip cannot answer it differently from the step loop."""
    hits = []
    for i, step in enumerate(job.get("steps") or []):
        name = step_name(step, i)
        entry = next((e for e in exempts if e.get("kind") == "unavailable"
                      and e is exemption_entry([e], wf, job_id, name, step)), None)
        if entry:
            hits.append((name, entry))
    return hits


def exemption_for(exempts: list[dict], wf: str, job: str, step: str) -> str | None:
    e = exemption_entry(exempts, wf, job, step)
    return e["reason"] if e else None


# A step that exercises code. Exempting one means the mirror never ran the tests it
# claims to mirror (review of 1d17806: Unite-Group's spine `Test` step was exempted and
# the mirror still said PASS). That is allowed only as a DECLARED gap -- the entry says
# `"test_gap": true` -- and every such gap is counted in the verdict line.
TEST_STEP = re.compile(r"\b(?:test|tests|jest|vitest|pytest|playwright|mocha|tsc|type-?check"
                       r"|lint|eslint|ruff|e2e)\b", re.IGNORECASE)
# Kind C: every exemption is a counted gap unless the step's `uses` is a known
# non-check upload/publish action. A scanner denylist (Snyk/Trivy/gitleaks/grep -r,
# then a name-contains-"upload" exception) kept missing shapes: R4-1 a gitleaks/grep
# step named "Scan secrets and upload SARIF"; R4-2 `rg` / `git grep` secret scans.
# Matched on `uses` only, never the step name. github/codeql-action/init is a check;
# only upload-sarif is the report.
NON_CHECK_USES = (
    "actions/upload-artifact",
    "actions/download-artifact",
    "codecov/codecov-action",
    "github/codeql-action/upload-sarif",
)


def action_id(uses: str) -> str:
    return str(uses or "").split("@", 1)[0].strip()


def is_non_check_action(step: dict) -> bool:
    """True only for genuine upload/publish actions, matched on `uses` never the name."""
    return action_id(step.get("uses") or "") in NON_CHECK_USES


def runs_tests(step: dict, name: str) -> bool:
    return bool(TEST_STEP.search(name) or TEST_STEP.search(str(step.get("run") or "")))


def runs_security_checks(step: dict, name: str) -> bool:
    """True unless this step's `uses` is an allowlisted non-check action.

    `name` is accepted so existing call sites keep working and is ignored: a scan
    named with "upload" is still a scan (R4-1).
    """
    return not is_non_check_action(step)


def skipped_is_gap(entry: dict, steps: list[tuple[dict, str]]) -> bool:
    """A skip is a counted gap if the entry declares one or the step is a check.

    The declaration counts on its own: the detector is a pattern, and on 24/09/2026 it
    missed `& python ...test_estate_sync.py` inside a pwsh step, so a declared gap was
    reported as test_gaps=0. Kind C: every non-allowlisted exemption is a check.
    """
    return (entry.get("test_gap") is True
            or any(not is_non_check_action(st) for st, _n in steps))


def exemption_problem(entry: dict, steps: list[tuple[dict, str]]) -> str | None:
    """Why this exemption may not skip these steps, or None."""
    if entry.get("test_gap") is True:
        return None
    hit = next((n for st, n in steps if not is_non_check_action(st)), None)
    if hit is None:
        return None
    return (f"exemption skips {hit!r}, which runs tests or a security/dependency scan; "
            f'declare it with "test_gap": true or run it '
            f'({entry.get("source", "exemption file")})')


def major(version: str) -> str:
    m = re.search(r"(\d+)", str(version))
    return m.group(1) if m else ""


NODE_DIRS = [Path.home() / ".nvm" / "versions" / "node", Path.home() / ".local" / "share" / "node"]


def _version_of(binary: str, env: dict) -> subprocess.CompletedProcess:
    """`<binary> --version`, or an empty result when the binary is not on PATH.

    Not installed and not even present under that NAME are the same fact to this
    function, and neither is fatal -- the caller's whole job is to return a WARN note and
    let the step run on whatever this machine has.

    Before 2026-09-23 this was a bare subprocess.run, so a missing binary raised
    FileNotFoundError out of check_runtime, out of run_steps, out of run_job and out of
    main(). On this MacBook `python3` exists and `python` does not, so the ENTIRE mirror
    died on `python --version` -- and because no report was written, the release gate
    reported "a GitHub PR check would fail on this head", a verdict it had never reached.
    One absent binary was rendered as a failing pull request.
    """
    try:
        return subprocess.run([binary, "--version"], capture_output=True, text=True, env=env)
    except (FileNotFoundError, OSError):
        return subprocess.CompletedProcess([binary, "--version"], 127, "", "")


def _version_matches(have: str, need: str) -> bool:
    """3.11 matches 3.11.4; 3.11.1 matches 3.11.1 but never 3.11.10."""
    return have == need or have.startswith(need + ".")


def _reports(exe: Path, need: str, env: dict) -> bool:
    """True when `exe --version` runs and reports the pinned version."""
    got = _version_of(str(exe), env)
    got_v = (got.stdout or got.stderr).split()[-1] if (got.stdout or got.stderr) else ""
    return got.returncode == 0 and _version_matches(got_v, need)


def check_runtime(step: dict, ctx: Ctx, env: dict) -> str | None:
    """Put the pinned runtime first on PATH when installed. Returns a WARN note when it is not:
    the step then runs on the runtime this machine has, and the report says so."""
    uses = str(step.get("uses", "")).split("@")[0]
    want = (step.get("with") or {})
    if uses == "actions/setup-node" and want.get("node-version"):
        need = major(ctx.sub(want["node-version"]))
        have = _version_of("node", env).stdout
        if need and major(have) != need:
            hits = sorted(p for d in NODE_DIRS if d.is_dir() for p in d.glob(f"v{need}.*"))
            if not hits:
                return f"workflow pins Node {need}; none installed, ran on {have.strip()}"
            env["PATH"] = f"{hits[-1] / 'bin'}{os.pathsep}{env['PATH']}"
    if uses == "actions/setup-python" and want.get("python-version"):
        need = str(ctx.sub(want["python-version"])).strip().rstrip(".x")
        # A runner gives each job a fresh interpreter that holds only what the job itself
        # installs, so each job gets a new venv of its own, and every other venv leaves
        # PATH first (the worktree's .venv that base_env adds, one the caller had active,
        # or a symlink to either). Left behind the job's venv, one answered for a tool the
        # job forgot to install (review of 4d2d4a57); read before the filter, one built the
        # job's venv (cabcba91) or silently became the job's runtime (cfbf43a6).
        env["PATH"] = os.pathsep.join(
            d for d in env["PATH"].split(os.pathsep)
            if d and not (Path(d).resolve().parent / "pyvenv.cfg").exists())
        exe = find_python(need, env) if need else None
        if exe:
            ctx.python_venv = fresh_venv(need, exe)
            env["PATH"] = f"{venv_scripts_dir(ctx.python_venv)}{os.pathsep}{env['PATH']}"
            env["VIRTUAL_ENV"] = str(ctx.python_venv)
            return None
        if not need:
            return None
        # No interpreter for the pin. A provisioned `.venv-py<version>` in the repo is the
        # older approved stand-in; its own interpreter must report the pinned version, or a
        # stale or mislabelled venv would stand in for the runtime the workflow asked for.
        pinned_venv = venv_scripts_dir(
            Path(env.get("GITHUB_WORKSPACE", "")) / f".venv-py{need}")
        if all(_reports(pinned_venv / name, need, env) for name in ("python", "python3")):
            env["PATH"] = f"{pinned_venv}{os.pathsep}{env['PATH']}"
            return None
        have = _version_of("python3", env)
        have_v = (have.stdout or have.stderr).split()[-1] if (have.stdout or have.stderr) else "nothing"
        return f"workflow pins Python {need}; none installed, ran on {have_v}"
    return None


# GNU `timeout`, which every ubuntu runner has and macOS does not. Without it a
# workflow step fails with 127 here and passes on GitHub. Exit 124 on expiry, as GNU.
TIMEOUT_SHIM = """#!/usr/bin/env python3
import os, re, signal, subprocess, sys
args = sys.argv[1:]
sig, kill_after, preserve = signal.SIGTERM, None, False
def secs(v):
    m = re.fullmatch(r"([0-9.]+)([smhd]?)", v)
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
while args and args[0].startswith("-"):
    a = args.pop(0)
    if a in ("-s", "--signal"):
        v = args.pop(0); sig = getattr(signal, v if v.startswith("SIG") else "SIG" + v, None) or int(v)
    elif a.startswith("--signal="):
        v = a.split("=", 1)[1]; sig = getattr(signal, v if v.startswith("SIG") else "SIG" + v, None) or int(v)
    elif a in ("-k", "--kill-after"):
        kill_after = secs(args.pop(0))
    elif a.startswith("--kill-after="):
        kill_after = secs(a.split("=", 1)[1])
    elif a == "--preserve-status":
        preserve = True
    elif a in ("--foreground", "-v", "--verbose"):
        pass
    elif a == "--":
        break
duration, cmd = secs(args[0]), args[1:]
proc = subprocess.Popen(cmd)
try:
    sys.exit(proc.wait(timeout=duration or None))
except subprocess.TimeoutExpired:
    proc.send_signal(sig)
    try:
        rc = proc.wait(timeout=kill_after)
    except subprocess.TimeoutExpired:
        proc.kill(); rc = proc.wait()
    sys.exit((128 - rc if rc < 0 else rc) if preserve else 124)
"""


def gnu_timeout_on_path(path: str | None = None) -> bool:
    """True when the `timeout` a job would find on `path` is GNU coreutils' timeout.

    This replaces `subprocess.run(["which", "timeout"])`, which was wrong on Windows
    TWICE over, and the two were easy to confuse for each other:

    1. `which` is not a Windows command. Launched from PowerShell the mirror died in
       base_env with FileNotFoundError [WinError 2] before a single job ran, and the
       release gate reads a crash as "nothing is known about this head" -- while the
       SAME commit mirrored fine from Git Bash, which has /usr/bin/which. One host,
       two verdicts, decided by the shell that happened to start it (02/11/2026,
       founder's PC).

    2. Windows ships its OWN C:/Windows/System32/timeout.exe, which sleeps or waits
       for a keypress and CANNOT run a command. So `shutil.which("timeout")` alone --
       the obvious repair -- would have found that file, reported the host already has
       `timeout`, installed no shim, and handed every `timeout 300 <cmd>` step a program
       that ignores <cmd>. A loud crash would have become a quiet wrong answer.

    Hence the probe: found, and it says it is GNU. Observed on the founder's PC --
    System32/timeout.exe --version exits 1 with "ERROR: Invalid value for timeout
    (/T)"; Git's /usr/bin/timeout.exe exits 0 with "timeout (GNU coreutils) 8.32".
    A `timeout` that is neither (BSD, busybox) now gets the shim rather than being
    trusted, which is the safe direction: the shim implements the GNU semantics the
    workflow asked for.
    """
    try:
        exe = shutil.which("timeout", path=path)
    except AttributeError:
        # shutil.which inspects sys.platform. A win32 platform string on a POSIX
        # host (tests patch it; a broken embed could too) has no _winapi, so
        # which raises. Treat timeout as absent and install the GNU shim.
        return False
    if not exe:
        return False
    try:
        got = subprocess.run([exe, "--version"], capture_output=True, text=True,
                             errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False  # unreadable or hung: treat as absent and shim it
    return got.returncode == 0 and "GNU coreutils" in (got.stdout or "")


def timeout_shim() -> Path | None:
    if gnu_timeout_on_path():
        return None
    d = Path(scratch_dir("ci-mirror-timeout-"))
    (d / "timeout").write_text(TIMEOUT_SHIM, encoding="utf-8")
    (d / "timeout").chmod(0o755)
    return d


# A runner is disposable and its sudo needs no password; this machine is shared, and
# on the MacBook sudo authenticates with Touch ID, so a step's `sudo` sat on a prompt
# nobody saw until the job timed out (20/11/2026: CARSI's `sudo rm -f /etc/apt/... ||
# true` cost 1800 s and a refused receipt). Every step's sudo is refused at once
# instead: exit 1 with a reason, and the workflow's own `|| true` decides, as on a
# runner without sudo rights. Never forward to the real sudo, not even `sudo -n`:
# passwordless sudo here would let a workflow step change this machine.
#
# Applied in spawn_contained, the one place a step process starts, AFTER every writer
# of PATH (workflow, job and step `env:`, GITHUB_ENV, GITHUB_PATH, runtime and venv
# setup), so none of them can put the machine's sudo back in front (review of 2d77cf27:
# a step `env: PATH: /usr/bin:/bin` did). Hard boundary, not covered: a step running as
# this user can reset PATH itself, name /usr/bin/sudo outright, or rewrite the refusal
# between its own check and use. With Touch ID that can only wait for a finger, never
# run privileged unattended; the job timeout still ends it.
#
# The message is fixed and never echoes the arguments: a secret expanded into a sudo
# argument would otherwise land in the step log and the receipt (discovery of 569265eb).
SUDO_REFUSAL = """#!/bin/sh
echo "ci-mirror: sudo refused; steps run on a shared machine, not a disposable runner" >&2
exit 1
"""
_sudo_dir: Path | None = None


def _refusal_intact(exe: Path) -> bool:
    """The refusal file is ours: a regular file (not a link) holding exactly our bytes."""
    try:
        return (not exe.is_symlink() and exe.is_file()
                and exe.read_text(encoding="utf-8") == SUDO_REFUSAL and os.access(exe, os.X_OK))
    except OSError:
        return False


def sudo_refusal_dir() -> Path:
    """One refusal folder per mirror process. Made again if a cleanup removed it or an
    earlier step replaced the file (a link to /usr/bin/sudo, or a sleeping script)."""
    global _sudo_dir
    if _sudo_dir is None or not _refusal_intact(_sudo_dir / "sudo"):
        d = Path(scratch_dir("ci-mirror-sudo-"))
        (d / "sudo").write_text(SUDO_REFUSAL, encoding="utf-8")
        (d / "sudo").chmod(0o755)
        _sudo_dir = d
    return _sudo_dir


def with_sudo_refused(env: dict) -> dict:
    """A copy of a step's final env whose PATH finds the refusal before any real sudo."""
    return {**env, "PATH": f"{sudo_refusal_dir()}{os.pathsep}{env.get('PATH', '')}"}


# GitHub runs these checks as another account, on a machine with none of this account's
# files. The job's empty HOME does not hide them: `pwd.getpwuid` and an absolute path still
# reach the real home. On 05/12/2026 a test read this account's installed launchd job file,
# passed `donectl verify` and both mirrors, and failed on GitHub (pull request 364, head
# 07fe3998; UNI-3794).
#
# On macOS every step therefore runs under a sandbox that answers "no such file" for the
# whole account home, and opens again only what a runner has too: the checkout, the
# mirror's own scratch, the interpreter running it, and installed toolchains. It is an
# allow-list: anything else under the home, a script in a PATH folder included, is absent,
# as on the runner. A link or a list that merely points at a folder opens nothing: a
# borrowed install, venv or object store must prove it is one (_Opened.add_found), and
# commands on PATH are judged one by one (_open_path_folder), and a compiled one opens the
# libraries its own load commands name, file by file (_open_libraries). Elsewhere nothing
# is hidden and the report says so.
#
# Named limits. Reads, and running what cannot be read (UNI-4100), only by a path under the
# account home: files outside it (an
# external volume), writes into it, and whatever a service reads on a step's behalf
# (keychain, launchd, Docker, any socket) are not covered. Open whole, wherever a link at
# that name leads: the toolchain folders below, and the folders this run made or is configured
# with (checkout, its git folder, scratch, temp, runner temp, artifacts, browser caches and
# copies, ESTATE_TEST_LOG_DIR, the interpreter running it). A step that runs sandbox-exec
# leaves this seal for its own profile, because macOS lets no sealed process apply a second
# one. A library a compiled PATH program names opens even if nothing else would load it, so
# long as it is itself compiled code; dlopen at run time is not read ahead. Other setuid
# programs than ps stay refused, though a runner could run them. A seal built inside a sealed step cannot list a folder a toolchain wildcard names, nor re-read the
# marker beside a borrowed install or object store, so it hides those: less open, never more.
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Run outside the seal: sandbox-exec (see above), and ps, which is setuid, so macOS refuses
# it in any sandbox at all.
SEAL_UNSEALED = (SANDBOX_EXEC, "/bin/ps")
# Installed toolchains, relative to the account home: what setup steps give a runner.
TOOLCHAIN_HOME = (".local/opt", ".local/share/uv/python", ".local/share/node",
                  ".local/lib/node_modules", ".local/node*", ".nvm/versions", ".pyenv",
                  ".cargo/bin", ".rustup", ".bun", "Library/pnpm", ".docker/bin",
                  ".docker/run", "Library/Caches/ms-playwright")
# Folders under the home that must read as absent once sealed, as the home itself must.
SEAL_CANARIES = (".claude", "Library/LaunchAgents")
# Running follows reading under the home (UNI-4100); the probe proves it held.
SEAL_EXEC_DENY = '(deny process-exec (with errno 2) (subpath (param "HOME")))'
# The first four bytes of a compiled macOS program: thin either way round, or universal.
MACH_O = tuple(bytes.fromhex(magic) for magic in
               ("feedface", "cefaedfe", "feedfacf", "cffaedfe", "cafebabe", "cafebabf"))
# A harmless program the probe must fail to run, under the home where the gate keeps state.
SEAL_EXEC_CANARY = (".local", "state", "pr-release-gate", "seal-exec-canary")
SEAL_PROBE = ("import os,subprocess,sys\n"
              "os.listdir(sys.argv[1])\n"
              "if sys.argv[2]:\n"
              " try: subprocess.run([sys.argv[2]], timeout=20)\n"
              " except FileNotFoundError: pass\n"
              " else: sys.exit('still runnable: ' + sys.argv[2])\n"
              "for path in sys.argv[3:]:\n"
              " try: os.listdir(path)\n"
              " except FileNotFoundError: continue\n"
              " sys.exit('still readable: ' + path)\n"
              "print('SEALED')\n")


class AccountSeal(NamedTuple):
    prefix: list   # put in front of every step's command; empty means steps run as before
    status: str    # "sealed", "not-sealed" (this host cannot) or "failed" (it did not hold)
    detail: str
    allowed: list  # what stays readable under the account home, for the report
    hidden: tuple = ()  # (PATH entry, real target) pairs the seal hides; named, never silent


def account_home() -> Path:
    """The account's real home, as `pwd.getpwuid` gives it to any test, whatever HOME says."""
    import pwd
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _within(path: str, top: str) -> bool:
    return path == top or path.startswith(top.rstrip(os.sep) + os.sep)


def _links_on_the_way(path: str) -> list[str]:
    """Every link that resolving `path` passes through, a link's own target included."""
    found: list[str] = []
    todo = os.path.abspath(path)
    for _ in range(40):  # the kernel gives up on a loop long before this
        parts = Path(todo).parts
        for end in range(2, len(parts) + 1):
            prefix = os.path.join(*parts[:end])
            if os.path.islink(prefix):
                found.append(prefix)
                todo = os.path.normpath(os.path.join(
                    os.path.dirname(prefix), os.readlink(prefix), *parts[end:]))
                break
        else:
            break
    return found


class _Opened:
    """What stays readable under the account home. Nothing outside it needs a rule, and no
    rule is ever made for the home itself or above it."""

    def __init__(self, home: str):
        self.home = home
        self.trees: set[str] = set()  # readable with everything under them
        self.files: set[str] = set()  # this one path only: a file, a link, a folder listing
        self.names: set[str] = set()  # existence only: the folders on the way to the above
        self.toolchains: set[str] = set()  # where the installed toolchains really are
        self.hidden: list[tuple[str, str]] = []  # PATH tools left shut, so a step's miss is named

    def holds(self, path: str) -> bool:
        return any(_within(path, tree) for tree in self.trees | self.toolchains)

    def below(self, path: str) -> bool:
        return path != self.home and _within(path, self.home)

    def add(self, given, whole: bool = True) -> None:
        given = os.path.abspath(given)
        real = os.path.realpath(given)
        links = _links_on_the_way(given)
        self.files.update(link for link in links if self.below(link))
        if self.below(real):
            (self.trees if whole else self.files).add(real)
        for path in (given, real, *links):
            self.names.update(str(up) for up in Path(path).parents if _within(str(up), self.home))

    def add_found(self, given, proof) -> None:
        """Open what a link or a list kept on this account points at (a borrowed install or
        object store) only when what it resolves to proves to be that. The name alone opens
        nothing: on a runner it would lead to nothing."""
        if proof(os.path.realpath(given)):
            self.add(given)

    def covers(self, path: str) -> bool:
        return not _within(path, self.home) or self.holds(path)


def _installed_modules(folder: str) -> bool:
    return os.path.basename(folder) == "node_modules" and os.path.isfile(
        os.path.join(os.path.dirname(folder), "package.json"))


def _python_venv(folder: str) -> bool:
    return os.path.isfile(os.path.join(folder, "pyvenv.cfg"))


def _object_store(folder: str) -> bool:
    return os.path.basename(folder) == "objects" and os.path.isfile(
        os.path.join(os.path.dirname(folder), "HEAD"))


def _named_by(home: str, pattern: str) -> list:
    """What a wildcard under the home names. A folder that cannot be listed names nothing: a
    seal built inside another seal is refused there (Python before 3.13 raises it), and what
    a seal builder cannot see it does not open."""
    try:
        return list(Path(home).glob(pattern))
    except OSError:
        return []


def _compiled_program(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(4) in MACH_O
    except OSError:
        return False


# Load commands that name a library dyld loads with the program, and the one naming a folder
# to look in for @rpath: LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB,
# LC_LAZY_LOAD_DYLIB, LC_LOAD_UPWARD_DYLIB; LC_RPATH.
DYLIB_COMMANDS = (0xC, 0x80000018, 0x8000001F, 0x20, 0x80000023)
LC_RPATH = 0x8000001C


def _load_commands(path: str) -> tuple[list, list]:
    """The libraries and rpath folders a compiled program names, read from its own load
    commands (every slice of a universal one). Anything unreadable or malformed names nothing."""
    import struct
    try:
        with open(path, "rb") as handle:
            data = handle.read(16 << 20)
    except OSError:
        return [], []
    slices = [0]
    if data[:4] in (bytes.fromhex("cafebabe"), bytes.fromhex("cafebabf")):
        wide = data[3] == 0xBF
        count = struct.unpack_from(">I", data, 4)[0] if len(data) >= 8 else 0
        size = 32 if wide else 20
        slices = []
        for index in range(min(count, 32)):
            at = 8 + index * size
            if at + size > len(data):
                break
            slices.append(struct.unpack_from(">Q" if wide else ">I", data, at + 8)[0])
    libraries: list[str] = []
    rpaths: list[str] = []
    for start in slices:
        magic = data[start:start + 4]
        if magic not in MACH_O[:4]:
            continue
        order = ">" if magic in MACH_O[0::2] else "<"
        if start + 28 > len(data):
            continue
        ncmds = struct.unpack_from(order + "I", data, start + 16)[0]
        at = start + (32 if magic in (MACH_O[2], MACH_O[3]) else 28)
        for _ in range(min(ncmds, 4096)):
            if at + 12 > len(data):
                break
            cmd, size, offset = struct.unpack_from(order + "III", data, at)
            if size < 12 or at + size > len(data):
                break
            if (cmd in DYLIB_COMMANDS or cmd == LC_RPATH) and 12 <= offset < size:
                name = data[at + offset:at + size].split(b"\0", 1)[0]
                name = name.decode("utf-8", "replace")
                (rpaths if cmd == LC_RPATH else libraries).append(name)
            at += size
    return libraries, rpaths


def _resolve_library(name: str, loader: str, executable: str, rpaths: list) -> list:
    """Where dyld looks for a library a program names: @loader_path is the folder of the image
    naming it, @executable_path the program's, @rpath each rpath folder in turn."""
    def expand(text: str) -> str:
        if text.startswith("@loader_path"):
            return os.path.dirname(loader) + text[len("@loader_path"):]
        if text.startswith("@executable_path"):
            return os.path.dirname(executable) + text[len("@executable_path"):]
        return text
    if name.startswith("@rpath/"):
        candidates = [os.path.join(expand(folder), name[len("@rpath/"):]) for folder in rpaths]
    else:
        candidates = [expand(name)]
    return [os.path.normpath(path) for path in candidates if os.path.isabs(path)]


def _open_libraries(opened: _Opened, program: str) -> None:
    """Open the libraries under the home that a compiled program loads, and theirs in turn:
    the named files only, each proved to be compiled code, never the folder they sit in. A
    runner's setup installs a program with its libraries; without them dyld answers "no such
    file" and the step fails here and not on GitHub."""
    executable = os.path.realpath(program)
    todo = [(executable, [])]
    seen = {executable}
    while todo and len(seen) < 256:
        image, inherited = todo.pop()
        names, own = _load_commands(image)
        rpaths = [*own, *inherited]  # dyld searches the image's own rpaths, then its loaders'
        rpaths = [os.path.dirname(image) + r[len("@loader_path"):]
                  if r.startswith("@loader_path") else r for r in rpaths]
        for name in names:
            for candidate in _resolve_library(name, image, executable, rpaths):
                if not os.path.exists(candidate):
                    continue  # dyld tries the next place
                if not _within(candidate, opened.home):
                    break  # readable anyway, and where dyld stops looking
                real = os.path.realpath(candidate)
                if real in seen or not _compiled_program(real):
                    break
                seen.add(real)
                opened.add(candidate, whole=False)
                todo.append((real, rpaths))
                break


def _open_path_folder(opened: _Opened, folder: str) -> None:
    """A PATH folder under the home is open for its listing, its compiled programs and its
    links into what is open anyway. A script installed there is this account's own, and so is
    a link that names one, wherever the script lives; so is a PATH folder that is only a
    shortcut out of the home, unless a toolchain is installed behind that shortcut. A Python
    venv's folder is the exception: it is an installed environment, open whole."""
    named = os.path.abspath(folder)
    real = os.path.realpath(folder)
    if opened.below(named) and not _within(real, opened.home) and any(
            opened.below(link) and link not in opened.files
            for link in _links_on_the_way(named)):
        return
    venv = os.path.dirname(os.path.normpath(folder))
    if _python_venv(venv) and _within(real, os.path.realpath(venv)):
        # with pyvenv.cfg hidden, its python3 silently becomes the system interpreter
        opened.add(venv)
        opened.add(folder)
        return
    opened.add(folder, whole=False)
    if opened.covers(real):
        return
    try:
        entries = list(os.scandir(real))
    except OSError:
        return
    for entry in entries:
        if not entry.is_file():  # follows a link; folders and broken links need nothing
            continue
        target = os.path.realpath(entry.path)  # a plain file names itself
        # A compiled program beside the entry or outside the home stands in for one a
        # runner's setup installs. Anything else must already be open.
        near = os.path.dirname(target) == real or not _within(target, opened.home)
        if opened.holds(target) or (near and _compiled_program(target)):
            opened.add(entry.path, whole=False)
            if _compiled_program(target):
                _open_libraries(opened, target)
        else:
            opened.hidden.append((entry.path, target))


def account_seal(root: Path, ctx: "Ctx", environ: dict | None = None,
                 platform: str | None = None) -> AccountSeal:
    """How this run hides the build account's files from its steps, proved before use: a
    sealed child must list the checkout and must be told the account's folders are absent."""
    environ = dict(os.environ) if environ is None else environ
    platform = sys.platform if platform is None else platform
    if platform != "darwin":
        return AccountSeal([], "not-sealed", "this host cannot hide the account's own files "
                           "from a step; only GitHub proves no test depends on them", [])
    home = os.path.realpath(account_home())
    checkout = os.path.realpath(root)
    if _within(home, checkout):
        return AccountSeal([], "failed", f"the checkout {checkout} holds the whole account "
                           "home, so the account's files cannot be hidden from it", [])
    opened = _Opened(home)
    opened.add(checkout)
    essential = [checkout]
    try:
        stores = [common_git_dir(root)]
    except (OSError, subprocess.CalledProcessError):
        stores = []
    for store in stores:
        essential.append(str(store))
        opened.add(store)
        alternates = store / "objects" / "info" / "alternates"
        if alternates.is_file():  # a clone that borrows objects from another
            for line in alternates.read_text(encoding="utf-8").splitlines():
                if line.strip() and not line.startswith("#"):
                    opened.add_found(store / "objects" / line.strip(), _object_store)
    for pattern in ("node_modules", ".venv*", "*/node_modules", "*/.venv*", "*/*/node_modules"):
        for borrowed in Path(checkout).glob(pattern):  # installs the checkout links to
            if borrowed.is_symlink():
                opened.add_found(borrowed, _installed_modules if borrowed.name == "node_modules"
                                 else _python_venv)
    # What this run made or is configured to hand its steps, and the interpreter running it.
    for path in (scratch_root(), tempfile.gettempdir(), ctx.values.get("runner.temp"),
                 getattr(ctx, "artifact_store", None), executables_root(environ, platform),
                 host_browser_cache(environ, Path(home), platform),
                 environ.get("ESTATE_TEST_LOG_DIR"), sys.prefix, sys.exec_prefix,
                 sys.base_prefix, sys.base_exec_prefix):
        if path:
            opened.add(path)
    opened.add(sys.executable, whole=False)
    for pattern in TOOLCHAIN_HOME:
        for tool in (_named_by(home, pattern) if "*" in pattern else [Path(home) / pattern]):
            if os.path.lexists(tool):
                opened.add(tool)
                opened.toolchains.add(os.path.realpath(tool))
    for folder in environ.get("PATH", "").split(os.pathsep):
        if os.path.isabs(folder) and os.path.isdir(folder):
            _open_path_folder(opened, folder)

    params = [("HOME", home)]
    # What cannot be read cannot be run either (UNI-4100). With reads alone shut, execve still
    # started a hidden script: a shell's own PATH lookup checks the file first and skips it,
    # but `find -exec`, `env` and Python's subprocess try execve on each PATH entry, so a
    # session's rm-guard shim stood in front of /bin/rm and its /bin/sh could not read it.
    # Refused as "no such file", execve moves on to the next PATH entry, as on a runner.
    rules = ['(version 1)(allow default)(deny file-read* (with errno 2) (subpath (param "HOME")))'
             + SEAL_EXEC_DENY]
    runnable = []
    for tag, operation, kind, paths in (("T", "file-read*", "subpath", opened.trees),
                                        ("F", "file-read*", "literal", opened.files),
                                        ("N", "file-read-metadata", "literal", opened.names)):
        named = []
        for index, path in enumerate(sorted(paths)):
            params.append((f"{tag}{index}", path))
            named.append(f'({kind} (param "{tag}{index}"))')
        if named:
            rules.append(f"(allow {operation} {' '.join(named)})")
            if operation == "file-read*":
                runnable += named
    if runnable:  # the same paths, so running follows reading with one owner
        rules.append(f"(allow process-exec {' '.join(runnable)})")
    unsealed = " ".join(f'(literal "{program}")' for program in SEAL_UNSEALED)
    rules.append(f"(allow process-exec {unsealed} (with no-sandbox))")
    prefix = [SANDBOX_EXEC]
    for key, value in params:
        prefix += ["-D", f"{key}={value}"]
    prefix += ["-p", "".join(rules)]
    allowed = sorted(path for path in opened.trees if os.path.exists(path))
    hidden = list(opened.hidden)

    # Asked for whether or not this process can see them: a mirror started inside a sealed
    # step sees none of them, and it too must prove the profile it is about to apply.
    canaries = [home] + [path for path in (os.path.join(home, name) for name in SEAL_CANARIES)
                         if not any(_within(path, top) for top in essential)]
    # Reads shut prove nothing about running (UNI-4100): the probe must also fail to run a
    # program of the home's that nothing opened. Written, never read, so a mirror inside a
    # sealed step can make it too. One the run opens anyway is not a canary, so none is asked.
    runner = os.path.join(home, *SEAL_EXEC_CANARY)
    try:
        if opened.holds(os.path.realpath(runner)) or any(_within(runner, top) for top in essential):
            runner = ""
        else:
            # Not makedirs: its exist_ok check reads the folder, which a seal refuses.
            for depth in range(1, len(SEAL_EXEC_CANARY)):
                try:
                    os.mkdir(os.path.join(home, *SEAL_EXEC_CANARY[:depth]))
                except FileExistsError:
                    pass
            # A new file swapped into place, never the one already there: opening the fixed
            # name wrote through any link left at it, into that link's target (Cursor review
            # of 2f0fae35). Write-only, because a seal refuses the read mkstemp asks for. The
            # swap also means a second mirror never runs a half-written canary.
            fresh = f"{runner}.{os.getpid()}.{os.urandom(8).hex()}"
            fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o700)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    os.fchmod(fh.fileno(), 0o700)  # whatever the umask is
                    fh.write("#!/bin/sh\nexit 0\n")
                os.replace(fresh, runner)
            except OSError:
                os.unlink(fresh)
                raise
        probe = subprocess.run([*prefix, sys.executable, "-I", "-c", SEAL_PROBE, checkout,
                                runner, *canaries], cwd=checkout, capture_output=True,
                               text=True, timeout=60)
        why = "" if probe.returncode == 0 and probe.stdout.strip() == "SEALED" else (
            (probe.stderr or probe.stdout).strip() or f"the probe exited {probe.returncode}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        why = str(exc)
    if why:
        why = why.splitlines()[-1][:300]
        return AccountSeal([], "failed", f"the seal over {home} did not hold: {why}. The steps "
                           "ran able to read or run this account's files, so a test that depends on "
                           "them is not caught here. Run the gate outside any other sandbox",
                           allowed, hidden)
    return AccountSeal(prefix, "sealed", f"steps cannot read {home} except what is listed",
                       allowed, hidden)


def playwright_browsers(environ: dict, home: Path, platform: str) -> str | None:
    """Where this machine's Playwright browsers already are, or None.

    The replay SKIPs `npx playwright install` as setup and gives every job an empty HOME,
    so without this a Playwright job dies with "Executable doesn't exist" having tested
    nothing (Pi-Dev-Ops placecards-e2e, 04/10/2026). Pointing at the browsers the install
    step would have provided is what GitHub's job has after that step."""
    if environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return environ["PLAYWRIGHT_BROWSERS_PATH"]
    cache = home / ("Library/Caches" if platform == "darwin" else ".cache") / "ms-playwright"
    return str(cache) if cache.is_dir() else None


def job_uses_playwright(job: dict) -> bool:
    return any("playwright" in str(step.get("run") or "") for step in job.get("steps") or [])


# A setup step that installs Playwright browsers. Only decides whether the step RUNS rather
# than being skipped; the step itself goes through run_step exactly as the workflow wrote
# it. Every attempt to parse the line and replay part of it opened a hole (reviews of
# 9affe9a9 and 81956f31: a dropped `&& exit 1` tail, a failing redirection, a dropped
# step env). `install-deps` installs OS packages, not browsers, and stays skipped.
# It must START a line (as the command, not text after `echo` or `#`), and the whole step
# must be plain setup, so nothing rides along on a line that goes to the real shell
# (review of 3b63c52b: `echo playwright install; ...` ran for real).
BROWSER_INSTALL = re.compile(r"(?:npx|pnpm exec)\s+playwright\s+install(?![\w-])")


def installs_browsers(step: dict, ctx: "Ctx | None" = None) -> bool:
    if step.get("uses") or not is_setup(step) or not plain_setup(step, ctx):
        return False
    return any(BROWSER_INSTALL.match(ln) for ln in logical_lines(str(step.get("run") or "")) or [])


def host_browser_cache(environ: dict, home: Path, platform: str) -> str:
    return environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(
        home / ("Library/Caches" if platform == "darwin" else ".cache") / "ms-playwright")


def browser_install_env(ctx: Ctx, job_env: dict) -> dict:
    """Aim a browser-install step at this machine's shared cache, so the build the
    candidate pins persists across runs (Pi-Dev-Ops placecards-e2e pinned 1.63.0,
    chromium-1243, the host had 1223/1228/1234; 04/10 and 22/10/2026). Only when the
    browsers path is the mirror's own copy or unset: a workflow's own value is kept, and a
    step's own `env:` still wins in run_step."""
    if job_env.get("PLAYWRIGHT_BROWSERS_PATH") not in (None, getattr(ctx, "browser_copy", None)):
        return {}
    return {"PLAYWRIGHT_BROWSERS_PATH": host_browser_cache(dict(os.environ), Path.home(), sys.platform)}


def refresh_browser_copy(ctx: Ctx, job_env: dict) -> str | None:
    """Re-copy the shared cache into the job's isolated browser dir after an install
    changed it. Returns a problem when the re-copy fails: the job would have no browser,
    and that is the environment's fault, not a test failure. The dest is the internal
    exec root on macOS (clone_browsers), never a path under /Volumes; the old copy must
    go first. A failure here is reported, never swallowed."""
    old = getattr(ctx, "browser_copy", None)
    drop_copy(old)
    # Forget the dropped copy before re-copying: clone_browsers may raise Unrunnable
    # (exec root under /Volumes, space floor), and the job must not keep naming it.
    ctx.browser_copy = None
    ours = job_env.get("PLAYWRIGHT_BROWSERS_PATH") in (None, old)
    if ours:
        job_env.pop("PLAYWRIGHT_BROWSERS_PATH", None)
    browsers = playwright_browsers(dict(os.environ), Path.home(), sys.platform)
    home = getattr(ctx, "job_home", None)
    ctx.browser_copy = clone_browsers(browsers, home, sys.platform) if browsers and home else None
    if ours and ctx.browser_copy:
        job_env["PLAYWRIGHT_BROWSERS_PATH"] = ctx.browser_copy
    if browsers and home and not ctx.browser_copy:
        return ("environment: re-copying the Playwright browsers into the job's browser "
                "dir failed after the install, so the job has no browser")
    return None


def _require_internal_exec_root(root: Path) -> Path:
    """Resolve `root` and refuse it when it is (or follows a link onto) /Volumes."""
    resolved = Path(root).expanduser().resolve()
    if under_volumes(resolved):
        raise Unrunnable(
            f"executable root {resolved} is under /Volumes; Playwright browsers must not "
            "launch from a removable volume (macOS TCC kTCCServiceSystemPolicyRemovableVolumes "
            f"saturates sandboxd). Set {EXEC_ROOT_ENV} to a path on the internal disk; "
            "never falling back to /Volumes."
        )
    return resolved


def _tree_bytes(path: str) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def exec_space_problem(src: str, dest_fs: Path, environ: dict, platform: str) -> str | None:
    """Refuse when copying `src` onto `dest_fs`'s filesystem would leave fewer than the
    configured floor (default 50 GiB) of free bytes. 0 disables. Never falls back to
    /Volumes: the caller must fail closed."""
    raw = environ.get(EXEC_MIN_FREE_ENV)
    try:
        floor = DEFAULT_EXEC_MIN_FREE_GIB if raw is None else float(raw)
    except (TypeError, ValueError):
        floor = float("nan")
    if not (floor == floor and floor != float("inf")) or floor < 0:
        return (f"{EXEC_MIN_FREE_ENV}={raw!r} is not a usable floor (a finite number of "
                "GiB >= 0; 0 disables). Refusing rather than guessing.")
    if floor == 0:
        return None
    probe = Path(dest_fs).expanduser().resolve()
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        free = shutil.disk_usage(probe).free
    except OSError as exc:
        return (f"could not measure free space on {probe}: {exc}. Refusing rather than "
                "placing browsers under /Volumes.")
    extra = _tree_bytes(src)
    try:
        if platform == "darwin" and os.path.isdir(src) and \
                os.stat(src).st_dev == os.stat(probe).st_dev:
            extra = 0  # APFS clonefile (`cp -c`) consumes no extra space
    except OSError:
        pass
    projected = free - extra
    floor_bytes = floor * GIB
    if projected < floor_bytes:
        return (f"copying Playwright browsers onto {dest_fs} would leave "
                f"{projected / GIB:.1f} GiB free, below the {floor:g} GiB floor "
                f"({EXEC_MIN_FREE_ENV}). Refusing rather than launching from /Volumes "
                "or filling the internal disk. Free space first.")
    return None


def _is_junction(path: str) -> bool:
    """True when `path` is a Windows directory junction. Python 3.12+ answers with
    os.path.isjunction. Older Python (GitHub's estate-checks run 3.11) reads the reparse tag
    from lstat: a junction is IO_REPARSE_TAG_MOUNT_POINT. A host whose lstat has no reparse tag
    (macOS, Linux) cannot hold a junction. An lstat that fails counts as a junction."""
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        return isjunction(path)
    try:
        tag = getattr(os.lstat(path), "st_reparse_tag", None)
    except OSError:
        return True
    return tag is not None and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def _has_junction(root: str) -> bool:
    """True when any folder under `root` is a Windows directory junction."""
    for dirpath, dirnames, _files in os.walk(root, followlinks=False):
        for name in list(dirnames):
            if _is_junction(os.path.join(dirpath, name)):
                return True
    return False


def clone_browsers(src: str, home: str, platform: str,
                   environ: dict | None = None) -> str | None:
    """Copy the browsers into an isolated per-job directory and return that copy's path,
    or None.

    Pointing the job at the real cache would hand it a path into the real home, which the
    empty HOME exists to hide (review of fdef1e3). On APFS `cp -c` clones, so 3.7 GB copies
    in about 1.5 s and uses no space. A failed copy gives the job no browser: fail closed.

    On macOS the copy lives under `~/Library/Caches/ci-mirror-executables/<job-unique>`
    (overridable by CI_MIRROR_EXEC_ROOT), never under the job HOME on /Volumes. A dest
    that resolves under /Volumes, or a copy that would leave the exec filesystem below
    50 GiB free, raises Unrunnable rather than falling back. Non-macOS without an
    override still copies into the job HOME, unless that HOME is itself under /Volumes."""
    environ = os.environ if environ is None else environ
    # A cache that is a symlink (the Mac mini keeps ms-playwright on the SSD behind one) must
    # be copied as files: `cp -R` of the link copies the link, which resolves back under
    # /Volumes and is refused below. Followed once, here, so the folder measured for space is
    # the folder copied even if the link is repointed in between.
    src = os.path.realpath(src)
    root = executables_root(environ, platform)
    if root is not None:
        dest_home = _require_internal_exec_root(root)
        problem = exec_space_problem(src, dest_home, environ, platform)
        if problem:
            raise Unrunnable(problem)
        if not _creatable(dest_home):
            raise Unrunnable(
                f"executable root {dest_home} is not writable; refusing rather than "
                "placing browsers under /Volumes"
            )
        dest_dir = scratch_dir("ci-mirror-exec-", root=str(dest_home))
    else:
        if under_volumes(home):
            raise Unrunnable(
                f"job HOME {home} is under /Volumes; Playwright browsers must not launch "
                f"from a removable volume. Set {EXEC_ROOT_ENV} to a path on the internal disk."
            )
        dest_dir = home
    dest = Path(dest_dir) / "ms-playwright"
    # "/." copies the directory's contents into `dest`.
    if platform == "win32":
        # Windows has no `cp` on Python's PATH: the run below raised FileNotFoundError and
        # crashed the whole mirror (CI_MIRROR_CRASH, 11/12/2026, UNI-3867). Copy in Python,
        # keeping links as links so links_escape() still judges them. A directory junction is
        # not a link to copytree: it is copied through, and the files it points at land in the
        # job as plain files that links_escape() cannot see. Any junction refuses the copy
        # (review of f45a6510).
        copied = not _has_junction(src)
        if copied:
            try:
                shutil.copytree(src, dest, symlinks=True, dirs_exist_ok=True)
            except (OSError, shutil.Error):
                copied = False
    else:
        cmd = (["cp", "-cR", src + "/.", str(dest)] if platform == "darwin"
               else ["cp", "-a", "--reflink=auto", src + "/.", str(dest)])
        copied = subprocess.run(cmd, capture_output=True).returncode == 0
    if not copied or links_escape(dest):
        shutil.rmtree(dest, ignore_errors=True)
        return None
    if under_volumes(dest):
        # Belt: a copy that landed on /Volumes anyway is torn down, never launched.
        shutil.rmtree(dest, ignore_errors=True)
        raise Unrunnable(
            f"cloned browser path {dest} resolved under /Volumes; refusing to launch it"
        )
    return str(dest)


def _artifact_args(step: dict, ctx: Ctx) -> dict[str, str]:
    return {k: ctx.sub(str(v)) for k, v in (step.get("with") or {}).items()}


def _artifact_dir(ctx: Ctx, wf_name: str, name: str) -> Path:
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise Unrunnable(f"artifact name {name!r} is not usable")
    return ctx.artifact_store / re.sub(r"[^A-Za-z0-9._-]+", "_", wf_name) / name


def emulate_artifact_step(step: dict, wf_name: str, root: Path, ctx: Ctx) -> tuple[str, str]:
    """actions/upload-artifact and download-artifact, on this machine.

    Upload copies the matched files into a per-run store under the artifact `name`, rooted at
    the path itself when it is one directory, else at the matched files' common parent (as the
    real action does). Download copies that artifact to `path` (default: the workspace); with
    no `name` it copies every artifact into path/<name>. A download whose artifact was never
    uploaded earlier in this workflow run raises Unrunnable: it can never pass silently."""
    action = str(step["uses"]).split("@")[0]
    w = _artifact_args(step, ctx)
    if action == "actions/download-artifact":
        unsupported = sorted(set(w) & {"pattern", "merge-multiple", "artifact-ids", "run-id",
                                       "github-token", "repository"})
        if unsupported:
            raise Unrunnable(f"download-artifact input(s) {unsupported} are not emulated")
        dest = (root / w.get("path", ".")).resolve()
        if root.resolve() not in (dest, *dest.parents):
            raise Unrunnable(f"download-artifact path {w.get('path')!r} is outside the workspace")
        run_dir = _artifact_dir(ctx, wf_name, w.get("name") or "x").parent
        have = sorted(d.name for d in run_dir.iterdir() if d.is_dir()) if run_dir.is_dir() else []
        wanted = [w["name"]] if w.get("name") else have
        if not wanted:
            raise Unrunnable("download-artifact: no artifact has been uploaded earlier in this run")
        for name in wanted:
            if name not in have:
                raise Unrunnable(f"download-artifact: no artifact named {name!r} was uploaded "
                                 f"earlier in {wf_name}; uploaded so far: {have}")
            target = dest if w.get("name") else dest / name
            shutil.copytree(run_dir / name, target, symlinks=True, dirs_exist_ok=True)
        return "PASS", f"restored {wanted} to {dest}"
    patterns = [ln.strip() for ln in w.get("path", "").splitlines() if ln.strip()]
    if not patterns:
        raise Unrunnable("upload-artifact has no path")
    if any(pat.startswith("!") for pat in patterns):
        raise Unrunnable("upload-artifact exclusion patterns are not emulated")
    matches = []
    for pat in patterns:
        full = str(root / pat)
        matches += [Path(m) for m in sorted(glob.glob(full, recursive=True))] if any(
            c in pat for c in "*?[") else ([Path(full)] if os.path.lexists(full) else [])
    files = []
    for m in matches:
        if m.is_dir() and not m.is_symlink():
            files += [Path(d) / n for d, ds, fs in os.walk(m) for n in fs + [x for x in ds if os.path.islink(os.path.join(d, x))]]
        else:
            files.append(m)
    if len(matches) == 1 and len(patterns) == 1 and matches[0].is_dir():
        base = matches[0]
    elif files:
        base = Path(os.path.commonpath([str(f.parent) for f in files]))
    else:
        base = root
    if w.get("include-hidden-files") != "true":
        files = [f for f in files if not any(part.startswith(".") for part in f.relative_to(base).parts)]
    if not files:
        msg = f"upload-artifact {w.get('name', 'artifact')!r}: no files found for {patterns}"
        policy = w.get("if-no-files-found", "warn")
        # An empty upload is never excused because some other step was exempted.
        # GitHub still ran the producer. The only local skip is an exact-name
        # exemption of THIS upload step, applied in run_steps before we get here.
        if policy == "error":
            raise Unrunnable(msg)
        return ("PASS", msg) if policy == "ignore" else ("WARN-runtime", msg)
    out = _artifact_dir(ctx, wf_name, w.get("name", "artifact"))
    if out.exists():
        raise Unrunnable(f"upload-artifact: an artifact named {out.name!r} was already uploaded in this run")
    for f in files:
        dst = out / f.relative_to(base)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst, follow_symlinks=False)
    return "PASS", f"stored {len(files)} file(s) as {out.name!r}"


def drop_copy(copy: str | None) -> None:
    """Remove only the browser copy this job made, by the path recorded when it was made.
    A workflow or step may set HOME; cleanup must never follow it (review of 4915d44).
    When the copy lives under a ci-mirror-exec-* unique dir, that dir goes too, so a
    refresh or a failed job does not leave executables on the internal disk."""
    if not copy:
        return
    shutil.rmtree(copy, ignore_errors=True)
    parent = os.path.dirname(os.path.abspath(copy))
    if os.path.basename(parent).startswith("ci-mirror-exec-"):
        shutil.rmtree(parent, ignore_errors=True)


def links_escape(tree: Path) -> bool:
    """True when any symlink in `tree` resolves outside it. `cp` keeps links as links, so
    one pointing into the real home would hand the job the real home after all (review of
    4915d44). App bundles' own relative links resolve inside and are fine."""
    root = os.path.realpath(tree)
    for dirpath, dirnames, filenames in os.walk(tree):
        for name in dirnames + filenames:
            entry = os.path.join(dirpath, name)
            if not os.path.islink(entry):
                continue
            try:
                inside = os.path.commonpath([root, os.path.realpath(entry)]) == root
            except ValueError:
                # Windows: a link to another drive shares no root with the copy, so
                # commonpath raises. That link is outside the tree (PR 390 review).
                inside = False
            if not inside:
                return True
    return False


def job_identity_env(ctx: Ctx) -> dict:
    """What a runner tells every step about the run, on this machine or in a container."""
    return {"CI": "true", "GITHUB_ACTIONS": "true",
            "GITHUB_EVENT_NAME": "pull_request", "GITHUB_SHA": ctx.values["github.sha"],
            "GITHUB_BASE_REF": ctx.values["github.base_ref"],
            "GITHUB_HEAD_REF": ctx.values["github.head_ref"],
            "RUNNER_TEMP": ctx.values["runner.temp"], "RUNNER_OS": ctx.values["runner.os"],
            # GitHub sets this on every runner. The mirror emulates a self-hosted one, so a manifest
            # `hosted-skip` suite runs here (scripts/run-estate-checks.py plan(), UNI-3845).
            "RUNNER_ENVIRONMENT": ctx.values.get("runner.environment", "self-hosted"),
            "GITHUB_REPOSITORY": ctx.values["github.repository"],
            "GITHUB_REPOSITORY_OWNER": ctx.values["github.repository"].split("/")[0],
            "GITHUB_ACTOR": ctx.values["github.actor"], "GITHUB_REF": ctx.values["github.ref"],
            "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "0",
            "GITHUB_RUN_NUMBER": "0", "GITHUB_RUN_ATTEMPT": "1"}


def base_env(root: Path, ctx: Ctx, files: dict[str, Path]) -> dict:
    path = os.environ.get("PATH", "/usr/bin:/bin")
    shim = timeout_shim()
    if shim:
        # os.pathsep, not ":". Before gnu_timeout_on_path this branch was unreachable on
        # Windows (the mirror had already crashed in `which`); reaching it with ":" would
        # have fused the shim dir and the first real PATH entry into one unusable element.
        path = f"{shim}{os.pathsep}{path}"
    venv = venv_bindir(root)
    if venv.is_dir():
        path = f"{venv}{os.pathsep}{path}"
    # An empty HOME per job, as a runner has. With the real one, a test that read
    # ~/.claude passed here because this Mac's ~/.claude IS the repo, then failed on the
    # Mini runner (25/09/2026: test_find_cred, test_check_memory_index).
    # A scratch dir, so it goes when the job does (12/10/2026: 444 had not).
    home = scratch_dir(JOB_HOME_PREFIX)
    env = {"HOME": home, "PATH": path, "TERM": "dumb", "GITHUB_WORKSPACE": str(root),
           **job_identity_env(ctx),
           # a step that runs a mirror (the release gate's own tests do) is part of THIS run
           "CI_MIRROR_NESTED": "1"}
    # A runner's /tmp is a real directory. On macOS /tmp (and /var, where a shell's TMPDIR
    # points) is a symlink into /private, so custody checks that refuse any symlink in a
    # path failed here only (17/10/2026: Unite-Group build-codex assertNormal,
    # "non_regular_path", 5 contract tests). Steps keep the /tmp they always used, resolved.
    # Not runner.temp: on the Mini that path holds spaces ("Mini Mini 2T Storage"), and
    # Unite-Group's autonomy-hook symlink test then failed instead.
    if os.name == "nt":
        tmp = os.environ.get("TEMP") or tempfile.gettempdir()
        env["TMPDIR"] = env["TEMP"] = env["TMP"] = tmp
    else:
        env["TMPDIR"] = os.path.realpath("/tmp")
    if os.environ.get("ESTATE_TEST_LOG_DIR"):
        env["ESTATE_TEST_LOG_DIR"] = os.environ["ESTATE_TEST_LOG_DIR"]
    env.update({k: str(v) for k, v in files.items()})
    return env


def read_kv_file(path: Path) -> dict[str, str]:
    """Parse GITHUB_ENV / GITHUB_OUTPUT, including KEY<<DELIM heredocs."""
    out, lines = {}, path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    i = 0
    while i < len(lines):
        line = lines[i]
        if "<<" in line and "=" not in line.split("<<")[0]:
            key, delim = line.split("<<", 1)
            buf, i = [], i + 1
            while i < len(lines) and lines[i] != delim:
                buf.append(lines[i])
                i += 1
            out[key] = "\n".join(buf)
        elif "=" in line:
            key, val = line.split("=", 1)
            out[key] = val
        i += 1
    return out


def step_workdir(step: dict, job: dict, wf: dict) -> str | None:
    return step.get("working-directory") or ((job.get("defaults") or {}).get("run") or {}).get(
        "working-directory") or ((wf.get("defaults") or {}).get("run") or {}).get("working-directory")


def step_shell(step: dict, job: dict, wf: dict) -> str | None:
    return step.get("shell") or ((job.get("defaults") or {}).get("run") or {}).get("shell") or \
        ((wf.get("defaults") or {}).get("run") or {}).get("shell")


DOCKER_NOT_INSTALLED = "the docker client is not installed on this host"
DOCKER_NOT_STARTED = "the docker client could not be started"
# What a step's output carries when it could not use Docker: the client could not reach its
# daemon (socket missing or refused, Docker Desktop not started), or there was no client
# to run (the shell's, Python's, Node's and Go's wording, and the mirror's own from
# docker_call). Key one of host_tool_fault; never enough on its own.
DOCKER_DAEMON_DOWN = re.compile(
    r"cannot connect to the docker daemon"
    r"|failed to connect to the docker api"
    r"|is the docker daemon running"
    r"|error during connect:[^\n]*(docker|pipe)"
    r"|dial unix [^\n]*docker[^\n]*: connect: (no such file or directory|connection refused)"
    r"|(?<![\w.-])docker: (command not found|not found|no such file or directory)"
    r"|no such file or directory: 'docker'"
    r"|spawn docker enoent"
    r'|exec: "docker": executable file not found'
    rf"|{re.escape(DOCKER_NOT_INSTALLED)}|{re.escape(DOCKER_NOT_STARTED)}",
    re.IGNORECASE)


def docker_call(args: list[str], timeout: float | None = None,
                feed: str | None = None) -> subprocess.CompletedProcess:
    """Every Docker call the mirror itself makes; `feed` goes to its stdin. A client that
    cannot be started, or a call that does not finish, is Unrunnable with the reason, never a
    traceback."""
    try:
        if feed is not None:
            return stdin_bytes.run(["docker", *args], feed, capture_output=True, timeout=timeout)
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise Unrunnable(DOCKER_NOT_INSTALLED) from None
    except subprocess.TimeoutExpired:
        raise Unrunnable(f"`docker {args[0]}` did not finish within {timeout}s") from None
    except OSError as exc:
        raise Unrunnable(f"{DOCKER_NOT_STARTED}: {exc}") from None


def docker_daemon_down() -> str | None:
    """None when Docker can be used from this host, otherwise why it cannot (no client,
    or a daemon that does not answer).

    Asked with the mirror's own environment, never a step's, so nothing a pull request
    puts on a step's PATH can answer for the host."""
    try:
        proc = docker_call(["version", "--format", "{{.Server.Version}}"], timeout=20)
    except Unrunnable as exc:
        return "the Docker daemon did not answer within 20s" if "did not finish" in str(exc) else str(exc)
    if proc.returncode == 0 and proc.stdout.strip():
        return None
    lines = (proc.stderr or proc.stdout).strip().splitlines()
    return lines[-1][:300] if lines else f"`docker version` exited {proc.returncode} with no output"


def host_tool_fault(output: str, *, own_docker_call: bool = False) -> str | None:
    """The one owner of "did this fail because of the machine, not the change?" (UNI-3575).

    Returns the reason only when BOTH keys hold: this work used Docker and it did not
    work, AND Docker cannot be used from this host when the mirror asks directly. One key
    alone changes nothing: a step that only prints the words while Docker works here
    keeps its own result, and a host without Docker does not excuse an unrelated failure.

    Key one is known, not read, for a Docker call the mirror made itself (the service
    containers): pass own_docker_call=True and the wording of the failure is not looked
    at, so a call that timed out, exited in words nobody listed, or left a container that
    never became healthy is judged by the host alone. A workflow step is opaque (`npm run
    verify:container` names no Docker), so there key one is read from the step's own
    output: no daemon to reach, or no client to run. The host is asked only when key one
    holds, so an ordinary step costs nothing extra.

    The exit code is not a key. run_step asks this of every step before it reads the exit
    code or continue-on-error, because a workflow that carries on after its Docker step
    did not work (continue-on-error, `|| true`, an `if` around the call) would otherwise
    read PASS for work this machine never did.

    Named limits. The two keys cannot tell a step that could not reach Docker from one
    whose result had another cause and that also printed Docker's message, while Docker
    really is unusable here. The step that started this rule ran `npm run
    verify:container`, so the output is the only evidence a step touched Docker. Such a
    step reads UNAVAILABLE-host: no receipt, its own exit code and output kept in the
    row, and it gets its own result again as soon as Docker works on this host. A step
    that hides the message as well (`docker info >/dev/null 2>&1 || exit 0`) leaves no
    evidence and keeps its own result; so does a step that hits its time limit, whose
    output is not read.

    On 28/11/2026 Docker Desktop was not running on the MacBook; a container step was
    recorded FAIL and the gate said a GitHub check would fail on a head GitHub had passed."""
    if not own_docker_call and not DOCKER_DAEMON_DOWN.search(output or ""):
        return None
    why = docker_daemon_down()
    return f"the Docker daemon does not answer this host ({why})" if why else None


def run_step(step: dict, job: dict, wf: dict, root: Path, ctx: Ctx, job_env: dict,
             files: dict[str, Path], timeout_s: int,
             extra_env: dict | None = None) -> tuple[str, str]:
    step_env = {k: ctx.sub(v) for k, v in (step.get("env") or {}).items()}
    env = {**job_env, **(extra_env or {}), **step_env}
    wd = step_workdir(step, job, wf)
    cwd = root / ctx.sub(wd) if wd else root
    script = ctx.sub(step["run"])
    shell = step_shell(step, job, wf)
    pwsh = shell in ("pwsh", "powershell")
    if not pwsh and shell != "python":
        script = with_first_party_grep_scope(adapt_gitleaks_fetch(script), root)
    if pwsh:
        # GitHub's own wrapper for `shell: pwsh`: stop on error, exit with the last code
        script = ("$ErrorActionPreference = 'stop'\n" + script +
                  "\nif ((Test-Path -LiteralPath variable:\\LASTEXITCODE)) { exit $LASTEXITCODE }\n")
    with tempfile.NamedTemporaryFile("w", suffix=".ps1" if pwsh else ".sh", delete=False, encoding="utf-8") as fh:
        fh.write(script)
    if pwsh:
        cmd = ["pwsh", "-NoProfile", "-NonInteractive", "-Command", f". '{fh.name}'"]
    elif shell == "python":
        cmd = ["python3", fh.name]
    else:
        shell_cmd = UNSPECIFIED_SHELL if shell is None else DEFAULT_SHELL
        cmd = [host_bash(), *shell_cmd[1:], fh.name]
    try:
        seal = getattr(ctx, "seal", None)
        proc = run_contained(cmd, cwd, env, ctx, timeout_s, seal.prefix if seal else ())
        if proc is None:
            return "FAIL", f"timed out after {timeout_s}s"
    except FileNotFoundError:  # `finally` below is the only cleanup (round 20: a second
        # unlink here raised from `finally` and replaced this FAIL with a crash)
        return "FAIL", f"`{cmd[0]}` is not installed here, so this `shell: {shell}` step cannot run"
    finally:
        os.unlink(fh.name)
    take_command_files(step, ctx, job_env, files)
    return step_verdict(step, wf, ctx, proc)


def run_contained(cmd, cwd, env, ctx: Ctx, timeout_s: int,
                  seal_prefix=()) -> subprocess.CompletedProcess | None:
    """Run one step's process to its end inside its own container; None when it hit the limit."""
    child = spawn_contained(cmd, cwd, env, ctx.step_groups, seal_prefix=seal_prefix)
    try:
        out, err = child.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        # The whole container, so no backgrounded child keeps the pipes open; then
        # wait() without draining them, as subprocess.run did.
        try:
            stopped = kill_contained(child.step_group, hard=True)
        except ProcTableUnreadable:
            stopped = False  # the shell is still this mirror's own uncollected child
        if not stopped:
            child.kill()
        child.wait()
        forget_if_empty(ctx.step_groups, child.step_group)
        return None
    forget_if_empty(ctx.step_groups, child.step_group)
    return subprocess.CompletedProcess(cmd, child.returncode, out, err)


def take_command_files(step: dict, ctx: Ctx, job_env: dict, files: dict[str, Path],
                       pathsep: str = os.pathsep) -> None:
    """Carry what a step wrote to GITHUB_ENV, GITHUB_PATH and GITHUB_OUTPUT to later steps."""
    job_env.update(read_kv_file(files["GITHUB_ENV"]))
    for extra in (files["GITHUB_PATH"].read_text(encoding="utf-8").splitlines() if files["GITHUB_PATH"].exists() else []):
        # one entry per LINE, as GitHub reads it: the Mini's scratch path has spaces (16/10/2026)
        if not extra.strip():
            continue
        job_env["PATH"] = f"{extra}{pathsep}{job_env['PATH']}"
    if step.get("id"):
        ctx.outputs[step["id"]] = read_kv_file(files["GITHUB_OUTPUT"])
    files["GITHUB_OUTPUT"].write_text("", encoding="utf-8")


def step_verdict(step: dict, wf: dict, ctx: Ctx, proc: subprocess.CompletedProcess) -> tuple[str, str]:
    """(status, detail) for a step that ran to its end, with its whole output kept on disk."""
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-25:]
    # stderr is appended after stdout, so a noisy stderr pushes the runner's own
    # count lines out of the tail. Pin them back in, stripped of colour codes.
    counts = [re.sub(r"\x1b\[[0-9;]*m", "", ln).strip()
              for ln in (proc.stdout + proc.stderr).splitlines()
              if re.search(r"Test Files |^\s*(\x1b\[[0-9;]*m)*\s*Tests |^# (tests|pass|fail|skipped) |^Ran \d+ tests?"
                           r"|^\s*(\x1b\[[0-9;]*m)*\s*\d+ (passed|failed|skipped|flaky|did not run)\b", ln)]
    if counts:
        tail = ["[counts] " + c for c in counts] + tail
    # A 25-line tail is often all server noise, and on a PASS it can cut the very test a
    # reviewer must see named (Pi-Dev-Ops RA-7898 round 23: 13 passed, 12 named). Keep the
    # whole output on disk for every step, pass or fail.
    logs = STATE / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", f"{wf.get('name', '')}-{step.get('name', '')}").strip("-")[:80]
    full = logs / f"{ctx.values['github.sha'][:12]}-{slug}.log"
    full.write_text(proc.stdout + "\n--- stderr ---\n" + proc.stderr, encoding="utf-8")
    # The host question is asked first and of every step, whatever its exit code and whatever
    # the workflow does with a failure (continue-on-error, `|| true`, an `if` around the
    # call). A step that could not use Docker here did not do on this machine what it does
    # on GitHub, so neither a PASS nor a FAIL is this host's to give: unknown.
    fault = host_tool_fault(proc.stdout + proc.stderr)
    if fault:
        return "UNAVAILABLE-host", (
            f"this machine could not run the step: {fault}. Get Docker working here and "
            f"run the gate again.\nexit {proc.returncode} (full output: {full})\n" + "\n".join(tail))
    if proc.returncode != 0 and not step.get("continue-on-error"):
        return "FAIL", f"exit {proc.returncode} (full output: {full})\n" + "\n".join(tail)
    return "PASS", f"(full output: {full})\n" + "\n".join(tail)


def remap_env(env: dict, port_map: dict[int, int]) -> dict:
    """remap_ports over every value, plus bare `*PORT` values. A job that reaches its service
    through `PGPORT: 5432` names no `localhost:5432`, so URL rewriting alone left it on the host
    port; on 22/10/2026 pgtap-pilot reached Homebrew's postgres there ("pilot_shadow" missing)."""
    out = {}
    for k, v in env.items():
        v = remap_ports(v, port_map)
        if k.upper().endswith("PORT") and v.strip().isdigit() and int(v.strip()) in port_map:
            v = str(port_map[int(v.strip())])
        out[k] = v
    return out


def remap_ports(text: str, port_map: dict[int, int]) -> str:
    """Point `localhost:H` / `127.0.0.1:H` at the port a moved service really uses.

    One pass, each address looked up once: replacing port by port chained {5432: 5433,
    5433: 60000} into localhost:5432 -> 60000, the second service's port (review of
    94449682). draw_port also keeps every used port out of the keys, so a value that is
    rewritten twice (ctx.sub, then remap_env) does not move again either."""
    if not port_map:
        return text
    return re.sub(r"\b(localhost|127\.0\.0\.1):(\d+)\b",
                  lambda m: f"{m.group(1)}:{port_map.get(int(m.group(2)), m.group(2))}", str(text))


def loopback_port_free(port: int) -> bool:
    import socket
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Draws free_port() may take to find one port outside the excluded set. A host whose OS keeps
# handing back excluded ports fails with the reason instead of looping (review of 94449682:
# a loop of `while new in taken: new = free_port()` never ended when the OS kept answering
# the same port).
PORT_DRAW_LIMIT = 64


def draw_port(excluded) -> int:
    """The one owner of choosing a host port for the mirror: never a port in `excluded`, and
    at most PORT_DRAW_LIMIT draws. Every caller passes every port the job already names or
    uses, so a drawn port can never stand for another service (review of 94449682)."""
    excluded = {int(p) for p in excluded}
    for _ in range(PORT_DRAW_LIMIT):
        port = free_port()
        if port not in excluded:
            return port
    raise Unrunnable(f"no free host port outside the {len(excluded)} this job names or has "
                     f"used, after {PORT_DRAW_LIMIT} draws")


E2E_PORT_NAMES = ("E2E_PORT", "E2E_PORT_2", "E2E_PORT_3")


def e2e_port_env(env: dict, reserved=()) -> dict:
    """Free ports for the app servers a job's E2E tests start, one per name not already set.

    On GitHub each job has a whole machine, so a Playwright webServer on localhost:3000 always
    binds. On this Mac another session's dev server may hold it: on 19/11/2026 CARSI's
    e2e-tests failed twice ("http://localhost:3000 is already used") about 20 minutes into a
    receipt run, and waiting is a race because the Claude desktop app restarts its preview
    server. The mirror cannot move a port a repository hard-codes, so it offers these and the
    repository's Playwright config reads them with its own defaults. GitHub never sets them,
    so GitHub's runs are unchanged; a value already in `env` is kept.

    A port is never handed out if the job already names it. Rather than guess which values are
    ports (a whole-value match missed APP_URL=http://localhost:50102, review of b62ebf5a), every
    run of digits in every env value is reserved, plus `reserved` (a remapped service's host
    port, review r1 of 38b21382). Reserving a number that was not a port only costs a redraw.
    Limit: a port written only in a file or a command line is not seen here; it is the same
    bind race start_services already accepts."""
    out: dict = {}
    taken = {int(d) for v in env.values() for d in re.findall(r"\d+", str(v))}
    taken |= {int(p) for p in reserved}
    for name in E2E_PORT_NAMES:
        if env.get(name):
            continue
        port = draw_port(taken)
        taken.add(port)
        out[name] = str(port)
    return out


# Docker's own refusal to publish a host port, in the wordings seen so far. Group 1 is the port.
PORT_REFUSALS = (
    # Docker Desktop's forwarder (Windows/WSL, macOS): a port Windows has reserved, or one a
    # process outside the Linux VM holds. Seen on the PC 28-29/11/2026 (RA-8665).
    re.compile(r"ports are not available: exposing port \S+ \S*?:(\d+)\b"),
    # dockerd on Linux: its own allocator, and the userland proxy's bind.
    re.compile(r"Bind for \S*?:(\d+) failed: port is already allocated"),
    re.compile(r"listen \S+ \S*?:(\d+): bind: address already in use"),
)

# Total `docker run` attempts for one service while Docker keeps refusing host ports. On the
# PC 1960 of WSL's 28232 ephemeral ports were reserved by Windows (about 7%), so eight
# refusals in a row is about one run in a billion: a host that does that is broken, and the
# job fails with every port listed rather than drawing for ever.
REFUSED_PORT_ATTEMPTS = 8


def refused_host_port(stderr: str) -> int | None:
    """The host port Docker refused to publish, or None when the failure was something else."""
    for pattern in PORT_REFUSALS:
        m = pattern.search(stderr or "")
        if m:
            return int(m.group(1))
    return None


def start_services(job_id: str, job: dict, ctx: Ctx) -> list[str]:
    """Start each `services:` container with Docker, as the Actions runner does, and wait
    for its healthcheck. Raises Unrunnable with the reason when Docker cannot do it.

    A GitHub runner has nothing on the service's host port; this Mac may. On 15/10/2026
    Homebrew's postgresql@15 held 127.0.0.1:5432, Docker published 0.0.0.0:5432 beside it,
    and every `localhost:5432` step reached Homebrew's server (P1010, user denied). So a busy
    host port is moved to a free one, and ctx.sub rewrites `localhost:<port>` to match.

    Docker, not a bind test, decides whether a host port can be published. Under WSL the
    mirror's bind test runs in the Linux VM and cannot see a port Windows has reserved or a
    Windows process holds; free_port() draws from WSL's ephemeral range (32768-60999), which
    overlaps the Windows dynamic range where Hyper-V reserves blocks. On 28-29/11/2026 two
    RA-8665 receipt runs failed "cannot run locally" on 55865 and 55803, both inside the
    reserved block 55766-55865. So when Docker refuses a host port the mirror may move (any
    `host:container` spec, whether the workflow's own port or one drawn here), that port is
    drawn again by draw_port, never a refused port and never one any service of the job
    declares or already uses, up to REFUSED_PORT_ATTEMPTS runs in all. Each
    move is printed, and a service that still cannot start names every port tried.
    Named limit: a spec bound to an address (`127.0.0.1:5432:5432`) or with no host port is
    published as written, so a refusal there fails as before."""
    names: list[str] = []
    services = job.get("services") or {}
    # Every host port any service of this job declares, address-bound specs included. A port
    # drawn for one service must never be one of these, or `localhost:<it>` would be read as
    # the other service's address (review of 94449682).
    declared = {int(p.split(":")[-2]) for svc in services.values()
                for p in map(str, svc.get("ports") or [])
                if p.count(":") >= 1 and p.split(":")[-2].isdigit()}

    def used() -> set[int]:
        return declared | set(ctx.port_map) | set(ctx.port_map.values())

    try:
        for sid, svc in services.items():
            name = f"ci-mirror-{re.sub(r'[^a-z0-9]', '-', job_id.lower())}-{sid}-{os.getpid()}"
            head = ["run", "-d", "--rm", "--name", name]
            for k, v in (svc.get("env") or {}).items():
                head += ["-e", f"{k}={ctx.sub(v)}"]
            # (wanted host port or None when published as written, container side)
            specs: list[tuple[int | None, str]] = []
            for port in svc.get("ports") or []:
                host, sep, inner = str(port).rpartition(":")
                if sep and host.isdigit():
                    if not loopback_port_free(int(host)):
                        ctx.port_map[int(host)] = draw_port(used())
                    specs.append((int(host), inner))
                else:
                    specs.append((None, str(port)))
            tail = shlex.split(str(svc.get("options") or "")) + [ctx.sub(svc["image"])]
            refused: list[int] = []
            while True:
                args = list(head)
                for wanted, inner in specs:
                    published = inner if wanted is None else \
                        f"{ctx.port_map.get(wanted, wanted)}:{inner}"
                    args += ["-p", published]
                try:
                    proc = docker_call(args + tail, timeout=900)
                except Unrunnable as exc:
                    raise Unrunnable(f"service {sid} did not start: {exc}") from None
                if proc.returncode == 0:
                    break
                why = proc.stderr.strip()[-300:]
                port = refused_host_port(proc.stderr)
                wanted = next((w for w, _ in specs if w is not None
                               and ctx.port_map.get(w, w) == port), None)
                if port is not None and wanted is not None:
                    refused.append(port)
                tried = (f" (Docker refused host ports {', '.join(map(str, refused))})"
                         if refused else "")
                if wanted is None or len(refused) >= REFUSED_PORT_ATTEMPTS:
                    raise Unrunnable(f"service {sid} did not start{tried}: {why}")
                # A refused publish normally leaves nothing behind (--rm), but the next
                # attempt reuses the name, so make sure of it.
                stop_services([name])
                try:
                    new = draw_port(used() | set(refused))
                except Unrunnable as exc:
                    raise Unrunnable(f"service {sid} did not start{tried}: {exc}") from None
                ctx.port_map[wanted] = new
                print(f"ci_mirror: service {sid}: Docker refused host port {port} for "
                      f"{wanted}; trying {new}", file=sys.stderr)
            names.append(name)
            deadline = time.time() + 180
            while True:
                state = docker_call(
                    ["inspect", "-f",
                     "{{if .State.Health}}{{.State.Health.Status}}{{else}}running{{end}}", name],
                    timeout=60).stdout.strip()
                if state in ("healthy", "running"):
                    break
                if time.time() > deadline:
                    raise Unrunnable(f"service {sid} never became healthy (last: {state or 'gone'})")
                time.sleep(2)
    except Unrunnable:
        stop_services(names)
        raise
    return names


def stop_services(names: list[str]) -> None:
    if names:
        # -v: an explicit rm skips --rm's cleanup, so without it every postgres
        # service orphaned its data volume (584 of them, ~50 GB, 02/10/2026).
        try:
            docker_call(["rm", "-f", "-v", *names], timeout=300)
        except Unrunnable:
            pass  # no client or no answer: there is nothing left that this call could remove


# R1 (founder, 24/11/2026): the full suite is proven by GitHub's own required check on the
# exact pushed head, never by this mirror. Two shapes would otherwise let a local PASS stand in
# for it. A SHARDED job (`vitest --shard i/N` over a matrix): `first_matrix` runs only the first
# entry, so a local PASS would cover one shard and read as the whole job (RestoreAssist RA-8625
# splits unit tests 4 ways). And, when `issue` runs with --affected-tests, the job behind a
# declared full-suite check (`--full-suite-gap NAME`, from .github/pr-release-gate-full-suite)
# plus the matrix jobs it needs: the Mac ran the affected tests instead. Both are recorded as
# counted SKIP-test-gap rows marked `"partial": true`, and the report then says
# `"full_suite": false`. No local path can label them full.
SHARD_FLAG = re.compile(r"--shard\b")


def sharded_job(job: dict) -> bool:
    """True when a step splits the suite with `--shard` (vitest, jest, playwright), or the
    job's matrix has a key naming a shard. The second catches a split whose flag lives in a
    package.json script or an env var, where the step text never says `--shard`."""
    if any(SHARD_FLAG.search(str(step.get("run") or "")) for step in job.get("steps") or []):
        return True
    matrix = (job.get("strategy") or {}).get("matrix")
    return isinstance(matrix, dict) and any("shard" in str(k).lower() for k in matrix)


def only_test_steps(job: dict) -> bool:
    """True when every step that is not setup runs tests. A declared full-suite job that also
    holds other guards (a secret scan, a portability check) is run whole here instead: gapping
    it would drop those guards from the local run. That is the fail-safe direction."""
    for step in job.get("steps") or []:
        name = str(step.get("name") or step.get("uses") or "")
        if is_setup(step):
            continue
        if not runs_tests(step, name):
            return False
    return True


def job_display_name(job_id: str, job: dict) -> str:
    return str(job.get("name") or job_id)


def full_suite_gap_reason(wf: dict, job_id: str, job: dict, gaps) -> str | None:
    """Why this job is a partial (never full-suite) job here, or None."""
    if sharded_job(job):
        return ("PARTIAL: sharded test job (--shard); a local run would cover one shard of the "
                "matrix, so it is not run here and never counts as the full suite. Full-suite "
                "proof is GitHub's aggregate required check on the exact head")
    if not gaps:
        return None
    if job_display_name(job_id, job) in gaps and only_test_steps(job):
        return ("PARTIAL: affected tests ran locally instead of this full-suite job (R1); "
                "full-suite proof is GitHub's required check on the exact head")
    if (job.get("strategy") or {}).get("matrix"):
        for other_id, other in (wf.get("jobs") or {}).items():
            other = other or {}
            if job_display_name(other_id, other) in gaps and job_id in needs_names(other):
                return ("PARTIAL: matrix job behind the declared full-suite check "
                        f"{job_display_name(other_id, other)!r}; affected tests ran locally (R1)")
    return None


def full_suite_covered(results: list[dict]) -> bool:
    """False when any test job here was sharded or replaced by affected tests (R1)."""
    return not any(r.get("partial") for r in results)


def first_matrix(job: dict, ctx: Ctx) -> dict:
    matrix = ((job.get("strategy") or {}).get("matrix")) or {}
    if isinstance(matrix, str):
        raise Unrunnable("matrix is computed from an expression")
    pick = {k: v[0] for k, v in matrix.items() if isinstance(v, list) and v and k != "include"}
    return pick


def command_files_dir() -> Path:
    """A fresh directory for a job's GITHUB_ENV / GITHUB_OUTPUT / GITHUB_PATH /
    GITHUB_STEP_SUMMARY, at a path with no whitespace. GitHub's runners never put
    whitespace in those paths, so workflows redirect to them unquoted
    (`echo k=v >> $GITHUB_OUTPUT`, as GitHub's docs show), and bash refuses an unquoted
    redirect to a path with a space ("ambiguous redirect"). tempfile follows the gate
    shell's TMPDIR, and on the Mini that is a volume whose name has spaces: 4 Synthex
    steps failed that way in a run of 117 (17/10/2026, agent-pr-checks.yml,
    dependency-check.yml). The default temp dir when its path has no whitespace, else /tmp.
    Never the Mini's scratch_root(): both its volumes have a space in their names. Made by
    scratch_dir, so the job's end removes it and sweep_stale() knows a dead run's."""
    for parent in (tempfile.gettempdir(), "/tmp"):
        if not re.search(r"\s", parent):
            return Path(scratch_dir("ci-mirror-job-", root=parent))
    raise RuntimeError("no directory without whitespace for a job's command files: "
                       f"TMPDIR is {tempfile.gettempdir()!r}")


def command_files() -> dict[str, Path]:
    tmp = command_files_dir()
    files = {k: tmp / k for k in ("GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STEP_SUMMARY")}
    for f in files.values():
        f.write_text("", encoding="utf-8")
    return files


def run_job(wf_name: str, wf: dict, job_id: str, job: dict, root: Path, ctx: Ctx,
            exempts: list[dict], results: list[dict]) -> None:
    """Run one job. Every scratch dir it made -- its HOME, its GITHUB_* files, runtime
    shims -- is removed when it ends, however it ends, as GitHub discards a job's machine."""
    mark = len(_scratch)
    beat(f"set up job {wf_name} :: {job_id}")
    try:
        _run_job(wf_name, wf, job_id, job, root, ctx, exempts, results)
    finally:
        discard_scratch(mark)


def _run_job(wf_name: str, wf: dict, job_id: str, job: dict, root: Path, ctx: Ctx,
             exempts: list[dict], results: list[dict]) -> None:
    def record(step: str, status: str, detail: str = "", secs: float = 0.0) -> None:
        results.append({"workflow": wf_name, "job": job_id, "step": step, "status": status,
                        "detail": detail, "seconds": round(secs, 1)})
    start = len(results)
    ctx.job_failed = False
    ctx.host_blocked = None
    ctx.port_map = {}
    ctx.outputs = {}
    try:
        _run_job_body(wf_name, wf, job_id, job, root, ctx, exempts, results, record)
    finally:
        # Job-level outputs (`needs.<id>.outputs`) are captured here while
        # steps.*.outputs still live on ctx. The next job resets ctx.outputs
        # at start; do not wipe them here — callers (and tests) read step
        # outputs after run_job returns.
        record_job_need(ctx, job_id, job, results[start:])


def _run_job_body(wf_name: str, wf: dict, job_id: str, job: dict, root: Path, ctx: Ctx,
                  exempts: list[dict], results: list[dict], record) -> None:
    for need in needs_names(job):
        why = (ctx.job_needs.get(need) or {}).get("host_blocked")
        if why:
            # The needed job's outcome is unknown, so whether GitHub would run this job,
            # and what it would find, is unknown too: not a FAIL and not a skip. Checked
            # before `if:`, which may itself read needs.<job>.result.
            ctx.host_blocked = why
            return record("*", "UNAVAILABLE-host",
                          f"not attempted: needed job '{need}' could not run on this host "
                          f"({why}), so the result of this job is unknown")
    # GitHub's `if:` is the source of truth. An exemption never licenses an
    # inference about a job GitHub would not run: that is SKIP-filter, not exempt.
    if not ctx.condition(job.get("if")):
        return record("*", "SKIP-filter", f"job if: {job.get('if')}")
    partial = full_suite_gap_reason(wf, job_id, job, getattr(ctx, "full_suite_gaps", ()))
    if partial:
        for name, entry in unavailable_steps(exempts, wf_name, job_id, job):
            record(name, "UNAVAILABLE-host", entry["reason"])
        record("*", "SKIP-test-gap", partial)
        results[-1]["partial"] = True
        return None
    whole = exemption_entry(exempts, wf_name, job_id, "*")
    if whole and whole.get("kind") == "unavailable":
        # Unavailable is not a skip: the run cannot be green, so the test-gap
        # declaration rule -- which exists to stop an exempted test step riding along
        # inside a PASS -- has nothing left to protect here.
        return record("*", "UNAVAILABLE-host", whole["reason"])
    if whole:
        # Unavailable outranks every skip, at every granularity (review r1 of f214cdd0,
        # P1-WHOLE-JOB-EXEMPT-MASKS-HOST-UNAVAILABLE): this lookup was keyed by step "*",
        # so a step-level unavailable entry was never read here, the job was skipped
        # whole, and the run read PASS. Each step this host cannot attempt is recorded
        # as such before the exemption is applied, so the run stays UNPROVEN-HOST.
        for name, entry in unavailable_steps(exempts, wf_name, job_id, job):
            record(name, "UNAVAILABLE-host", entry["reason"])
        steps = [(st, str(st.get("name") or st.get("uses") or "")) for st in job.get("steps") or []]
        problem = exemption_problem(whole, steps)
        if problem:
            return record("*", "FAIL", problem)
        status = "SKIP-test-gap" if skipped_is_gap(whole, steps) else "SKIP-exempt"
        return record("*", status, whole["reason"])
    if job.get("container"):
        return record("*", "FAIL", "job runs inside a container image; exempt it with a reason")
    if job.get("uses"):
        return record("*", "FAIL", f"reusable workflow {job['uses']}; exempt it with a reason")
    if (wf_name, job_id) in getattr(ctx, "linux_jobs", ()):
        return run_linux_job(wf_name, wf, job_id, job, root, ctx, exempts, record)
    files = command_files()
    browser_copy = None
    try:
        ctx.matrix = first_matrix(job, ctx)
        env = base_env(root, ctx, files)
        ctx.job_home = env["HOME"]
        browsers = playwright_browsers(dict(os.environ), Path.home(), sys.platform) if job_uses_playwright(job) else None
        copy = clone_browsers(browsers, env["HOME"], sys.platform) if browsers else None
        browser_copy = ctx.browser_copy = copy
        if copy:
            env["PLAYWRIGHT_BROWSERS_PATH"] = copy
        ctx.env = env
        env.update({k: ctx.sub(v) for k, v in {**(wf.get("env") or {}), **(job.get("env") or {})}.items()})
    except Unrunnable as exc:
        drop_copy(browser_copy)
        return record("*", "FAIL", str(exc))
    try:
        services = start_services(job_id, job, ctx)
    except Unrunnable as exc:
        drop_copy(browser_copy)
        # start_services raises only for Docker work the mirror did itself, so the host
        # is the only question: whatever the failure said, it is not a verdict on the
        # change while Docker cannot be used here.
        fault = host_tool_fault(str(exc), own_docker_call=True)
        if fault:
            ctx.host_blocked = f"the service containers of job '{job_id}'"
            return record("*", "UNAVAILABLE-host",
                          f"this machine could not run the job's service containers: {fault}. "
                          f"Get Docker working here and run the gate again.\n{exc}")
        return record("*", "FAIL", f"cannot run locally: {exc}")
    env.update(remap_env(env, ctx.port_map))
    if job_uses_playwright(job):
        # After services, so a remapped service port is never handed out (review r1 of
        # 38b21382). Only for Playwright jobs, and a host that refuses loopback binds (a review
        # sandbox) keeps the repo's own default ports instead of failing every job. So does a
        # host where draw_port runs out of draws (Unrunnable): the services are already up, and
        # the repo's defaults are what GitHub uses.
        try:
            env.update(e2e_port_env(env, reserved=ctx.port_map.values()))
        except (OSError, Unrunnable):
            pass
    ctx.step_groups = []
    try:
        run_steps(wf_name, wf, job_id, job, root, ctx, exempts, env, files, None, record)
    finally:
        end_step_groups(ctx, record)
        stop_services(services)
        drop_copy(ctx.browser_copy)


def end_step_groups(ctx: Ctx, record) -> None:
    """Stop whatever a job's steps left running, and say so when that was not possible."""
    try:
        left = reap_groups(ctx.step_groups)
    except ProcTableUnreadable as exc:
        # A condition of this machine, not a result of the change under test: nothing
        # was signalled, and nothing is claimed about what the steps left behind.
        record("*", "UNAVAILABLE-host",
               "could not read this machine's process table, so what this job's steps "
               f"may have left running was neither checked nor signalled: {exc}")
    else:
        if left:
            record("*", "FAIL", f"could not stop process group(s) {left} that this "
                                "job's steps started; they are still running")


# ---- declared Linux jobs ----------------------------------------------------------
# UNI-4119, 19/12/2026: Restoration-World's CI downloads the Linux x86_64 Godot, so on macOS
# every step after the download ended "cannot execute binary file" (exit 126) and no change
# to that repo could earn a receipt. A job named under `linux_container` in either exemption
# file runs here inside one disposable linux/amd64 container instead of on this machine.
#
# It is not an exemption: every step still runs, and an exemption entry still means what it
# means. The entry names a job and nothing else. The image is chosen here, from the job's own
# `runs-on`, so a pull request cannot bring an image whose `bash` always succeeds. Nothing of
# this machine is mounted and none of its environment is passed in; the job gets the commit
# under test through its own checkout step, one commit deep, as GitHub's default gives it.
#
# What the container cannot do is refused (a FAIL with the reason), never skipped: any action
# but a plain actions/checkout, `services:`, another runner label, another shell.
#
# NAMED LIMITS. The image is GitHub's own self-hosted runner image: Ubuntu 24.04 with git,
# curl, unzip, jq and Python. The hosted `ubuntu-latest` is Ubuntu 26.04 (read from
# actions/runner-images on 26/12/2026) and has far more installed; no 26.04 runner image was
# found that day. A tool that is missing here fails the step, a false red; a difference
# between the two Ubuntu releases is seen only by GitHub's own check, which stays required.
# The container has the network, as a hosted runner has. Through Docker Desktop it can also
# open this machine's listening ports, as a step run on this machine already can.
LINUX_IMAGE = ("ghcr.io/actions/actions-runner@sha256:"  # linux/amd64 manifest, read 26/12/2026
               "f27b6b17cac3d21c17d5c04f785d5230fae2f5d728c1aecb2038bbcf2ad3eae7")
LINUX_RUNS_ON = ("ubuntu-latest", "ubuntu-24.04")
LINUX_LABEL = "ci-mirror-linux-job"
LINUX_HOME = "/home/runner"
LINUX_TEMP = f"{LINUX_HOME}/work/_temp"
LINUX_FILES = f"{LINUX_HOME}/work/_command_files"
LINUX_SHELLS = {None: UNSPECIFIED_SHELL, "bash": DEFAULT_SHELL, "sh": ["sh", "-e"], "python": ["python3"]}
LINUX_PULL_S = 1800
LINUX_ENTRY_KEYS = {"workflow", "job", "reason"}


def load_linux_jobs(root: Path) -> frozenset[tuple[str, str]]:
    """The (workflow, job) pairs either exemption file declares under `linux_container`."""
    jobs = set()
    for path in (root / EXEMPT_FILE, GLOBAL_EXEMPT_DIR / f"{repo_slug(root)}.json"):
        if not path.is_file():
            continue
        declared = json.loads(path.read_text(encoding="utf-8")).get("linux_container", [])
        if not isinstance(declared, list):
            raise SystemExit(f"{path}: linux_container is a list of jobs, not {declared!r}")
        for e in declared:
            # A stray space would name no job, and the job would quietly run on this machine.
            if not (isinstance(e, dict) and set(e) == LINUX_ENTRY_KEYS
                    and all(isinstance(v, str) and v and v == v.strip() for v in e.values())
                    and "*" not in e["workflow"] + e["job"]):
                raise SystemExit(f"{path}: a linux_container entry is exactly a workflow, a job "
                                 f"and a reason, each named in full: {e}")
            jobs.add((e["workflow"], e["job"]))
    return frozenset(jobs)


# Run inside the container with the commit as $1 and the repository as $2.
LINUX_CHECKOUT = """
git init -q .
git index-pack --stdin < /tmp/head.pack > /dev/null
echo "$1" > .git/shallow
git checkout -q --detach "$1"
git remote add origin "https://github.com/$2"
test "$(git rev-parse HEAD)" = "$1"
test -z "$(git status --porcelain)"
sudo rm -f /tmp/head.pack
"""


class LinuxJob:
    """One declared job's container: started, given the checkout, asked to run steps, removed."""

    def __init__(self, job_id: str, slug: str):
        self.name = f"ci-mirror-linux-{re.sub(r'[^a-z0-9]', '-', job_id.lower())}-{os.getpid()}"
        repo = slug.split("/")[-1] or "repo"
        self.workspace = f"{LINUX_HOME}/work/{repo}/{repo}"
        self.checked_out = False

    def ask(self, script: str, *args: str, timeout: float = 120, cwd: str = "/",
            feed: str | None = None) -> str:
        """The mirror's own call inside the container: its output, or Unrunnable."""
        got = docker_call(["exec", "-i", "-w", cwd, self.name, "sh", "-ec", script, "sh", *args],
                          timeout=timeout, feed=feed)
        if got.returncode:
            raise Unrunnable(f"the Linux container refused the mirror: {got.stderr.strip()[-300:]}")
        return got.stdout

    def start(self, job: dict, ctx: Ctx) -> dict:
        """Start it and return the environment its steps get."""
        runs_on = job.get("runs-on")
        runs_on = ctx.sub(runs_on) if isinstance(runs_on, str) else runs_on
        if runs_on not in LINUX_RUNS_ON:
            raise Unrunnable(f"declared as a Linux container job, but runs-on is {runs_on!r}; "
                             f"only {', '.join(LINUX_RUNS_ON)} can run in it")
        if job.get("services"):
            raise Unrunnable("a Linux container job cannot have services: here")
        if docker_call(["image", "inspect", LINUX_IMAGE], timeout=60).returncode:
            beat("pull the Linux job image", allow_s=LINUX_PULL_S)
            pulled = docker_call(["pull", "-q", "--platform", "linux/amd64", LINUX_IMAGE],
                                 timeout=LINUX_PULL_S)
            if pulled.returncode:
                raise Unrunnable(f"could not pull {LINUX_IMAGE}: {pulled.stderr.strip()[-300:]}")
        # It ends by itself after the longest job GitHub allows, so one whose mirror was
        # killed outright (no `finally`) is still removed.
        ran = docker_call(["run", "-d", "--rm", "--init", "--platform", "linux/amd64",
                           "--name", self.name, "--label", LINUX_LABEL,
                           LINUX_IMAGE, "sleep", str(GITHUB_DEFAULT_JOB_S)], timeout=300)
        if ran.returncode:
            raise Unrunnable(f"the Linux container did not start: {ran.stderr.strip()[-300:]}")
        machine = self.ask("uname -sm").strip()
        if machine != "Linux x86_64":
            raise Unrunnable(f"the container is {machine!r}, not Linux x86_64")
        self.ask('mkdir -p "$@"', self.workspace, LINUX_TEMP, LINUX_FILES)
        # In place on this job's own copy of the values (run_linux_job).
        ctx.values.update({"github.workspace": self.workspace, "runner.temp": LINUX_TEMP,
                           "runner.os": "Linux", "runner.arch": "X64"})
        return {**job_identity_env(ctx), "HOME": LINUX_HOME, "TERM": "dumb", "RUNNER_ARCH": "X64",
                "PATH": self.ask("printenv PATH").strip(), "GITHUB_WORKSPACE": self.workspace}

    def checkout(self, step: dict, root: Path, ctx: Ctx) -> str:
        """Answer a plain actions/checkout with the commit under test; anything else is refused."""
        action, _, ref = str(step["uses"]).partition("@")
        if action != "actions/checkout" or ref not in CHECKOUT_REFS or step.get("with") or self.checked_out:
            raise Unrunnable(f"{step['uses']} cannot run in the Linux container: only one plain "
                             "actions/checkout, with no inputs, is answered there")
        head = ctx.values["github.sha"]
        pack = Path(scratch_dir("ci-mirror-job-")) / "head.pack"
        # This commit's own objects and no history: a partial clone does not hold the older ones.
        try:
            names = git(root, "rev-list", "--objects", "--no-object-names", "--no-walk", head)
            with open(pack, "wb") as fh:
                stdin_bytes.run(["git", "-C", str(root), "pack-objects", "-q", "--stdout"], names,
                                check=True, stdout=fh, stderr=subprocess.PIPE)
        except subprocess.CalledProcessError as exc:
            why = exc.stderr if isinstance(exc.stderr, str) else exc.stderr.decode("utf-8", "replace")
            raise Unrunnable(f"could not read the commit under test: {why.strip()[-300:]}") from None
        pack.chmod(0o644)  # `docker cp` keeps the mode, and the job is another user there
        beat("copy the checkout into the Linux container")
        copied = docker_call(["cp", "-q", str(pack), f"{self.name}:/tmp/head.pack"], timeout=600)
        if copied.returncode:
            raise Unrunnable(f"could not copy the checkout in: {copied.stderr.strip()[-300:]}")
        beat("check the commit out in the Linux container")
        # LINUX_CHECKOUT writes .git/shallow so history ends at this commit, as the default
        # fetch-depth of 1 does: a step that needs older commits must fail here too.
        self.ask(LINUX_CHECKOUT, head, ctx.values["github.repository"], cwd=self.workspace, timeout=600)
        self.checked_out = True
        return f"commit {head[:12]} checked out in the Linux container ({LINUX_IMAGE})"

    def run_step(self, step: dict, job: dict, wf: dict, root: Path, ctx: Ctx, job_env: dict,
                 files: dict[str, Path], timeout_s: int) -> tuple[str, str]:
        shell = step_shell(step, job, wf)
        if shell not in LINUX_SHELLS:
            raise Unrunnable(f"shell {shell!r} is not available in the Linux container")
        wd = step_workdir(step, job, wf)
        cwd = posixpath.join(self.workspace, ctx.sub(wd)) if wd else self.workspace
        inside = {k: f"{LINUX_FILES}/{k}" for k in files}
        env = {**job_env, **{k: ctx.sub(v) for k, v in (step.get("env") or {}).items()}, **inside}
        script = f"{LINUX_FILES}/step"
        # Fresh command files for each step, as the runner gives it.
        self.ask('cat > "$1"; shift; for f in "$@"; do : > "$f"; done', script, *inside.values(),
                 feed=ctx.sub(step["run"]))
        cmd = ["docker", "exec", *(w for k, v in env.items() for w in ("-e", f"{k}={v}")),
               "-w", cwd, self.name, *LINUX_SHELLS[shell], script]
        proc = run_contained(cmd, root, dict(os.environ), ctx, timeout_s)
        if proc is None:
            # Ending the client leaves the step running in there, so the container goes; a
            # later `if: always()` step then fails and says why.
            self.close()
            return "FAIL", f"timed out after {timeout_s}s"
        if proc.returncode:
            fault = host_tool_fault("", own_docker_call=True)
            if fault:
                return "UNAVAILABLE-host", ("this machine could not run the step in its Linux "
                                            f"container: {fault}\nexit {proc.returncode}")
        for k, path in files.items():
            path.write_text(self.ask('cat "$1" 2>/dev/null || true', inside[k]), encoding="utf-8")
        take_command_files(step, ctx, job_env, files, pathsep=":")
        return step_verdict(step, wf, ctx, proc)

    def close(self) -> None:
        stop_services([self.name])


def run_linux_job(wf_name: str, wf: dict, job_id: str, job: dict, root: Path, ctx: Ctx,
                  exempts: list[dict], record) -> None:
    """_run_job_body for a job declared under `linux_container`."""
    host_values, ctx.values = ctx.values, dict(ctx.values)
    ctx.step_groups = []
    linux = LinuxJob(job_id, ctx.values["github.repository"])
    try:
        try:
            files = command_files()
            ctx.matrix = first_matrix(job, ctx)
            ctx.env = env = linux.start(job, ctx)
            env.update({k: ctx.sub(v) for k, v in {**(wf.get("env") or {}), **(job.get("env") or {})}.items()})
        except Unrunnable as exc:
            fault = host_tool_fault(str(exc), own_docker_call=True)
            if fault:
                ctx.host_blocked = f"the Linux container of job '{job_id}'"
                return record("*", "UNAVAILABLE-host",
                              f"this machine could not run the job's Linux container: {fault}. "
                              f"Get Docker working here and run the gate again.\n{exc}")
            return record("*", "FAIL", f"cannot run locally: {exc}")
        ctx.linux_ran = [*getattr(ctx, "linux_ran", ()), f"{wf_name} :: {job_id}"]
        run_steps(wf_name, wf, job_id, job, root, ctx, exempts, env, files, None, record, linux)
    finally:
        ctx.values = host_values
        end_step_groups(ctx, record)
        linux.close()


# ---- step containment -------------------------------------------------------------
# Each step runs inside its own container, so whatever it backgrounds (`npm run dev &`)
# can be reaped when the job ends. On GitHub each job's machine is discarded; here the
# next job shares this one (CCW-CRM 06/10/2026: security's dev server outlived its job
# and Next refused to start smoke-erp's in the same folder).
#
# POSIX: a new session, so the child's pid IS its process-group id and killpg reaches
# every descendant.
#
# A NUMBER IS NOT AN IDENTITY (UNI-3621, 28/11/2026). The system reissues a group's
# number once the group is empty and its leader collected. A 65-minute receipt run passed
# every step and then failed on "could not stop process group(s) [71535]": 71535 was by
# then a macOS preferences service of another account, started by launchd minutes after
# the step that had held the number ended. The same mistake had the mirror send TERM and
# KILL to whatever held a remembered number.
#
# So a step's group is recorded as a StepGroup: its number AND the mirror's own handle on
# the step's shell (the leader). No clock is compared, because any start time has a
# precision and two processes can share one (first review of this change: the start time
# ps prints is whole seconds). The identity is the kernel's own rule instead: a number is
# not reissued while its process is an uncollected child, and only this mirror can
# collect the shell. Before any signal and before any "still running" answer:
#   1. the shell is polled. Not yet collected: the number is still the step's, exactly,
#      and stays so until this mirror collects it, so a signal by number is safe.
#   2. then the process table is read. If the shell HAS been collected and a process
#      holds the number, that process got it after the collection, so it is a stranger:
#      the step's group is gone. Not alive, never signalled.
#   3. otherwise the group is alive when a process that has not finished is in it. A
#      finished, uncollected process is not: there is nothing left of it to stop (macOS
#      answers a signal to such a group with "operation not permitted", which the old
#      code read as alive).
# "Operation not permitted" is no longer an answer to "is it alive" at all; it only ever
# means a signal to a group known to be this step's was refused, and that group is then
# still in the table and reported, as before. A step that ends with nothing left is
# forgotten at once (forget_if_empty), so only groups that really hold a survivor are
# carried to the end of the job. A process table that cannot be read stops everything:
# no signal is sent, and the job row is UNAVAILABLE-host.
#
# NAMED LIMIT. When the shell is collected, nothing holds number N as a process, and
# group N still has running members, those members are taken as the step's. While the
# step's own survivors are in group N that is exact (a number in use as a group is not
# reissued). To be someone else's, the step's group must first empty while still
# recorded (so only between a step's last survivor exiting and the end of that job), N
# must be reissued to a process that makes its own group, starts children in it and
# exits, all inside that window. A group has no identity of its own to check, so this is
# not detected. In that same collected state the table is read a moment before the
# signal is sent, not atomically with it.
#
# Windows has nothing of that shape. CREATE_NEW_PROCESS_GROUP only changes where Ctrl-C
# and Ctrl-Break are delivered, and `taskkill /T` walks parent-child links, so anything
# whose parent has already exited escapes it. The only containment that holds a whole
# tree there is a Job Object: a process in a job cannot leave it, every process it
# creates joins it, and TerminateJobObject ends all of them at once whatever their
# parentage. That is the ownership RestoreAssist's lane gate names when it refuses win32
# "without Job Object ownership".
#
# RESIDUAL RACE, stated rather than hidden. The job is assigned immediately after
# CreateProcess returns, not before: Popen does not expose the child's thread handle, so
# CREATE_SUSPENDED cannot be resumed without reimplementing the spawn. A grandchild
# started in the microseconds before assignment would be outside the job. The child is a
# shell that has not finished loading in that window, so this has never been observed --
# but it is a hole, not a proof.
#
# FAIL CLOSED. Every Win32 call here is checked, and a failure raises Unrunnable, which
# run_steps records as a step FAIL with the reason. A step that cannot be contained is
# never run uncontained and never reported as a pass.
_WIN_JOBS: dict[int, int] = {}  # Windows only: child pid -> job object HANDLE

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _JOB_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_BASIC_ACCOUNTING_INFORMATION = 1
    _JOB_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_int64),
                    ("TotalKernelTime", ctypes.c_int64),
                    ("ThisPeriodTotalUserTime", ctypes.c_int64),
                    ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                    ("TotalPageFaultCount", wintypes.DWORD),
                    ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD),
                    ("TotalTerminatedProcesses", wintypes.DWORD)]

    def _win_fail(call: str) -> None:
        raise Unrunnable(f"{call} failed on this Windows host "
                         f"(GetLastError {ctypes.get_last_error()}); a step that cannot "
                         "be contained in a Job Object is not run uncontained")

    def _win_new_job() -> int:
        """A job that kills everything left in it when the last handle closes, so a
        crashed mirror cannot leak a step's dev server either."""
        job = _k32.CreateJobObjectW(None, None)
        if not job:
            _win_fail("CreateJobObjectW")
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_LIMIT_KILL_ON_JOB_CLOSE
        if not _k32.SetInformationJobObject(job, _JOB_EXTENDED_LIMIT_INFORMATION,
                                            ctypes.byref(info), ctypes.sizeof(info)):
            _k32.CloseHandle(job)
            _win_fail("SetInformationJobObject")
        return job

    def _win_assign(job: int, handle: int) -> None:
        if not _k32.AssignProcessToJobObject(job, handle):
            _k32.CloseHandle(job)
            _win_fail("AssignProcessToJobObject")

    def _win_active(job: int) -> int:
        acct = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
        if not _k32.QueryInformationJobObject(job, _JOB_BASIC_ACCOUNTING_INFORMATION,
                                              ctypes.byref(acct), ctypes.sizeof(acct), None):
            # A refused query is not an answer. Reported as still alive, which makes the
            # job FAIL rather than quietly passing over processes it could not see.
            return 1
        return int(acct.ActiveProcesses)


class ProcTableUnreadable(Exception):
    """This machine's process table could not be read, so no group can be checked."""


class ProcRow(NamedTuple):
    pgid: int
    state: str  # ps `stat` or /proc state; a leading Z (or X) is finished, not running


class StepGroup(int):
    """A step's container: the leader's process number and the mirror's own handle on
    that leader (`child`, a Popen). An int, so it reads and reports as before."""

    def __new__(cls, pid: int, child=None):
        group = super().__new__(cls, pid)
        group.child = child
        return group


def _parse_ps(text: str) -> dict[int, ProcRow]:
    """Rows of `ps -o pid= -o pgid= -o stat=`. A row that cannot be read is an error,
    never skipped: a skipped row is a process this mirror cannot see."""
    table: dict[int, ProcRow] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        try:
            if len(parts) != 3:
                raise ValueError(line)
            table[int(parts[0])] = ProcRow(int(parts[1]), parts[2])
        except ValueError:
            raise ProcTableUnreadable(f"unreadable ps row {line!r}") from None
    if not table:
        raise ProcTableUnreadable("ps listed no processes")
    return table


def _parse_proc_stat(text: str) -> ProcRow:
    """One Linux /proc/<pid>/stat. The command name may hold spaces and brackets, so
    fields are counted from the last `)`: state, ppid, pgrp."""
    fields = text[text.rfind(")") + 1:].split()
    try:
        return ProcRow(int(fields[2]), fields[0])
    except (IndexError, ValueError):
        raise ProcTableUnreadable(f"unreadable /proc stat {text[:80]!r}") from None


def _read_proc_table() -> dict[int, ProcRow]:
    if sys.platform.startswith("linux"):
        table: dict[int, ProcRow] = {}
        try:
            names = os.listdir("/proc")
        except OSError as exc:
            raise ProcTableUnreadable(f"/proc: {exc}") from None
        for name in names:
            if not name.isdigit():
                continue
            try:
                text = Path("/proc", name, "stat").read_text(encoding="utf-8")
            except (FileNotFoundError, ProcessLookupError):
                continue  # ended between the listing and the read: it is not running
            except OSError as exc:
                raise ProcTableUnreadable(f"/proc/{name}/stat: {exc}") from None
            table[int(name)] = _parse_proc_stat(text)
    else:
        ps = "/bin/ps" if os.path.exists("/bin/ps") else "ps"
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}
        try:
            run = subprocess.run([ps, "-A", "-o", "pid=", "-o", "pgid=", "-o", "stat="],
                                 capture_output=True, text=True, timeout=20, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProcTableUnreadable(f"ps: {exc}") from None
        if run.returncode != 0:
            raise ProcTableUnreadable(f"ps exited {run.returncode}: {run.stderr.strip()[:200]}")
        table = _parse_ps(run.stdout)
    # Positive control: a table that does not show this very process, in its own group,
    # is not a table to act on.
    me = table.get(os.getpid())
    if me is None or me.pgid != os.getpgrp():
        raise ProcTableUnreadable("the process table does not show this process correctly")
    return table


def _proc_table() -> dict[int, ProcRow]:
    """Every process on this machine: number -> (group, state). One retry, then
    ProcTableUnreadable; never a partial or guessed answer."""
    try:
        return _read_proc_table()
    except ProcTableUnreadable:
        time.sleep(0.2)
        return _read_proc_table()


def _alive_now(groups: list[StepGroup]) -> list[StepGroup]:
    """The groups that still hold a running process of the step that started them. See
    "A NUMBER IS NOT AN IDENTITY" above; the order here, poll then table, is the rule."""
    if os.name == "nt":
        return [g for g in groups if _WIN_JOBS.get(g) is not None and _win_active(_WIN_JOBS[g]) > 0]
    uncollected = []
    for group in groups:
        child = getattr(group, "child", None)
        if not isinstance(group, StepGroup) or child is None:
            raise TypeError(f"process group {group!r} carries no handle on its leader; a "
                            "bare number is not an identity and is never checked or signalled")
        uncollected.append(child.poll() is None)
    table = _proc_table()
    alive = []
    for group, held in zip(groups, uncollected):
        if not held and int(group) in table:
            continue  # collected before the table was read, so this holder is a stranger
        if any(row.pgid == int(group) and row.state[:1] not in ("Z", "X") for row in table.values()):
            alive.append(group)
    return alive


def forget_if_empty(step_groups: list[StepGroup], group: StepGroup) -> None:
    """Drop a finished step's group when nothing of it is still running, so its number is
    not remembered after the system is free to reissue it. A group with a survivor, and
    any group while the table cannot be read, stays recorded for the end of the job."""
    if os.name == "nt":
        return  # the Job Object handle is the identity there, and is closed at job end
    try:
        if _alive_now([group]):
            return
    except ProcTableUnreadable:
        return
    step_groups[:] = [g for g in step_groups if g is not group]


def spawn_contained(cmd, cwd, env, step_groups: list[StepGroup], seal_prefix=()):
    """Start `cmd` inside its own container and record it in `step_groups` before this
    returns, so no interrupt can leave a container nobody reaps. The record is also set
    on the returned child as `step_group`. `seal_prefix` (account_seal, macOS only) goes in
    front of the command; sandbox-exec replaces itself with it, so the group is unchanged."""
    if os.name == "nt":
        job = _win_new_job()
        try:
            child = subprocess.Popen(
                cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        except BaseException:
            _k32.CloseHandle(job)
            raise
        try:
            _win_assign(job, int(child._handle))
        except BaseException:
            # The child is already running; "never run uncontained" means it does not keep
            # running either.
            child.kill()
            child.wait()
            raise
        _WIN_JOBS[child.pid] = job
        child.step_group = StepGroup(child.pid, child)
        step_groups.append(child.step_group)
        return child

    # SIGINT and every cleanup signal (on POSIX SIGTERM and SIGHUP; all three end the run,
    # install_signal_handlers) are held from launch until the group is recorded, so an
    # interrupt cannot land in between and leave a group nobody reaps (review of 81956f31:
    # SIGHUP was not held); the child gets the original mask back before exec. It also gets
    # SIGINT at its default, as a runner step does: a mirror launched with `nohup ... &`
    # inherits SIGINT ignored, which survives exec, and a step's own Ctrl-C tests then fail
    # (Pi-Dev-Ops, 22/10/2026).
    # Last, after every PATH writer (see SUDO_REFUSAL), and before signals are held, so
    # a failure to write the refusal cannot leave the caller's signals blocked.
    env = with_sudo_refused(env)
    if seal_prefix:
        # sandbox-exec reports a missing program as its own exit 71; callers expect the
        # FileNotFoundError Popen raises. It still searches PATH itself, inside the seal.
        if not shutil.which(cmd[0], path=env.get("PATH")):
            raise FileNotFoundError(cmd[0])
        cmd = [*seal_prefix, *cmd]
    held = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, *cleanup_signals()})

    def child_signals() -> None:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        signal.signal(signal.SIGQUIT, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_SETMASK, held)

    try:
        child = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True, preexec_fn=child_signals)
        child.step_group = StepGroup(child.pid, child)
        step_groups.append(child.step_group)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
    return child


def kill_contained(group: StepGroup, hard: bool) -> bool:
    """End a recorded container. POSIX: SIGTERM, or SIGKILL when `hard`, and only after
    the process table shows the group is still the one this step started. Windows: a Job
    Object has one ending, so the soft pass and the hard pass are the same call. Returns
    False when nothing was signalled or the kill could not be delivered, so the caller
    can fall back to the child alone -- a refused signal never counts as success."""
    if os.name == "nt":
        job = _WIN_JOBS.get(group)
        if job is None:
            return False
        if not _k32.TerminateJobObject(job, 1):
            print(f"ci_mirror: TerminateJobObject failed for pid {group} "
                  f"(GetLastError {ctypes.get_last_error()})", file=sys.stderr)
            return False
        return True
    if not _alive_now([group]):
        return False
    try:
        os.killpg(int(group), signal.SIGKILL if hard else signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _group_alive(group: StepGroup) -> bool:
    return bool(_alive_now([group]))


def _still_alive(groups: list[StepGroup], secs: float) -> list[StepGroup]:
    deadline = time.time() + secs
    live = _alive_now(groups)
    while live and time.time() < deadline:
        time.sleep(0.1)
        live = _alive_now(live)
    return live


def reap_groups(groups: list[StepGroup], grace_s: float = 5.0) -> list[StepGroup]:
    """SIGTERM every process group a job's steps started and that is still running, then
    SIGKILL what is left after `grace_s`. Only groups this mirror created, and that are
    still the groups it created, are touched. Returns the groups still alive afterwards;
    a signal that was refused does not count as success. Raises ProcTableUnreadable,
    having signalled nothing further, when this machine's process table cannot be read.
    The list is emptied either way."""
    try:
        for group in _alive_now(list(groups)):
            kill_contained(group, hard=False)
        live = _still_alive(list(groups), grace_s)
        for group in live:
            kill_contained(group, hard=True)
        left = _still_alive(live, 2.0)
        if os.name == "nt":
            # Close the job of every container that is gone. A job whose processes outlived
            # the kill keeps its handle open on purpose: KILL_ON_JOB_CLOSE then ends them
            # when this mirror exits, and `left` still reports them honestly as not stopped.
            for group in list(groups):
                if group not in left:
                    job = _WIN_JOBS.pop(group, None)
                    if job is not None:
                        _k32.CloseHandle(job)
        return left
    finally:
        groups.clear()


GITHUB_DEFAULT_JOB_S = 360 * 60  # docs.github.com: jobs.<job_id>.timeout-minutes, default 360
STEP_FLOOR_S = 30 * 60
UNMEASURED_STEP_S = 120 * 60


def step_limit_s(job: dict, measured: float | None) -> tuple[int, bool]:
    """(limit in seconds, whether GitHub enforces the same limit) for one step.

    UNI-3575, 26/11/2026: the mirror killed every step of a job with no `timeout-minutes` at
    a fixed 30 minutes and called it a check GitHub would fail. GitHub allows 360, so a
    healthy 33-minute suite was refused a receipt. Founder rule 8: a long check's limit is
    about twice its last measured run. A declared limit is used as declared."""
    declared = job.get("timeout-minutes")
    if declared:
        return int(declared) * 60, True
    if measured is None:
        return UNMEASURED_STEP_S, False
    return int(min(GITHUB_DEFAULT_JOB_S, max(STEP_FLOOR_S, 2 * measured))), False


def timeout_detail(limit_s: int, declared: bool, measured: float | None) -> str:
    if declared:
        return f"timed out after {limit_s}s (the job's timeout-minutes; GitHub enforces it too)"
    basis = f"twice the last passing run of {int(measured)}s" if measured else "no passing run measured yet"
    return (f"stopped after {limit_s}s ({basis}). The job declares no timeout-minutes, so GitHub "
            f"would allow 360 minutes: treat this as a hang or an overloaded host to diagnose, "
            f"not a GitHub verdict. If the step is genuinely slower now, declare timeout-minutes.")


def measured_duration(path: Path, key: str) -> float | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError, AttributeError):
        return None
    return float(value) if isinstance(value, (int, float)) else None


def remember_duration(path: Path, key: str, secs: float) -> None:
    """Best effort: the history only sizes future limits. A failed write leaves the old
    limit in force and is said on stderr; it never fails the mirror."""
    try:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            data = {}
        data[key] = round(secs, 1)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        # Owner-only from creation, so no reader ever sees a wider file (review of 1c5cb5e4).
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)  # a leftover tmp from a crashed run keeps its old mode otherwise
            os.write(fd, json.dumps(data, indent=1, sort_keys=True).encode())
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError as exc:
        print(f"ci_mirror: could not record step duration ({exc}); limits stay as they were",
              file=sys.stderr)


def durations_path() -> Path:
    return STATE / "step-durations.json"  # read at call time so a test that moves STATE moves it


def duration_key(root: Path, wf_name: str, job_id: str, name: str) -> str:
    try:
        origin = git(root, "config", "--get", "remote.origin.url")
    except (OSError, subprocess.CalledProcessError):
        origin = ""
    # Only a hash is stored: the origin URL can carry a token (https://user:token@host), and
    # nothing in the history needs to be readable, only matched (review of 1c5cb5e4, P1).
    ident = f"{origin or root.resolve()}|{wf_name}|{job_id}|{name}"
    return hashlib.sha256(ident.encode()).hexdigest()


def run_steps(wf_name, wf, job_id, job, root, ctx, exempts, env, files, timeout_s, record,
              linux: LinuxJob | None = None) -> None:
    """timeout_s: None sizes each step's limit from the job and its measured history
    (step_limit_s). A number is a fixed per-step limit chosen by the caller (tests).
    linux: the container of a declared Linux job, which then runs every step."""
    ctx.job_failed = False
    ctx.python_venv = None
    # set by this job's checkout steps (follow_checkout)
    ctx.origin_stand_in = ctx.origin_include = None
    ctx.origin_signed_in = False
    def record_step(name, status, detail="", secs=0.0):
        if status == "FAIL":
            ctx.job_failed = True
        record(name, status, detail, secs)
    blocked_by = None  # the step this host could not run (host_tool_fault), if any
    for i, step in enumerate(job.get("steps") or []):
        name = step_name(step, i)
        start = time.time()
        if blocked_by:
            # What an unattempted step left behind is unknown, so nothing after it can be
            # run for a verdict: not a FAIL, and not "GitHub would skip it" either.
            record_step(name, "UNAVAILABLE-host",
                        f"not attempted: step '{blocked_by}' could not run on this host, "
                        "so the result of this later step is unknown")
            continue
        try:
            # First, for every checkout step whatever the mirror then does with it: one it
            # cannot vouch for (an `if:`, say) removes an earlier sign-in.
            note = follow_checkout(step, job, wf, root, ctx) if linux is None else ""
            # Evaluate GitHub's `if:` before any exemption. A step GitHub would
            # skip is SKIP-filter; never record it as exempt and never treat it
            # as a producer of anything downstream.
            if not ctx.condition(step.get("if")):
                record_step(name, "SKIP-filter", "an earlier step failed" if ctx.job_failed else f"if: {step.get('if')}")
                continue
            entry = exemption_entry(exempts, wf_name, job_id, name, step)
            if entry and entry.get("kind") == "unavailable":
                record_step(name, "UNAVAILABLE-host", entry["reason"])
                continue
            if entry:
                problem = exemption_problem(entry, [(step, name)])
                if problem:
                    record_step(name, "FAIL", problem)
                else:
                    record_step(name, "SKIP-test-gap" if skipped_is_gap(entry, [(step, name)])
                                else "SKIP-exempt",
                                entry["reason"])
                continue
            if linux is not None and step.get("uses"):
                record_step(name, "SKIP-setup", linux.checkout(step, root, ctx), time.time() - start)
            elif str(step.get("uses", "")).split("@")[0] in ARTIFACT_USES:
                status, detail = emulate_artifact_step(step, wf_name, root, ctx)
                record_step(name, status, detail, time.time() - start)
            elif step.get("uses"):
                warn = check_runtime(step, ctx, env)
                if not is_setup(step):
                    raise Unrunnable(f"third-party action {step['uses']} cannot run locally")
                record_step(name, "WARN-runtime" if warn else "SKIP-setup", warn or note)
            elif linux is None and fetches_present_head(step, job, wf, root, ctx, env):
                record_step(name, "SKIP-setup", "the PR head commit is already in this repository")
            elif linux is None and is_setup(step) and not installs_browsers(step, ctx) \
                    and not needs_install(step, job, wf, root, ctx):
                # Skipped only when skipping drops nothing. Otherwise refused, never run:
                # setup runs on this shared machine, not a fresh runner (review of
                # 137d94a3: `corepack enable && ...`, `npm install -g ... && ...`).
                if not (plain_setup(step, ctx) and step_shell(step, job, wf) in (None, "bash")
                        and all(dir_exists(d) for d in step_dirs(step, job, wf, root, ctx))):
                    raise Unrunnable("this setup step is more than plain setup commands, or runs "
                                     "in another shell or a missing directory; the mirror "
                                     "skips setup, and running it could change this machine. "
                                     "Split it so the setup line stands alone, or exempt it")
                record_step(name, "SKIP-setup")
            else:
                # A Linux job's setup steps all run: its container is a fresh machine.
                if linux is None and is_setup(step) and not installs_browsers(step, ctx) \
                        and not plain_setup(step, ctx):
                    # An install that has to run (no node_modules, or a job venv) still
                    # runs only as whole plain setup commands. needs_install and
                    # BROWSER_INSTALL search for words anywhere in the text, so
                    # `echo npm install && ...` would otherwise reach the real shell
                    # (review of 3b63c52b).
                    raise Unrunnable("this setup step is more than plain setup commands, so "
                                     "running it could do more than install. Split the install "
                                     "line so it stands alone, or exempt it")
                if linux is None and is_setup(step) and ctx.python_venv is None \
                        and HOST_PIP.search(str(step["run"])):
                    raise Unrunnable("this setup step runs pip with no job venv (setup-python), "
                                     "so it would install into this machine's Python. Split it "
                                     "or exempt it")
                shared = browser_install_env(ctx, env) if linux is None and installs_browsers(step, ctx) else {}
                # A caller-fixed limit (tests) neither reads nor writes the host's history,
                # so a test run never resizes a real receipt's limits.
                key = duration_key(root, wf_name, job_id, name) if timeout_s is None else None
                measured = measured_duration(durations_path(), key) if key else None
                limit_s, declared = ((int(timeout_s), True) if timeout_s is not None
                                     else step_limit_s(job, measured))
                if linux is None:
                    refresh_origin_stand_in(root, ctx)
                    place_checkout_sign_in(ctx)
                beat(f"step {job_id} :: {name}", allow_s=limit_s)
                status, detail = (run_step(step, job, wf, root, ctx, env, files, limit_s, shared)
                                  if linux is None else
                                  linux.run_step(step, job, wf, root, ctx, env, files, limit_s))
                beat(f"after step {job_id} :: {name}")
                if status == "FAIL" and detail == f"timed out after {limit_s}s":
                    detail = timeout_detail(limit_s, declared, measured)
                if shared and "PLAYWRIGHT_BROWSERS_PATH" not in (step.get("env") or {}) \
                        and status == "PASS":
                    # the shared cache changed under the job's copy; a failed re-copy is
                    # the machine's fault, not the tests'. Not when the browsers went to
                    # a path the workflow or step chose: the job never reads the copy.
                    problem = refresh_browser_copy(ctx, env)
                    if problem:
                        status, detail = "FAIL", problem
                record_step(name, status, detail, time.time() - start)
                if status == "UNAVAILABLE-host":
                    blocked_by = name
                    ctx.host_blocked = f"step '{name}' of job '{job_id}'"
                if status == "PASS" and key:
                    remember_duration(durations_path(), key, time.time() - start)
                if git(root, "rev-parse", "--is-shallow-repository") == "true":
                    # When the stand-in answered the step's fetch, it answers the repair too:
                    # the host may have no sign-in for the real origin (UNI-3697, over SSH),
                    # and a failed repair leaves every worktree of the repository shallow.
                    args, extra = own_git_sign_in(ctx)
                    fetched = subprocess.run(["git", *args, "fetch", "-q", "--unshallow",
                                              "origin"], cwd=root, capture_output=True,
                                             text=True, env={**os.environ, **extra})
                    if git(root, "rev-parse", "--is-shallow-repository") == "true":
                        # git's own words are the only thing that says what to fix; a bare
                        # "--unshallow failed" sent reviewers back to rerun it blind.
                        why = (fetched.stderr or fetched.stdout or "").strip()
                        raise Unrunnable("this step made the clone shallow and --unshallow failed"
                                         + (f": {why.splitlines()[-1][:300]}" if why else ""))
        except Unrunnable as exc:
            record_step(name, "FAIL", f"cannot run locally: {exc}")


MIN_FREE_ENV = "PR_RELEASE_GATE_MIN_FREE_GB"
DEFAULT_MIN_FREE_GB = 20.0  # same rule and reasoning as pr_release_gate.DEFAULT_MIN_FREE_GB


def disk_floor_problem(paths: list[Path]) -> str | None:
    """pr_release_gate.disk_floor_problem's twin. The gate runs this file as a subprocess,
    and the mirror is also run standalone, so each refuses on its own (RA-7876)."""
    raw = os.environ.get(MIN_FREE_ENV)
    try:
        floor = DEFAULT_MIN_FREE_GB if raw is None else float(raw)
    except ValueError:
        floor = float("nan")
    free = float("inf")
    for path in paths:
        probe = Path(path).expanduser().resolve()
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        free = min(free, shutil.disk_usage(probe).free / 1e9)
    if not (floor == floor and floor != float("inf")) or floor < 0:
        return (f"{MIN_FREE_ENV}={raw!r} is not a usable floor (a finite number of GB >= 0; "
                "0 disables it). Refusing rather than guessing.")
    if free < floor:
        return (f"only {free:.1f} GB free, below the {floor:g} GB floor ({MIN_FREE_ENV}). "
                "A mirror that starts this low dies mid-way, as on 02/10/2026; free space first.")
    return None


# The machine-wide lock (22/10/2026). Every release gate on the Mac runs this file and one
# flock serialises them all. `lsof` that day showed nine processes on it: two `--help`
# calls blocked 39 min and 1 h 46 min, six runs behind a holder 1 h 16 min into a Synthex
# suite, and nothing saying so -- Phill noticed before any agent did. The flock stays the
# only thing that excludes; in front of it sits a queue of ticket files, so the order is
# explicit and each waiter can say where it stands and who it is waiting for.
#
# Each waiter holds an flock on its own ticket for as long as it lives. A ticket whose
# flock can be taken belongs to a process that is gone, SIGKILL included, and is removed;
# a pid check would be fooled by pid reuse and would drop a stopped-but-alive waiter.
# A mirror without this code (an older copy on another branch) still takes the bare flock:
# it can go ahead of the queue, but it can never run alongside another mirror.
QUEUE_POLL_ENV, DEFAULT_QUEUE_POLL_S = "CI_MIRROR_QUEUE_POLL_S", 0.5
QUEUE_REFRESH_ENV, DEFAULT_QUEUE_REFRESH_S = "CI_MIRROR_QUEUE_REFRESH_S", 60.0
# Past this many minutes, a holder's run and a waiter's own wait are each warned about on
# every refresh. 330 reports on the Mini, 22/10/2026: p50 6.7 min, p99 52 min, max 85 min,
# so about 1 run in 100 trips it legitimately. A warning, never a kill: the holder is
# another session's release, and only that session (or Phill) may stop it.
WARN_MIN_ENV, DEFAULT_WARN_MIN = "CI_MIRROR_WARN_MIN", 60.0
# Slots (20/11/2026). One lock meant one mirror per machine, and on 19-20/11 RestoreAssist
# PRs waited hours behind each other's mirrors on a 10-core Mini that had room for more.
# The lock is now SLOTS lock files; the queue still decides who goes next, and the first in
# line takes any free slot. Slot 0 is the old `.mirror.lock`, so an older copy of this file
# still excludes against one slot. Every run already has its own scratch, pid-named Docker
# services and remapped ports; the one thing two runs must not share is a worktree (each
# removes the ignored files it made), so a run never starts beside one in its own repo.
# Default: a third of the cores, at most 3 (3 on the Mini). CI_MIRROR_SLOTS=1 restores
# one-at-a-time.
SLOTS_ENV, MAX_SLOTS = "CI_MIRROR_SLOTS", 16
_held_lock = None
_held_slot = None
# Windows has no flock. `msvcrt.locking` gives the two properties the queue actually needs:
# one holder at a time, and the kernel drops the lock when that holder dies however it dies,
# TerminateProcess included -- so a ticket whose lock can be taken still means an owner that
# is gone. Its locks are per handle, like flock's, so the probe on another waiter's ticket
# means the same thing on both.
#
# The locked byte sits far past any ticket's content on purpose. Windows file locks are
# MANDATORY, not advisory: a reader gets ERROR_LOCK_VIOLATION on a locked region, so locking
# byte 0 would have made a live waiter's ticket unreadable and `_queue_ahead` would have
# reported "{}" instead of the pid and repo it is there to name.
_LOCK_BYTE = 1 << 30


def _try_lock(handle) -> bool:
    """Take an exclusive lock on `handle` without waiting. True if this process now holds it.

    False means a live process holds it, and the queue reads that two ways: "wait" for the
    mirror lock, and "its owner is still alive" for another waiter's ticket."""
    if os.name == "posix":
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    pos = handle.tell()
    handle.seek(_LOCK_BYTE)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False
    finally:
        # The lock is on the handle, not on the position, so putting the position back
        # leaves the lock held and the caller's next read where it expected to be.
        handle.seek(pos)


def _try_lock_shared(handle) -> bool:
    """`_try_lock`, but taking a shared lock where the platform has one: used only to ask
    whether a ticket's owner is still alive, never to exclude anyone.

    Windows has no shared mode -- its `LK_RLCK` is documented as the same call as
    `LK_LOCK` -- so there an exclusive try answers the same question. On POSIX this stays
    byte-for-byte the `LOCK_SH | LOCK_NB` the queue has always used."""
    if os.name == "posix":
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    return _try_lock(handle)


def _lock(handle) -> None:
    """Take an exclusive lock on `handle`, waiting for as long as it takes. Only the queue's
    own short critical sections wait here. The mirror lock itself never does: a waiter has to
    stay able to report where it stands and who it is waiting for."""
    if os.name == "posix":
        fcntl.flock(handle, fcntl.LOCK_EX)
        return
    while not _try_lock(handle):
        time.sleep(0.05)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = float("nan")
    if value == value and 0 < value < float("inf"):
        return value
    print(f"ci_mirror: {name}={raw!r} is not a number > 0; using {default:g}", file=sys.stderr)
    return default


def _queue_dir() -> Path:
    return STATE / "queue"


def _slot_count() -> int:
    default = max(1, min(3, (os.cpu_count() or 1) // 3))
    raw = os.environ.get(SLOTS_ENV)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if 1 <= value <= MAX_SLOTS:
        return value
    print(f"ci_mirror: {SLOTS_ENV}={raw!r} is not a whole number from 1 to {MAX_SLOTS}; "
          f"using {default}", file=sys.stderr)
    return default


def _slot_lock_file(slot: int) -> Path:
    return STATE / (".mirror.lock" if slot == 0 else f".mirror.lock.{slot}")


def _holder_file(slot: int = 0) -> Path:
    return STATE / (".mirror.holder.json" if slot == 0 else f".mirror.holder.{slot}.json")


def _take_free_slot(slots: int):
    """(slot, open locked handle) for the lowest free slot, or (None, None) when all are held."""
    for slot in range(slots):
        handle = open(_slot_lock_file(slot), "w", encoding="utf-8")
        if _try_lock(handle):
            return slot, handle
        handle.close()  # our own handle never held it, so closing releases nobody's lock
    return None, None


def _span(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}m{seconds % 60:02d}s"


def _join_queue(repo: str):
    """A ticket numbered after every live ticket, created and flocked under the queue's own
    short lock so nobody can read it half-written or take it for a dead one."""
    queue = _queue_dir()
    queue.mkdir(parents=True, exist_ok=True)
    with open(STATE / ".queue.lock", "a", encoding="utf-8") as guard:
        _lock(guard)
        seq_file = STATE / ".queue.seq"
        try:
            seq = int(seq_file.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            seq = 0
        for p in queue.glob("*.json"):
            try:
                seq = max(seq, int(p.name.split("-", 1)[0]))
            except ValueError:
                pass
        seq += 1
        seq_file.write_text(f"{seq}\n", encoding="utf-8")
        path = queue / f"{seq:012d}-{os.getpid()}.json"
        ticket = open(path, "w", encoding="utf-8")
        _lock(ticket)
        ticket.write(json.dumps({"pid": os.getpid(), "repo": str(Path(repo).resolve()),
                                 "since": time.time()}))
        ticket.flush()
    return path, ticket


def _queue_ahead(mine: Path) -> tuple[list[dict], int]:
    """(live tickets ahead of mine, live tickets in all), removing the tickets of the dead."""
    ahead, total, passed = [], 0, False
    with open(STATE / ".queue.lock", "a", encoding="utf-8") as guard:
        _lock(guard)
        for p in sorted(_queue_dir().glob("*.json")):
            if p == mine:
                passed, total = True, total + 1
                continue
            try:
                with open(p, encoding="utf-8") as other:
                    if not _try_lock_shared(other):
                        total += 1
                        if not passed:
                            try:
                                ahead.append(json.loads(other.read() or "{}"))
                            except ValueError:
                                ahead.append({})
                        continue
                # Outside the `with`, so the handle is closed first: Windows refuses to
                # delete a file this process still holds open. On POSIX the order makes no
                # difference, and either way this still runs under the queue guard.
                p.unlink(missing_ok=True)  # its owner is gone
            except FileNotFoundError:
                continue
    return ahead, total


def _live_holder(slot: int = 0) -> dict | None:
    # Through _pid_alive, not os.kill directly: on Windows a pid that is gone raises an
    # OSError neither branch below caught (see _win_pid_alive). _pid_alive keeps the old
    # answers -- a process we may not signal counts as alive, as PermissionError did.
    try:
        holder = json.loads(_holder_file(slot).read_text(encoding="utf-8"))
        alive = _pid_alive(int(holder["pid"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return holder if alive else None


def _live_holders(slots: int) -> list[dict]:
    return [h for h in (_live_holder(i) for i in range(slots)) if h]


def _report_wait(position: int, total: int, waited: float, bound_min: float,
                 first: dict | None = None, slots: int = 1, own_repo: dict | None = None) -> None:
    holders = _live_holders(slots)
    now = time.time()
    if holders:
        held = f"{len(holders)} of {slots} slots in use: " + ", ".join(
            f"pid {h.get('pid')} (repo {h.get('repo')}) running "
            f"{_span(now - float(h.get('started', now)))}" for h in holders)
    else:
        held = "holder unrecorded (an older ci_mirror, or the lock is between runs)"
    if own_repo:
        held += (f"; waiting for the mirror already running in the same worktree "
                 f"(pid {own_repo.get('pid')})")
    # A first-in-line waiter that never takes a free lock (a suspended session keeps its
    # ticket alive) holds up everyone behind it with no holder to name, so name it.
    if first:
        held += (f"; first in line: pid {first.get('pid')} (repo {first.get('repo')}), "
                 f"waiting {_span(time.time() - float(first.get('since', time.time())))}")
    print(f"ci_mirror: queued for the machine-wide mirror lock: position {position} of {total}; "
          f"{held}; this run has waited {_span(waited)}", file=sys.stderr, flush=True)
    for holder in holders:
        running = now - float(holder.get("started", now))
        if running > bound_min * 60:
            print(f"ci_mirror: WARNING: the mirror holding the lock (pid {holder.get('pid')}, repo "
                  f"{holder.get('repo')}) has been running {_span(running)}, longer than the "
                  f"{bound_min:g}-minute bound ({WARN_MIN_ENV}). It is not killed automatically; "
                  f"check it with: ps -o pid,etime,command -p {holder.get('pid')}",
                  file=sys.stderr, flush=True)
    if waited > bound_min * 60:
        print(f"ci_mirror: WARNING: this run has waited {_span(waited)} for the mirror lock, "
              f"longer than the {bound_min:g}-minute bound ({WARN_MIN_ENV}); it is position "
              f"{position} of {total}. Nothing is killed automatically.",
              file=sys.stderr, flush=True)


def _record_holder(repo: str, slot: int = 0) -> None:
    target = _holder_file(slot)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"pid": os.getpid(), "repo": str(Path(repo).resolve()),
                               "started": time.time()}), encoding="utf-8")
    os.replace(tmp, target)


def acquire_mirror_lock(repo: str):
    global _held_lock, _held_slot
    slots = _slot_count()
    # A mirror started by one of this mirror's own steps must not wait for the lock its
    # parent holds: on 24/09/2026 the release gate's tests did exactly that and the suite
    # step deadlocked until its 900s timeout. It does not queue either: its parent is the
    # holder, and a ticket would put it behind runs that are waiting for that parent.
    # The marker only matters when the lock is busy: a stray CI_MIRROR_NESTED=1 in an
    # operator's shell still takes a free lock, so it cannot bypass serialisation.
    if os.environ.get("CI_MIRROR_NESTED") == "1":
        slot, lock = _take_free_slot(slots)
        if lock is None:
            print("ci_mirror: nested inside a running mirror; not waiting for its lock", flush=True)
            return None
        _record_holder(repo, slot)
        _held_lock, _held_slot = lock, slot
        return lock
    poll = _env_float(QUEUE_POLL_ENV, DEFAULT_QUEUE_POLL_S)
    refresh = _env_float(QUEUE_REFRESH_ENV, DEFAULT_QUEUE_REFRESH_S)
    bound = _env_float(WARN_MIN_ENV, DEFAULT_WARN_MIN)
    mine = str(Path(repo).resolve())
    path, ticket = _join_queue(repo)
    try:
        start, last = time.time(), None
        while True:
            ahead, total = _queue_ahead(path)
            same = None
            if not ahead:  # first in line: only now may it take a slot
                same = next((h for h in _live_holders(slots) if h.get("repo") == mine), None)
                if same is None:
                    slot, lock = _take_free_slot(slots)
                    if lock is not None:
                        # Recorded while this ticket still stands first, so the next in
                        # line can never see the slot taken but the worktree unrecorded.
                        _record_holder(repo, slot)
                        break
            now = time.time()
            if last is None or now - last >= refresh:
                _report_wait(len(ahead) + 1, total, now - start, bound,
                             ahead[0] if ahead else None, slots, same)
                last = now
            time.sleep(poll)
        if last is not None:
            print(f"ci_mirror: took the mirror lock after waiting {_span(time.time() - start)}",
                  file=sys.stderr, flush=True)
    finally:
        # Close first, then unlink: Windows refuses to delete a file this process still
        # holds open (WinError 32, hit on 02/11/2026 the first time this ran there). On
        # POSIX the two orders are equivalent -- in the gap the ticket is unlocked, so a
        # prober that reads it as dead removes it, which is what this line was about to do.
        ticket.close()
        path.unlink(missing_ok=True)
    _held_lock, _held_slot = lock, slot
    return lock


def release_mirror_lock() -> None:
    """Forget the holder record, then the lock -- in that order, so a record removed here
    can never be the next holder's."""
    global _held_lock, _held_slot
    if _held_lock is None:
        return
    record = _holder_file(_held_slot or 0)
    try:
        if json.loads(record.read_text(encoding="utf-8")).get("pid") == os.getpid():
            record.unlink(missing_ok=True)
    except (OSError, ValueError, AttributeError):
        pass
    _held_lock.close()
    _held_lock, _held_slot = None, None


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--json", help="write the machine-readable result here")
    ap.add_argument("--only", action="append", default=[], help="limit to these workflow files")
    ap.add_argument("--full-suite-gap", action="append", default=[],
                    help="R1: name of a declared full-suite check whose job (and the matrix jobs "
                         "it needs) is a counted partial gap because affected tests ran instead")
    # For pr_release_gate's run on HEAD merged with main (a detached temporary worktree):
    # GitHub runs only pull_request workflows on that merge, and the PR branch's name is not
    # readable from a detached HEAD.
    ap.add_argument("--pull-request-only", action="store_true",
                    help="skip push-only workflows (they test the branch alone, not the merge)")
    ap.add_argument("--head-ref", help="branch name for github.head_ref when HEAD is detached")
    # UNI-4133: pr_release_gate.py issue --parent-pr proves the parent and passes both.
    ap.add_argument("--stacked-parent", help="full SHA of the open parent pull request's head: "
                    "only github.event.pull_request.changed_files is counted from it")
    ap.add_argument("--stacked-head", help="full SHA of this pull request's own head "
                    "(required with --stacked-parent; HEAD may be its merge with main)")
    return ap


def main() -> int:
    # First of all: `--help` (and a bad argument) must not sweep scratch or wait for the
    # lock. On 22/10/2026 two `--help` calls had waited 39 min and 1 h 46 min behind it.
    args = _parser().parse_args()
    install_signal_handlers()
    start_watchdog()  # real runs only; importing this file starts no thread
    try:
        # Before the disk floor: when stale scratch is what put free space under it, the
        # floor alone would refuse every run and the space would never come back.
        sweep_at_start()
        return _main(args)
    finally:
        discard_scratch()
        release_mirror_lock()


def _main(args) -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    # Before the lock: a refusal must not first wait out another mirror's run (RA-7876).
    # It writes a report like every other exit, with a verdict of its own, so the gate
    # never reads it as a failing check or a crash.
    problem = disk_floor_problem([Path.home(), Path(args.repo), STATE])
    if problem:
        target = Path(args.json) if args.json else STATE / "refused-disk.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({
            "schema": 1, "root": str(Path(args.repo).resolve()), "head_sha": "", "base_sha": "",
            "changed_files": 0, "verdict": "REFUSED-DISK",
            "results": [{"workflow": "-", "job": "-", "step": "-", "status": "REFUSED-DISK",
                         "detail": problem, "seconds": 0}]}, indent=2) + "\n", encoding="utf-8")
        print(f"CI_MIRROR_REFUSED_DISK report={target}\n{problem}", file=sys.stderr)
        return 2
    acquire_mirror_lock(args.repo)  # held until main() releases it
    beat("start of run")  # arms the watchdog; time queued above is not a stall
    # Resolve the destination BEFORE anything can fail. The caller prints "see <this
    # path>" on a non-zero exit, so the path has to be known even when the run dies on
    # its first git call. See the try/except that wraps the body below.
    out = Path(args.json) if args.json else None
    head = ""
    try:
        root = Path(git(Path(args.repo), "rev-parse", "--show-toplevel"))
        head = git(root, "rev-parse", "HEAD")
        if out is None:
            out = STATE / f"{head}.json"
        if git(root, "rev-parse", "--is-shallow-repository") == "true":
            raise RuntimeError(
                "shallow clone: base..HEAD ranges are wrong here. Run: git fetch --unshallow origin")
        return _mirror(args, root, head, out)
    except Exception:
        # EVERY exit writes the report. Until 2026-09-23 the report was built eight lines
        # from the end of this function, after every step had run, and nothing wrote it on
        # any abnormal exit: one early return plus a dozen unguarded check=True git calls.
        # pr_release_gate.py then printed "ci-mirror FAILED: a GitHub PR check would fail
        # on this head; see <path>.json" -- naming a file that was never created, and
        # asserting a verdict this program had not reached. On 23/09 the lock file was
        # stamped and no report existed at all.
        #
        # A crash and a failing step are different facts. Recording the traceback is what
        # lets the caller tell them apart instead of fusing them into one sentence.
        if out is None:
            out = STATE / "crash.json"
        report = {"schema": 1, "root": str(Path(args.repo).resolve()), "head_sha": head,
                  "base_sha": "", "changed_files": 0, "verdict": "CRASH",
                  "results": [{"workflow": "-", "job": "-", "step": "-", "status": "CRASH",
                               "detail": traceback.format_exc(), "seconds": 0}]}
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"\nCI_MIRROR_CRASH head={head or '?'} report={out}", file=sys.stderr)
        print(traceback.format_exc(), file=sys.stderr)
        return 1


def _ignored(root: Path) -> set[str]:
    """Gitignored paths on disk; a wholly ignored directory is one entry ending in /."""
    return set(git(root, "ls-files", "--others", "--ignored", "--exclude-standard",
                   "--directory").splitlines())


def _clean_ignored_since(root: Path, before: set[str]) -> None:
    """Remove gitignored paths that were not on disk when the mirror started.

    A symlink is removed as a link: resolving it first would delete what it points at,
    which can be a tracked folder or something outside the repo.
    """
    top = root.resolve()
    for rel in sorted(p for p in _ignored(root) - before if p):
        target = root / rel.rstrip("/")
        parent = target.parent.resolve()
        if parent != top and top not in parent.parents:
            continue
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)
        else:
            target.unlink(missing_ok=True)
        print(f"cleaned   {rel} (gitignored, written by an earlier mirrored job)")


def pull_request_files(root: Path, parent: str | None, pr_head: str | None) -> int | None:
    """The file count GitHub gives a pull request built on another one; None when none is stated.

    GitHub counts a pull request's files against its base BRANCH. For a stacked pull request
    that is the parent's branch, not main (UNI-4133: RestoreAssist 00b6bfa3 read 101 files, 78
    of them the parent's). One pull request has one count, so the run on HEAD merged with main
    uses it too: it is measured to the pull request's own head, never to the merge commit,
    which would add every file main gained. Callers keep main for everything else."""
    if parent is None and pr_head is None:
        return None
    for name, sha in (("parent", parent), ("head", pr_head)):
        if not re.fullmatch(r"[0-9a-f]{40}", sha or ""):
            raise RuntimeError(f"stacked {name} must be a full commit SHA, got {sha!r}")
    if parent == pr_head:
        raise RuntimeError("stacked parent is the pull request's own head")
    for older, newer in ((parent, pr_head), (pr_head, "HEAD")):
        if subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", older, newer],
                          capture_output=True).returncode:
            raise RuntimeError(f"stacked parent not usable: {older} is not an ancestor of {newer}")
    return len([c for c in git(root, "diff", "--name-only", f"{parent}...{pr_head}").splitlines() if c])


def _mirror(args, root: Path, head: str, out: Path) -> int:
    base = git(root, "merge-base", args.base, "HEAD")
    branch = getattr(args, "head_ref", None) or git(root, "rev-parse", "--abbrev-ref", "HEAD")
    base_branch = github_base_branch(root, args.base)
    changed = [c for c in git(root, "diff", "--name-only", f"{base}...HEAD").splitlines() if c]
    stacked_parent = getattr(args, "stacked_parent", None)
    stacked_head = getattr(args, "stacked_head", None)
    pr_files = pull_request_files(root, stacked_parent, stacked_head)
    ctx = Ctx(root, base, head, branch, base_branch)
    ctx.full_suite_gaps = frozenset(getattr(args, "full_suite_gap", None) or ())
    stat = git(root, "diff", "--numstat", f"{base}...HEAD").splitlines()
    ctx.values.update({
        # The only value a stated parent changes. `changed` also drives the path filters and
        # stays against main, so no workflow is skipped because the parent holds its files.
        "github.event.pull_request.changed_files": str(len(changed) if pr_files is None else pr_files),
        "github.event.pull_request.additions": str(sum(int(x.split()[0]) for x in stat if x.split()[0].isdigit())),
        "github.event.pull_request.deletions": str(sum(int(x.split()[1]) for x in stat if x.split()[1].isdigit())),
        "github.event.pull_request.draft": "false",
    })
    exempts = load_exemptions(root)
    ctx.linux_jobs = load_linux_jobs(root)
    untracked_before = set(git(root, "ls-files", "--others", "--exclude-standard").splitlines())
    ignored_before = _ignored(root)
    results: list[dict] = []
    ctx.seal = account_seal(root, ctx)
    if ctx.seal.status == "failed":
        # Never green: a test that reads this account's files would pass here (UNI-3794).
        results.append({"workflow": "-", "job": "-", "step": "hide the build account's files",
                        "status": "UNAVAILABLE-host", "detail": ctx.seal.detail, "seconds": 0})
    wf_dir = root / ".github" / "workflows"
    wf_files = sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml"))) if wf_dir.is_dir() else []
    for path in wf_files:
        if args.only and path.name not in args.only:
            continue
        wf = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        trig = pr_trigger(wf)
        if trig is None:
            # 26/10/2026, Unite-Group #1278: ci.yml (20 jobs, one of them the commit-message
            # guard) runs on `push` only. This loop skipped it without a line, the mirror said
            # PASS on 3 steps, and GitHub failed the branch. A push workflow is still not run
            # here, but it is named and counted so nobody reads the PASS as covering it.
            # 28/10/2026, Unite-Group #1315: counting it was not enough. A receipt was issued
            # with push_unmirrored=1, the PR was opened, and GitHub's ci.yml failed two jobs
            # (route-smoke coverage, gitleaks) that this mirror never ran. A push workflow that
            # GitHub will run for this branch is now mirrored job by job, like pull_request.
            push = push_trigger(wf)
            if getattr(args, "pull_request_only", False):
                continue
            if push is None or not push_applies(push, changed, branch):
                continue
            why_not = None
            event_kind = "push"
        else:
            why_not = workflow_applies(trig, changed, base_branch)
            event_kind = "pull_request"
        if why_not:
            results.append({"workflow": path.name, "job": "*", "step": "*", "status": "SKIP-filter",
                            "detail": why_not, "seconds": 0})
            continue
        apply_event_context(ctx, event_kind, branch)
        for job_id, job in jobs_in_need_order(wf.get("jobs") or {}):
            # GitHub gives every job a fresh checkout. Without this, a gitignored file one
            # job writes (`next build` writes next-env.d.ts) is still on disk for the next
            # job's tests, which fail on a file GitHub's runner never has.
            _clean_ignored_since(root, ignored_before)
            run_job(path.name, wf, job_id, job or {}, root, ctx, exempts, results)
    created = set(git(root, "ls-files", "--others", "--exclude-standard").splitlines()) - untracked_before
    for rel in sorted(c for c in created if c):
        (root / rel).unlink(missing_ok=True)
        print(f"cleaned   {rel} (written by a mirrored step)")
    beat("write the report")
    fails = [r for r in results if r["status"] == "FAIL"]
    executed = [r for r in results if r["status"] in EXECUTED_STATUSES]
    unavailable = [r for r in results if r["status"] == "UNAVAILABLE-host"]
    verdict = mirror_verdict(results)
    if not executed:
        fails.append({"workflow": "-", "job": "-", "step": "-", "status": "FAIL",
                      "detail": "no applicable workflow steps ran (branch/path/event "
                                "filters excluded everything, or nothing was selected). "
                                "That is not a PASS"})
    report = {"schema": 1, "root": str(root), "head_sha": head, "base_sha": base,
              "changed_files": len(changed), "verdict": verdict, "results": results,
              "test_gaps": sum(r["status"] == "SKIP-test-gap" for r in results),
              # R1: false whenever any test job was sharded or replaced by affected tests;
              # then only GitHub's required check on the head proves the full suite.
              "full_suite": full_suite_covered(results),
              "push_unmirrored": sum(r["status"] == "SKIP-trigger" for r in results),
              "host_unavailable": len(unavailable),
              "account_files": {"status": ctx.seal.status, "detail": ctx.seal.detail,
                                "readable_under_home": ctx.seal.allowed,
                                "path_tools_hidden": [list(pair) for pair in ctx.seal.hidden]},
              "host": {"platform": sys.platform, "hostname": socket.gethostname()}}
    if getattr(ctx, "linux_ran", None):
        report["linux_container"] = {"image": LINUX_IMAGE, "jobs": ctx.linux_ran}
    if pr_files is not None:
        report.update(pull_request_files=pr_files, stacked_parent=stacked_parent,
                      stacked_head=stacked_head)
    STATE.mkdir(parents=True, exist_ok=True)
    # The caller names the path; it does not have to have created the directory. Before
    # this, a --json under a fresh directory raised FileNotFoundError after every step had
    # already run, and the release gate read that as "a GitHub PR check would fail on this
    # head" -- a mirror that passed, reported as a red PR.
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if os.environ.get("ESTATE_TEST_LOG_DIR"):
        retained = Path(os.environ["ESTATE_TEST_LOG_DIR"]) / "mirrors"
        retained.mkdir(parents=True, exist_ok=True)
        (retained / f"{head}-{os.getpid()}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for r in results:
        line = f"{r['status']:<12} {r['workflow']} :: {r['job']} :: {r['step']}"
        print(line + (f"  ({r['detail'].splitlines()[0]})" if r["detail"] and r["status"] not in ("FAIL", "PASS") else ""))
    for r in fails:
        print(f"\n--- FAIL {r['workflow']} :: {r['job']} :: {r['step']}\n{r['detail']}")
    for r in unavailable:
        print(f"\n--- UNAVAILABLE on {socket.gethostname()} ({sys.platform}) "
              f"{r['workflow']} :: {r['job']} :: {r['step']}\n{r['detail']}")
    for entry, target in ctx.seal.hidden:
        print(f"seal: PATH tool hidden from steps: {os.path.basename(entry)} -> {target} "
              "(install it under one of the open toolchain folders, e.g. ~/.local/opt)")
    print(f"\nCI_MIRROR_{verdict} head={head} steps={len(results)} fails={len(fails)} "
          f"test_gaps={report['test_gaps']} push_unmirrored={report['push_unmirrored']} "
          f"host_unavailable={report['host_unavailable']} "
          f"account_files={ctx.seal.status} report={out}")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
