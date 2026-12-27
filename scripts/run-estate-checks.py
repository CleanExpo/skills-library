#!/usr/bin/env python3
"""Run the test suites CI is supposed to run, and prove none was silently dropped.

THE FAULT THIS EXISTS FOR. A workflow that names its test files by path is making a bet
about where tests live, and the bet is invisible when it loses: a suite that is not named
does not fail, it simply never runs, and the build stays green. Measured 2026-08-31 in
this repo: 32 test suites present, 4 named by any workflow, 28 unrun — 13 of which pass
today and had never been executed by anything but a person remembering to. Nothing
anywhere recorded that. The first draft of estate-checks.yml then named six suites of
which four did not exist on the branch, which would have been red on its first run.

So discovery is the source of truth and scripts/test-manifest.txt is the decision record.
A suite on disk that the manifest does not mention FAILS THE BUILD, because the only way
a suite can be unrun is if somebody wrote down why.

    python3 scripts/run-estate-checks.py              # run the manifest's `run` set
    python3 scripts/run-estate-checks.py --list       # print the plan, run nothing
    python3 scripts/run-estate-checks.py --suite <path> [--suite <path> ...]  # only these
    python3 scripts/run-estate-checks.py --self-test  # prove the coverage and cap checks can fail
    python3 scripts/run-estate-checks.py --check-limits  # caps in suite-time-limits.json vs 2x run time
    python3 scripts/run-estate-checks.py --hosted-skip  # only the suites GitHub cannot run
    ESTATE_SHARD=3/8 python3 scripts/run-estate-checks.py    # Linux shard 3 of 8 (CI matrix)
    ESTATE_SHARD=macos python3 scripts/run-estate-checks.py  # the macOS-only suites
    python3 scripts/run-estate-checks.py --partition 8      # print the shards, run nothing

SHARDS (19/12/2026). The suites ran one after another in one ~40-minute step (271 suites,
2,400 s). estate-checks.yml now runs them as a matrix: each job sets ESTATE_SHARD=i/N and
runs one slice: `macos` runs the suites in scripts/macos-suites.txt (on macos-latest), and
i/N runs shard i of the rest (on ubuntu-latest). partition() is the one owner of the split:
every `run` suite lands in exactly one shard, balanced by scripts/suite-durations.json, and the same input gives the
same split on every runner. The required `checks` job then proves the shards ran the whole
plan (scripts/verify-estate-shards.py). Weights decide balance only, never membership.

A suite passes on exit 0 AND a sign that a test ran (tests_ran). One that exits 0 and shows
none, a file with no main block for example, fails the run by name (UNI-3690).

Each suite runs under the shared TIMEOUT unless scripts/suite-time-limits.json gives it a
measured cap; a cap below twice the recorded run time fails the build (UNI-3535).

Stdlib only.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "scripts" / "test-manifest.txt"
LIMITS = ROOT / "scripts" / "suite-time-limits.json"
DURATIONS = ROOT / "scripts" / "suite-durations.json"
MACOS_LIST = ROOT / "scripts" / "macos-suites.txt"  # suites that run on the macOS shard only
DEFAULT_WEIGHT_S = 10.0  # a suite with no measurement yet (about the measured median)
SHARD_ENV = "ESTATE_SHARD"            # "i/N": run only shard i of N
SHARD_REPORT_ENV = "ESTATE_SHARD_REPORT"  # where a shard writes what it ran, for `checks`
MAX_SHARDS = 64
# Fallback cap used only when the limits file cannot be read; that case also fails the
# build (see load_limits), so this never silently decides a real run.
TIMEOUT = 900
LIMIT_FACTOR = 2   # founder rule 8: a long check's cap is about twice its measured run
TAIL_LINES = 40    # the end of a failing suite's output is always printed
HEAD_LINES = 200   # at most this many lines from above the tail are printed
LINE_CHARS = 1000  # no printed line is longer than this


def discover(root: Path) -> list[str]:
    """Every tracked test_*.py. Uses git, so build artefacts and venvs cannot inflate it.

    Falls back to a walk when git is unavailable — but reports which one it used, because
    "found nothing" from a broken discovery looks exactly like "there is nothing".
    """
    try:
        # --others --exclude-standard so an added-but-not-yet-committed suite is seen
        # too. A discovery that reads only the index is blind to exactly the file a
        # contributor just created, which is the moment the decision is being made.
        out = subprocess.run(["git", "-C", str(root), "ls-files",
                              "--cached", "--others", "--exclude-standard"],
                             capture_output=True, text=True, check=True).stdout
        files = out.splitlines()
    except Exception:
        files = [str(p.relative_to(root)) for p in root.rglob("test_*.py")]
    return sorted(f for f in files
                  if Path(f).name.startswith("test_") and f.endswith(".py"))


def parse_manifest(path: Path) -> tuple[dict[str, str], list[str]]:
    """-> ({path: 'run'|'skip'|'hosted-skip'}, errors). A skip or hosted-skip without a reason
    is an error."""
    decisions: dict[str, str] = {}
    errors: list[str] = []
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or parts[0] not in ("run", "skip", "hosted-skip"):
            errors.append(f"{path.name}:{n}: expected `run <path>`, `skip <path>  # why` or "
                          f"`hosted-skip <path>  # why`")
            continue
        verb, rest = parts
        target, _, comment = rest.partition("#")
        target = target.strip()
        if verb == "run" and comment.strip() == ALL_SKIP_MARK:
            errors.append(f"{path.name}:{n}: `{ALL_SKIP_MARK}` for {target} has no reason. "
                          f"Say why every test in it may be skipped.")
        if verb in ("skip", "hosted-skip") and not comment.strip():
            errors.append(f"{path.name}:{n}: `{verb} {target}` has no reason. "
                          f"A suite is only allowed to not run if somebody said why.")
        if target in decisions:
            errors.append(f"{path.name}:{n}: {target} is listed twice")
        decisions[target] = verb
    return decisions, errors


def all_skip_reasons(path: Path) -> dict[str, str]:
    """{suite: why} for each `run <path>  # all-skip: <why>` line: the suites that may end with
    every test skipped. parse_manifest() reports a mark with no reason."""
    reasons: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        verb, _, rest = raw.strip().partition(" ")
        target, _, comment = rest.partition("#")
        if verb == "run" and comment.strip().startswith(ALL_SKIP_MARK):
            reasons[target.strip()] = comment.strip()[len(ALL_SKIP_MARK):].strip()
    return reasons


def on_hosted_runner(environ=None) -> bool:
    """True on a GitHub-hosted runner. GitHub sets RUNNER_ENVIRONMENT; the local CI mirror exports
    `self-hosted`, and a developer's shell exports nothing. Only the exact value `github-hosted`
    counts, so an unset or odd value can never switch a suite off."""
    return (os.environ if environ is None else environ).get("RUNNER_ENVIRONMENT") == "github-hosted"


def plan(found: list[str], decisions: dict[str, str], environ=None) -> tuple[list, list, list]:
    """-> (to_run, declared_skipped, hosted_skipped). The one place that reads `hosted-skip`
    (UNI-3845): a suite no GitHub-hosted runner can run (macOS sandbox-exec and Docker at once)
    is left out only on one; the local mirror, which gates the release receipt, runs it."""
    hosted = on_hosted_runner(environ)
    to_run = [f for f in found if decisions.get(f) == "run"
              or (decisions.get(f) == "hosted-skip" and not hosted)]
    skipped = [f for f in found if decisions.get(f) == "skip"]
    hosted_skipped = [f for f in found if decisions.get(f) == "hosted-skip" and hosted]
    return to_run, skipped, hosted_skipped


def parse_shard(spec: str) -> tuple[int, int]:
    """"i/N" -> (i, N), "macos" -> (0, 0). Anything else raises: a malformed shard must never
    quietly mean "run everything" or "run nothing"."""
    if str(spec).strip() == "macos":
        return 0, 0
    left, sep, right = str(spec).strip().partition("/")
    if not sep or not left.isdigit() or not right.isdigit():
        raise ValueError(f"{SHARD_ENV} must be i/N (for example 3/8), not {spec!r}")
    i, n = int(left), int(right)
    if not 1 <= n <= MAX_SHARDS or not 1 <= i <= n:
        raise ValueError(f"{SHARD_ENV}={spec!r}: need 1 <= i <= N <= {MAX_SHARDS}")
    return i, n


def load_weights(path: Path = DURATIONS) -> dict[str, float]:
    """Measured seconds per suite. Absent or unreadable gives {}: every suite then gets
    DEFAULT_WEIGHT_S, which changes balance and nothing else."""
    try:
        got = json.loads(path.read_text())["seconds"]
        return {str(k): float(v) for k, v in got.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0}
    except Exception:
        return {}


def partition(suites: list[str], n: int, weights: dict[str, float]) -> list[list[str]]:
    """Split `suites` into n shards of near-equal measured time (longest first, each to the
    lightest shard; ties go to the lower shard). Deterministic, so every matrix job computes
    the same split. Every suite is in exactly one shard: self_test() proves it."""
    load = [0.0] * n
    shards: list[list[str]] = [[] for _ in range(n)]
    for rel in sorted(suites, key=lambda r: (-weights.get(r, DEFAULT_WEIGHT_S), r)):
        k = min(range(n), key=lambda j: (load[j], j))
        shards[k].append(rel)
        load[k] += weights.get(rel, DEFAULT_WEIGHT_S)
    return [sorted(sh) for sh in shards]


def load_macos(path: Path = MACOS_LIST) -> tuple[list[str], list[str]]:
    """-> (suites, errors). One path per line, `# why` required, as the manifest's skips."""
    if not path.exists():
        return [], []
    found, errors = [], []
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        target, _, why = line.partition("#")
        target = target.strip()
        if not why.strip() or " " in target:
            errors.append(f"{path.name}:{n}: expected `<suite path>  # why`")
        elif target in found:
            errors.append(f"{path.name}:{n}: {target} is listed twice")
        else:
            found.append(target)
    return found, errors


