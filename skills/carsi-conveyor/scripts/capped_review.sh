#!/bin/bash
# Paid OpenRouter review under the founder's $20 cap (approved 19/10/2026).
# Moved from /tmp/carsi-discover/openrouter-capped-review.sh (original left in place).
# usage: capped_review.sh <brief> <base> <head> <repo> <out.json> [--paths p ...]
# exit: independent_review.py's own code, 4 = refused at the cap, 5 = usage probe failed (no spend).
set -u
K="$(cd "$(dirname "$0")/.." && pwd)"
STATE="${CONVEYOR_STATE:-$HOME/.local/state/carsi-conveyor}"
CAP=20
BASE_FILE="$STATE/or-baseline-usd.txt"
PROBE="${CONVEYOR_SPEND_PROBE:-$K/scripts/or_usage.py}"
[ -f "$BASE_FILE" ] || { echo "[cap] no baseline at $BASE_FILE; refusing to spend"; exit 5; }
NOW=$(python3 -I "$PROBE") || { echo "[cap] usage probe failed; refusing to spend"; exit 5; }
SPENT=$(python3 -c "print(round($NOW - $(cat "$BASE_FILE"), 4))") || exit 5
echo "[cap] spent since baseline: \$$SPENT of \$$CAP"
python3 -c "import sys; sys.exit(0 if $SPENT < $CAP - 1.5 else 1)" || { echo "[cap] REFUSED: would risk exceeding \$$CAP"; exit 4; }
BRIEF=$1 BASE=$2 HEAD=$3 REPO=$4 OUT=$5; shift 5
cd "$REPO" || exit 6
PR_GATE_DIFF_BUDGET_CHARS=900000 PR_GATE_OPENROUTER_PAID_APPROVAL=founder-20261019-cap20 PR_GATE_OPENROUTER_MODEL=openai/gpt-5.6-terra \
  python3 "${CONVEYOR_REVIEWER:-$HOME/.claude/skills/pr-release-gate/scripts/independent_review.py}" \
  --brief "$BRIEF" --base "$BASE" --head "$HEAD" --repo "$REPO" --out "$OUT" --lane openrouter "$@"
RC=$?
AFTER=$(python3 -I "$PROBE") && echo "[cap] this run: \$$(python3 -c "print(round($AFTER - $NOW, 4))"); total since baseline: \$$(python3 -c "print(round($AFTER - $(cat "$BASE_FILE"), 4))")"
exit $RC
