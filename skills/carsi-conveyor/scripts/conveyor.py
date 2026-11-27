#!/usr/bin/env python3
"""CARSI conveyor: a deterministic state machine that walks each CARSI branch from a builder's
head to a merged, live-verified PR, so nobody has to watch and wait.

WHY (founder, 19/10/2026): "build the system/harness that takes care of it - testing, watching,
and auto fixing so there is no need for me the human to watch and wait. It is done in Parallel
also while other work continues." The coordinator thread was doing every step by hand: writing
the next round's brief, running the capped review, messaging the builder, running the release
gate, pushing, watching CI, waiting on founder holds and probing the deploy.

HARD FACT this is built around: on CleanExpo/CARSI an automation readies draft PRs and
squash-merges them minutes after checks go green (#909: draft->ready->merged in 6 s). Opening a
PR IS merging it. So every pre-merge condition (a "hold") is checked BEFORE the PR opens, and the
conveyor itself never merges, never marks a PR ready, never deploys, never touches production
data, never force-pushes and never spends beyond the founder's cap.

Stages: waiting-builder -> reviewing -> fixing -> gating -> pushing -> ci -> ready-to-open ->
opened -> merged-verified | parked(reason).

Modes (state/mode): dry-run (no side effects at all: plans only), hold-release (reviews, gates
and builder messages run; nothing is pushed or opened), live (everything). Default dry-run.

Usage:
  conveyor.py tick [--quiet]          one idempotent pass (lock-protected)
  conveyor.py status                  one-screen table; writes latest.md
  conveyor.py mode [dry-run|hold-release|live]
  conveyor.py signoff <branch> "<note>" [--hold NAME]   founder only; needs a real terminal
  conveyor.py rebut <branch> "<evidence>"               re-review the same head with a rebuttal
  conveyor.py unpark <branch>
  conveyor.py set <branch> <key> <value>                owner_thread, after, brief_template, ...
  conveyor.py hold add <branch> <hold> | hold drop <branch> <hold> (drop needs a real terminal)
  conveyor.py seed                    write the initial queue (refuses if one exists)
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
SKILL = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("CONVEYOR_STATE", str(HOME / ".local/state/carsi-conveyor")))
GATE = os.environ.get("CONVEYOR_GATE", str(HOME / ".claude/skills/pr-release-gate/scripts/pr_release_gate.py"))
REVIEW_SCRIPT = os.environ.get("CONVEYOR_REVIEW", str(SKILL / "scripts/capped_review.sh"))
SPEND_PROBE = os.environ.get("CONVEYOR_SPEND_PROBE", str(SKILL / "scripts/or_usage.py"))
MAIN_REPO = os.environ.get("CONVEYOR_MAIN_REPO", str(HOME / "CARSI"))
COORDINATOR = os.environ.get("CONVEYOR_COORDINATOR", "thr_vtvrumngq3")

CAP_USD = 20.0
CAP_MARGIN_USD = 1.5          # refuse a review when spent >= CAP - MARGIN (one review costs well under this)
HOLD_ALERT_AFTER_S = 24 * 3600
PROBE_ALERT_AFTER_S = 2 * 3600
LOCKOUT_RECHECK_S = 3600      # a prod-lockout PASS older than this is re-run before opening
WORKFLOWS = ("ci.yml", "security.yml")
MODES = ("dry-run", "hold-release", "live")
STAGES = ("waiting-builder", "reviewing", "fixing", "gating", "pushing", "ci", "ready-to-open",
          "opened", "merged-verified", "parked")
DEFAULT_TESTS = ["npm run type-check", "npm run lint", "npm run test:unit",
                 "npm run check:iicrc-terminology", "npm run check:iicrc-compliance",
                 "npm run check:cec-surfaces", "npm run check:au-english",
                 "npm run check:standards-claims"]
SETTABLE = {"owner_thread", "after", "brief_template", "review_paths", "probe", "title", "notes",
            "base_override", "tests", "staff", "worktree"}
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def utcnow() -> float:
    return float(os.environ.get("CONVEYOR_NOW", "0")) or time.time()


def iso(ts: float | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%MZ") if ts else "-"


# ── side-effect layer ─────────────────────────────────────────────────────────
# Every effect on the outside world goes through Env. Tests substitute a fake; the real one
# shells out with list argv (never a shell string built from data) and never prints a secret.
class Env:
    def __init__(self):
        self.mode = read_mode()

    def run(self, argv, cwd=None, env=None, timeout=600):
        try:
            cp = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
            return cp.returncode, cp.stdout, cp.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 127, "", f"{type(exc).__name__}: {exc}"

    def git(self, wt, *args):
        return self.run(["git", "-C", str(wt), *args], timeout=180)

    def gh(self, cwd, *args):
        return self.run(["gh", *args], cwd=cwd, timeout=180)

    def tell(self, thread, msg):
        """room-cli thread tell; falls back to the thread's queue (send-r.py behaviour)."""
        rc, out, err = self.run(["room-cli", "thread", "tell", thread, msg], timeout=60)
        if rc != 0:
            rc, out, err = self.run(["room-cli", "thread", "queue", "create", thread, msg], timeout=60)
        return rc

    def spend_usd(self):
        """Account usage in USD, or None when the probe fails (a failed probe is never $0)."""
        rc, out, _ = self.run([sys.executable, "-I", SPEND_PROBE], timeout=60)
        try:
            return float(out.strip()) if rc == 0 else None
        except ValueError:
            return None

    def spawn(self, name, argv, cwd):
        """Detached background job; the next tick reads <job>.rc. Survives this process."""
        jobs = STATE / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        log, rcf = jobs / f"{name}.log", jobs / f"{name}.rc"
        for p in (log, rcf):
            if p.exists():
                p.unlink()
        cmd = (f"{' '.join(shlex.quote(a) for a in argv)} > {shlex.quote(str(log))} 2>&1; "
               f"echo $? > {shlex.quote(str(rcf))}.tmp && mv {shlex.quote(str(rcf))}.tmp {shlex.quote(str(rcf))}")
        p = subprocess.Popen(["/bin/bash", "-c", cmd], cwd=cwd, start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"name": name, "pid": p.pid, "log": str(log), "rc_file": str(rcf), "started": utcnow()}

    def job_result(self, job):
        """(done, rc). A job whose process vanished without writing rc is done with rc None."""
        rcf = Path(job["rc_file"])
        if rcf.exists():
            try:
                return True, int(rcf.read_text().strip())
            except ValueError:
                return True, None
        try:
            os.kill(job["pid"], 0)
            return False, None
        except ProcessLookupError:
            return True, None
        except PermissionError:
            return False, None

    def http_status(self, url):
        rc, out, _ = self.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-L",
                               "--max-time", "30", url], timeout=60)
        try:
            return int(out.strip()) if rc == 0 else 0
        except ValueError:
            return 0

    def http_body(self, url):
        rc, out, _ = self.run(["curl", "-s", "-L", "--max-time", "30", url], timeout=60)
        return out if rc == 0 else ""

    def lockout_check(self, staff):
        sys.path.insert(0, str(SKILL / "scripts"))
        import prod_lockout  # noqa: E402 - only imported when the hold is evaluated
        return prod_lockout.check(staff)