def split_plan(to_run: list[str], n: int, weights: dict[str, float],
               macos: list[str]) -> tuple[list[str], list[list[str]]]:
    """-> (the macOS shard, n Linux shards). The one owner of which suite runs where."""
    mac = sorted(set(to_run) & set(macos))
    rest = [r for r in to_run if r not in set(mac)]
    return mac, partition(rest, n, weights)


def plan_digest(suites: list[str]) -> str:
    """One hash for the whole plan, so `checks` can prove every shard split the same plan."""
    import hashlib
    return hashlib.sha256("\n".join(sorted(suites)).encode()).hexdigest()


def partition_problems(suites: list[str], shards: list[list[str]]) -> list[str]:
    """Empty when the shards hold every suite exactly once and nothing else."""
    flat = [s for sh in shards for s in sh]
    problems = []
    if len(flat) != len(set(flat)):
        dup = sorted({s for s in flat if flat.count(s) > 1})
        problems.append(f"in more than one shard: {dup}")
    if missing := sorted(set(suites) - set(flat)):
        problems.append(f"in no shard: {missing}")
    if extra := sorted(set(flat) - set(suites)):
        problems.append(f"not in the plan: {extra}")
    return problems


def check_coverage(found: list[str], decisions: dict[str, str]) -> list[str]:
    """The whole point. Unlisted-on-disk is fatal; listed-but-absent is also fatal.

    The second half matters as much as the first: a manifest entry for a file that no
    longer exists is how a `run` line quietly becomes a no-op.
    """
    problems = []
    for f in found:
        if f not in decisions:
            problems.append(
                f"NOT IN MANIFEST: {f}\n"
                f"    A new suite appeared and nothing decided whether CI runs it. Add "
                f"`run {f}` to scripts/test-manifest.txt, or `skip {f}  # <why>`.")
    for listed in decisions:
        if listed not in found:
            problems.append(
                f"IN MANIFEST BUT NOT ON DISK: {listed}\n"
                f"    The path moved or was deleted; this entry now guards nothing.")
    return problems


def load_limits(path: Path = LIMITS) -> tuple[int, dict[str, dict], list[str]]:
    """-> (default_seconds, {suite: {cap_seconds, measured_seconds, source}}, errors).

    The default is TIMEOUT, the one shared cap. A file that exists but cannot be read is
    an error (never quietly the default); a file that is absent means no suite has its
    own cap, which main() says out loud. One owner: run_suite and the guard both read
    this, never a copy.
    """
    if not path.exists():
        return TIMEOUT, {}, []
    errors: list[str] = []
    try:
        suites = json.loads(path.read_text())["suites"]
        if not isinstance(suites, dict):
            raise ValueError("suites must be an object")
    except Exception as e:
        return TIMEOUT, {}, [f"{path.name}: unreadable ({e})"]
    for rel, v in suites.items():
        for key in ("cap_seconds", "measured_seconds"):
            if not (isinstance(v, dict) and isinstance(v.get(key), (int, float))
                    and not isinstance(v.get(key), bool) and math.isfinite(v[key])
                    and v[key] > 0):
                errors.append(f"{path.name}: {rel}: {key} must be a positive number")
        if isinstance(v, dict) and not str(v.get("source", "")).strip():
            errors.append(f"{path.name}: {rel}: source (where it was measured) is empty")
    return TIMEOUT, suites, errors


def cap_for(rel: str, default: int, suites: dict[str, dict]) -> int:
    entry = suites.get(rel)
    return int(entry["cap_seconds"]) if entry else default


def check_time_limits(default: int, suites: dict[str, dict],
                      decisions: dict[str, str]) -> list[str]:
    """The cap a suite really gets (its own, else the default) must be at least
    LIMIT_FACTOR times its recorded run time, and every entry must name a suite the
    manifest runs. A cap below that fails the next slow runner on an unrelated PR
    (UNI-3535: test_ci_mirror_runtime_parity ran 865 s of its 900 s cap)."""
    problems = []
    for rel, v in sorted(suites.items()):
        if decisions.get(rel) not in ("run", "hosted-skip"):
            problems.append(f"LIMIT FOR A SUITE THAT IS NOT RUN: {rel}\n"
                            f"    suite-time-limits.json names it but the manifest does "
                            f"not `run` it.")
            continue
        need = math.ceil(LIMIT_FACTOR * v["measured_seconds"])
        cap = cap_for(rel, default, suites)
        if cap < need:
            problems.append(f"CAP TOO CLOSE TO RUN TIME: {rel}\n"
                            f"    cap {cap}s < {LIMIT_FACTOR} x measured "
                            f"{v['measured_seconds']}s = {need}s. Raise its cap_seconds "
                            f"in scripts/suite-time-limits.json, or speed the suite up and "
                            f"record the new measurement.")
    return problems


def _text(captured) -> str:
    """Captured output as text. A timeout hands back bytes on Linux, text on Windows,
    and None when nothing was captured."""
    if captured is None:
        return ""
    if isinstance(captured, bytes):
        return captured.decode("utf-8", errors="replace")
    return captured


