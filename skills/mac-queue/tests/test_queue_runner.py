#!/usr/bin/env python3
"""Tests for the unattended Mac job queue (skills/mac-queue).

Every test runs the real runner script (zsh) in a throwaway HOME with a stub `claude`
that writes start/end times, so parallelism, serialisation, the drain loop, NOT-BEFORE,
claims, the time limit and the LIVE STATE block are measured, not assumed.

    python3 skills/mac-queue/tests/test_queue_runner.py
    MAC_QUEUE_RUNNER=/path/to/other/queue-runner.sh python3 ...   # run against another copy

Stdlib only. Needs zsh, jq and python3 (all present on macOS). A `gtimeout` stub is
written when the host has neither gtimeout nor timeout, so the time-limit path is still
exercised rather than skipped.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
RUNNER = Path(os.environ.get("MAC_QUEUE_RUNNER", SKILL / "scripts" / "queue-runner.sh"))
REFRESH = Path(os.environ.get("MAC_QUEUE_REFRESH", SKILL / "scripts" / "queue-refresh.py"))
INSTALLER = SKILL / "scripts" / "install.sh"

STUB_CLAUDE = r'''#!/usr/bin/env python3
# Stub claude: records the prompt and start/end times, then behaves per markers in the job.
import json, os, re, sys, time
args = sys.argv[1:]
prompt = args[args.index("-p") + 1] if "-p" in args else ""
home = os.environ["HOME"]
m = re.search(r"JOBID=(\S+)", prompt)
jid = m.group(1) if m else "unknown"
if "--resume" in args:                       # the runner reopened a session: log it, then finish or not
    sid = args[args.index("--resume") + 1]
    with open(os.path.join(home, "resume-calls.log"), "a") as f:
        f.write(json.dumps({"sid": sid, "cwd": os.getcwd(), "prompt": prompt, "args": args}) + "\n")
    if "slow" in sid:
        time.sleep(30)
    if "forget" in sid:
        result = "still waiting for the review"
    else:
        result = "collected\nSTATUS: green | PRs: https://github.com/o/r/pull/8 | waiting on Phill: nothing"
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": result, "session_id": sid}))
    sys.exit(0)
calls = os.path.join(home, "stub-calls.log")
with open(os.path.join(home, "nice-%s.txt" % jid), "w") as f:
    f.write(str(os.nice(0)))
with open(os.path.join(home, "prompt-%s.txt" % jid), "w") as f:
    f.write(prompt)
with open(calls, "a") as f:
    f.write("start %s %.3f\n" % (jid, time.time()))
if "KILLWORKER" in prompt:
    import subprocess, signal
    gp = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(os.getppid())], capture_output=True, text=True).stdout.strip())
    os.kill(gp, signal.SIGKILL)
    time.sleep(1)
    sys.exit(1)                         # the run ends too, with nothing written
m = re.search(r"SLEEP=(\d+(?:\.\d+)?)", prompt)
if m:
    time.sleep(float(m.group(1)))
with open(calls, "a") as f:
    f.write("end %s %.3f\n" % (jid, time.time()))
m = re.search(r"RESULT<<(.*?)>>", prompt, re.S)
if m:
    result = m.group(1)
elif "NOSTATUS" in prompt:
    result = "did the work but forgot the line"
elif "REDSTATUS" in prompt:
    result = "STATUS: red | PRs: none | waiting on Phill: a decision"
else:
    result = "ok\nSTATUS: green | PRs: https://github.com/o/r/pull/7 | waiting on Phill: nothing"
out = {"type": "result", "subtype": "success", "is_error": "ISERROR" in prompt, "result": result}
m = re.search(r"SESSION=(\S+)", prompt)
if m:
    out["session_id"] = m.group(1)
print(json.dumps(out))
sys.exit(3 if "EXIT3" in prompt else 0)
'''

STUB_GH = r'''#!/usr/bin/env python3
# Stub gh: canned answers for the calls queue-refresh makes. GH_STUB_FAIL=1 fails every call.
import json, os, sys, time
a = sys.argv[1:]
with open(os.path.join(os.environ["HOME"], "gh-calls.log"), "a") as f:
    f.write(" ".join(a) + "\n")
if os.environ.get("GH_STUB_FAIL"):
    sys.stderr.write("gh: network down\n"); sys.exit(1)
if a[:2] == ["pr", "list"] and os.environ.get("GH_STUB_EMPTY"):
    print("[]")
elif a[:2] == ["pr", "list"]:
    print(json.dumps([{"number": 42, "headRefOid": "abc1234def5678ab", "mergeable": "CONFLICTING",
                        "isDraft": True, "title": "Fix the thing",
                        "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))}]))
elif a[:1] == ["api"] and a[1].endswith("/check-runs?per_page=100"):
    print(json.dumps({"total_count": 3, "check_runs": [
        {"status": "completed", "conclusion": "success"},
        {"status": "completed", "conclusion": "failure"},
        {"status": "in_progress", "conclusion": None}]}))
elif a[:1] == ["api"] and a[1].startswith("repos/"):
    print(json.dumps({"default_branch": "trunk"}))
else:
    sys.exit(1)
'''

STUB_TIMEOUT = r'''#!/usr/bin/env python3
# Minimal GNU-timeout stand-in for hosts without coreutils: 124 on expiry, 137 after --kill-after.
import subprocess, sys, signal
a = sys.argv[1:]
kill_after = None
while a and a[0].startswith("--"):
    if a[0].startswith("--kill-after="):
        kill_after = float(a[0].split("=", 1)[1].rstrip("s"))
    a = a[1:]
limit = float(a[0].rstrip("s")); cmd = a[1:]
p = subprocess.Popen(cmd)
try:
    sys.exit(p.wait(timeout=limit))
except subprocess.TimeoutExpired:
    p.send_signal(signal.SIGTERM)
    try:
        p.wait(timeout=kill_after or 60); sys.exit(124)
    except subprocess.TimeoutExpired:
        p.kill(); p.wait(); sys.exit(137)
'''

STUB_BOARD = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.path.join(os.environ["HOME"], "board-calls.log"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
if sys.argv[1:2] == ["update"] and not os.path.exists(os.path.join(os.environ["HOME"], "board-card-exists")):
    sys.stderr.write("no card\n"); sys.exit(1)
if sys.argv[1:2] == ["add"]:
    open(os.path.join(os.environ["HOME"], "board-card-exists"), "w").close()
'''


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


class Sandbox:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="macq-"))
        self.home = self.root / "home"
        self.q = self.home / "session-handoffs" / "queue"
        for d in (self.q / "done", self.q / "log", self.home / ".local" / "bin", self.home / "bin",
                  self.home / ".t3" / "caches"):
            d.mkdir(parents=True, exist_ok=True)
        self.bin = self.home / ".local" / "bin"
        _write_exec(self.bin / "claude", STUB_CLAUDE)
        _write_exec(self.bin / "gh", STUB_GH)
        _write_exec(self.bin / "board-stub", STUB_BOARD)
        # caffeinate: pass straight through so tests never hold a real power assertion
        _write_exec(self.bin / "caffeinate", '#!/bin/sh\n[ "$1" = "-i" ] && shift\nexec "$@"\n')
        if not (shutil.which("gtimeout") or shutil.which("timeout")):
            _write_exec(self.bin / "gtimeout", STUB_TIMEOUT)
        if REFRESH.exists():
            shutil.copy(REFRESH, self.home / "bin" / "queue-refresh")
            (self.home / "bin" / "queue-refresh").chmod(0o755)
        self.env = {
            "HOME": str(self.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "QUEUE_CLAUDE_BIN": str(self.bin / "claude"), "QUEUE_GH_BIN": str(self.bin / "gh"),
            "QUEUE_POLL_SECONDS": "0.3", "QUEUE_BOARD": "off", "QUEUE_LANES": "3",
            "QUEUE_T3_CACHES": str(self.home / ".t3" / "caches"), "LANG": "en_AU.UTF-8",
        }
        self.mtime = time.time() - 1000

    def job(self, name: str, body: str, header: str = "") -> Path:
        p = self.q / name
        p.write_text(header + body + "\n")
        self.mtime += 1                       # strictly increasing: file order is age order
        os.utime(p, (self.mtime, self.mtime))
        return p

    def run(self, timeout: float = 60, **extra: str) -> subprocess.CompletedProcess:
        env = dict(self.env, **extra)
        return subprocess.run(["/bin/zsh", str(RUNNER)], env=env, capture_output=True, text=True,
                              timeout=timeout)

    def start(self, **extra: str) -> subprocess.Popen:
        env = dict(self.env, **extra)
        return subprocess.Popen(["/bin/zsh", str(RUNNER)], env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)

    def calls(self) -> dict[str, list[float]]:
        out: dict[str, list[float]] = {}
        p = self.home / "stub-calls.log"
        if p.exists():
            for line in p.read_text().split("\n"):
                if line:
                    kind, jid, t = line.split()
                    out.setdefault(jid, []).append(float(t))
        return out

    def status_lines(self) -> list[str]:
        p = self.q / "STATUS.md"
        return [l for l in p.read_text().split("\n") if l.strip()] if p.exists() else []

    def inbox(self) -> list[str]:
        return sorted(p.name for p in self.q.glob("*.md") if p.name != "STATUS.md")

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def iso(epoch: float, offset: str) -> str:
    """An ISO-8601 time built at run time; offset '' gives a naive time (no zone)."""
    if offset == "Z":
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))
    if offset == "+10:00":
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch + 36000)) + "+10:00"
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch))


def overlap(a: list[float], b: list[float]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


class Base(unittest.TestCase):
    def install_env(self, **extra):
        # the stub is named by its full path; it is also first on PATH, so a regression calls it, not launchd
        return dict(self.sb.env, PATH=str(self.sb.bin) + ":/usr/bin:/bin:/usr/sbin:/sbin",
                    **{"QUEUE_LAUNCHCTL": str(self.sb.bin / "launchctl"), **extra})

    def setUp(self) -> None:
        self.sb = Sandbox()
        self.addCleanup(self.sb.cleanup)
        self._sleepers: list[subprocess.Popen] = []

    def tearDown(self) -> None:
        for p in self._sleepers:
            p.kill(); p.wait()

    def sleeper(self) -> int:
        p = subprocess.Popen(["/bin/sleep", "60"])
        self._sleepers.append(p)
        return p.pid

    def resumes(self) -> list[dict]:
        p = self.sb.home / "resume-calls.log"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


class QueueRunnerTests(Base):
    # ---- baseline behaviour (must keep working) ------------------------------------------
    def test_a_job_runs_and_writes_a_green_status_line(self):
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        self.assertIn("a", self.sb.calls())
        self.assertEqual(self.sb.inbox(), [])
        lines = self.sb.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("| 01-a | green |", lines[0])
        self.assertIn("https://github.com/o/r/pull/7", lines[0])
        self.assertTrue(list((self.sb.q / "done").glob("*-01-a.md")))

    def test_missing_status_line_is_red(self):
        self.sb.job("01-a.md", "JOBID=a NOSTATUS")
        self.sb.run()
        self.assertIn("red (no status line)", self.sb.status_lines()[0])

    # ---- a run that ended its turn while a background command was still going ---------------
    def test_a_run_that_ends_without_its_status_line_is_reopened_and_finishes(self):
        # 19/12/2026: jobs 15 and 14-tradehall started a review in the background, ended the turn
        # to wait for it, and `claude -p` exited; nobody read the review
        self.sb.job("01-a.md", "JOBID=a NOSTATUS SESSION=sess-ok")
        self.sb.run()
        calls = self.resumes()
        self.assertEqual([c["sid"] for c in calls], ["sess-ok"])
        self.assertEqual(os.path.realpath(calls[0]["cwd"]),
                         os.path.realpath(self.sb.home / "session-handoffs" / "work"))
        self.assertIn("STATUS:", calls[0]["prompt"])
        self.assertIn("--permission-mode", calls[0]["args"])
        self.assertIn("Never merge", calls[0]["prompt"])
        lines = self.sb.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("| 01-a | green |", lines[0])
        self.assertIn("/pull/8", lines[0])
        first = list((self.sb.q / "log").glob("*-01-a.turn1.json"))
        self.assertEqual(len(first), 1, "the first turn's output is kept")
        self.assertIn("forgot the line", first[0].read_text())

    def test_reopening_is_capped_and_then_red(self):
        self.sb.job("01-a.md", "JOBID=a NOSTATUS SESSION=sess-forget")
        self.sb.run()
        self.assertEqual(len(self.resumes()), 3)
        lines = self.sb.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("red (no status line)", lines[0])

    def test_a_finished_or_failed_run_is_never_reopened(self):
        self.sb.job("01-a.md", "JOBID=a SESSION=s1")
        self.sb.job("02-b.md", "JOBID=b REDSTATUS SESSION=s2")
        self.sb.job("03-c.md", "JOBID=c NOSTATUS ISERROR SESSION=s3")
        self.sb.job("04-d.md", "JOBID=d NOSTATUS EXIT3 SESSION=s4")
        self.sb.run()
        self.assertEqual(self.resumes(), [])
        self.assertEqual(len(self.sb.status_lines()), 4)

    def test_reopened_turns_share_the_jobs_one_time_limit(self):
        # the limit each turn was given is read from the timeout call itself, not from the clock
        log = self.sb.home / "limits.log"
        real = shutil.which("gtimeout") or shutil.which("timeout") or str(self.sb.bin / "gtimeout")
        recorder = self.sb.bin / "timeout-recorder"
        _write_exec(recorder, f'#!/bin/sh\necho "$2" >> "{log}"\nexec "{real}" "$@"\n')
        self.sb.job("01-a.md", "JOBID=a NOSTATUS SLEEP=3 SESSION=sess-forget")
        self.sb.run(QUEUE_TIMEOUT_BIN=str(recorder), QUEUE_JOB_LIMIT_SECONDS="500", QUEUE_MAX_RESUMES="1")
        limits = [int(l) for l in log.read_text().split() if l.isdigit()]
        self.assertIn(500, limits)
        self.assertEqual(len(self.resumes()), 1)
        self.assertLessEqual(limits[-1], 497)

    def test_a_reopened_turn_that_hits_the_limit_is_red(self):
        self.sb.job("01-a.md", "JOBID=a NOSTATUS SESSION=sess-slow")
        self.sb.run(QUEUE_JOB_LIMIT_SECONDS="6", QUEUE_KILL_AFTER="1", QUEUE_RESUME_MIN_SECONDS="1")
        self.assertEqual(len(self.resumes()), 1)
        self.assertIn("red (stopped at the 6s limit)", self.sb.status_lines()[0])

    def test_the_guard_says_never_end_a_turn_on_a_background_command(self):
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        prompt = (self.sb.home / "prompt-a.txt").read_text()
        self.assertIn("Never end your turn while a background command is still running", prompt)

    def test_jobs_run_at_normal_priority(self):
        # zsh lowers background jobs to nice 5 unless BG_NICE is off, and a job is one
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        self.assertEqual((self.sb.home / "nice-a.txt").read_text(), str(os.nice(0)))

    def test_the_time_limit_stops_a_job_and_reports_red(self):
        self.sb.job("01-a.md", "JOBID=a SLEEP=30")
        t0 = time.time()
        self.sb.run(QUEUE_JOB_LIMIT_SECONDS="2", QUEUE_KILL_AFTER="2")
        self.assertLess(time.time() - t0, 20)
        line = self.sb.status_lines()[0]
        self.assertIn("red (stopped at the", line)

    def test_a_live_legacy_runner_lock_means_nothing_starts(self):
        lock = self.sb.q / ".runner.lock"
        lock.mkdir()
        (lock / "pid").write_text(str(self.sleeper()))
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        self.assertEqual(self.sb.calls(), {})
        self.assertEqual(self.sb.inbox(), ["01-a.md"])

    def test_a_stale_legacy_lock_does_not_block(self):
        lock = self.sb.q / ".runner.lock"
        lock.mkdir()
        (lock / "pid").write_text("999999")
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        self.assertIn("a", self.sb.calls())

    # ---- 1. NOT-BEFORE -------------------------------------------------------------------
    def test_not_before_in_the_future_is_skipped_and_the_next_job_runs(self):
        self.sb.job("01-later.md", "JOBID=later", header="NOT-BEFORE: %s\n" % iso(time.time() + 86400 * 365, "+10:00"))
        self.sb.job("02-now.md", "JOBID=now")
        self.sb.run()
        self.assertEqual(list(self.sb.calls()), ["now"])
        self.assertEqual(self.sb.inbox(), ["01-later.md"])
        self.assertIn("not before", (self.sb.q / "log" / "runner.log").read_text())

    def test_not_before_in_the_past_runs(self):
        self.sb.job("01-due.md", "JOBID=due", header="NOT-BEFORE: %s\n" % iso(time.time() - 86400 * 365, "Z"))
        self.sb.run()
        self.assertIn("due", self.sb.calls())

    def test_a_notes_file_in_the_inbox_is_never_run_or_moved(self):
        # 19/12/2026: Phill's rulings were written to queue/DECISIONS.md, next in line as a "job"
        for name in ("DECISIONS.md", "README.md", "LANE-NOTES.md"):
            self.sb.job(name, "JOBID=notes")
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        self.assertEqual(list(self.sb.calls()), ["a"])
        self.assertEqual(self.sb.inbox(), ["DECISIONS.md", "LANE-NOTES.md", "README.md"])

    def test_an_unreadable_not_before_holds_the_job(self):
        self.sb.job("01-bad.md", "JOBID=bad", header="NOT-BEFORE: next tuesday\n")
        self.sb.job("02-naive.md", "JOBID=naive", header="NOT-BEFORE: %s\n" % iso(time.time() - 86400 * 365, ""))
        self.sb.run()
        self.assertEqual(self.sb.calls(), {})
        self.assertEqual(self.sb.inbox(), ["01-bad.md", "02-naive.md"])
        self.assertIn("unreadable NOT-BEFORE", (self.sb.q / "log" / "runner.log").read_text())

    # ---- 3. lanes and the drain loop -----------------------------------------------------
    def test_three_different_repos_run_in_parallel(self):
        for n in "abc":
            self.sb.job(f"0{n}.md", f"JOBID={n} SLEEP=3", header=f"REPO: o/{n}\n")
        t0 = time.time()
        self.sb.run()
        took = time.time() - t0
        c = self.sb.calls()
        self.assertEqual(sorted(c), ["a", "b", "c"])
        self.assertTrue(overlap(c["a"], c["b"]) and overlap(c["b"], c["c"]), c)
        self.assertLess(took, 8, "three 3-second jobs took %.1fs: they ran one after another" % took)
        self.assertEqual(len(self.sb.status_lines()), 3)

    def test_two_jobs_on_the_same_repo_run_one_after_the_other(self):
        self.sb.job("01-a.md", "JOBID=a SLEEP=1.5", header="REPO: CleanExpo/x\n")
        self.sb.job("02-b.md", "JOBID=b SLEEP=1.5", header="REPO: cleanexpo/X, o/other\n")
        self.sb.run()
        c = self.sb.calls()
        self.assertEqual(sorted(c), ["a", "b"], "the drain loop should run both in one pass")
        self.assertFalse(overlap(c["a"], c["b"]), c)
        self.assertLess(c["a"][0], c["b"][0])

    def test_jobs_with_no_repo_share_one_lane(self):
        self.sb.job("01-a.md", "JOBID=a SLEEP=1.5")
        self.sb.job("02-b.md", "JOBID=b SLEEP=1.5")
        self.sb.run()
        c = self.sb.calls()
        self.assertEqual(sorted(c), ["a", "b"])
        self.assertFalse(overlap(c["a"], c["b"]), c)

    def test_lane_count_caps_concurrency(self):
        for n in "abcd":
            self.sb.job(f"0{n}.md", f"JOBID={n} SLEEP=2", header=f"REPO: o/{n}\n")
        self.sb.run(QUEUE_LANES="2")
        c = self.sb.calls()
        self.assertEqual(len(c), 4)
        events = sorted([(v[0], 1) for v in c.values()] + [(v[1], -1) for v in c.values()])
        live = peak = 0
        for _, d in events:
            live += d; peak = max(peak, live)
        self.assertEqual(peak, 2)

    def test_a_job_dropped_while_another_runs_is_picked_up_without_a_new_tick(self):
        self.sb.job("01-a.md", "JOBID=a SLEEP=3", header="REPO: o/a\n")
        proc = self.sb.start()
        time.sleep(1.2)
        self.sb.job("02-b.md", "JOBID=b", header="REPO: o/b\n")
        proc.wait(timeout=60)
        c = self.sb.calls()
        self.assertIn("b", c)
        self.assertLess(c["b"][0], c["a"][1], "b should start while a is still running")

    # ---- 2. claims -----------------------------------------------------------------------
    def test_a_claim_is_held_while_the_job_runs_and_released_after(self):
        self.sb.job("01-a.md", "JOBID=a SLEEP=2", header="REPO: CleanExpo/Skills-Library\n")
        proc = self.sb.start()
        claim = self.sb.q / "claims" / "cleanexpo__skills-library.claim"
        deadline = time.time() + 10
        while not claim.exists() and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue(claim.exists(), "no claim file while the job ran")
        text = claim.read_text()
        for key in ("pid=", "job=01-a.md", "host=", "start="):
            self.assertIn(key, text)
        proc.wait(timeout=60)
        self.assertFalse(claim.exists(), "claim not released")

    def test_a_repo_claimed_by_another_live_process_waits(self):
        claims = self.sb.q / "claims"
        claims.mkdir()
        host = subprocess.run(["hostname", "-s"], capture_output=True, text=True).stdout.strip()
        (claims / "o__x.claim").write_text(f"pid={self.sleeper()}\njob=interactive\nhost={host}\nstart=now\n")
        self.sb.job("01-a.md", "JOBID=a", header="REPO: o/x\n")
        self.sb.job("02-b.md", "JOBID=b", header="REPO: o/y\n")
        self.sb.run()
        self.assertEqual(list(self.sb.calls()), ["b"])
        self.assertEqual(self.sb.inbox(), ["01-a.md"])

    def test_a_stale_claim_is_cleared(self):
        claims = self.sb.q / "claims"
        claims.mkdir()
        host = subprocess.run(["hostname", "-s"], capture_output=True, text=True).stdout.strip()
        (claims / "o__x.claim").write_text(f"pid=999999\njob=old\nhost={host}\nstart=then\n")
        self.sb.job("01-a.md", "JOBID=a", header="REPO: o/x\n")
        self.sb.run()
        self.assertIn("a", self.sb.calls())

    def test_an_invalid_repo_line_is_red_and_never_runs(self):
        self.sb.job("01-a.md", "JOBID=a", header="REPO: not a repo; rm -rf /\n")
        self.sb.run()
        self.assertEqual(self.sb.calls(), {})
        self.assertEqual(self.sb.inbox(), [])
        self.assertIn("red (invalid REPO line)", self.sb.status_lines()[0])

    def test_the_board_card_carries_the_live_claims(self):
        self.sb.job("01-a.md", "JOBID=a", header="REPO: o/x\n")
        self.sb.run(QUEUE_BOARD="on", QUEUE_BOARD_CMD=str(self.sb.bin / "board-stub"))
        calls = [json.loads(l) for l in (self.sb.home / "board-calls.log").read_text().split("\n") if l]
        claimed = [c for c in calls if c[0] == "update" and "--claimed-by" in c]
        self.assertTrue(any("o/x" in c[c.index("--claimed-by") + 1] for c in claimed), calls)
        self.assertEqual(calls[-1][calls[-1].index("--status") + 1], "parked", calls[-1])

    def test_an_idle_runner_writes_the_board_only_as_a_heartbeat(self):
        env = dict(QUEUE_BOARD="on", QUEUE_BOARD_CMD=str(self.sb.bin / "board-stub"))
        for _ in range(3):
            self.sb.run(**env)                     # three idle ticks: one write, not three
        log = self.sb.home / "board-calls.log"
        updates = [l for l in log.read_text().split("\n") if l.startswith('["update"')]
        self.assertEqual(len(updates), 2, updates)  # the failed first update (no card) and the one after add
        self.sb.run(QUEUE_BOARD_HEARTBEAT_SECONDS="0", **env)
        updates = [l for l in log.read_text().split("\n") if l.startswith('["update"')]
        self.assertEqual(len(updates), 3, updates)

    def test_the_guard_says_to_check_recent_prs_and_handoffs(self):
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        prompt = (self.sb.home / "prompt-a.txt").read_text()
        self.assertIn("open PRs created in the last 24 hours", prompt)
        self.assertIn("newer files in ~/session-handoffs/", prompt)

    # ---- 4 and 10. LIVE STATE and lane capacity ------------------------------------------
    def _t3_cache(self, age_hours: float = 0.1):
        now = time.time()
        iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))
        caches = self.sb.home / ".t3" / "caches"
        (caches / "codex.json").write_text(json.dumps({"status": "ready", "auth": {"status": "authenticated"},
            "usageLimits": {"checkedAt": iso(now - age_hours * 3600), "windows": [
                {"label": "Weekly", "usedPercent": 100, "resetsAt": iso(now + 86400 * 3)}]}}))
        (caches / "claudeAgent.json").write_text(json.dumps({"status": "ready", "auth": {"status": "authenticated"},
            "usageLimits": {"checkedAt": iso(now - age_hours * 3600), "windows": [
                {"label": "Weekly", "usedPercent": 77, "resetsAt": iso(now + 86400 * 3)}]}}))
        (caches / "cursor.json").write_text(json.dumps({"status": "disabled", "auth": {"status": "unknown"}}))

    def test_the_prompt_starts_with_a_live_state_block(self):
        self._t3_cache()
        self.sb.job("01-a.md", "JOBID=a", header="REPO: CleanExpo/x\n")
        self.sb.run()
        prompt = (self.sb.home / "prompt-a.txt").read_text()
        self.assertIn("LIVE STATE at", prompt)
        block = prompt[prompt.index("LIVE STATE at"):prompt.index("JOBID=a")]
        self.assertIn("CleanExpo/x", block)
        self.assertIn("#42", block)
        self.assertIn("abc1234", block)
        self.assertIn("CONFLICTING", block)
        self.assertIn("draft", block)
        self.assertIn("trunk", block)              # the default branch, not a literal main
        self.assertIn("1 pass, 1 fail, 1 pending", block)
        self.assertIn("Codex: OUT", block)
        self.assertIn("Claude: 77% used", block)
        self.assertIn("Cursor: UNKNOWN", block)
        self.assertLess(prompt.index("LIVE STATE at"), prompt.index("JOBID=a"))

    def test_a_failed_gh_call_reads_unavailable_never_empty(self):
        self.sb.job("01-a.md", "JOBID=a", header="REPO: CleanExpo/x\n")
        self.sb.run(GH_STUB_FAIL="1")
        prompt = (self.sb.home / "prompt-a.txt").read_text()
        self.assertIn("UNAVAILABLE", prompt)
        self.assertNotIn("no open PRs", prompt)

    def test_a_stale_t3_cache_is_labelled_stale(self):
        self._t3_cache(age_hours=30)
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        prompt = (self.sb.home / "prompt-a.txt").read_text()
        self.assertIn("STALE", prompt)

    def test_live_state_is_capped_at_40_lines(self):
        self._t3_cache()
        repos = ", ".join(f"o/r{i}" for i in range(30))
        self.sb.job("01-a.md", "JOBID=a", header=f"REPO: {repos}\n")
        self.sb.run()
        prompt = (self.sb.home / "prompt-a.txt").read_text()
        block = prompt[prompt.index("LIVE STATE at"):prompt.index("END LIVE STATE")]
        self.assertLessEqual(len(block.strip().split("\n")), 40)


    # ---- hardening found by the Jev triage and confirmed by reading the code ---------------
    def test_a_held_supervisor_flock_means_a_second_runner_exits(self):
        lockfile = self.sb.q / ".supervisor.flock"
        holder = subprocess.Popen([sys.executable, "-c",
            "import fcntl,sys,time; f=open(sys.argv[1],'a'); fcntl.lockf(f, fcntl.LOCK_EX); print('held', flush=True); time.sleep(60)",
            str(lockfile)], stdout=subprocess.PIPE, text=True)
        self._sleepers.append(holder)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        self.assertEqual(self.sb.calls(), {})
        self.assertEqual(self.sb.inbox(), ["01-a.md"])

    def test_a_worker_that_dies_without_a_status_line_is_reported_red(self):
        self.sb.job("01-a.md", "JOBID=a KILLWORKER")
        self.sb.run()
        time.sleep(2)                           # the run outlives its worker by a second; the next tick reports it
        self.sb.run()
        lines = self.sb.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("| 01-a | red (lost:", lines[0])
        self.assertEqual(list((self.sb.q / "claims").glob("*.claim")), [])

    def test_a_job_left_running_by_a_dead_runner_is_reported_red_on_the_next_start(self):
        lane = self.sb.q / "lanes" / "lane-1"
        lane.mkdir(parents=True)
        (lane / "pid").write_text("999999")
        (lane / "job").write_text("09-orphan.md")
        (lane / "out").write_text("orphan-run-09.json")
        self.sb.run()
        lines = self.sb.status_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("| 09-orphan | red (lost:", lines[0])
        self.assertFalse(lane.exists())

    def test_a_missing_timeout_binary_refuses_to_run(self):
        self.sb.job("01-a.md", "JOBID=a")
        r = self.sb.run(QUEUE_TIMEOUT_BIN="/nonexistent/gtimeout")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.sb.calls(), {})
        self.assertEqual(self.sb.inbox(), ["01-a.md"])

    def test_logs_status_and_claims_are_private_to_the_user(self):
        self.sb.job("01-a.md", "JOBID=a SLEEP=1", header="REPO: o/x\n")
        proc = self.sb.start()
        claim = self.sb.q / "claims" / "o__x.claim"
        deadline = time.time() + 10
        while not claim.exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(claim.exists())
        self.assertEqual(claim.stat().st_mode & 0o077, 0, oct(claim.stat().st_mode))
        proc.wait(timeout=60)
        for f in (self.sb.q / "log").glob("*01-a*"):
            self.assertEqual(f.stat().st_mode & 0o077, 0, (f, oct(f.stat().st_mode)))

    def test_lane_notes_show_until_they_expire(self):
        (self.sb.q / "lane-notes.txt").write_text(
            "# comment\n%s | Cursor: out until later\n%s | Old: expired note\n"
            % (iso(time.time() + 86400, "Z"), iso(time.time() - 86400, "Z")))
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        prompt = (self.sb.home / "prompt-a.txt").read_text()
        self.assertIn("recorded by hand, not probed): Cursor: out until later", prompt)
        self.assertNotIn("Old: expired note", prompt)

    def test_an_empty_pr_list_says_none_and_names_its_source(self):
        self.sb.job("01-a.md", "JOBID=a", header="REPO: o/empty\n")
        self.sb.run(GH_STUB_EMPTY="1")
        prompt = (self.sb.home / "prompt-a.txt").read_text()
        self.assertIn("open PRs: none (gh answered with an empty list)", prompt)

    def test_installer_fails_loudly_when_launchctl_fails(self):
        _write_exec(self.sb.bin / "launchctl", "#!/bin/sh\nexit 5\n")
        env = self.install_env()
        r = subprocess.run(["/bin/zsh", str(INSTALLER)], env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("FAILED", r.stdout + r.stderr)

    # ---- installer -----------------------------------------------------------------------
    def test_a_test_home_never_reaches_the_launchctl_on_path(self):
        # 19/12/2026 11:58: a run stopped at its time limit lost its stub, PATH then found the real
        # launchctl, and the live queue was unloaded. `on_path` stands in for the real one here.
        on_path, log = self.sb.bin / "launchctl", self.sb.home / "on-path.log"
        _write_exec(on_path, f'#!/bin/sh\necho "$1" >> "{log}"\n')
        gone = self.sb.home / "stub-launchctl"
        for stub in ("", "launchctl", "/bin/launchctl", str(self.sb.home / "missing"), str(gone)):
            _write_exec(gone, '#!/bin/sh\nrm -f "$0"\nexit 1\n')      # removed part way through the install
            with self.subTest(stub=stub):
                r = subprocess.run(["/bin/zsh", str(INSTALLER)], env=self.install_env(QUEUE_LAUNCHCTL=stub),
                                   capture_output=True, text=True, timeout=60)
                self.assertFalse(log.exists(), log.exists() and log.read_text())
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertRegex(r.stderr, "REFUSED|FAILED")

    def test_the_installed_launchd_job_is_never_throttled(self):
        # 19/12/2026, measured with one-shot launchd jobs on the busy Mini: 60 program starts took
        # 0.19 to 0.34 s as Standard and 20 to 75 s as Background, and every job inherited that
        import plistlib
        done = subprocess.run(["/bin/zsh", str(INSTALLER)], capture_output=True, text=True, timeout=60,
                              env=dict(self.sb.env, QUEUE_INSTALL_NO_LAUNCHCTL="1"))
        self.assertEqual(done.returncode, 0, done.stderr)
        plist = self.sb.home / "Library" / "LaunchAgents" / "com.unite.queue-runner.plist"
        body = plistlib.loads(plist.read_bytes())
        self.assertEqual(body.get("ProcessType"), "Standard")
        self.assertFalse({"LowPriorityIO", "LowPriorityBackgroundIO", "Nice"} & set(body))

    def test_a_deferred_reload_happens_on_the_next_install(self):
        # the first run rewrites the plist but must not reload under a running job; the second sees an
        # unchanged plist, and used to call that "already loaded", so launchd kept the old settings
        import fcntl
        log = self.sb.home / "launchctl.log"
        _write_exec(self.sb.bin / "launchctl", f'#!/bin/sh\necho "$1" >> "{log}"\n')
        env = self.install_env()
        install = lambda: subprocess.run(["/bin/zsh", str(INSTALLER)], env=env, capture_output=True,
                                         text=True, timeout=60)
        with open(self.sb.q / ".supervisor.flock", "w") as held:
            fcntl.lockf(held, fcntl.LOCK_EX)      # a live supervisor holds this lock
            for _ in range(2):
                self.assertIn("RELOAD DEFERRED", install().stdout)
        self.assertNotIn("bootout", log.read_text())
        done = install()
        self.assertIn("reloaded: com.unite.queue-runner", done.stdout, done.stderr)
        self.assertEqual(log.read_text().split().count("bootout"), 1)
        install()
        self.assertEqual(log.read_text().split().count("bootout"), 1, "reloaded once, not on every install")

    def test_installer_keeps_the_prior_bytes_and_is_idempotent(self):
        if not INSTALLER.exists():
            self.fail("installer missing")
        old = self.sb.home / "bin" / "queue-runner.sh"
        old.write_text("#!/bin/zsh\n# old runner\n")
        env = dict(self.sb.env, QUEUE_INSTALL_NO_LAUNCHCTL="1")
        for _ in range(2):
            r = subprocess.run(["/bin/zsh", str(INSTALLER)], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(old.read_bytes(), (SKILL / "scripts" / "queue-runner.sh").read_bytes())
        baks = list((self.sb.home / "bin").glob("queue-runner.sh.bak-*"))
        self.assertEqual(len(baks), 1, baks)        # second run changed nothing, so no second backup
        self.assertIn(b"# old runner", baks[0].read_bytes())
        plist = self.sb.home / "Library" / "LaunchAgents" / "com.unite.queue-runner.plist"
        self.assertTrue(plist.exists())
        self.assertIn(str(self.sb.home / "bin" / "queue-runner.sh"), plist.read_text())


class Sweep1912(Base):
    """One test per class of finding in the 19/12/2026 discovery sweep (Grok and Kimi)."""

    def until(self, ok, seconds=15):
        end = time.time() + seconds
        while time.time() < end and not ok():
            time.sleep(0.05)
        self.assertTrue(ok(), "timed out waiting")

    def one(self, body="JOBID=a", header="", **env):
        """Run one job and return its STATUS line's state column."""
        self.sb.job("01-a.md", body, header=header)
        self.sb.run(**env)
        lines = self.sb.status_lines()
        self.assertEqual(len(lines), 1, lines)
        return lines[0].split(" | ")[2]

    # a job is never lost and never overlapped, however the supervisor stops
    def test_a_stopped_supervisor_leaves_a_live_jobs_claim_and_lane_in_place(self):
        self.sb.job("01-a.md", "JOBID=a SLEEP=4", header="REPO: o/x\n")
        proc = self.sb.start()
        self.until(lambda: "a" in self.sb.calls())
        proc.terminate()
        proc.wait(timeout=30)
        self.assertTrue((self.sb.q / "claims/o__x.claim").exists(), "the live job lost its claim")
        self.assertTrue((self.sb.q / "lanes/lane-1").exists(), "the live job lost its lane")
        self.sb.job("02-b.md", "JOBID=b", header="REPO: o/x\n")
        self.sb.run()
        self.assertNotIn("b", self.sb.calls(), "a second job started on a repo still in use")
        self.until(lambda: self.sb.status_lines())
        time.sleep(0.5)
        self.sb.run()
        self.assertIn("b", self.sb.calls())
        self.assertEqual([l.split(" | ")[1] for l in self.sb.status_lines()], ["01-a", "02-b"])

    def test_a_job_that_outlives_its_worker_keeps_its_repo_and_its_result(self):
        # 19/12/2026 11:58: unloading the runner killed the supervisor and the worker shells, while three
        # claude runs lived on; a finished one was then reported lost though its result was on disk
        self.sb.job("01-a.md", "JOBID=a SLEEP=4", header="REPO: o/x\n")
        proc = self.sb.start()
        self.until(lambda: "a" in self.sb.calls())
        worker = int((self.sb.q / "lanes/lane-1/pid").read_text())
        os.kill(worker, signal.SIGKILL)
        proc.kill()
        proc.wait(timeout=30)
        self.sb.job("02-b.md", "JOBID=b", header="REPO: o/x\n")
        self.sb.run()
        self.assertNotIn("b", self.sb.calls(), "a second job started on a repo still in use")
        self.assertEqual(self.sb.status_lines(), [], "a running job was reported as ended")
        self.until(lambda: any(p.stat().st_size for p in (self.sb.q / "log").glob("*-01-a.json")))
        time.sleep(0.5)
        self.sb.run()
        self.assertIn("b", self.sb.calls())
        self.assertEqual([l.split(" | ")[1:3] for l in self.sb.status_lines()], [["01-a", "green"], ["02-b", "green"]])

    def test_a_worker_that_dies_alone_does_not_free_a_running_job(self):
        self.sb.job("01-a.md", "JOBID=a SLEEP=4", header="REPO: o/x\n")
        proc = self.sb.start()
        self.until(lambda: "a" in self.sb.calls())
        os.kill(int((self.sb.q / "lanes/lane-1/pid").read_text()), signal.SIGKILL)
        self.sb.job("02-b.md", "JOBID=b", header="REPO: o/x\n")
        proc.wait(timeout=60)
        self.until(lambda: any(p.stat().st_size for p in (self.sb.q / "log").glob("*-01-a.json")))
        time.sleep(0.5)
        self.sb.run()
        self.assertEqual([l.split(" | ")[1:3] for l in self.sb.status_lines()], [["01-a", "green"], ["02-b", "green"]])

    def test_a_supervisor_killed_just_after_taking_a_job_still_gets_it_reported(self):
        _write_exec(self.sb.bin / "mv", '#!/bin/sh\n/bin/mv "$@"\ncase "$2" in */done/*) kill -9 $PPID;; esac\n')
        self.sb.job("01-a.md", "JOBID=a")
        self.sb.run()
        (self.sb.bin / "mv").unlink()
        self.sb.run()
        self.assertIn("| 01-a | red (lost:", self.sb.status_lines()[0])

    def test_a_job_that_never_left_the_inbox_is_run_not_reported_lost(self):
        lane = self.sb.q / "lanes/lane-1"
        lane.mkdir(parents=True)
        for k, v in (("pid", "999999"), ("job", "01-a.md"), ("out", "x-01-a.json"), ("moved", str(self.sb.q / "done/x-01-a.md"))):
            (lane / k).write_text(v)
        self.assertEqual(self.one(), "green")

    def test_a_lane_whose_pid_was_reused_is_reported_lost(self):
        lane = self.sb.q / "lanes/lane-1"
        lane.mkdir(parents=True)
        for k, v in (("pid", str(self.sleeper())), ("start", "Mon Jan  1 00:00:00 2001"), ("job", "09-orphan.md"), ("out", "")):
            (lane / k).write_text(v)
        self.sb.run()
        self.assertIn("| 09-orphan | red (lost:", self.sb.status_lines()[0])
        self.assertFalse(lane.exists())

    def test_claims_compare_the_process_not_its_spelling(self):
        claims = self.sb.q / "claims"
        claims.mkdir()
        host = subprocess.run(["hostname", "-s"], capture_output=True, text=True).stdout.strip()
        pid = self.sleeper()
        for i, loc in enumerate(("C", "en_AU.UTF-8")):
            start = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                                   env={"LC_ALL": loc, "PATH": "/bin:/usr/bin"}).stdout.strip()
            (claims / f"o__live{i}.claim").write_text(f"pid={pid}\njob=x\nhost={host.swapcase()}\nlstart={start}\n")
            self.sb.job(f"0{i}-live.md", f"JOBID=live{i}", header=f"REPO: o/live{i}\n")
        (claims / "o__zero.claim").write_text(f"pid=0\njob=x\nhost={host}\nlstart=\n")
        (claims / "o__dead.claim").write_text(f"pid=999999\njob=x\nhost={host.swapcase()}\nlstart=\n")
        self.sb.job("03-zero.md", "JOBID=zero", header="REPO: o/zero\n")
        self.sb.job("04-dead.md", "JOBID=dead", header="REPO: o/dead\n")
        self.sb.run()
        self.assertEqual(sorted(self.sb.calls()), ["dead", "zero"])

    # the result is read exactly, or it is red
    def test_only_an_exact_status_word_counts(self):
        for text, want in (("STATUS: Red | PRs: none", "red"), ("  STATUS: red | PRs: none", "red"), ("STATUS: GREEN", "green"),
                           ("STATUS: green| PRs: none", "green"), ("STATUS: green|red | PRs: none", "red (unrecognised status)"),
                           ("STATUS: redacted | PRs: none", "red (unrecognised status)"), ("STATUS: greenish", "red (unrecognised status)")):
            with self.subTest(text):
                self.assertEqual(self.one(f"JOBID=a SESSION=s1 RESULT<<{text}>>"), want)
                self.assertEqual(self.resumes(), [])
                (self.sb.q / "STATUS.md").unlink()

    def test_without_a_working_jq_nothing_starts(self):
        _write_exec(self.sb.bin / "jq", "#!/bin/sh\nexit 127\n")
        self.sb.job("01-a.md", "JOBID=a")
        self.assertNotEqual(self.sb.run().returncode, 0)
        self.assertEqual(self.sb.inbox(), ["01-a.md"])

    def test_an_unreadable_result_says_so(self):
        _write_exec(self.sb.bin / "jq", '#!/bin/sh\n[ "$1" = -n ] && exit 0\nexit 5\n')
        self.assertEqual(self.one(), "red (could not read the result)")

    def test_a_job_never_runs_outside_its_neutral_folder(self):
        (self.sb.home / "session-handoffs/work").write_text("not a folder")
        self.assertIn("red (no work folder", self.one())
        self.assertEqual(self.sb.calls(), {})

    # job files: headers, names and links
    def test_repo_names_github_cannot_have_are_refused(self):
        for repo in ("../secret", "o/..", "-x/y", "foo__bar/baz"):
            with self.subTest(repo):
                self.assertEqual(self.one(header=f"REPO: {repo}\n"), "red (invalid REPO line)")
                (self.sb.q / "STATUS.md").unlink()
        self.assertEqual(self.sb.calls(), {})

    def test_a_header_too_far_down_is_refused_not_ignored(self):
        pre = "line\n" * 20
        for key in ("NOT-BEFORE: 2099-01-01T00:00:00+00:00", "REPO: o/x"):
            with self.subTest(key):
                self.assertIn("after line 20", self.one(header=pre + key + "\n"))
                (self.sb.q / "STATUS.md").unlink()
        self.assertEqual(self.sb.calls(), {})
        self.assertEqual(self.one(header="REPO: o/x\n" + pre + "REPO: o/example\n"), "green")

    def test_note_names_and_odd_names(self):
        (self.sb.q / "PLAN-2026.md").write_text("JOBID=note\n")
        (self.sb.q / "04-link.md").symlink_to(self.sb.home / "elsewhere.md")
        self.sb.job("01-a | b.md", "JOBID=a")
        self.sb.run()
        self.assertEqual(list(self.sb.calls()), ["a"])
        self.assertEqual(self.sb.status_lines()[0].split(" | ")[1:3], ["01-a - b", "green"])
        self.assertIn("04-link.md", (self.sb.q / "log/runner.log").read_text())

    def test_a_lower_case_status_file_is_never_a_job(self):
        (self.sb.q / "status.md").write_text("old line JOBID=cased\n")
        self.sb.run()
        self.assertEqual(self.sb.calls(), {})
        self.assertTrue((self.sb.q / "status.md").exists())

    def test_a_bad_number_setting_falls_back_to_the_default(self):
        self.assertEqual(self.one(QUEUE_LANES="many", QUEUE_JOB_LIMIT_SECONDS="0", QUEUE_MAX_RESUMES="x"), "green")
        self.assertIn("QUEUE_LANES", (self.sb.q / "log/runner.log").read_text())

    # LIVE STATE survives any shape of input
    def refresh(self, *repos, codex=None, gh=None, **env):
        if codex is not None:
            (self.sb.home / ".t3/caches/codex.json").write_text(json.dumps(codex))
        if gh is not None:
            _write_exec(self.sb.bin / "gh", "#!/bin/sh\necho '%s'\n" % gh)
        r = subprocess.run([sys.executable, str(REFRESH), *repos], env=dict(self.sb.env, **env), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("END LIVE STATE", r.stdout)
        return r.stdout

    def test_one_odd_reply_never_hides_the_rest(self):
        for codex in ([], {"usageLimits": {"windows": ["bad"]}}, {"usageLimits": {"windows": 3}}, {"auth": "x"}):
            out = self.refresh("o/x", codex=codex)
            self.assertIn("Codex: UNKNOWN", out)
            self.assertIn("o/x: default branch trunk", out)
        for gh in ("[]", '"x"', "null", '{"default_branch": "main", "check_runs": 3}'):
            self.assertIn("UNAVAILABLE", self.refresh("o/x", gh=gh))

    def test_a_percent_stored_as_text_still_counts(self):
        soon = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 9000))
        win = lambda used: {"usageLimits": {"checkedAt": soon, "windows": [{"label": "Weekly", "usedPercent": used, "resetsAt": soon}]}}
        self.assertIn("Codex: OUT until", self.refresh(codex=win("100")))
        self.assertIn("Codex: UNKNOWN", self.refresh(codex=win("lots")))

    def test_a_bad_stale_setting_falls_back(self):
        for v in ("soon", "nan", "-1"):
            self.refresh(QUEUE_T3_STALE_HOURS=v)

    def test_the_reload_frees_the_lock_before_launchd_starts_the_runner(self):
        _write_exec(self.sb.bin / "launchctl", """#!%s
import fcntl, os, sys
if sys.argv[1] == "bootstrap":
    f = open(os.path.join(os.environ["HOME"], "session-handoffs/queue/.supervisor.flock"), "a")
    fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
""" % sys.executable)
        env = self.install_env()
        r = subprocess.run(["/bin/zsh", str(INSTALLER)], env=env, capture_output=True, text=True, timeout=60)
        self.assertIn("reloaded:", r.stdout, r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