# ── state ─────────────────────────────────────────────────────────────────────
def read_mode() -> str:
    p = STATE / "mode"
    m = p.read_text().strip() if p.exists() else "dry-run"
    return m if m in MODES else "dry-run"


def load_queue() -> dict:
    p = STATE / "queue.json"
    if not p.exists():
        return {"items": [], "meta": {}}
    return json.loads(p.read_text())


def save_queue(q: dict) -> None:
    p = STATE / "queue.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(q, indent=2))
    os.replace(tmp, p)


def log_event(item, text):
    (STATE / "logs").mkdir(parents=True, exist_ok=True)
    name = (item["branch"].replace("/", "__") if item else "conveyor")
    with open(STATE / "logs" / f"{name}.log", "a") as fh:
        fh.write(f"{iso(utcnow())} {text}\n")


def find(q, branch):
    for it in q["items"]:
        if it["branch"] == branch:
            return it
    raise SystemExit(f"no queue item for {branch}")


def new_item(branch, worktree, owner_thread=None, **kw):
    it = {"branch": branch, "worktree": worktree, "owner_thread": owner_thread, "base": None,
          "head": None, "stage": "waiting-builder", "round": 0, "last_report": None, "findings": [],
          "rebuttals": [], "holds": [], "pr": None, "notes": "", "after": None,
          "brief_template": None, "review_paths": [], "probe": None, "title": None,
          "tests": None, "staff": None, "reviewed_head": None, "review_attempts": 0,
          "gate_blocked_streak": 0, "job": None, "ci": {}, "spend_usd": 0.0, "alerts": {},
          "hold_state": {}, "stage_since": None, "parked_reason": None, "rebase_told": None,
          "plan": None, "waiting_on": None}
    it.update(kw)
    return it


# ── helpers over the Env ──────────────────────────────────────────────────────
def wt_head(env, it):
    rc, out, _ = env.git(it["worktree"], "rev-parse", "HEAD")
    return out.strip() if rc == 0 and SHA_RE.match(out.strip()) else None


def wt_clean(env, it):
    rc, out, _ = env.git(it["worktree"], "status", "--porcelain")
    return rc == 0 and out.strip() == ""


def main_tip(env, it):
    rc, out, _ = env.git(it["worktree"], "rev-parse", "origin/main")
    return out.strip() if rc == 0 and SHA_RE.match(out.strip()) else None


def on_main(env, it, main_sha):
    rc, _, _ = env.git(it["worktree"], "merge-base", "--is-ancestor", main_sha, "HEAD")
    return rc == 0


def alert_once(it, key, text, alerts):
    """Queue a judgement-call line for the coordinator, at most once per key."""
    if it["alerts"].get(key):
        return
    it["alerts"][key] = utcnow()
    alerts.append(f"[{it['branch']}] {text}")


def owner(it):
    return it.get("owner_thread") or COORDINATOR


def set_stage(it, stage, waiting=None, reason=None):
    if stage not in STAGES:
        raise ValueError(stage)
    if it["stage"] != stage:
        log_event(it, f"stage {it['stage']} -> {stage}" + (f" ({reason})" if reason else ""))
        it["stage"] = stage
        it["stage_since"] = utcnow()
    it["waiting_on"] = waiting
    if stage == "parked":
        it["parked_reason"] = reason


def act(env, it, plan, fn):
    """Perform `fn` unless dry-run; in dry-run record what would have happened."""
    if env.mode == "dry-run":
        it["plan"] = plan
        log_event(it, f"(dry-run) would {plan}")
        return None
    it["plan"] = None
    return fn()


def releases_allowed(env):
    return env.mode == "live"


# ── brief ─────────────────────────────────────────────────────────────────────
GENERIC_BRIEF = """INDEPENDENT REVIEWER, PR release gate. REFUTE, do not bless. Default FAIL when uncertain.

Repo: CleanExpo/CARSI. Your cwd is a disposable review worktree at the candidate head (no node_modules).
base_sha: {base}
head_sha: {head}
implementation_agent: claude
Scope: full review of base..head (read every commit message). Branch {branch}.
Licence rules (CARSI CLAUDE.md): no IICRC certification or unapproved CEC-hour claims; Australian English.
Report only real, reachable defects with a concrete failing scenario.
"""


