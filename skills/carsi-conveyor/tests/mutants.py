"""Mutation controls: each planted defect, applied to a COPY of scripts/, must make the suite fail.

A test that cannot fail does not count. The real scripts are never edited; their sha256 is taken
before and after to prove that. Exit 0 only when every mutant is killed and the unmutated copy
passes (the positive control).
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"

MUTANTS = [
    ("gate verify bypassed before open", "conveyor.py",
     """    ok, why = gate_verify(env, it)
    if not ok:
        set_stage(it, "fixing", waiting="receipt failed verify before open")""",
     """    ok, why = True, ""
    if not ok:
        set_stage(it, "fixing", waiting="receipt failed verify before open")"""),
    ("gate verify bypassed before push", "conveyor.py",
     """    ok, why = gate_verify(env, it)
    if not ok:
        set_stage(it, "fixing", waiting="receipt no longer verifies; re-gate needed")""",
     """    ok, why = True, ""
    if not ok:
        set_stage(it, "fixing", waiting="receipt no longer verifies; re-gate needed")"""),
    ("founder hold self-satisfies", "conveyor.py",
     """        return False, f"waiting for: conveyor signoff""", """        return True, f"waiting for: conveyor signoff"""),
    ("signoff for an old head accepted", "conveyor.py",
     """                if s.get("head") == it["head"]:""", """                if True:"""),
    ("unknown hold treated as satisfied", "conveyor.py",
     """    return False, f"unknown hold {hold!r}""", """    return True, f"unknown hold {hold!r}"""),
    ("tick lock removed", "conveyor.py",
     """        fcntl.flock(lockf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)""", """        pass"""),
    ("malformed review not retried", "conveyor.py",
     """        if it["review_attempts"] < 2:""", """        if it["review_attempts"] < 1:"""),
    ("malformed review retried forever", "conveyor.py",
     """        if it["review_attempts"] < 2:""", """        if it["review_attempts"] < 99:"""),
    ("spend cap disabled", "conveyor.py",
     """    if spent >= CAP_USD - CAP_MARGIN_USD:""", """    if False:"""),
    ("failed spend probe treated as $0", "conveyor.py",
     """    if spent is None:
        it["waiting_on"] = "spend probe failed; refusing to spend\"""",
     """    if spent is None and False:
        it["waiting_on"] = "spend probe failed; refusing to spend\""""),
    ("force push", "conveyor.py",
     """"push", "-u", "origin", it["branch"]""", """"push", "--force", "-u", "origin", it["branch"]"""),
    ("FAIL not routed to the builder", "conveyor.py",
     """        act(env, it, f"tell {owner(it)} the FAIL findings", lambda: env.tell(owner(it), msg))""",
     """        pass"""),
    ("CI read off the exact SHA", "conveyor.py",
     """        runs = [r for r in json.loads(out or "[]") if r.get("headSha") == it["head"]]""",
     """        runs = [r for r in json.loads(out or "[]")]"""),
    ("dry-run performs side effects", "conveyor.py",
     """    if env.mode == "dry-run":
        it["plan"] = plan""", """    if False:
        it["plan"] = plan"""),
    ("hold-release pushes", "conveyor.py",
     """    return env.mode == "live\"""", """    return env.mode != "dry-run\""""),
    ("PR marked ready after opening", "conveyor.py",
     """    rc, out, _ = env.gh(it["worktree"], "pr", "view", str(n), "--json", "state,mergedAt,headRefOid")""",
     """    env.gh(it["worktree"], "pr", "ready", str(n))
    rc, out, _ = env.gh(it["worktree"], "pr", "view", str(n), "--json", "state,mergedAt,headRefOid")"""),
    ("deploy verified without the positive control", "conveyor.py",
     """    if ctrl == 200 and got == int(probe.get("expect", 200)) and body_ok:""",
     """    if got == int(probe.get("expect", 200)) and body_ok:"""),
    ("rebase drift ignored", "conveyor.py",
     """    if not it.get("base_override") and not on_main(env, it, main_sha):""", """    if False:"""),
    ("gate BLOCKED never escalates", "conveyor.py",
     """    if it["gate_blocked_streak"] >= 2:""", """    if it["gate_blocked_streak"] >= 99:"""),
    ("write-capable DB role accepted", "prod_lockout.py",
     """    if writes:""", """    if False:"""),
    ("superuser flag ignored", "prod_lockout.py",
     """    writes = [k for k in PROBE_COLS[1:] if probe[k] == "t"]""",
     """    writes = [k for k in PROBE_COLS[2:] if probe[k] == "t"]"""),
    ("session not read-only", "prod_lockout.py",
     '''PREAMBLE = """SET default_transaction_read_only = on;
SET statement_timeout = '20s';
BEGIN TRANSACTION READ ONLY;
"""''', '''PREAMBLE = """SET statement_timeout = '20s';
BEGIN;
"""'''),
    ("student row no longer outranks admin column", "prod_lockout.py",
     """         WHEN bool_or(lower(r.name) = 'student') THEN 'student'\n""", ""),
    ("inactive admin passes", "prod_lockout.py",
     """if not (role == "admin" and a)]""", """if not (role == "admin")]"""),
    ("missing secret passes", "prod_lockout.py",
     """    if not url:
        return "BLOCKED\"""", """    if not url:
        return "PASS\""""),
    ("password leaks into detail", "prod_lockout.py",
     """    if secret:
        out, err = out.replace(secret, "***"), err.replace(secret, "***")""",
     """    err = err + " pw=" + secret"""),
    ("cap script margin removed", "capped_review.sh",
     """$SPENT < $CAP - 1.5""", """$SPENT < $CAP + 100"""),
    ("cap script spends on a failed probe", "capped_review.sh",
     """NOW=$(python3 -I "$PROBE") || { echo "[cap] usage probe failed; refusing to spend"; exit 5; }""",
     """NOW=$(python3 -I "$PROBE") || NOW=0"""),
    ("cap script drops the 900k diff budget", "capped_review.sh",
     """PR_GATE_DIFF_BUDGET_CHARS=900000 """, ""),
    ("PR opened outside the conveyor ignored", "conveyor.py",
     """    if st != "opened" and outside_pr(env, it, alerts):""",
     """    if False:"""),
    ("holds checked only at open, not before push", "conveyor.py",
     """    waiting = unmet_holds(env, it, alerts)
    if waiting:
        it["waiting_on"] = "hold (kept local, unpushed): " + "; ".join(waiting)
        return""", """    pass"""),
    ("auto-PR on a held branch left open", "conveyor.py",
     """            res = act(env, it, f"close PR #{n} (holds unmet)", close)""", """            res = None"""),
    ("closed auto-PR closed again every tick", "conveyor.py",
     """and p.get("number") not in closed]""", """]"""),
    ("open PR before review not flagged", "conveyor.py",
     """        if it["stage"] in PRE_PUSH:
            alert_once(it, f"early-pr-""", """        if False:
            alert_once(it, f"early-pr-"""),
    ("host-less secret accepted", "prod_lockout.py",
     """ or not u.hostname or not u.username:""", """:"""),
]


