#!/usr/bin/env bash
# Task 9 check: PR #1104 fleet-ref-pr-guard.yml (pull_request_target -> pull_request + hourly sweep).
# Usage: task9-check.sh <repo root containing .github/workflows/fleet-ref-pr-guard.yml>
# Exit 0 = workflow is valid AND the guard closes planted fleet PRs and leaves clean PRs alone.
# Never calls GitHub: `gh` is replaced by a stub on PATH. Needs: bash, python3 + PyYAML, jq.
set -u
ROOT="${1:-.}"
WF="$ROOT/.github/workflows/fleet-ref-pr-guard.yml"
fails=0
ok()   { echo "ok   $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }

[ -f "$WF" ] || { echo "FAIL workflow file missing: $WF"; exit 2; }
command -v jq >/dev/null || { echo "FAIL jq missing (needed to run the sweep filter)"; exit 2; }

# ---- (a) lint
if command -v actionlint >/dev/null 2>&1; then
  if actionlint "$WF"; then ok "actionlint clean"; else fail "actionlint reported problems"; fi
else
  echo "note actionlint not installed; falling back to python yaml.safe_load + structural asserts"
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Structural asserts + extract job scripts/conditions (PyYAML parses the key `on` as boolean True)
python3 - "$WF" "$TMP" <<'PY' || fails=$((fails + 1))
import sys, yaml, json, os
wf, tmp = sys.argv[1], sys.argv[2]
d = yaml.safe_load(open(wf))
trig = d.get("on", d.get(True))
errs = []
def need(c, m):
    print(("ok   " if c else "FAIL ") + m)
    if not c: errs.append(m)
need(isinstance(trig, dict), "workflow parses and has an `on` block")
trig = trig if isinstance(trig, dict) else {}
need("pull_request_target" not in trig, "no pull_request_target trigger (blocked by default in public repos from 2 Dec 2026)")
need("pull_request" in trig, "pull_request trigger present")
need(set(trig.get("pull_request", {}).get("types", [])) >= {"opened", "reopened"}, "pull_request types include opened and reopened")
need("schedule" in trig, "schedule trigger present (hourly sweep)")
need("workflow_dispatch" in trig, "workflow_dispatch trigger present")
need(d.get("permissions", {}).get("pull-requests") == "write", "permissions: pull-requests: write")
jobs = d.get("jobs", {})
need("close" in jobs, "job `close` present")
need("sweep" in jobs, "job `sweep` present")
if "close" in jobs:
    c = jobs["close"]
    cond = c.get("if", "")
    need("fleet-unit/" in cond and "fleet-ledger" in cond, "close job condition names fleet-unit/ and fleet-ledger")
    need(all("actions/checkout" not in str(s.get("uses", "")) for s in c.get("steps", [])), "close job has no checkout (no PR code runs)")
    need(c.get("timeout-minutes") is not None, "close job has timeout-minutes")
    json.dump({"if": cond, "run": c["steps"][-1].get("run", "")}, open(os.path.join(tmp, "close.json"), "w"))
if "sweep" in jobs:
    s = jobs["sweep"]
    need(s.get("timeout-minutes") is not None, "sweep job has timeout-minutes")
    json.dump({"if": s.get("if", ""), "run": s["steps"][-1].get("run", "")}, open(os.path.join(tmp, "sweep.json"), "w"))
sys.exit(1 if errs else 0)
PY

# ---- (b) prove the guard fires
mkdir -p "$TMP/bin"
# Stub gh: `gh api ... --jq FILTER` runs the REAL filter from the workflow through jq on planted JSON;
# `gh pr close N ...` records the PR number. No network.
cat > "$TMP/bin/gh" <<'STUB'
#!/usr/bin/env bash
if [ "$1" = "api" ]; then
  shift; filter=""
  while [ $# -gt 0 ]; do [ "$1" = "--jq" ] && { filter="$2"; shift; }; shift; done
  jq -r "$filter" "$GH_STUB_PRS"
elif [ "$1" = "pr" ] && [ "$2" = "close" ]; then
  echo "$3" >> "$GH_STUB_CLOSED"
else
  echo "unexpected gh call: $*" >&2; exit 99
fi
STUB
chmod +x "$TMP/bin/gh"

cat > "$TMP/bad.json" <<'J'
[{"number":7,"head":{"ref":"fleet-unit/syn-1390-probe"}},
 {"number":8,"head":{"ref":"feature/normal-change"}},
 {"number":9,"head":{"ref":"fleet-ledger"}},
 {"number":10,"head":{"ref":"my-fleet-unit/lookalike"}}]
J
cat > "$TMP/clean.json" <<'J'
[{"number":8,"head":{"ref":"feature/normal-change"}},
 {"number":10,"head":{"ref":"my-fleet-unit/lookalike"}},
 {"number":11,"head":{"ref":"fleet-ledger-notes"}}]
J

run_sweep() { # $1 = prs json ; prints closed PR numbers sorted, sets SWEEP_RC
  rm -f "$TMP/closed.txt"; : > "$TMP/closed.txt"
  python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["run"])' "$TMP/sweep.json" > "$TMP/sweep.sh"
  ( cd "$TMP" && PATH="$TMP/bin:$PATH" GH_STUB_PRS="$1" GH_STUB_CLOSED="$TMP/closed.txt" REPO=o/r bash "$TMP/sweep.sh" >/dev/null 2>"$TMP/sweep.err" )
  echo $? > "$TMP/rc.txt"
  sort -n "$TMP/closed.txt" | tr '\n' ' '
}

if [ -f "$TMP/sweep.json" ]; then
  got="$(run_sweep "$TMP/bad.json")"; SWEEP_RC="$(cat "$TMP/rc.txt")"
  [ "$SWEEP_RC" = 0 ] && [ "$got" = "7 9 " ] && ok "sweep closes exactly PRs 7 and 9 on the planted bad input (got: $got)" || fail "sweep on bad input: rc=$SWEEP_RC closed=[$got], want rc=0 closed=[7 9 ]"
  got="$(run_sweep "$TMP/clean.json")"; SWEEP_RC="$(cat "$TMP/rc.txt")"
  [ "$SWEEP_RC" = 0 ] && [ -z "$got" ] && ok "sweep closes nothing on clean input" || fail "sweep on clean input: rc=$SWEEP_RC closed=[$got], want none"
else
  fail "no sweep job to exercise (guard cannot catch merge-conflicted or fork PRs)"
fi

# close job: evaluate its `if` expression on bad/clean events, then run its script with the stub
if [ -f "$TMP/close.json" ]; then
  python3 -I - "$TMP" <<'PY' || fails=$((fails + 1))
import json, re, sys, subprocess, os
tmp = sys.argv[1]
c = json.load(open(os.path.join(tmp, "close.json")))
def ev(expr, event, head):
    e = expr.strip()
    if e.startswith("${{"): e = e[3:-2].strip()
    e = re.sub(r"startsWith\(([^,]+),\s*('[^']*')\)", r"(\1).startswith(\2)", e)
    e = e.replace("github.head_ref", "HEAD").replace("github.event_name", "EVENT").replace("&&", " and ").replace("||", " or ")
    return bool(eval(e, {"__builtins__": {}}, {"HEAD": head, "EVENT": event}))
cases = [("pull_request", "fleet-unit/x", True), ("pull_request", "fleet-ledger", True),
         ("pull_request", "feature/normal", False), ("pull_request", "my-fleet-unit/x", False),
         ("pull_request_target", "feature/normal", False)]
bad = 0
for event, head, want in cases:
    # the parent used pull_request_target and has no event_name test: evaluate with EVENT undefined-safe
    got = ev(c["if"], event, head)
    if event == "pull_request_target" and "event_name" not in c["if"]:
        continue
    print(("ok   " if got == want else "FAIL ") + f"close job if: event={event} head={head} -> {got} (want {want})")
    bad += got != want
# the run step really closes the PR with the stub
open(os.path.join(tmp, "close.sh"), "w").write(c["run"])
closed = os.path.join(tmp, "closed2.txt"); open(closed, "w").close()
env = dict(os.environ, PATH=os.path.join(tmp, "bin") + ":" + os.environ["PATH"], GH_STUB_CLOSED=closed, GH_STUB_PRS="/dev/null", PR="42", REPO="o/r")
rc = subprocess.run(["bash", os.path.join(tmp, "close.sh")], env=env, cwd=tmp, capture_output=True).returncode
got = open(closed).read().split()
good = rc == 0 and got == ["42"]
print(("ok   " if good else "FAIL ") + f"close step closes PR 42 via gh (rc={rc} closed={got})")
sys.exit(1 if (bad or not good) else 0)
PY
fi

echo
if [ "$fails" -eq 0 ]; then echo "all checks passed"; exit 0; else echo "$fails check group(s) FAILED"; exit 1; fi
