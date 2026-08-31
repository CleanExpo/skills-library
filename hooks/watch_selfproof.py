"""Re-prove the hook install on a cadence, because an install is an EVENT.

WHY THIS EXISTS
---------------
2026-08-17, PHILL_DESKTOP. `install.py` put six hooks in place at 15:31-15:35
and refused to exit 0 until `selfproof.py` passed 6/6 from the installed
location. That closed "reinstalling stale bugs". It did not close, and could
not close, "something reverts the install two hours later".

At ~17:49:45 three of the six files - 03_quality_gate.py, violation_log.py and
decision_rights_matrix.py - were restored to their pre-install versions.
selfproof went from 6/6 to 1/6. Nothing noticed. It was found only because a
human happened to run selfproof by hand during a session resume, and the only
reason the five failures could be read as REAL rather than as a dead harness was
that 04_evidence_gate.py happened to survive and hold the floor.

The estate's whole defect class is state assumed from a past event. Here it
appeared inside the remedy for that class. So: prove still-installed on a
cadence, and write the proof somewhere that survives.

DESIGN NOTES, each one paid for
-------------------------------
* The heartbeat is written OFF ~/.claude. That directory's .gitignore line 1 is
  `*` and a scheduled job rebases it every 15 minutes; a record kept there is
  not durable and is not visible to git either way.
* An ABSENT heartbeat must be as loud as a FAILING one. `--check` treats a
  missing or stale record as DEGRADED, never as healthy. Absent is UNKNOWN, not
  benign - a watcher that gets unregistered would otherwise look identical to a
  watcher reporting all-clear, which is the exact failure this file exists to
  catch, reproduced one level up.
* selfproof's exit code is captured directly from the subprocess, never through
  a pipe. `cmd | tail` reports tail's status; that trap has already produced a
  false green in this estate twice.
* The heartbeat records a SHA-256 of selfproof.py itself. A reverted or
  neutered prover (`exit 0`) would otherwise report a healthy 6/6 forever, and
  the watcher would faithfully relay it.
* It records host, user and the HOME it actually checked, because "the hooks are
  fine" is a claim about one directory on one machine for one account.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import pathlib
import platform
import re
import socket
import subprocess
import sys

# The reporter must never take the hook down with it: if hook_failure.py is
# missing, fall back to stderr rather than raising.
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from hook_failure import record_failure
except Exception:  # noqa: BLE001
    def record_failure(hook, where, exc=None, note=None):
        sys.stderr.write("[hook-failure:no-module] {} {} {!r} {!r}\n".format(
            hook, where, exc, note))

TOTAL_CHECKS = 6
STALE_AFTER_SECONDS = 3600  # two 15-minute intervals plus slack


def durable_dir():
    """The heartbeat's home, deliberately NOT under ~/.claude.

    Defaults to the estate harness directory that already holds
    hook-failures.jsonl, so the failure channel and the liveness channel sit
    together and one `ls` answers both questions.
    """
    override = os.environ.get("HOOK_WATCH_DIR")
    if override:
        return pathlib.Path(override)
    return pathlib.Path.home() / "Pi-CEO" / ".harness" / "swarm"


def heartbeat_path():
    return durable_dir() / "selfproof-heartbeat.jsonl"


def degraded_marker():
    return durable_dir() / "HOOKS-DEGRADED.json"


def selfproof_path():
    override = os.environ.get("HOOK_SELFPROOF")
    if override:
        return pathlib.Path(override)
    return pathlib.Path.home() / ".claude" / "hooks" / "selfproof.py"


def home_or_unknown():
    """`Path.home()` RAISES when it cannot resolve a home directory.

    Found by a test that ran the watcher with a stripped environment. `home` is
    a metadata field on the record - it says which account's ~/.claude was
    checked - and it must never be able to take down a watcher that is otherwise
    working. A scheduled task started in an odd context is exactly where this
    would have fired, and a crash there is silence, which is the failure mode
    this file exists to remove.
    """
    try:
        return str(pathlib.Path.home())
    except (RuntimeError, OSError):
        return "UNKNOWN"


def sha256_of(path):
    try:
        return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()[:16]
    except OSError:
        return None


def parse_k(output):
    """Recover how many checks produced their evidence.

    Two shapes, because selfproof prints one on success and one on failure:
      "SELF-PROOF HELD: all 6 checks produced the evidence they claim to produce."
      "SELF-PROOF FAILED: 5 of 6 hooks could not report a failure."
    Counting "  ok " lines is the fallback and is the most direct measure of all.
    """
    m = re.search(r"SELF-PROOF FAILED:\s*(\d+)\s+of\s+(\d+)", output)
    if m:
        failed, total = int(m.group(1)), int(m.group(2))
        return total - failed, total
    m = re.search(r"SELF-PROOF HELD:\s*all\s+(\d+)\s+checks", output)
    if m:
        total = int(m.group(1))
        return total, total
    ok_lines = len(re.findall(r"^\s+ok\s+", output, flags=re.M))
    fail_lines = len(re.findall(r"^\s+FAIL\s+", output, flags=re.M))
    if ok_lines or fail_lines:
        return ok_lines, ok_lines + fail_lines
    return None, None


def run_once():
    sp = selfproof_path()
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    record = {
        "ts": now,
        "host": socket.gethostname(),
        "platform": platform.system(),
        "user": os.environ.get("USERNAME") or os.environ.get("USER") or "?",
        "home": home_or_unknown(),
        "selfproof": str(sp),
        "selfproof_sha16": sha256_of(sp),
    }

    if not sp.exists():
        # The prover itself is gone. That is not a pass and not a crash - it is
        # the most severe reading available, because nothing is being proven.
        record.update({"k": 0, "total": TOTAL_CHECKS, "exit": None,
                       "verdict": "DEGRADED", "reason": "selfproof.py is missing"})
        return record

    try:
        # No pipe. The exit code comes straight off the process.
        proc = subprocess.run([sys.executable, str(sp)],
                              capture_output=True, text=True, timeout=300)
    except Exception as e:
        # This is the watcher of the prover. When it cannot run selfproof at all,
        # nothing downstream distinguishes "the prover failed" from "the watcher
        # failed" — both surface as DEGRADED. Record which one it was.
        record_failure("watch_selfproof.py", "run_selfproof", e,
                       note="could not execute {}".format(sp))
        record.update({"k": None, "total": TOTAL_CHECKS, "exit": None,
                       "verdict": "DEGRADED", "reason": "could not run selfproof: {}".format(e)})
        return record

    out = (proc.stdout or "") + (proc.stderr or "")
    k, total = parse_k(out)
    record.update({
        "k": k,
        "total": total if total else TOTAL_CHECKS,
        "exit": proc.returncode,
        # Unparseable output is DEGRADED, never healthy. A prover whose format
        # changed is a prover we cannot read, which is not the same as a pass.
        "verdict": ("HELD" if (proc.returncode == 0 and k is not None and total and k == total)
                    else "DEGRADED"),
    })
    if record["verdict"] == "DEGRADED":
        record["reason"] = "selfproof exit {}, {} of {} checks held".format(
            proc.returncode, k, total)
        record["failing"] = re.findall(r"^\s+FAIL\s+(.+?)$", out, flags=re.M)[:10]
    return record


def write_record(record):
    d = durable_dir()
    d.mkdir(parents=True, exist_ok=True)
    with heartbeat_path().open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")

    marker = degraded_marker()
    if record["verdict"] == "DEGRADED":
        marker.write_text(json.dumps(record, indent=2), encoding="utf-8")
    elif marker.exists():
        marker.unlink()
    return record


def latest_record():
    p = heartbeat_path()
    if not p.exists():
        return None
    last = None
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            last = json.loads(line)
        except ValueError:
            continue
    return last


def check():
    """Read the heartbeat and rule on it. Exit 0 only for a FRESH, HELD record.

    Silence is the failure mode this whole file is about, so a missing or stale
    heartbeat exits non-zero exactly like a failing one. If the watcher stops
    running, this must go red - otherwise removing the watcher would be the
    quietest way to make the estate look healthy.
    """
    rec = latest_record()
    if rec is None:
        print("DEGRADED: no heartbeat at {} - the watcher has never run, or its "
              "record was removed. Absent is UNKNOWN, not benign.".format(heartbeat_path()))
        return 2
    try:
        ts = datetime.datetime.fromisoformat(rec["ts"])
    except (KeyError, ValueError):
        print("DEGRADED: heartbeat has no readable timestamp: {!r}".format(rec.get("ts")))
        return 2
    age = (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
    if age > STALE_AFTER_SECONDS:
        print("DEGRADED: heartbeat is {:.0f}s old (stale after {}s). Last verdict {} "
              "on {} - but that was then.".format(age, STALE_AFTER_SECONDS,
                                                  rec.get("verdict"), rec.get("host")))
        return 2
    if rec.get("verdict") != "HELD":
        print("DEGRADED: {} of {} checks held on {} at {} - {}".format(
            rec.get("k"), rec.get("total"), rec.get("host"), rec.get("ts"),
            rec.get("reason", "")))
        for f in rec.get("failing", []):
            print("    FAIL {}".format(f))
        return 1
    print("HELD: {}/{} on {} at {} ({:.0f}s ago), selfproof sha {}".format(
        rec.get("k"), rec.get("total"), rec.get("host"), rec.get("ts"), age,
        rec.get("selfproof_sha16")))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true",
                    help="read the latest heartbeat and rule on it; do not run selfproof")
    a = ap.parse_args()

    if a.check:
        return check()

    rec = write_record(run_once())
    print("{} {} k={}/{} exit={} -> {}".format(
        rec["ts"], rec["host"], rec.get("k"), rec.get("total"),
        rec.get("exit"), rec["verdict"]))
    if rec["verdict"] != "HELD":
        print("record: {}".format(degraded_marker()))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
