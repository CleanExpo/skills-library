#!/bin/bash
# Runs pr_shepherd.py over every release-gated repo and keeps the latest report at
# ~/.local/state/pr-shepherd/latest.txt (history in report-<UTC>.txt). Driven every
# 30 minutes by ~/Library/LaunchAgents/com.unite.pr-shepherd.plist. Safe steps only:
# see pr_shepherd.py's docstring. Never merges, pushes or edits code.
#
# It fails loudly (UNI-3575). From 22 Nov 2026 a half-merged bot_receipt.py crashed every
# run for four days while launchd recorded exit 0, because this wrapper put the Python
# exit into the report and then exited 0 itself. Now:
#   * a canary imports the shepherd and bot_receipt before any repo is touched;
#   * any canary or repo failure makes this script exit 1, writes FAILED.json naming what
#     failed, and raises the MAC-SHEPHERD-FAILED board card (queued in the outbox when the
#     Mini is away); a clean run closes the card and removes FAILED.json once the close is held.
#   * the state folder is proven writable (create + remove a probe file) before anything
#     runs; if it is not, or a report or FAILED file cannot be written mid-run, the script
#     says so on stderr (launchd keeps it) and exits 1, running no repo it cannot report on.
# Test hooks (tests/test_pr_shepherd.py): SHEPHERD_SCRIPTS, SHEPHERD_REPOS, SHEPHERD_PYTHON.
export PATH="/Users/phillmcgurk/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
unset GIT_ASKPASS
STATE="$HOME/.local/state/pr-shepherd"
die() { echo "pr_shepherd_all.sh: $*" >&2; exit 1; }
PROBE="$STATE/.probe.$$"
if ! mkdir -p "$STATE" 2>/dev/null || ! : > "$PROBE" 2>/dev/null || ! rm -f "$PROBE" 2>/dev/null; then
  rm -f "$PROBE" 2>/dev/null
  die "state folder $STATE is not writable; no repo was run and no report can be kept"
fi
STAMP="$(date -u +%Y%m%dT%H%MZ)"
OUT="$STATE/report-$STAMP.txt"
SCRIPTS="${SHEPHERD_SCRIPTS:-$HOME/.claude/skills/pr-release-gate/scripts}"
PY="${SHEPHERD_PYTHON:-/usr/bin/python3}"
REPOS="${SHEPHERD_REPOS:-CleanExpo/Unite-Group:$HOME/Unite-Group CleanExpo/RestoreAssist:$HOME/RestoreAssist CleanExpo/CARSI:$HOME/CARSI CleanExpo/Pi-Dev-Ops:$HOME/Pi-Dev-Ops}"
FAILED_FILE="$STATE/FAILED.list"
: > "$FAILED_FILE" || die "cannot write $FAILED_FILE; no repo was run"

{
  echo "PR shepherd run $STAMP"
  if ! "$PY" -c "import sys; sys.path.insert(0, sys.argv[1]); import bot_receipt, pr_shepherd" "$SCRIPTS"; then
    echo "SHEPHERD_CANARY_FAILED: pr_shepherd or bot_receipt does not import from $SCRIPTS"
    echo "canary" >> "$FAILED_FILE"
  else
    for pair in $REPOS; do
      repo="${pair%%:*}"; local_path="${pair#*:}"
      echo
      echo "=== $repo"
      "$PY" "$SCRIPTS/pr_shepherd.py" --repo "$repo" --local "$local_path"
      rc=$?
      echo "(exit $rc)"
      [ "$rc" -ne 0 ] && echo "$repo" >> "$FAILED_FILE"
    done
  fi
  true  # the group's status is only "could the report be opened"; repo failures are in FAILED.list
} > "$OUT" 2>&1 || die "cannot write the report $OUT"
cp "$OUT" "$STATE/latest.txt" || die "cannot write $STATE/latest.txt"

if [ -s "$FAILED_FILE" ]; then
  "$PY" - "$STATE/FAILED.json" "$STAMP" "$OUT" "$FAILED_FILE" <<'EOF'
import json, os, sys
path, stamp, report, listing = sys.argv[1:5]
failures = [l.strip() for l in open(listing) if l.strip()]
tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump({"stamp": stamp, "report": report, "failures": failures}, f, indent=1)
os.replace(tmp, path)
EOF
  [ $? -eq 0 ] || echo "pr_shepherd_all.sh: cannot write $STATE/FAILED.json" >&2
  "$PY" "$SCRIPTS/board_outbox.py" card --id MAC-SHEPHERD-FAILED --status todo \
    --title "PR shepherd failing: no receipts are being dispatched" \
    --note "Run $STAMP failed on: $(tr '\n' ' ' < "$FAILED_FILE"). Report: $OUT. Owner: macbook-lead repairs the installed gate scripts (git -C ~/.claude status) and reruns pr_shepherd_all.sh." \
    >> "$OUT" 2>&1
  rm -f "$FAILED_FILE"
  exit 1
fi
rm -f "$FAILED_FILE"

# FAILED.json means "the alarm card is open". It goes only once the close card is held
# (on the board or in the outbox); a lost close is retried by the next clean run.
if [ -f "$STATE/FAILED.json" ]; then
  if "$PY" "$SCRIPTS/board_outbox.py" card --id MAC-SHEPHERD-FAILED --status done \
       --title "PR shepherd failing: no receipts are being dispatched" \
       --note "Run $STAMP completed cleanly." >> "$OUT" 2>&1; then
    rm -f "$STATE/FAILED.json"
  else
    echo "alarm close card not held; FAILED.json kept so the next run retries it" >> "$OUT"
  fi
fi
exit 0