def build_brief(it, base, head):
    """Template (the branch's last coordinator brief, or the generic one) with base/head
    rewritten, plus a conveyor section carrying prior findings and every rebuttal."""
    tpl = None
    if it.get("brief_template") and Path(it["brief_template"]).is_file():
        tpl = Path(it["brief_template"]).read_text()
    if not tpl:
        tpl = GENERIC_BRIEF.format(base=base, head=head, branch=it["branch"])
    lines = []
    for ln in tpl.split("\n"):
        if ln.startswith("head_sha: "):
            ln = "head_sha: " + head
        elif ln.startswith("base_sha: "):
            ln = "base_sha: " + base
        lines.append(ln)
    s = "\n".join(lines).rstrip("\n")
    if "head_sha: " + head not in s or "base_sha: " + base not in s:
        raise ValueError("brief template has no base_sha/head_sha lines to bind")
    rnd = it["round"] + 1
    s += f"\n\nRound {rnd} (conveyor) at head {head}, base {base}."
    if it["findings"]:
        s += (f" The previous round at {str(it.get('reviewed_head') or '')[:8]} raised: "
              + "; ".join(f"{f.get('severity', '')} {f.get('title') or f.get('id')} ({f.get('file')}:{f.get('line')})"
                          for f in it["findings"])
              + ". Confirm each is closed and that each new test fails on its planted defect,"
                " then review the whole diff.")
    live = [r for r in it["rebuttals"]]
    if live:
        s += "\nREBUTTALS from the builder, verify before re-raising (re-raise only with a concrete path):"
        for r in live:
            s += f"\n- [{str(r.get('head', ''))[:8]}] {r['text']}"
    return s + "\nReport only real, reachable defects with a concrete failing scenario.\n"


def validate_report(path, base, head):
    """(ok, data_or_reason). Mirrors the gate's own shape checks that matter for routing."""
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        return False, f"unreadable report: {exc}"
    if not isinstance(d, dict):
        return False, "report is not an object"
    if d.get("head_sha") != head or d.get("base_sha") != base:
        return False, f"report bound to {d.get('base_sha')}..{d.get('head_sha')}, not {base}..{head}"
    if d.get("verdict") not in ("PASS", "FAIL"):
        return False, f"verdict {d.get('verdict')!r}"
    if d["verdict"] == "FAIL" and not d.get("blocking_findings"):
        return False, "FAIL with no blocking findings"
    if str(d.get("reviewer_agent", "")).lower() == "claude":
        return False, "reviewer is claude"
    return True, d


# ── holds ─────────────────────────────────────────────────────────────────────
def signoffs():
    p = STATE / "signoffs.json"
    return json.loads(p.read_text()) if p.exists() else []


def eval_hold(env, it, hold):
    """(satisfied, detail). Never self-satisfies a founder hold."""
    if hold.startswith("founder-signoff:"):
        name = hold.split(":", 1)[1]
        for s in reversed(signoffs()):
            if s.get("branch") == it["branch"] and s.get("hold") == name:
                if s.get("head") == it["head"]:
                    return True, f"signed {s.get('at')} by {s.get('user')}: {s.get('note')}"
                return False, f"signed for {str(s.get('head'))[:8]}, head is now {str(it['head'])[:8]}: re-sign"
        return False, f"waiting for: conveyor signoff {it['branch']} \"<note>\" --hold {name} (Phill, in a terminal)"
    if hold == "prod-lockout-check":
        hs = it["hold_state"].get(hold) or {}
        if hs.get("status") == "PASS" and hs.get("head") == it["head"] and utcnow() - hs.get("at", 0) < LOCKOUT_RECHECK_S:
            return True, hs.get("detail", "")
        if env.mode == "dry-run":
            return False, "(dry-run) would run the read-only production lockout query"
        status, detail = env.lockout_check(it.get("staff"))
        it["hold_state"][hold] = {"status": status, "detail": detail, "at": utcnow(), "head": it["head"]}
        return status == "PASS", f"{status}: {detail}"
    return False, f"unknown hold {hold!r} (never treated as satisfied)"


# ── the tick ──────────────────────────────────────────────────────────────────
def review_job_name(it, head, attempt):
    return f"review-{it['branch'].replace('/', '__')}-{head[:12]}-r{it['round'] + 1}-a{attempt}"


def start_review(env, it, base, head, alerts, q):
    if any(o is not it and o["stage"] == "reviewing" and o.get("job") for o in q["items"]):
        it["waiting_on"] = "review slot (one paid review at a time)"
        return
    spent = spend_since_baseline(env)
    if spent is None:
        it["waiting_on"] = "spend probe failed; refusing to spend"
        alert_once(it, f"spendprobe-{head}", "OpenRouter usage probe failed; no review started (cap cannot be proven).", alerts)
        return
    if spent >= CAP_USD - CAP_MARGIN_USD:
        if env.mode == "dry-run":
            it["waiting_on"] = f"(dry-run) a review would be REFUSED: ${spent:.2f} of ${CAP_USD:.0f} spent"
            return
        set_stage(it, "parked", reason=f"cap: ${spent:.2f} spent of ${CAP_USD:.0f}")
        alert_once(it, f"cap-{head}", f"REFUSED a review: ${spent:.2f} of the ${CAP_USD:.0f} cap is spent.", alerts)
        return
    brief = build_brief(it, base, head)

    def go():
        reviews = STATE / "reviews"
        reviews.mkdir(parents=True, exist_ok=True)
        stem = f"{it['branch'].replace('/', '__')}-r{it['round'] + 1}-{head[:12]}-a{it['review_attempts'] + 1}"
        bp, out = reviews / f"brief-{stem}.md", reviews / f"review-{stem}.json"
        bp.write_text(brief)
        rwt = Path(MAIN_REPO) / ".claude/worktrees" / f"review-{head}"
        if not rwt.exists():
            rc, _, err = env.git(MAIN_REPO, "worktree", "add", "--detach", str(rwt), head)
            if rc != 0:
                return f"review worktree failed: {err.strip()[:200]}"
        argv = ["/bin/bash", REVIEW_SCRIPT, str(bp), base, head, str(rwt), str(out)]
        for p in it.get("review_paths") or []:
            argv += ["--paths", p]
        it["job"] = env.spawn(review_job_name(it, head, it["review_attempts"] + 1), argv, str(rwt))
        it["job"].update({"kind": "review", "report": str(out), "brief": str(bp), "base": base,
                          "head": head, "spend_before": env.spend_usd()})
        it["review_attempts"] += 1
        it["base"], it["head"] = base, head
        set_stage(it, "reviewing", waiting="reviewer")
        return None

    err = act(env, it, f"review round {it['round'] + 1} of {head[:8]} on base {base[:8]}", go)
    if err:
        it["waiting_on"] = err