# ---- how a run ends (UNI-3686) ---------------------------------------------------------
# A wall-clock limit is not a verdict. The positive control passed 22 of 22 in 121 s on a
# quiet Mini and stopped at its 180 s limit at load 76, and one suite took 6 minutes on a
# busy MacBook. The same code, judged by how busy the machine was. So no run is stopped for
# being slow. A run is stopped only on evidence that it made no progress, measured in ways
# that do not change with machine speed or load:
#   - its processes used no CPU time and printed nothing for HANG_IDLE seconds;
#   - it used more CPU seconds than its cap (cap_for) AND printed nothing for HANG_IDLE
#     seconds: a loop that never ends. A run that is still printing is never stopped for CPU;
#   - where CPU use cannot be read: it printed nothing for HANG_IDLE seconds (said so);
#   - it printed more than OUTPUT_CAP bytes: a loop that prints without end.
# A run has ended only when its own process AND every process it started have ended, and
# this runner can show it. Seeing nothing is not proof: where the process list cannot be read,
# a run whose own process ended is UNKNOWN, not ENDED. (_PosixTree names the one macOS limit.)
# A run stopped any of these ways is HUNG. HUNG and UNKNOWN are never a pass, never a verdict.
# One owner: run_suite calls run_bounded and keeps no time limit of its own. Any other runner
# that must tell "slow" from "stuck" calls run_bounded instead of copying it.
HANG_IDLE = 300
OUTPUT_CAP = 100 * 1024 * 1024
POLL_SECONDS = 1.0


def _cpu_seconds(text: str) -> float:
    """ps's TIME column, [[dd-]hh:]mm:ss[.cc], as seconds."""
    days, _, clock = text.rpartition("-")
    seconds = 0.0
    for part in clock.split(":"):
        seconds = seconds * 60 + float(part)
    return (int(days) if days else 0) * 86400 + seconds


def _posix_rows() -> dict[int, tuple[int, int, float, str]] | None:
    """{pid: (ppid, pgid, cpu seconds, start time)} for every live process, or None when the
    process list cannot be read. A zombie has ended, so it is left out."""
    rows: dict[int, tuple[int, int, float, str]] = {}
    proc = Path("/proc")
    if (proc / "self" / "stat").is_file():
        tick = os.sysconf("SC_CLK_TCK")
        for d in proc.iterdir():
            if not d.name.isdigit():
                continue
            try:
                stat = (d / "stat").read_text()
                f = stat[stat.rfind(")") + 2:].split()  # the name in () may hold spaces
                if f[0] == "Z":
                    continue
                rows[int(d.name)] = (int(f[1]), int(f[2]), (int(f[11]) + int(f[12])) / tick,
                                     f[19])
            except (OSError, ValueError, IndexError):
                continue  # a process that ended while it was read
        return rows or None
    try:  # macOS: no /proc
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid=,stat=,time=,lstart="],
                             capture_output=True, text=True, timeout=60,
                             stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        p = line.split()
        try:
            if p[3].startswith("Z"):
                continue
            rows[int(p[0])] = (int(p[1]), int(p[2]), _cpu_seconds(p[4]), " ".join(p[5:]))
        except (ValueError, IndexError):
            continue
    return rows or None


def _linux_subreaper() -> bool:
    """Make this process adopt every orphan the run leaves (Linux PR_SET_CHILD_SUBREAPER), so a
    process that leaves the run's group and loses its parent is still found, as this runner's
    child. False where the system has no such call."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes
        return ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


class _PosixTree:
    """Every live process the run started.

    A process is in the run when it is the run's own process (until reaped), in the run's
    process group, seen in the run at an earlier sample (same pid AND start time, so a reused
    pid is not counted), on Linux a child of this runner (it adopts the run's orphans), or a
    descendant of any of these. A process seen once stays tracked when it leaves the group.
    Named limit (macOS, UNI-3686): macOS has no subreaper. A process that leaves the run's
    process group and loses its parent before any sample sees it (samples are POLL_SECONDS
    apart) is adopted by launchd, and this runner cannot see it."""

    def __init__(self, proc: subprocess.Popen):
        self.root = proc.pid
        self.reaped = False
        self.seen: set[tuple[int, str]] = set()
        self.subreaper = _linux_subreaper()

    def sample(self):
        rows = _posix_rows()
        if rows is None:
            return None
        kids: dict[int, list[int]] = {}
        for pid, (ppid, _, _, _) in rows.items():
            kids.setdefault(ppid, []).append(pid)
        todo = [] if self.reaped else [self.root]
        todo += [pid for pid, (_, pgid, _, _) in rows.items() if pgid == self.root]
        todo += [pid for pid, start in self.seen if pid in rows and rows[pid][3] == start]
        if self.subreaper:
            todo += kids.get(os.getpid(), [])
        tree: dict[int, float] = {}
        while todo:
            pid = todo.pop()
            if pid in rows and pid not in tree:
                tree[pid] = rows[pid][2]
                self.seen.add((pid, rows[pid][3]))
                todo += kids.get(pid, [])
        return tree

    @staticmethod
    def alive(sample) -> bool:
        return bool(sample)

    def kill(self, last) -> None:
        import signal
        try:
            os.killpg(self.root, signal.SIGKILL)
        except OSError:
            pass
        for pid in last or ():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def close(self) -> None:
        """Reap every process of the run that became this runner's child (Linux adopts them).
        Unreaped, an ended child stays a zombie, which still answers os.kill(pid, 0)."""
        for _ in range(40):
            left = False
            for pid, _ in list(self.seen):
                if pid == self.root:
                    continue  # Popen reaps the run's own process
                try:
                    if os.waitpid(pid, os.WNOHANG)[0] == 0:
                        left = True  # still running: just killed, or never ours to wait for
                except ChildProcessError:
                    pass  # not this runner's child, or already reaped
            if not left:
                return
            time.sleep(0.05)


class _WinJob:
    """A Windows job object. Every process the run starts joins it, so its CPU total covers
    them all, ended ones included. The child joins a moment after it starts; a process it
    starts in that moment would not be counted (it is still Python starting up)."""

    def __init__(self, proc: subprocess.Popen):
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                wintypes.DWORD, ctypes.c_void_p]
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.CloseHandle.argtypes = [wintypes.HANDLE]

        class Accounting(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
            _fields_ = [("user", ctypes.c_int64), ("kernel", ctypes.c_int64),
                        ("period_user", ctypes.c_int64), ("period_kernel", ctypes.c_int64),
                        ("faults", wintypes.DWORD), ("processes", wintypes.DWORD),
                        ("active", wintypes.DWORD), ("terminated", wintypes.DWORD)]

        self.ctypes, self.k, self.info = ctypes, k, Accounting()
        self.reaped = False
        self.job = k.CreateJobObjectW(None, None)
        if not self.job:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW")
        if not k.AssignProcessToJobObject(self.job, int(proc._handle)):
            err = ctypes.get_last_error()
            k.CloseHandle(self.job)
            raise OSError(err, "AssignProcessToJobObject")

    def sample(self):
        """{0: CPU seconds of every process ever in the job, -1: processes started,
        -2: processes still running}. Negative keys are counts, not CPU."""
        c = self.ctypes
        if not self.k.QueryInformationJobObject(self.job, 1, c.byref(self.info),
                                                c.sizeof(self.info), None):
            return None
        return {0: (self.info.user + self.info.kernel) / 1e7, -1: float(self.info.processes),
                -2: float(self.info.active)}

    @staticmethod
    def alive(sample) -> bool:
        return bool(sample) and sample.get(-2, 0) > 0

    def kill(self, last) -> None:
        self.k.TerminateJobObject(self.job, 1)

    def close(self) -> None:
        self.k.CloseHandle(self.job)


def _sample(tree):
    """One reading of the tree, or None when it cannot be read this time."""
    try:
        return tree.sample()
    except OSError:
        return None


def _watch(proc: subprocess.Popen):
    """A CPU watcher for proc's whole tree, or None when this machine cannot give one."""
    try:
        tree = _WinJob(proc) if os.name == "nt" else _PosixTree(proc)
    except (OSError, AttributeError):
        return None
    if _sample(tree) is None:
        tree.close()
        return None
    return tree


def _stop(proc: subprocess.Popen, tree, last) -> None:
    """End the run and everything it started, then reap it."""
    if tree is not None:
        try:
            tree.kill(last)
        except OSError:
            pass
    elif os.name != "nt":  # no tracker: end at least the run's own process group
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass  # the job or the group already ended it
    proc.wait()


def run_bounded(argv: list[str], cwd: str | None = None, env: dict | None = None,
                cap: float = TIMEOUT, idle: float | None = None,
                max_output: int | None = None) -> tuple[str, int | None, str, float]:
    """Run argv to its end unless it is stuck. -> (state, exit code, output, seconds).

    state "ENDED": the process and every process it started ended by themselves; the exit
    code is the process's own.
    state "HUNG": this runner stopped it (see HANG_IDLE above). The exit code is None and the
    output ends with one line that says why. A caller must report HUNG as UNKNOWN.
    state "UNKNOWN": its own process ended, but this machine could not show whether the
    processes it started had ended (no process list). Not ENDED: ENDED needs that proof. The
    exit code is None, so no caller can read it as a verdict; the last line says why.
    """
    idle = HANG_IDLE if idle is None else idle
    max_output = OUTPUT_CAP if max_output is None else max_output
    start = time.monotonic()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        # Files, not pipes: a grandchild that keeps a pipe open never lets a read end.
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=err, start_new_session=(os.name != "nt"))
        tree, why, last, used, seen, code = None, None, None, {}, (0, 0), None
        unknown = None
        try:  # from here on, nothing may leave the run going: see the except below
            tree = _watch(proc)
            quiet_since = printed_since = time.monotonic()
            while True:
                if code is None:
                    try:
                        code = proc.wait(timeout=POLL_SECONDS)
                        if tree is not None:
                            tree.reaped = True
                    except subprocess.TimeoutExpired:
                        pass
                else:
                    time.sleep(POLL_SECONDS)
                sample = _sample(tree) if tree is not None else None
                if code is not None and tree is None:
                    # Nothing seen is not "nothing running": without a process list, the end
                    # of the processes it started cannot be shown.
                    unknown = (f"UNKNOWN: its own process ended with exit {code}, but this "
                               f"machine's processes could not be listed, so whether the "
                               f"processes it started have ended is not known")
                    _stop(proc, None, None)
                    break
                if code is not None and sample is not None and not tree.alive(sample):
                    break  # the run and every process it started have ended
                now = time.monotonic()
                size = (os.fstat(out.fileno()).st_size, os.fstat(err.fileno()).st_size)
                if size != seen:
                    quiet_since = printed_since = now
                elif sample is not None and sample != last:
                    quiet_since = now
                last, seen = (sample if sample is not None else last), size
                for pid, cpu in (sample or {}).items():
                    if pid >= 0:
                        used[pid] = max(cpu, used.get(pid, 0.0))
                left = ("" if code is None else
                        f" (its own process ended with exit {code}; processes it started had not)")
                if sum(size) > max_output:
                    why = f"HUNG: printed more than {max_output} bytes without ending{left}"
                elif tree is None and now - printed_since >= idle:
                    why = (f"HUNG after {now - start:.0f}s: nothing printed for {idle:g}s, and "
                           f"this machine's CPU use could not be read, so it may have been "
                           f"working{left}")
                elif tree is not None and now - quiet_since >= idle:
                    why = (f"HUNG after {now - start:.0f}s: no CPU used and nothing printed "
                           f"for {idle:g}s{left}")
                elif sum(used.values()) > cap and now - printed_since >= idle:
                    why = (f"HUNG: used more than {cap:g} CPU seconds, its cap, and printed "
                           f"nothing for {idle:g}s{left}")
                if why:
                    _stop(proc, tree, last)
                    break
        except BaseException:
            _stop(proc, tree, last)  # an error while watching must not leave the run going
            raise
        finally:
            if tree is not None:
                tree.close()
        out.seek(0)
        err.seek(0)
        # Line ends as text=True gave them: a Windows "\r\n" written back out would double.
        output = (_text(out.read()) + _text(err.read())).replace("\r\n", "\n").replace("\r", "\n")
    secs = time.monotonic() - start
    if why or unknown:
        kept = output.rstrip("\n") + "\n" if output.strip() else ""
        return ("HUNG", None, kept + why, secs) if why else ("UNKNOWN", None, kept + unknown, secs)
    return "ENDED", code, output, secs


