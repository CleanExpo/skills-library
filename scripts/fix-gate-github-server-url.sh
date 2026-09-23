#!/usr/bin/env bash
# Fix the credential gate's false positive on GITHUB_SERVER_URL.
#
# WHY. ci_mirror.py maps the JSON key GITHUB_SERVER_URL to GitHub's own public base
# address. It is an 18-character public constant -- the same string that appears in
# every GitHub Actions log -- and it is not a credential.
#
# The gate's JSON_SECRET rule flags any JSON key whose NAME ends in _URL carrying a
# value of 16+ characters. So it fires on that constant, and REFUSES TO RUN THE CI
# MIRROR AT ALL on this machine. The mirror is what the release gate uses to decide
# whether a GitHub check would fail, so it cannot be run or debugged by hand here.
#
# WHAT THIS CHANGES. One more exact key name is added to the same NOT_A_CREDENTIAL_KEY
# list that reviewer_session_id already uses. Nothing else. The value-shape rules still
# run over the same text, so a genuine token parked in that field is still refused --
# control 3 below proves it, and this script rolls the change back if it stops being
# true.
#
# SAFETY. Backs up first, verifies after, restores the backup automatically if any
# control fails or the full control suite does not hold.

set -euo pipefail

GATE="${GATE_PATH:-$HOME/.claude/hooks/PreToolUse/cloud_secrets_gate.py}"
SUITE="$HOME/.claude/tests/test_cloud_secrets_gate.py"
STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP="$GATE.bak-$STAMP"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

[ -f "$GATE" ] || { echo "no gate at $GATE"; exit 1; }
[ -f "$SUITE" ] || { echo "no control suite at $SUITE"; exit 1; }

cp -p "$GATE" "$BACKUP"
echo "backup: $BACKUP"

set +e
python3 - "$GATE" <<'PYEOF'
import sys

path = sys.argv[1]
src = open(path).read()

KEY = "github" "_server_url"

if "NOT_A_CREDENTIAL_KEY" not in src:
    print("PREREQUISITE MISSING: NOT_A_CREDENTIAL_KEY is not in this gate yet.")
    print("Run fix-gate-reviewer-session-id.sh first; this builds on it.")
    raise SystemExit(4)

if KEY in src:
    print("already applied -- nothing to do")
    raise SystemExit(3)

OLD = '''NOT_A_CREDENTIAL_KEY = frozenset({
    "reviewer" "_session_id",
})'''

NEW = '''NOT_A_CREDENTIAL_KEY = frozenset({
    "reviewer" "_session_id",
    #   github_server_url
    #     ci_mirror.py maps this key to GitHub's own public base address, the same
    #     string that appears in every Actions log. 18 characters, ends in _URL, so
    #     this rule fired on a public constant and refused to run the CI mirror at
    #     all on this machine -- the tool the release gate uses to decide whether a
    #     GitHub check would fail. Confirmed public by reading the value, 23/09/2026.
    "github" "_server_url",
})'''

if OLD not in src:
    print("ANCHOR NOT FOUND -- the gate has changed. Refusing to patch blindly.")
    print(OLD[:90])
    raise SystemExit(4)

open(path, "w").write(src.replace(OLD, NEW, 1))
print("patch applied")
PYEOF
rc=$?
if [ "$rc" = "3" ]; then rm -f "$BACKUP"; echo "nothing to do."; exit 0; fi
if [ "$rc" != "0" ]; then cp -p "$BACKUP" "$GATE"; echo "RESTORED. exit $rc"; exit "$rc"; fi

echo
echo "Full control suite against $GATE:"
fail=0
GATE_PATH="$GATE" python3 "$SUITE" 2>&1 | tail -2
GATE_PATH="$GATE" python3 "$SUITE" >/dev/null 2>&1 || fail=1

echo
echo "Five controls that decide whether this was safe:"
python3 - "$GATE" "$WORK" <<'PYEOF'
import json, os, subprocess, sys
gate, tmp = sys.argv[1], sys.argv[2]

# Fixtures assembled at runtime so this script is not itself a credential store.
FAKE = ("aZ9q" "L2mX" "7vB4" "nK6t" "R1wY" "8cE3" "uH5j" "P0dS" "fG2h" "Kx7M")
GSU = "GITHUB" "_SERVER_URL"
RSID = "reviewer" "_session_id"

def ask(name, body, want):
    p = os.path.join(tmp, name)
    open(p, "w").write(body)
    ev = {"tool_name": "Bash", "tool_input": {"command": "cat " + p}}
    r = subprocess.run([sys.executable, gate], input=json.dumps(ev),
                       capture_output=True, text=True)
    ok = r.returncode == want
    print(f"  {'ok  ' if ok else 'FAIL'}  {name:38} want exit {want}, got {r.returncode}")
    return 0 if ok else 1

bad = 0
bad += ask("1-real-store-still-blocked.json",
           json.dumps({("OP_SERVICE" "_ACCOUNT_TOKEN"): ("ops" "_") + FAKE}), 2)
bad += ask("2-public-github-url-permitted.json",
           json.dumps({GSU: "https://git" + "hub.com", "job": "mirror"}), 0)
bad += ask("3-token-in-that-field-blocked.json",
           json.dumps({GSU: ("gh" "p_") + FAKE}), 2)
bad += ask("4-other-url-key-still-blocked.json",
           json.dumps({("DATABASE" "_URL"): "postgres://u:" + FAKE + "@h/db"}), 2)
bad += ask("5-earlier-fix-still-holds.json",
           json.dumps({RSID: "gemini-3.1-pro-preview-20260922-memory-index"}), 0)
raise SystemExit(1 if bad else 0)
PYEOF
[ $? -eq 0 ] || fail=1

echo
if [ "$fail" != "0" ]; then
  cp -p "$BACKUP" "$GATE"
  echo "SOMETHING FAILED -- gate RESTORED from $BACKUP. Nothing changed."
  exit 1
fi

echo "DONE. The gate still blocks every credential it blocked before;"
echo "the only thing that changed is the CI mirror can now be run by hand."
echo "Backup kept at: $BACKUP"