def spend_since_baseline(env):
    now = env.spend_usd()
    if now is None:
        return None
    bf = STATE / "or-baseline-usd.txt"
    if not bf.exists():
        return None
    try:
        return now - float(bf.read_text().strip())
    except ValueError:
        return None


def finish_review(env, it, alerts, q):
    job = it["job"]
    done, rc = env.job_result(job)
    if not done:
        it["waiting_on"] = "reviewer running"
        return
    after = env.spend_usd()
    if after is not None and job.get("spend_before") is not None:
        it["spend_usd"] = round(it["spend_usd"] + max(0.0, after - job["spend_before"]), 4)
    it["job"] = None
    if rc == 4:  # capped_review.sh refused at the cap
        set_stage(it, "parked", reason="cap refused by capped_review.sh")
        alert_once(it, f"cap-{job['head']}", "the capped review script refused at the spend cap.", alerts)
        return
    ok, data = validate_report(job["report"], job["base"], job["head"]) if rc == 0 else (False, f"review exit {rc}")
    if not ok:
        if it["review_attempts"] < 2:
            log_event(it, f"malformed review ({data}); one retry")
            set_stage(it, "fixing" if it["findings"] else "waiting-builder", waiting="retrying malformed review")
            it["retry_review"] = True
            return
        set_stage(it, "parked", reason=f"review malformed twice: {data}")
        alert_once(it, f"malformed-{job['head']}", f"review malformed twice ({data}); log {job['log']}", alerts)
        return
    it["round"] += 1
    it["review_attempts"] = 0
    it["retry_review"] = False
    it["reviewed_head"] = job["head"]
    it["last_report"] = job["report"]
    it["rebuttals_reviewed"] = len(it["rebuttals"])
    if data["verdict"] == "FAIL":
        it["findings"] = [{k: f.get(k) for k in ("severity", "title", "id", "file", "line", "reproduction", "suggested_fix")}
                          for f in data.get("blocking_findings") or []]
        msg = findings_message(it, data, job["report"])
        act(env, it, f"tell {owner(it)} the FAIL findings", lambda: env.tell(owner(it), msg))
        set_stage(it, "fixing", waiting=f"builder fix or REBUT ({len(it['findings'])} findings)")
        alert_once(it, f"fail-{job['report']}", f"review round {it['round']} FAIL, {len(it['findings'])} blocking; "
                   f"builder told. Triage: {job['report']}", alerts)
        return
    it["findings"] = []
    start_gate(env, it, q)


def findings_message(it, r, report):
    lines = [f"CARSI conveyor: independent review of {it['branch']} at {r.get('head_sha')}: {r.get('verdict')}, "
             f"{len(r.get('blocking_findings') or [])} blocking findings. Full report: {report} (read every reproduction).",
             "Fix all of them on the same branch under the same rules as your brief; prove each new test fails on its "
             "planted defect; re-run your full Done verify; commit (do not push). The conveyor re-reviews your new head "
             "automatically. To dispute a finding instead, reply REBUT with evidence: the coordinator records it with "
             f"`conveyor rebut {it['branch']} \"<evidence>\"`.", ""]
    for i, b in enumerate(r.get("blocking_findings") or [], 1):
        lines.append(f"{i}. {b.get('id') or b.get('title')} ({b.get('file')}:{b.get('line')}): "
                     f"{str(b.get('reproduction') or b.get('why_it_matters') or b.get('evidence') or '')[:600]}")
        lines.append(f"   Suggested fix: {str(b.get('suggested_fix'))[:400]}")
    return "\n".join(lines)


def start_gate(env, it, q):
    if any(o is not it and o["stage"] == "gating" and o.get("job") for o in q["items"]):
        set_stage(it, "gating", waiting="gate slot (one release gate at a time)")
        return

    def go():
        tests = it.get("tests") or DEFAULT_TESTS
        script = STATE / "jobs" / f"gate-{it['branch'].replace('/', '__')}.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        q = shlex.quote
        body = ["set -u", f"cd {q(it['worktree'])}", f"python3 {q(GATE)} provision || exit 10",
                f"python3 {q(GATE)} issue --primary-agent claude --review-report {q(it['last_report'])} "
                + " ".join(f"--test {q(t)}" for t in tests) + " || exit 11",
                f"python3 {q(GATE)} verify || exit 12"]
        script.write_text("\n".join(body) + "\n")
        it["job"] = env.spawn(f"gate-{it['branch'].replace('/', '__')}-{it['head'][:12]}", ["/bin/bash", str(script)], it["worktree"])
        it["job"].update({"kind": "gate", "head": it["head"]})
        set_stage(it, "gating", waiting="release gate running")

    act(env, it, f"run the release gate on {str(it['head'])[:8]}", go)
    if env.mode == "dry-run":
        set_stage(it, "gating", waiting="(dry-run) release gate not run")