def is_pass_line(line: str) -> bool:
    """True only for a line that reports a pass, or a blank line.

    This list says what may be HIDDEN from a failing suite's log. It is short on purpose:
    a line in a format nobody has seen yet is not on it, so it is shown. The other way
    round (a list of what failure looks like) loses every failure the list did not
    predict. Plain string checks, no regex, so a huge line costs one pass over it.
    """
    s = line.strip().lower()
    if not s:
        return True
    for word in ("ok", "pass", "passed"):
        if s == word or (s.startswith(word) and s[len(word)] in " \t:|"):
            return True
    if s.endswith("... ok"):       # unittest -v: "test_x (mod.Case.test_x) ... ok"
        return True
    return s.strip(".") == ""      # unittest progress dots: "....."


def failure_report(output: str) -> list[str]:
    """The lines to print for a failing suite.

    THE FAULT THIS EXISTS FOR. The runner printed the last 40 lines and nothing else.
    skills/spm/scripts/test_preflight.py prints 89, so on 14/11/2026 two early failing
    checks left `FAIL: preflight (2 failing)` and 39 OK lines in the log, twice, and the
    names of the two checks were gone. (UNI-3406)

    So: the tail as before, and above it every line that is not a pass line. Bounded,
    because one runaway suite must not bury every other suite's result: HEAD_LINES from
    above the tail, TAIL_LINES of tail, LINE_CHARS per line. Whatever is left out is
    counted in the log, so a cut never looks like a complete picture.
    """
    def clip(line: str) -> str:
        if len(line) <= LINE_CHARS:
            return line
        return f"{line[:LINE_CHARS]} ...[{len(line) - LINE_CHARS} more chars cut]"

    lines = output.strip().splitlines()
    cut = max(0, len(lines) - TAIL_LINES)
    head, tail = lines[:cut], lines[cut:]
    if not head:
        return [clip(ln) for ln in tail]

    notable = [ln for ln in head if not is_pass_line(ln)]
    report = [f"-- above the last {len(tail)} lines: {len(notable)} line(s) that are not "
              f"pass lines, {len(head) - len(notable)} pass or blank line(s) hidden --"]
    report += [clip(ln) for ln in notable[:HEAD_LINES]]
    if len(notable) > HEAD_LINES:
        report.append(f"-- {len(notable) - HEAD_LINES} more line(s) not shown (cap "
                      f"{HEAD_LINES}); set ESTATE_TEST_LOG_DIR to keep the full output --")
    report.append(f"-- last {len(tail)} lines --")
    report += [clip(ln) for ln in tail]
    return report


# ---- did a test run at all (UNI-3690) --------------------------------------------------
# THE FAULT. Pass or fail was the exit status and nothing else. A suite with no main block
# defines its tests, calls none, exits 0 and read as PASS: three suites did, and on 27/12/2026
# one of them spent a whole review round (UNI-4324). So exit 0 now also needs a sign that a
# test ran, in one of the forms below. Printing something is NOT a sign ("initialising
# fixture" is text too), so a form this list does not know is refused by name, never passed.
#   a count    unittest `Ran 12 tests in 0.1s`, pytest `12 passed in 0.1s`, a script's
#              `12/12 passed` (or `12/12 controls held`). The last count printed decides, so
#              a run the suite was testing cannot speak for the suite's own.
#   a check    with no count anywhere: a line that names a passed check, `ok   <name>`.
# A test that was skipped did not run: when every test was skipped, none ran. A suite only one
# platform can run says so in the manifest, `run <path>  # all-skip: <why>`. That excuses
# "every test was skipped" and nothing else: the same suite with no main block still fails.
RAN, ALL_SKIPPED, NOTHING = "ran", "all skipped", "nothing"
ALL_SKIP_MARK = "all-skip:"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_UNITTEST = re.compile(r"Ran (\d+) tests? in [\d.]+s$")
_UNITTEST_END = re.compile(r"(?:OK|FAILED|NO TESTS RAN)(?: \((.*)\))?$")
_PYTEST = re.compile(r"=* ?((?:no tests ran|\d+ [a-z]+(?:, \d+ [a-z]+)*)) in [\d.]+s(?: \([\d:]+\))? ?=*$")
_FRACTION = re.compile(r"(\d+)/(\d+) (?:[a-z]+ )?(?:passed|pass|held)\b", re.IGNORECASE)
_NAMED_CHECK = re.compile(r"(?:ok|pass|passed)[ \t:|]+[^\s:|]", re.IGNORECASE)


