#!/bin/bash
# Cloudroom Loop entry point (every 15 min). Runs one quiet conveyor tick. The tick prints ONLY
# when a judgement call is needed; that text is sent to the coordinator thread and echoed so the
# Loops Review tab shows it. Nothing printed = a silent skipped tick.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
[ -n "${ROOM_CLI:-}" ] && export PATH="$(dirname "$ROOM_CLI"):$PATH"
unset GIT_ASKPASS
K="$HOME/.claude/skills/carsi-conveyor"
COORD="${CONVEYOR_COORDINATOR:-thr_vtvrumngq3}"
OUT="$(/usr/bin/python3 "$K/scripts/conveyor.py" tick --quiet 2>&1)"
RC=$?
[ -z "$OUT" ] && [ $RC -eq 0 ] && exit 0
[ $RC -ne 0 ] && OUT="CARSI conveyor tick exited $RC:
$OUT"
/usr/bin/python3 - "$COORD" "$OUT" <<'PY'
import subprocess, sys
thread, msg = sys.argv[1], sys.argv[2]
r = subprocess.run(["room-cli", "thread", "tell", thread, msg], capture_output=True, text=True)
if r.returncode != 0:
    r = subprocess.run(["room-cli", "thread", "queue", "create", thread, msg], capture_output=True, text=True)
print(f"[told {thread}: exit {r.returncode}]")
PY
echo "$OUT"
exit 0