def finish_gate(env, it, alerts):
    done, rc = env.job_result(it["job"])
    if not done:
        it["waiting_on"] = "release gate running"
        return
    job, it["job"] = it["job"], None
    text = Path(job["log"]).read_text(errors="replace") if Path(job["log"]).exists() else ""
    if rc == 0 and f"PR_RELEASE_GATE_PASS head={job['head']}" in text:
        it["gate_blocked_streak"] = 0
        it["gate_log"] = job["log"]
        set_stage(it, "pushing", waiting="push (live mode)")
        return
    it["gate_blocked_streak"] += 1
    tail = "\n".join(text.strip().splitlines()[-25:])
    msg = (f"CARSI conveyor: the release gate BLOCKED {it['branch']} at {job['head']} (exit {rc}). Full log: {job['log']}\n"
           f"Last lines:\n{tail}\nFix on the same branch and commit; the conveyor re-reviews and re-gates the new head.")
    act(env, it, f"tell {owner(it)} the gate BLOCKED log", lambda: env.tell(owner(it), msg))
    set_stage(it, "fixing", waiting=f"builder fix for gate BLOCKED (exit {rc})")
    if it["gate_blocked_streak"] >= 2:
        alert_once(it, f"gate2-{job['head']}", f"release gate BLOCKED {it['gate_blocked_streak']} times in a row; log {job['log']}", alerts)


def gate_verify(env, it):
    rc, out, err = env.run([sys.executable, GATE, "verify"], cwd=it["worktree"], timeout=900)
    return rc == 0 and f"PR_RELEASE_GATE_PASS head={it['head']}" in out + err, (out + err).strip()[-300:]


def do_push(env, it, alerts):
    # On CARSI a push makes the CleanExpo automation open a ready PR and merge it within minutes
    # (#910, 19/10/2026: auto-opened on push and merged before its lockout hold). So every hold is
    # satisfied BEFORE the push; a held item stays local and unpushed.
    waiting = unmet_holds(env, it, alerts)
    if waiting:
        it["waiting_on"] = "hold (kept local, unpushed): " + "; ".join(waiting)
        return
    if not releases_allowed(env):
        it["waiting_on"] = f"push disabled in {env.mode} mode"
        it["plan"] = f"git -C <wt> push -u origin {it['branch']}, then dispatch {', '.join(WORKFLOWS)}"
        return
    ok, why = gate_verify(env, it)
    if not ok:
        set_stage(it, "fixing", waiting="receipt no longer verifies; re-gate needed")
        alert_once(it, f"verify-{it['head']}", f"receipt failed verify before push: {why}", alerts)
        return
    rc, _, err = env.git(it["worktree"], "push", "-u", "origin", it["branch"])
    if rc != 0:
        it["waiting_on"] = f"push failed: {err.strip()[:160]}"
        alert_once(it, f"push-{it['head']}", f"git push failed: {err.strip()[:300]}", alerts)
        return
    for wf in WORKFLOWS:
        env.gh(it["worktree"], "workflow", "run", wf, "--ref", it["branch"])
    it["ci"] = {"dispatched_at": utcnow(), "head": it["head"]}
    set_stage(it, "ci", waiting="GitHub CI on the exact head")


def check_ci(env, it, alerts):
    results = {}
    for wf in WORKFLOWS:
        rc, out, err = env.gh(it["worktree"], "run", "list", "--workflow", wf, "--branch", it["branch"],
                              "--json", "databaseId,headSha,status,conclusion,url", "--limit", "20")
        if rc != 0:
            it["waiting_on"] = f"gh run list failed: {err.strip()[:120]}"
            return  # a failed read is never an empty success
        runs = [r for r in json.loads(out or "[]") if r.get("headSha") == it["head"]]
        results[wf] = runs[0] if runs else None
    it["ci"]["runs"] = {wf: (r or {}).get("databaseId") for wf, r in results.items()}
    missing = [wf for wf, r in results.items() if r is None]
    pending = [wf for wf, r in results.items() if r and r.get("status") != "completed"]
    red = [wf for wf, r in results.items() if r and r.get("status") == "completed" and r.get("conclusion") != "success"]
    if red:
        urls = ", ".join(results[wf].get("url", "") for wf in red)
        msg = (f"CARSI conveyor: GitHub CI is red for {it['branch']} at {it['head']} on {', '.join(red)}: {urls}. "
               "Fix on the same branch and commit; the conveyor re-reviews, re-gates and re-pushes the new head.")
        act(env, it, f"tell {owner(it)} CI is red", lambda: env.tell(owner(it), msg))
        set_stage(it, "fixing", waiting=f"builder fix for red CI ({', '.join(red)})")
        return
    if missing or pending:
        it["waiting_on"] = "CI: " + ", ".join([f"{w} not started" for w in missing] + [f"{w} running" for w in pending])
        if missing and utcnow() - it["ci"].get("dispatched_at", utcnow()) > PROBE_ALERT_AFTER_S:
            alert_once(it, f"ci-missing-{it['head']}", f"no CI run on the exact head after 2 h: {missing}", alerts)
        return
    set_stage(it, "ready-to-open", waiting="holds")