def tests_ran(output: str) -> str:
    """RAN, ALL_SKIPPED or NOTHING: what a suite that exited 0 shows about its own tests."""
    last: tuple[int, int] | None = None  # (tests that ran, tests skipped) of the last count
    named = after_unittest = False
    for raw in output.splitlines():
        line = _ANSI.sub("", raw[:LINE_CHARS]).strip()
        if not line:
            continue
        if after_unittest and (end := _UNITTEST_END.match(line)):
            skipped = re.search(r"\bskipped=(\d+)", end.group(1) or "")
            if skipped and last:
                last = (last[0] - int(skipped.group(1)), int(skipped.group(1)))
        after_unittest = False
        if found := _UNITTEST.match(line):
            last, after_unittest = (int(found.group(1)), 0), True
        elif found := _PYTEST.match(line):
            tally = {word: int(n) for n, word in re.findall(r"(\d+) ([a-z]+)", found.group(1))}
            last = (sum(tally.get(w, 0) for w in ("passed", "xfailed", "xpassed")),
                    tally.get("skipped", 0))
        elif found := _FRACTION.match(line):
            last = (int(found.group(1)), 0)
        elif _NAMED_CHECK.match(line):
            named = True
    if last is None:
        return RAN if named else NOTHING
    if last[0] > 0:
        return RAN
    return ALL_SKIPPED if last[1] > 0 else NOTHING


# Where a suite's temp folder comes from. THE FAULT: six suites paste temp paths into
# shell command strings unquoted, and their cases add spaces on purpose where spaces are
# the subject. A caller TMPDIR with a space (the Mac Mini keeps TMPDIR on "/Volumes/Mini
# Mini 2T Storage") changed what every such command meant, and 6 of 131 suites failed
# for reasons that had nothing to do with the code under test. So the runner, not the
# caller's environment, decides: each suite gets a fresh folder on a whitespace-free path,
# removed after a pass and kept after a failure so its leftovers can be read.
TMP_FALLBACKS = ("/tmp", "/var/tmp")

# The same fault in another form: the free disk of the machine running the suites. The
# release gate and ci_mirror refuse to start below a floor (PR_RELEASE_GATE_MIN_FREE_GB,
# CI_MIRROR_EXEC_MIN_FREE_GB). Suites that drive them saw "refused to start for lack of
# disk" instead of the verdict they test whenever the runner was short of space
# (skills-library #366: 3 failures on the MacBook runner at 4.8 GB free, a pass on the Mac
# mini at the same commit). Eight suites each pasted their own setdefault; four did not.
# One owner now: every suite starts with both floors off. A suite that tests a floor sets
# its own value inside the suite, which this cannot override.
HOST_NEUTRAL_ENV = {"PR_RELEASE_GATE_MIN_FREE_GB": "0", "CI_MIRROR_EXEC_MIN_FREE_GB": "0"}
KEPT_TEMP: dict[str, str] = {}  # suite -> the temp folder kept because it failed


def suite_temp_base() -> str:
    """The caller's temp folder if its path has no whitespace, else the first usable
    fallback. No usable folder raises: a silent fallback to a spaced path is the fault."""
    for cand in (tempfile.gettempdir(), *TMP_FALLBACKS):
        if (cand and not any(ch.isspace() for ch in cand) and os.path.isdir(cand)
                and os.access(cand, os.W_OK)):
            return cand
    raise RuntimeError("no whitespace-free temp folder: TMPDIR is %r and none of %s is "
                       "usable" % (tempfile.gettempdir(), ", ".join(TMP_FALLBACKS)))


def run_suite(rel: str, base: str | None = None,
              cap: int | None = None) -> tuple[bool, float, str]:
    start = time.monotonic()
    if cap is None:
        default, suites, _ = load_limits()
        cap = cap_for(rel, default, suites)
    tmp = tempfile.mkdtemp(prefix="estate-suite-", dir=base or suite_temp_base())
    env = dict(os.environ, TMPDIR=tmp, TMP=tmp, TEMP=tmp, **HOST_NEUTRAL_ENV)
    # The shard selects which suites THIS process runs. A suite that starts this runner on a
    # fixture repo of its own must see a whole run, not a slice of its fixture.
    for key in (SHARD_ENV, SHARD_REPORT_ENV):
        env.pop(key, None)
    # A HUNG run keeps what it printed before it stuck: the only clue to where. It fails the
    # build, and its last line says it is HUNG, not that the code is wrong.
    state, code, output = run_bounded([sys.executable, rel], cwd=str(ROOT), env=env, cap=cap)[:3]
    ok = state == "ENDED" and code == 0
    if ok:
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        KEPT_TEMP[rel] = tmp  # printed by main beside the report, never mixed into output
    if os.environ.get("ESTATE_TEST_LOG_DIR"):
        log = Path(os.environ["ESTATE_TEST_LOG_DIR"]) / (rel + ".log")
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(output)
    return ok, time.monotonic() - start, output