def digest():
    h = hashlib.sha256()
    for p in sorted(SCRIPTS.iterdir()):
        if p.is_file():
            h.update(p.name.encode() + p.read_bytes())
    return h.hexdigest()


def run_suite(scripts_dir):
    env = dict(os.environ, CONVEYOR_SCRIPTS=str(scripts_dir))
    cp = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(HERE)],
                        env=env, capture_output=True, text=True, cwd=str(HERE.parent), timeout=900)
    return cp.returncode, (cp.stdout + cp.stderr)


def main():
    before = digest()
    failures = []
    with tempfile.TemporaryDirectory() as t:
        base = Path(t) / "clean"
        shutil.copytree(SCRIPTS, base)
        rc, out = run_suite(base)
        if rc != 0:
            print("POSITIVE CONTROL FAILED: the unmutated copy does not pass\n" + out[-2000:])
            return 1
        print("positive control: unmutated copy passes")
        for i, (name, fname, old, new) in enumerate(MUTANTS, 1):
            d = Path(t) / f"m{i}"
            shutil.copytree(SCRIPTS, d)
            src = (d / fname).read_text()
            if src.count(old) != 1:
                failures.append(f"M{i} {name}: anchor found {src.count(old)} times (mutant not applied)")
                print(failures[-1])
                continue
            (d / fname).write_text(src.replace(old, new))
            rc, out = run_suite(d)
            killed = rc != 0
            tail = [ln for ln in out.splitlines() if ln.startswith(("FAIL:", "ERROR:"))][:3]
            print(f"M{i:02d} {'KILLED ' if killed else 'SURVIVED'} {name}" + (f"  <- {'; '.join(tail)}" if killed else ""))
            if not killed:
                failures.append(f"M{i} {name} survived")
    after = digest()
    print(f"real scripts sha256 before {before[:16]} after {after[:16]}: {'byte-identical' if before == after else 'CHANGED'}")
    if before != after:
        failures.append("real scripts changed during the mutation run")
    print(f"{len(MUTANTS) - len([f for f in failures if 'survived' in f or 'anchor' in f])}/{len(MUTANTS)} mutants killed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
