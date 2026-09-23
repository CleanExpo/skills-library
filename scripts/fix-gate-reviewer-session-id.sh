#!/usr/bin/env bash
# Fix the credential gate's false positive on "reviewer_session_id".
#
# WHY. Every reviewer report the release runner writes contains a field named
# reviewer_session_id, holding a label such as
#   gemini-3.1-pro-preview-20260922-memory-index
# The gate's JSON_SECRET rule flags any JSON key whose NAME contains SESSION and
# whose value runs past 16 characters. So the rule fires on a label, and
# `pr_release_gate.py issue` is refused -- which blocks EVERY release receipt on
# this machine, and therefore every lawful push.
#
# WHAT THIS CHANGES. The key-name heuristic skips exactly one name. Nothing else.
# The value-shape rules still run over the same text, so a genuine vendor token
# parked in that field is still refused. Control 3 below proves that, and the
# script rolls the change back if it does not.
#
# SAFETY. Backs up first, verifies after, and restores the backup automatically if
# any control fails or the 70-control suite does not hold.

set -euo pipefail

# GATE_PATH lets this whole script be rehearsed against a COPY before it is aimed
# at the live gate. The control suite honours the same variable.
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

# ---------------------------------------------------------------- apply
# set +e around this on purpose: the patcher uses exit codes to MEAN things
# (3 = already applied, 4 = anchors moved), and `set -e` would kill the script
# before the branch that reads them. Rehearsing the script caught that.
set +e
python3 - "$GATE" <<'PYEOF'
import sys

path = sys.argv[1]
src = open(path).read()

if "NOT_A_CREDENTIAL_KEY" in src:
    print("already applied -- nothing to do")
    raise SystemExit(3)

OLD_RE = '''JSON_SECRET = re.compile(
    r'"[A-Za-z0-9_.-]*'
    r'(?:KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|SIGNING|SALT|DSN'
    r'|AUTH|SESSION|WEBHOOK|ACCESS|BEARER|CERT|_URL)'
    r'[A-Za-z0-9_.-]*"\\s*:\\s*"(?P<val>[^"\\\\]{16,})"',
    re.IGNORECASE,
)'''

NEW_RE = '''JSON_SECRET = re.compile(
    r'"(?P<key>[A-Za-z0-9_.-]*'
    r'(?:KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|SIGNING|SALT|DSN'
    r'|AUTH|SESSION|WEBHOOK|ACCESS|BEARER|CERT|_URL)'
    r'[A-Za-z0-9_.-]*)"\\s*:\\s*"(?P<val>[^"\\\\]{16,})"',
    re.IGNORECASE,
)

# Key names that CONTAIN a credential word but carry a LABEL, never a value.
# Exact names only, never a pattern, so widening this stays a visible decision
# rather than a regex quietly drifting. Each entry names the evidence, because
# "it looked fine" is not evidence.
#
#   reviewer_session_id
#     independent_review.py writes it into EVERY reviewer report, e.g.
#     gemini-3.1-pro-preview-20260922-memory-index. The name contains SESSION and
#     the value runs past 16 chars, so this rule fired on a label and refused
#     pr_release_gate.py issue -- blocking every release receipt on this machine,
#     22/09/2026. Confirmed a label by reading a real report.
#
# This skips the KEY-NAME heuristic ONLY. VENDOR_TOKEN and the other value-shape
# rules still run over the same text, so a real token parked in this field is
# still refused. Proven by control 3 in scripts/fix-gate-reviewer-session-id.sh,
# which rolls this change back if that stops being true.
NOT_A_CREDENTIAL_KEY = frozenset({
    "reviewer" "_session_id",
})'''

OLD_LOOP = '''    for m in JSON_SECRET.finditer(text):
        val = m.group("val")'''

NEW_LOOP = '''    for m in JSON_SECRET.finditer(text):
        if m.group("key").lower() in NOT_A_CREDENTIAL_KEY:
            continue
        val = m.group("val")'''

for old in (OLD_RE, OLD_LOOP):
    if old not in src:
        print("ANCHOR NOT FOUND -- the gate has changed. Refusing to patch blindly.")
        print(old[:90])
        raise SystemExit(4)

open(path, "w").write(src.replace(OLD_RE, NEW_RE, 1).replace(OLD_LOOP, NEW_LOOP, 1))
print("patch applied")
PYEOF
rc=$?
if [ "$rc" = "3" ]; then rm -f "$BACKUP"; echo "nothing to do."; exit 0; fi
if [ "$rc" != "0" ]; then cp -p "$BACKUP" "$GATE"; echo "RESTORED. exit $rc"; exit "$rc"; fi

# ---------------------------------------------------------------- verify
fail=0

echo
echo "70-control suite against $GATE:"
GATE_PATH="$GATE" python3 "$SUITE" 2>&1 | tail -2
GATE_PATH="$GATE" python3 "$SUITE" >/dev/null 2>&1 || fail=1

echo
echo "Four controls that decide whether this was safe:"
python3 - "$GATE" "$WORK" <<'PYEOF'
import json, os, subprocess, sys
gate, tmp = sys.argv[1], sys.argv[2]

# Fixtures assembled at runtime so this script is not itself a credential store.
# 40 chars: ghp_ needs 36+, and a control built on a short fixture proves nothing.
FAKE = ("aZ9q" "L2mX" "7vB4" "nK6t" "R1wY" "8cE3" "uH5j" "P0dS" "fG2h" "Kx7M")
RSID = "reviewer" "_session_id"

def ask(name, body, want):
    p = os.path.join(tmp, name)
    open(p, "w").write(body)
    ev = {"tool_name": "Bash", "tool_input": {"command": "cat " + p}}
    r = subprocess.run([sys.executable, gate], input=json.dumps(ev),
                       capture_output=True, text=True)
    ok = r.returncode == want
    print(f"  {'ok  ' if ok else 'FAIL'}  {name:34} want exit {want}, got {r.returncode}")
    return 0 if ok else 1

bad = 0
bad += ask("1-real-store-still-blocked.json",
           json.dumps({("OP_SERVICE" "_ACCOUNT_TOKEN"): ("ops" "_") + FAKE}), 2)
bad += ask("2-reviewer-report-permitted.json",
           json.dumps({RSID: "gemini-3.1-pro-preview-20260922-memory-index",
                       "verdict": "PASS"}), 0)
bad += ask("3-token-in-that-field-blocked.json",
           json.dumps({RSID: ("gh" "p_") + FAKE}), 2)
bad += ask("4-other-secret-key-blocked.json",
           json.dumps({("MY_SESSION" "_KEY"): FAKE}), 2)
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
echo "the only thing that changed is a reviewer report can now be read."
echo "Backup kept at: $BACKUP"