def self_test() -> int:
    """Prove check_coverage can return non-empty. A coverage check that cannot fail is
    the same green-light-wired-to-nothing this file was written to remove, so it does
    not get to assert its own value without a demonstration."""
    cases = [
        ("an undeclared suite on disk is caught",
         (["a/test_x.py", "b/test_new.py"], {"a/test_x.py": "run"}), "NOT IN MANIFEST"),
        ("a manifest entry whose file is gone is caught",
         (["a/test_x.py"], {"a/test_x.py": "run", "b/test_old.py": "skip"}),
         "IN MANIFEST BUT NOT ON DISK"),
    ]
    failed = 0
    for name, (found, decisions), expect in cases:
        problems = check_coverage(found, decisions)
        hit = any(expect in p for p in problems)
        print(f"{'ok  ' if hit else 'FAIL'}  {name}")
        failed += 0 if hit else 1

    # The negative control. Without it, a check_coverage that returned a problem for
    # EVERY input would satisfy both cases above and fail every real build.
    clean = check_coverage(["a/test_x.py"], {"a/test_x.py": "run"})
    print(f"{'ok  ' if not clean else 'FAIL'}  a matching pair reports nothing")
    failed += 0 if not clean else 1

    # And prove a reasonless skip is rejected, since that is the rule that stops the
    # manifest degenerating into a list of everything anyone found inconvenient.
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
        fh.write("run a/test_x.py\nskip b/test_y.py\n")
        tmp = fh.name
    try:
        _, errors = parse_manifest(Path(tmp))
        hit = any("no reason" in e for e in errors)
        print(f"{'ok  ' if hit else 'FAIL'}  a skip with no reason is rejected")
        failed += 0 if hit else 1
    finally:
        os.unlink(tmp)

    # Did a test run at all (UNI-3690)? Each way to run none, then each form that shows one did.
    ran_cases = [
        ("", NOTHING), ("initialising fixture\n", NOTHING), ("test_x\nok\n", NOTHING),
        ("Ran 0 tests in 0.000s\n\nOK\n", NOTHING), ("Ran 0 tests in 0.000s\n\nNO TESTS RAN\n", NOTHING),
        ("===== no tests ran in 0.01s =====\n", NOTHING), ("0/0 passed\n", NOTHING), ("0/1 passed\n", NOTHING),
        ("PASS  an inner run\n0/0 passed\n", NOTHING), ("Ran 9 tests in 1.0s\n\nOK\n0/0 passed\n", NOTHING),
        ("Ran 3 tests in 0.1s\n\nOK (skipped=3)\n", ALL_SKIPPED), ("2 skipped in 0.01s\n", ALL_SKIPPED),
        ("Ran 3 tests in 0.1s\n\nOK (skipped=2)\n", RAN), ("Ran 1 test in 0.1s\n\nOK\n", RAN),
        ("===== 4 passed, 1 skipped in 0.31s =====\n", RAN), ("1 passed in 61.20s (0:01:01)\n", RAN),
        ("7/7 passed\n", RAN), ("7/7 controls held\n", RAN), ("0/0 passed\n10/10 passed\n", RAN),
        ("OK   | refused install\n", RAN), ("PASS: exit-code class\n", RAN),
    ]
    wrong = [(text, tests_ran(text), want) for text, want in ran_cases if tests_ran(text) != want]
    print(f"{'ok  ' if not wrong else 'FAIL'}  a suite that ran no test is told from one that did"
          + (f": {wrong}" if wrong else ""))
    failed += 0 if not wrong else 1

    # Time limits (UNI-3535). Red cases first: a cap under twice the measured run, the
    # shared default doing the same to an unlisted-cap suite, and a limit for a suite
    # that is not run. Then the matching clean case, so the check cannot be a constant.
    meas = {"s/test_a.py": {"cap_seconds": 900, "measured_seconds": 865, "source": "x"}}
    run_a = {"s/test_a.py": "run"}
    limit_cases = [
        ("a cap below 2x the measured run time is caught",
         check_time_limits(900, meas, run_a), "CAP TOO CLOSE TO RUN TIME"),
        ("a limit naming a suite the manifest does not run is caught",
         check_time_limits(900, {"s/test_a.py": dict(meas["s/test_a.py"], cap_seconds=1800)},
                           {"s/test_a.py": "skip"}), "NOT RUN"),
    ]
    for name, problems, expect in limit_cases:
        hit = any(expect in p for p in problems)
        print(f"{'ok  ' if hit else 'FAIL'}  {name}")
        failed += 0 if hit else 1
    ok_meas = {"s/test_a.py": dict(meas["s/test_a.py"], cap_seconds=1730)}
    clean = check_time_limits(900, ok_meas, run_a)
    print(f"{'ok  ' if not clean else 'FAIL'}  a cap of exactly 2x the measured run passes")
    failed += 0 if not clean else 1
    edge = check_time_limits(900, {"s/test_a.py": dict(meas["s/test_a.py"], cap_seconds=1729)},
                             run_a)
    print(f"{'ok  ' if edge else 'FAIL'}  a cap one second under 2x is caught")
    failed += 0 if edge else 1

    with tempfile.TemporaryDirectory() as td:
        bad = Path(td) / "limits.json"
        bad.write_text('{"suites": {"s/test_a.py": '
                       '{"cap_seconds": 1800, "measured_seconds": 0, "source": ""}}}')
        _, _, errs = load_limits(bad)
        hit = len(errs) == 2
        print(f"{'ok  ' if hit else 'FAIL'}  a zero measurement and an empty source are rejected")
        failed += 0 if hit else 1
        bad.write_text('{"suites": {"s/test_a.py": {"cap_seconds": Infinity, '
                       '"measured_seconds": NaN, "source": "x"}}}')
        _, _, errs = load_limits(bad)
        hit = len(errs) == 2
        print(f"{'ok  ' if hit else 'FAIL'}  an infinite cap and a NaN measurement are rejected")
        failed += 0 if hit else 1
        bad.write_text("{not json")
        _, _, errs = load_limits(bad)
        hit = bool(errs)
        print(f"{'ok  ' if hit else 'FAIL'}  an unreadable limits file is an error, not the default")
        failed += 0 if hit else 1

    # How a run ends (UNI-3686). A run is stopped only on evidence of no progress, never for
    # being slow and never for CPU use while it still prints. No case's verdict reads a clock:
    # each planted run either ends by itself (by CPU work done or by its own children) or
    # never ends, so only the rule under test can stop it.
    def _pid_alive(pid: int) -> bool:
        if os.name != "nt":
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except OSError:
                return True
            return True
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        h = k.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0x102  # WAIT_TIMEOUT
        finally:
            k.CloseHandle(ctypes.c_void_p(h))

    alive = ("import time\nend = time.monotonic() + 6\nwhile time.monotonic() < end:\n"
             "    t = time.process_time() + 0.05\n    while time.process_time() < t: pass\n"
             "    time.sleep(0.25)\n")
    # Busy for 4 CPU seconds, printing as it goes, then done: ends by CPU work, not by a clock.
    busy_printing = ("import time\nwhile time.process_time() < 4:\n"
                     "    t = time.process_time() + 0.05\n    while time.process_time() < t: pass\n"
                     "    print('progress', flush=True)\n")
    # The parent ends at once; a child it started finishes 3 s later and leaves a marker.
    outlived = ("import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', "
                "'import sys, time; time.sleep(3); open(sys.argv[1], \"w\").write(\"done\")', "
                "sys.argv[1]])\n")
    # The parent ends at once; a child it started never ends and records its pid.
    left_behind = ("import subprocess, sys\np = subprocess.Popen([sys.executable, '-c', "
                   "'import time; time.sleep(100000)'])\nopen(sys.argv[1], 'w').write(str(p.pid))\n")
    # A child in a new session (outside the run's process group) that never ends. "seen": the
    # parent lives 2.5 s, so samples see the child before the parent ends. "now": the parent
    # ends at once, so only a subreaper (Linux) or a job (Windows) can still find the child.
    detached = ("import subprocess, sys, time\np = subprocess.Popen([sys.executable, '-c', "
                "'import time; time.sleep(100000)'], start_new_session=True)\n"
                "open(sys.argv[1], 'w').write(str(p.pid))\n")
    detached_seen = detached + "time.sleep(2.5)\n"
    detached_now = detached + "\n"
    printing = "import time\nfor i in range(15):\n    print(i, flush=True)\n    time.sleep(0.2)\n"
    run_cases = [
        # label, source, run_bounded options, CPU readable, (state, code, last line has)
        ("a slow run that keeps working is not stopped at its cap",
         alive, dict(cap=3, idle=30), True, ("ENDED", 0, None)),
        ("a run that does nothing is HUNG",
         "import time\ntime.sleep(600)\n", dict(cap=900, idle=2), True,
         ("HUNG", None, "no CPU used and nothing printed for 2s")),
        ("a loop that never ends and prints nothing is HUNG past its CPU cap",
         "while True: pass\n", dict(cap=2, idle=3), True,
         ("HUNG", None, "used more than 2 CPU seconds, its cap, and printed nothing for 3s")),
        ("a busy run that keeps printing is not stopped at its CPU cap",
         busy_printing, dict(cap=1, idle=10), True, ("ENDED", 0, None)),
        ("a run that prints without end is HUNG at the output cap",
         "while True: print('x' * 1000, flush=True)\n",
         dict(cap=900, idle=600, max_output=200_000), True,
         ("HUNG", None, "printed more than 200000 bytes")),
        ("a child that outlives its parent is waited for",
         outlived, dict(cap=900, idle=30), True, ("ENDED", 0, None)),
        ("a child left running that never ends is HUNG, not ENDED",
         left_behind, dict(cap=900, idle=2), True,
         ("HUNG", None, "its own process ended with exit 0; processes it started had not")),
        ("a child that leaves the run's group, seen once, is still tracked: HUNG, not ENDED",
         detached_seen, dict(cap=900, idle=4), True,
         ("HUNG", None, "its own process ended with exit 0; processes it started had not")),
        ("a child that leaves the run's group as its parent ends is HUNG, not ENDED",
         detached_now, dict(cap=900, idle=2), True,
         ("HUNG", None, "its own process ended with exit 0; processes it started had not")),
        ("with processes unreadable, a run that keeps printing is not stopped, and its end is "
         "UNKNOWN, not ENDED", printing, dict(cap=1, idle=10), False,
         ("UNKNOWN", None, "whether the processes it started have ended is not known")),
        ("with CPU unreadable, a run that prints nothing is HUNG and says CPU was not read",
         "import time\ntime.sleep(600)\n", dict(cap=5, idle=2), False,
         ("HUNG", None, "nothing printed for 2s, and this machine's CPU use could not be read")),
    ]
    global _watch
    real_watch = _watch
    with tempfile.TemporaryDirectory() as td:
        for label, source, opts, readable, (want_state, want_code, want_line) in run_cases:
            if source is detached_now and sys.platform == "darwin":
                print(f"limit {label}: not run here, the named macOS limit in _PosixTree")
                continue
            src, mark = Path(td) / "case.py", Path(td) / "mark"
            src.write_text(source)
            mark.unlink(missing_ok=True)
            if not readable:
                _watch = lambda proc: None  # noqa: E731 - this machine "cannot read CPU"
            try:
                state, code, out, _ = run_bounded([sys.executable, str(src), str(mark)], **opts)
                got = f"{state} {code}: {(out.splitlines() or [''])[-1][:120]}"
            except Exception as exc:  # noqa: BLE001 - a crash is a failed control, named
                state, code, out, got = "CRASH", None, "", f"{type(exc).__name__}: {exc}"
            finally:
                _watch = real_watch
            hit = (state, code) == (want_state, want_code) and (
                want_line is None or bool(out.splitlines()) and want_line in out.splitlines()[-1])
            if source is outlived:
                hit = hit and mark.exists()  # it returned only after the child had finished
                got += f"; child finished: {mark.exists()}"
            if source in (left_behind, detached_seen, detached_now) and mark.exists():
                pid = int(mark.read_text())
                for _ in range(50):  # a killed child may stay a zombie until it is reaped
                    still = _pid_alive(pid)
                    if not still:
                        break
                    time.sleep(0.1)
                hit = hit and not still  # the child left behind was stopped with the run
                got += f"; child still running: {still}"
                if still:
                    try:
                        os.kill(pid, 9 if os.name != "nt" else 15)
                    except OSError:
                        pass
            print(f"{'ok  ' if hit else 'FAIL'}  {label}" + ("" if hit else f": {got}"))
            failed += 0 if hit else 1

    # An error while watching, or while the watcher starts, must not leave the run going. The
    # planted run writes a beat every 0.1 s and never ends by itself; after the error its file
    # must stop growing. A stopped run writes nothing, so a slow machine cannot fail this.
    class _Broken:
        def sample(self):
            raise RuntimeError("planted watcher error")

        def kill(self, last):
            pass

        def close(self):
            pass

    def _broken_start(proc):
        raise RuntimeError("planted watcher start error")

    for label, planted in (("an error while watching stops the run, not leaves it",
                            lambda proc: _Broken()),
                           ("an error while the watcher starts stops the run, not leaves it",
                            _broken_start)):
        with tempfile.TemporaryDirectory() as td:
            beat, pid_file = Path(td) / "beat", Path(td) / "pid"
            src = Path(td) / "beats.py"
            src.write_text("import os, sys, time\nopen(sys.argv[2], 'w').write(str(os.getpid()))\n"
                           "while True:\n    open(sys.argv[1], 'a').write('.')\n"
                           "    time.sleep(0.1)\n")
            raised = False
            _watch = planted
            try:
                run_bounded([sys.executable, str(src), str(beat), str(pid_file)], cap=900,
                            idle=600)
            except RuntimeError:
                raised = True
            finally:
                _watch = real_watch
            before = beat.stat().st_size if beat.exists() else 0
            time.sleep(3)
            after = beat.stat().st_size if beat.exists() else 0
            hit = raised and after == before
            if not hit and pid_file.exists():  # the planted run is still going: end it here
                try:
                    os.kill(int(pid_file.read_text()), 9 if os.name != "nt" else 15)
                except (OSError, ValueError):
                    pass
            print(f"{'ok  ' if hit else 'FAIL'}  {label}"
                  + ("" if hit else f": raised={raised}, beat file grew {before} -> {after}"))
            failed += 0 if hit else 1

    # SHARDS. The split is the one place a suite could fall between matrix jobs, so it has
    # to prove both directions: every suite in exactly one shard, and a broken split caught.
    import random
    rng = random.Random(7)
    names = [f"d{k % 9}/test_{k}.py" for k in range(271)]
    weights = {r: rng.choice([0.2, 1.0, 5.0, 40.0, 110.0]) for r in names[::2]}
    held = all(not partition_problems(names, partition(names, n, weights)) for n in range(1, 17))
    print(f"{'ok  ' if held else 'FAIL'}  every suite lands in exactly one shard, for 1..16 shards")
    failed += 0 if held else 1
    same = partition(names, 8, weights) == partition(list(reversed(names)), 8, dict(weights))
    print(f"{'ok  ' if same else 'FAIL'}  the split is the same whatever order the suites arrive in")
    failed += 0 if same else 1
    good = partition(names, 8, weights)
    broken = [good[0] + [good[1][0]], *good[1:]]          # one suite in two shards
    lost = [good[0][1:], *good[1:]]                       # one suite in none
    caught = (any("more than one shard" in p for p in partition_problems(names, broken))
              and any("in no shard" in p for p in partition_problems(names, lost)))
    print(f"{'ok  ' if caught else 'FAIL'}  a duplicated or a dropped suite is caught")
    failed += 0 if caught else 1
    loads = [sum(weights.get(r, DEFAULT_WEIGHT_S) for r in sh) for sh in good]
    even = max(loads) - min(loads) <= max(weights.values())
    print(f"{'ok  ' if even else 'FAIL'}  shards differ by at most the longest suite")
    failed += 0 if even else 1
    mac, linux = split_plan(names, 6, weights, names[:20] + ["not/in/plan.py"])
    whole = not partition_problems(names, [mac, *linux]) and set(mac) == set(names[:20])
    print(f"{'ok  ' if whole else 'FAIL'}  macOS shard + Linux shards hold every suite once")
    failed += 0 if whole else 1
    rejected = 0
    for spec in ("", "3", "0/8", "9/8", "1/0", "a/b", "1/65", "-1/8"):
        try:
            parse_shard(spec)
        except ValueError:
            rejected += 1
    ok_spec = rejected == 8 and parse_shard(" 3/8 ") == (3, 8) and parse_shard("macos") == (0, 0)
    print(f"{'ok  ' if ok_spec else 'FAIL'}  a malformed {SHARD_ENV} is refused, never read as all or none")
    failed += 0 if ok_spec else 1

    print("\nself-test: " + ("all controls held" if not failed else f"{failed} BROKEN"))
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()

    found = discover(ROOT)
    decisions, errors = parse_manifest(MANIFEST)
    problems = errors + check_coverage(found, decisions)
    default_cap, caps, limit_errors = load_limits()
    problems += limit_errors
    if not limit_errors:
        problems += check_time_limits(default_cap, caps, decisions)
    if "--check-limits" in argv:
        if problems:
            print("TIME LIMIT CHECK FAILED:\n")
            for p in problems:
                print("  " + p)
            return 1
        print(f"time limits ok: default {default_cap}s, {len(caps)} suite(s) with a "
              f"measured cap" + ("" if LIMITS.exists() else
                                 f" ({LIMITS.name} is ABSENT: every suite gets the default)"))
        return 0

    macos, mac_errors = load_macos()
    problems += mac_errors + [
        f"{MACOS_LIST.name}: {r} is not a `run` or `hosted-skip` suite in {MANIFEST.name}"
        for r in macos if decisions.get(r) not in ("run", "hosted-skip")]
    to_run, skipped, hosted_skipped = plan(found, decisions)
    # UNI-3903: `--suite <path>` (repeatable) runs only the named suites, each exactly as the
    # full run does (same interpreter, cwd, temp folder, env and time cap). The gate's
    # --affected-tests calls this, so a local affected run and CI cannot disagree about HOW a
    # suite runs. A named suite must be one this run would run; anything else refuses.
    wanted = [argv[i + 1] for i, a in enumerate(argv) if a == "--suite" and i + 1 < len(argv)]
    if "--suite" in argv:
        unknown = [s for s in wanted if s not in to_run]
        if argv.count("--suite") != len(wanted) or not wanted or unknown:
            problems.append("--suite must name suites this run would run (`run` in "
                            f"{MANIFEST.name}); not runnable here: {unknown or 'missing path'}")
        to_run, skipped, hosted_skipped = [f for f in to_run if f in wanted], [], []

    sharding = "--partition" in argv or bool(os.environ.get(SHARD_ENV, "").strip())
    # UNI-4123: the local CI mirror does not run the sharded jobs, so `checks` runs the
    # `hosted-skip` suites with this option there. Only ever all of them, and nothing else.
    if "--hosted-skip" in argv:
        if sharding or "--suite" in argv:
            problems.append(f"--hosted-skip cannot be combined with --suite, --partition or {SHARD_ENV}")
        if on_hosted_runner():
            problems.append("--hosted-skip: a GitHub-hosted runner cannot run these suites")
        to_run, skipped = [f for f in to_run if decisions.get(f) == "hosted-skip"], []
    # Splitting without the list would send every macOS-only suite to Linux, where it can pass by
    # skipping what it guards. An unsplit run does not read the list, so it does not need one.
    if sharding and not macos and not mac_errors:
        problems.append(f"{MACOS_LIST.name} is missing or names no suite, so the plan cannot be split")

    shard = None
    if "--partition" in argv:
        at = argv.index("--partition")
        try:
            n = parse_shard(f"1/{argv[at + 1]}")[1] if at + 1 < len(argv) else parse_shard("")[1]
        except ValueError as e:
            problems.append(f"--partition N: {e}")
            n = 0
        if problems:
            print("MANIFEST COVERAGE FAILED:\n" + "\n".join("  " + p for p in problems))
            return 1
        weights = load_weights()
        mac, linux = split_plan(to_run, n, weights, macos)
        shards = [mac, *linux]
        for k, sh in enumerate(shards):
            est = sum(weights.get(r, DEFAULT_WEIGHT_S) for r in sh)
            print(f"shard {'macos' if k == 0 else f'{k}/{n}'}: {len(sh)} suites, about {est:.0f}s")
        bad = partition_problems(to_run, shards)
        print(f"total {sum(len(sh) for sh in shards)} of {len(to_run)} planned suites; "
              f"plan sha256 {plan_digest(to_run)}")
        for rel in to_run:
            print(f"  plan  {rel}")
        for p in bad:
            print("  PARTITION BROKEN: " + p)
        return 1 if bad else 0
    if os.environ.get(SHARD_ENV, "").strip():
        if "--suite" in argv:
            problems.append(f"{SHARD_ENV} and --suite cannot be combined")
        try:
            shard = parse_shard(os.environ[SHARD_ENV])
        except ValueError as e:
            problems.append(str(e))
    if shard and not problems:
        full_plan = list(to_run)
        mac, linux = split_plan(full_plan, max(shard[1], 1), load_weights(), macos)
        to_run = mac if shard == (0, 0) else linux[shard[0] - 1]
        label = "macos" if shard == (0, 0) else f"{shard[0]}/{shard[1]}"
        print(f"shard {label}: {len(to_run)} of {len(full_plan)} planned suites "
              f"(the other shards run the rest; `checks` proves the union is the plan; "
              f"plan sha256 {plan_digest(full_plan)})")

    print(f"discovered {len(found)} suite(s): {len(to_run)} to run, {len(skipped)} "
          f"declared skipped" + (f", {len(hosted_skipped)} hosted-skip" if hosted_skipped else ""))
    for f in hosted_skipped:
        print(f"  hosted-skip  {f}  (left out on a GitHub-hosted runner; the local mirror runs it)")
    if problems:
        print("\nMANIFEST COVERAGE FAILED — the set of suites CI runs is not decided:\n")
        for p in problems:
            print("  " + p)
        return 1
    if "--list" in argv:
        for f in to_run:
            print(f"  run   {f}")
        for f in skipped:
            print(f"  skip  {f}")
        for f in hosted_skipped:
            print(f"  hosted-skip  {f}")
        return 0
    if not to_run:
        print("\nNo suites to run. That is not a pass — discovery or the manifest is "
              "wrong, and a build that runs nothing must never report green.")
        return 1

    try:
        base = suite_temp_base()
    except RuntimeError as e:
        print(f"\nCANNOT RUN: {e}")
        return 1
    if not LIMITS.exists():
        print(f"{LIMITS.name} is absent: every suite gets the {default_cap}s default")
    if base != tempfile.gettempdir():
        print(f"TMPDIR {tempfile.gettempdir()!r} contains whitespace; suites use {base}")

    failures, ran_none = [], []
    may_skip_all = all_skip_reasons(MANIFEST)
    results: dict[str, dict] = {}
    for f in to_run:
        ok, secs, output = run_suite(f, base, cap_for(f, default_cap, caps))
        shown = tests_ran(output) if ok else RAN  # a red suite is already red
        excused = shown == ALL_SKIPPED and f in may_skip_all
        ok = ok and (shown == RAN or excused)
        results[f] = {"status": "PASS" if ok else "FAIL", "seconds": round(secs, 1)}
        print(f"{'PASS' if ok else 'FAIL'}  {f}  ({secs:.1f}s)"
              + (f"  every test skipped, as declared: {may_skip_all[f]}" if excused else ""))
        if not ok:
            failures.append(f)
            if shown != RAN:
                ran_none.append(f)
                print("  NO TEST RAN: it exited 0 but " + (
                    f"every test in it was skipped. If that is right on some machine, write "
                    f"`run  {f}  # {ALL_SKIP_MARK} <why>` in {MANIFEST.name}." if shown == ALL_SKIPPED
                    else "shows no sign that a test ran. Does it end with a main block that calls "
                         "its tests and prints a count (`12/12 passed`)? See tests_ran()."))
            print("\n".join("      " + ln for ln in failure_report(output)))
            if f in KEPT_TEMP:
                print(f"  temp folder kept for inspection: {KEPT_TEMP[f]}")

    print(f"\n{len(to_run) - len(failures)}/{len(to_run)} suites passed"
          + (f"; {len(skipped)} declared skipped (NOT passes — see the manifest for why)"
             if skipped else ""))
    if failures:
        print("failed: " + ", ".join(failures))
    if ran_none:
        print("exited 0 with no test run: " + ", ".join(ran_none))
    report = os.environ.get(SHARD_REPORT_ENV, "").strip()
    if shard and report:
        Path(report).write_text(json.dumps({
            "shard": "macos" if shard == (0, 0) else shard[0], "of": shard[1], "plan_total": len(full_plan),
            "plan_sha256": plan_digest(full_plan), "suites": results}, indent=1) + "\n")
        print(f"shard report: {report}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