def unmet_holds(env, it, alerts):
    """Every hold not satisfied now, with its detail. Alerts once a day after 24 h of waiting."""
    waiting = []
    for h in it["holds"]:
        ok, detail = eval_hold(env, it, h)
        st = it["hold_state"].setdefault(h, {})
        st.setdefault("waiting_since", utcnow())
        if ok:
            st["satisfied"] = detail
            continue
        waiting.append(f"{h} ({detail})")
        if utcnow() - st["waiting_since"] > HOLD_ALERT_AFTER_S:
            day = int((utcnow() - st["waiting_since"]) // HOLD_ALERT_AFTER_S)
            alert_once(it, f"hold-{h}-{it['head']}-d{day}", f"hold {h} has waited {day * 24}+ h: {detail}", alerts)
    return waiting


def try_open(env, it, alerts):
    waiting = unmet_holds(env, it, alerts)
    if waiting:
        it["waiting_on"] = "hold: " + "; ".join(waiting)
        return
    if not releases_allowed(env):
        it["waiting_on"] = f"open disabled in {env.mode} mode"
        it["plan"] = "pr_release_gate.py verify, then pr_release_gate.py pr-create (draft)"
        return
    rc, out, _ = env.gh(it["worktree"], "pr", "list", "--head", it["branch"], "--state", "all", "--json", "number,state,url")
    if rc != 0:
        it["waiting_on"] = "gh pr list failed"
        return
    existing = json.loads(out or "[]")
    if existing:
        it["pr"] = existing[0]
        set_stage(it, "opened", waiting="merge")
        alert_once(it, f"existing-pr-{existing[0].get('number')}", f"a PR already exists for this branch: {existing[0].get('url')}", alerts)
        return
    ok, why = gate_verify(env, it)
    if not ok:
        set_stage(it, "fixing", waiting="receipt failed verify before open")
        alert_once(it, f"verify-open-{it['head']}", f"pr_release_gate.py verify refused before open: {why}", alerts)
        return
    body = STATE / "jobs" / f"pr-body-{it['branch'].replace('/', '__')}.md"
    body.parent.mkdir(parents=True, exist_ok=True)
    body.write_text(pr_body(it))
    title = it.get("title") or it["branch"]
    rc, out, err = env.run([sys.executable, GATE, "pr-create", "--repo-path", it["worktree"], "--title", title,
                            "--body-file", str(body)], cwd=it["worktree"], timeout=900)
    if rc != 0:
        it["waiting_on"] = f"pr-create refused: {(out + err).strip()[-200:]}"
        alert_once(it, f"prcreate-{it['head']}", f"pr-create refused: {(out + err).strip()[-300:]}", alerts)
        return
    m = re.search(r"https://github\.com/\S+/pull/(\d+)", out)
    it["pr"] = {"number": int(m.group(1)) if m else None, "url": m.group(0) if m else out.strip()[-120:], "state": "OPEN"}
    set_stage(it, "opened", waiting="merge (by the merge actor; the conveyor never merges)")


def pr_body(it):
    holds = "\n".join(f"- {h}: {(it['hold_state'].get(h) or {}).get('satisfied', '')}" for h in it["holds"]) or "- none"
    tests = "\n".join(f"- `{t}`" for t in (it.get("tests") or DEFAULT_TESTS))
    return (f"Head: `{it['head']}` on base `{it['base']}`.\n\n"
            f"Independent review: round {it['round']}, PASS, report `{it['last_report']}`.\n\n"
            f"Release gate (pr_release_gate.py provision, issue, verify): PASS; log `{it.get('gate_log')}`. Tests bound to the receipt:\n{tests}\n\n"
            f"GitHub CI on this exact head: {json.dumps(it['ci'].get('runs'))} all success.\n\n"
            f"Pre-merge holds, all satisfied before this PR opened:\n{holds}\n\n"
            f"{it.get('notes') or ''}\n\nOpened by the CARSI conveyor (~/.claude/skills/carsi-conveyor).\n")


def watch_merge(env, it, alerts):
    n = (it.get("pr") or {}).get("number")
    if not n:
        it["waiting_on"] = "PR number unknown"
        return
    rc, out, _ = env.gh(it["worktree"], "pr", "view", str(n), "--json", "state,mergedAt,headRefOid")
    if rc != 0:
        it["waiting_on"] = "gh pr view failed"
        return
    pr = json.loads(out)
    if pr.get("headRefOid") and pr["headRefOid"] != it["head"]:
        alert_once(it, f"prhead-{pr['headRefOid']}", f"PR #{n} head moved to {pr['headRefOid'][:8]} after opening.", alerts)
    if pr.get("state") == "CLOSED":
        set_stage(it, "parked", reason=f"PR #{n} closed without merge")
        alert_once(it, f"closed-{n}", f"PR #{n} was closed without merging.", alerts)
        return
    if pr.get("state") != "MERGED":
        it["waiting_on"] = "merge"
        return
    it["pr"]["state"] = "MERGED"
    it["pr"]["merged_at"] = pr.get("mergedAt")
    it.setdefault("merged_seen", utcnow())
    probe = it.get("probe")
    if not probe or not probe.get("url"):
        it["waiting_on"] = "merged; no deploy probe configured"
        alert_once(it, "noprobe", f"PR #{n} merged; set a deploy probe: conveyor set {it['branch']} probe "
                   "'{\"url\": \"https://...\", \"expect\": 200, \"control\": \"https://carsi.com.au/\"}'", alerts)
        return
    ctrl = env.http_status(probe.get("control") or "https://carsi.com.au/")
    got = env.http_status(probe["url"])
    body_ok = True
    if probe.get("contains"):
        body_ok = probe["contains"] in env.http_body(probe["url"])
    if ctrl == 200 and got == int(probe.get("expect", 200)) and body_ok:
        it["probe_result"] = {"url": probe["url"], "status": got, "control": ctrl, "at": utcnow()}
        set_stage(it, "merged-verified", waiting=None)
        return
    it["waiting_on"] = f"deploy probe: {probe['url']} -> {got} (want {probe.get('expect', 200)}), control -> {ctrl}"
    if utcnow() - it["merged_seen"] > PROBE_ALERT_AFTER_S:
        alert_once(it, "probe-late", f"merged 2 h ago but the deploy probe still fails: {it['waiting_on']}", alerts)


PRE_PUSH = ("waiting-builder", "reviewing", "fixing", "gating", "pushing")


def outside_pr(env, it, alerts):
    """A PR the conveyor did not open. On CARSI a push alone makes the automation open a READY PR
    and merge it within minutes, so:
      * OPEN on a branch with any unsatisfied hold -> close it (not draft) with a comment, alert;
        the item keeps its stage and stays local. (dry-run: plan + alert only.)
      * OPEN on a branch whose code has not passed review + gate here -> alert (merging unreviewed code);
      * otherwise (OPEN with holds met after our push, or MERGED) -> adopt it, never duplicate it.
    Returns True when the item is now `opened` and watch_merge should run."""
    rc, out, _ = env.gh(it["worktree"], "pr", "list", "--head", it["branch"], "--state", "all",
                        "--json", "number,state,url")
    if rc != 0:
        it["waiting_on"] = "gh pr list failed (outside-PR check could not run)"
        return False
    closed = set(it.get("closed_prs") or [])
    prs = [p for p in json.loads(out or "[]") if p.get("state") in ("OPEN", "MERGED") and p.get("number") not in closed]
    if not prs:
        return False
    pr = prs[0]
    n, state, url = pr.get("number"), pr.get("state"), pr.get("url")
    if state == "OPEN":
        unmet = unmet_holds(env, it, alerts) if it["holds"] else []
        if unmet:
            comment = ("Closed by the CARSI conveyor: this branch has pre-merge holds that are not satisfied ("
                       + "; ".join(unmet) + "). On CleanExpo/CARSI an open PR is merged automatically once checks "
                       "pass, so it must not stay open. The conveyor pushes and opens it again once every hold is met.")

            def close():
                rc2, _, err2 = env.gh(it["worktree"], "pr", "close", str(n), "--comment", comment)
                if rc2 == 0:
                    it.setdefault("closed_prs", []).append(n)
                return rc2, err2

            res = act(env, it, f"close PR #{n} (holds unmet)", close)
            done = res is not None and res[0] == 0
            alert_once(it, f"heldpr-{n}", (f"CLOSED auto-PR #{n}" if done else f"auto-PR #{n} is OPEN and NOT yet closed"
                       + (f" (close failed: {res[1].strip()[:160]})" if res and res[0] != 0 else ""))
                       + f" on a held branch; holds unmet: {', '.join(unmet)}: {url}", alerts)
            it["waiting_on"] = f"auto-PR #{n} on a held branch" + (" closed" if done else " NOT closed")
            return False
        if it["stage"] in PRE_PUSH:
            alert_once(it, f"early-pr-{n}", f"PR #{n} is OPEN but this head has not passed review + gate in the conveyor "
                       f"(stage {it['stage']}); on CARSI it will auto-merge on green: {url}", alerts)
    it["pr"] = {"number": n, "url": url, "state": state}
    if state == "MERGED" or it["stage"] in PRE_PUSH:
        unmet = [h for h in it["holds"] if not (it["hold_state"].get(h) or {}).get("satisfied")]
        alert_once(it, f"outside-pr-{n}", f"PR #{n} ({state}) appeared outside the conveyor"
                   + (f" with holds NOT satisfied: {', '.join(unmet)}" if unmet else "") + f": {url}", alerts)
    set_stage(it, "opened", waiting="merge", reason=f"PR #{n} {state}")
    return True


def after_blocked(q, it):
    dep = it.get("after")
    if not dep:
        return None
    for o in q["items"]:
        if o["branch"] == dep:
            return None if o["stage"] == "merged-verified" or (o.get("pr") or {}).get("state") == "MERGED" else dep
    return None


def step(env, q, it, alerts):
    it["plan"] = None
    it["waiting_on"] = None  # recomputed every tick; a stale reason is worse than none
    st = it["stage"]
    if st in ("parked", "merged-verified"):
        it["waiting_on"] = it.get("parked_reason") if st == "parked" else None
        return
    if it.get("job") and it["job"].get("kind") == "review":
        return finish_review(env, it, alerts, q)
    if it.get("job") and it["job"].get("kind") == "gate":
        return finish_gate(env, it, alerts)
    if st != "opened" and outside_pr(env, it, alerts):
        return watch_merge(env, it, alerts)
    if st == "pushing":
        return do_push(env, it, alerts)
    if st == "ci":
        return check_ci(env, it, alerts)
    if st == "ready-to-open":
        return try_open(env, it, alerts)
    if st == "opened":
        return watch_merge(env, it, alerts)
    if st == "gating":
        if it.get("head") and it.get("last_report") and it.get("reviewed_head") == it["head"]:
            return start_gate(env, it, q)
        set_stage(it, "fixing", waiting="no PASS review bound to this head")
        return
    # waiting-builder / fixing / reviewing-without-job: look for something to review
    dep = after_blocked(q, it)
    if dep:
        it["waiting_on"] = f"after {dep} merges"
        return
    head = wt_head(env, it)
    if not head:
        it["waiting_on"] = "worktree unreadable"
        return
    if not wt_clean(env, it):
        it["waiting_on"] = "builder: worktree has uncommitted changes"
        return
    main_sha = main_tip(env, it)
    base = it.get("base_override") or main_sha
    if not base:
        it["waiting_on"] = "origin/main unreadable"
        return
    if head == main_sha or (not it.get("base_override") and head == base):
        it["waiting_on"] = "builder: no commits on the branch yet"
        return
    new_head = head != it.get("reviewed_head")
    new_rebuttal = len(it["rebuttals"]) > it.get("rebuttals_reviewed", 0)
    if not (new_head or new_rebuttal or it.get("retry_review")):
        it["waiting_on"] = f"builder (head {head[:8]} already reviewed)"
        return
    if not it.get("base_override") and not on_main(env, it, main_sha):
        if it.get("rebase_told") != main_sha:
            msg = (f"CARSI conveyor: origin/main moved to {main_sha[:8]}. Rebase {it['branch']} onto origin/main "
                   "(the branch is unpushed, so rebase is allowed), re-run your Done verify, and commit. "
                   "The conveyor reviews only a branch that contains the current main.")
            if act(env, it, f"tell {owner(it)} to rebase onto {main_sha[:8]}", lambda: env.tell(owner(it), msg)) is not None:
                it["rebase_told"] = main_sha
        it["waiting_on"] = f"builder: rebase onto origin/main {main_sha[:8]}"
        return
    if new_head and head != it.get("head"):
        it["review_attempts"] = 0
        it["retry_review"] = False
    it["head"] = head
    start_review(env, it, base, head, alerts, q)


def tick(env=None, quiet=False):
    env = env or Env()
    STATE.mkdir(parents=True, exist_ok=True)
    lockf = open(STATE / "tick.lock", "a+")
    try:
        fcntl.flock(lockf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log_event(None, "tick refused: another tick holds the lock")
        if not quiet:
            print("tick refused: another tick holds the lock")
        return 3, []
    try:
        q = load_queue()
        alerts = []
        for it in q["items"]:
            try:
                step(env, q, it, alerts)
            except Exception as exc:  # noqa: BLE001 - one broken item must not stop the others
                log_event(it, f"error: {type(exc).__name__}: {exc}")
                alert_once(it, f"err-{type(exc).__name__}-{exc}"[:120], f"conveyor error: {type(exc).__name__}: {exc}", alerts)
            save_queue(q)  # persist after every item so a crash loses at most one step
        q["meta"]["last_tick"] = utcnow()
        q["meta"]["mode"] = env.mode
        save_queue(q)
        write_status(q, env)
        if alerts:
            print("CARSI conveyor needs a judgement call:\n" + "\n".join(alerts))
        elif not quiet:
            print(f"tick ok ({env.mode}); {len(q['items'])} items")
        return 0, alerts
    finally:
        fcntl.flock(lockf.fileno(), fcntl.LOCK_UN)
        lockf.close()


# ── status ────────────────────────────────────────────────────────────────────
def write_status(q, env, spent=None):
    rows = ["| branch | stage | round | spend | waiting on |", "|---|---|---|---|---|"]
    for it in q["items"]:
        w = it.get("waiting_on") or ""
        if it.get("plan"):
            w = (w + "; " if w else "") + "next: " + it["plan"]
        rows.append(f"| {it['branch']} | {it['stage']} | {it['round']} | ${it.get('spend_usd', 0):.2f} | {w[:160]} |")
    head = (f"CARSI conveyor - mode {env.mode} - last tick {iso(q['meta'].get('last_tick'))} - "
            f"spend since baseline {'$%.2f' % spent if spent is not None else 'unprobed'} of ${CAP_USD:.0f}")
    text = head + "\n\n" + "\n".join(rows) + "\n"
    (STATE / "latest.md").write_text(text)
    return text


def status(env=None, probe_spend=True):
    env = env or Env()
    q = load_queue()
    spent = spend_since_baseline(env) if probe_spend else None
    print(write_status(q, env, spent))
    return 0


# ── human / coordinator commands ──────────────────────────────────────────────
def require_tty(what):
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.environ.get("CONVEYOR_FAKE_TTY"):
        raise SystemExit(f"{what} needs a real terminal: it is the founder's act, and the conveyor and its "
                         "agents never perform it.")


def cmd_signoff(branch, note, hold):
    require_tty("signoff")
    q = load_queue()
    it = find(q, branch)
    if f"founder-signoff:{hold}" not in it["holds"]:
        raise SystemExit(f"{branch} has no founder-signoff:{hold} hold (holds: {it['holds']})")
    typed = input(f"Type the branch name to sign founder-signoff:{hold} for {branch} at {str(it['head'])[:8]}: ").strip()
    if typed != branch:
        raise SystemExit("branch name did not match; nothing signed")
    entries = signoffs()
    entries.append({"branch": branch, "hold": hold, "head": it["head"], "note": note,
                    "user": os.environ.get("USER", "?"), "at": iso(time.time())})
    (STATE / "signoffs.json").write_text(json.dumps(entries, indent=2))
    print(f"signed founder-signoff:{hold} for {branch} at {it['head']}")


def cmd_set(branch, key, value):
    if key not in SETTABLE:
        raise SystemExit(f"{key} is not settable (allowed: {', '.join(sorted(SETTABLE))}); stages and holds never are")
    q = load_queue()
    it = find(q, branch)
    try:
        v = json.loads(value)
    except ValueError:
        v = value
    it[key] = v
    save_queue(q)
    log_event(it, f"set {key}")
    print(f"{branch}.{key} set")


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd, rest = argv[1], argv[2:]
    if cmd == "tick":
        rc, _ = tick(quiet="--quiet" in rest)
        return 0 if rc == 3 and "--quiet" in rest else rc
    if cmd == "status":
        return status()
    if cmd == "mode":
        if rest:
            if rest[0] not in MODES:
                raise SystemExit(f"mode must be one of {MODES}")
            STATE.mkdir(parents=True, exist_ok=True)
            (STATE / "mode").write_text(rest[0] + "\n")
        print(read_mode())
        return 0
    if cmd == "signoff":
        hold = "copy"
        if "--hold" in rest:
            i = rest.index("--hold")
            hold = rest[i + 1]
            rest = rest[:i] + rest[i + 2:]
        cmd_signoff(rest[0], rest[1], hold)
        return 0
    if cmd == "rebut":
        q = load_queue()
        it = find(q, rest[0])
        it["rebuttals"].append({"text": rest[1], "head": it.get("head"), "at": iso(time.time())})
        save_queue(q)
        print(f"rebuttal recorded for {rest[0]}; next tick re-reviews {str(it.get('head'))[:8]}")
        return 0
    if cmd == "unpark":
        q = load_queue()
        it = find(q, rest[0])
        set_stage(it, "fixing" if it["findings"] else "waiting-builder", reason="unparked")
        it["parked_reason"], it["review_attempts"] = None, 0
        save_queue(q)
        return 0
    if cmd == "set":
        cmd_set(rest[0], rest[1], rest[2])
        return 0
    if cmd == "hold":
        q = load_queue()
        it = find(q, rest[1])
        if rest[0] == "add" and rest[2] not in it["holds"]:
            it["holds"].append(rest[2])
        elif rest[0] == "drop":
            require_tty("dropping a hold")
            it["holds"] = [h for h in it["holds"] if h != rest[2]]
        save_queue(q)
        print(f"{rest[1]} holds: {it['holds']}")
        return 0
    if cmd == "seed":
        sys.path.insert(0, str(SKILL / "scripts"))
        import seed  # noqa: E402
        return seed.main()
    print(__doc__)
    return 2


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    sys.exit(main(sys.argv))
