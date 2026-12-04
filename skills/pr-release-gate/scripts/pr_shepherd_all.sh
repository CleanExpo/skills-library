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
#   * every write to the state folder goes through state_write.py (temp file, fsync,
#     os.replace) and its exit status is checked (the kind that failed review three times:
#     a state write that can fail was not checked). The folder is proven writable first;
#     any write that fails mid-run says so on stderr (launchd keeps it) and the script
#     exits 1. tests/test_state_write.py fails if a raw redirection into state comes back.
#   * the report is built in memory (REPORT): each command's output is captured with $(...)
#     and its exit status kept, so no write can fail while the report is assembled. The only
#     file writes are state_write.py calls, each checked. (Review of 3596c5b7: an unchecked
#     append to a scratch report file let a run publish a truncated report and exit 0.) The
#     exit status is computed explicitly (RC), never left to a last command.
# To stop it (UNI-3748): create ~/.local/state/pr-shepherd/PAUSE; remove the file to resume.
# One cycle (UNI-3748): the repository list, each repository surveyed, then `--finish` writes
# view.md and does the mechanical steps; every exit leaves a heartbeat on the board host.
# Test hooks (tests/test_pr_shepherd.py): SHEPHERD_SCRIPTS, SHEPHERD_REPOS, SHEPHERD_PYTHON.
export PATH="/Users/phillmcgurk/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
unset GIT_ASKPASS
STATE="${PR_OWNER_STATE:-$HOME/.local/state/pr-shepherd}"
SCRIPTS="${SHEPHERD_SCRIPTS:-$HOME/.claude/skills/pr-release-gate/scripts}"
PY="${SHEPHERD_PYTHON:-/usr/bin/python3}"
# Served whatever their publication policy says: walked before the list was derived.
ALSO_SERVED="CleanExpo/CARSI:$HOME/CARSI CleanExpo/Pi-Dev-Ops:$HOME/Pi-Dev-Ops"
CYCLE=""
PAUSED=""
heartbeat() {
  code=$?
  trap - EXIT
  set -- --exit "$code"
  [ -n "$PAUSED" ] && set -- "$@" --paused
  [ -n "$CYCLE" ] && [ -f "$STATE/cycle/$CYCLE/summary.json" ] && set -- "$@" --summary "$STATE/cycle/$CYCLE/summary.json"
  "$PY" "$SCRIPTS/board_outbox.py" beat "$@" > /dev/null || echo "pr_shepherd_all.sh: the heartbeat was not written" >&2
  exit "$code"
}
trap heartbeat EXIT
trap 'exit 143' HUP INT TERM
SW() { "$PY" "$SCRIPTS/state_write.py" "$@"; }
die() { echo "pr_shepherd_all.sh: $*" >&2; exit 1; }
RC=0
fail() { echo "pr_shepherd_all.sh: $*" >&2; RC=1; }

# Pause (UNI-3748), checked before anything else: a paused shepherd writes no card and no
# report, and starts no repo, so no bot lane either. -L: a dangling link still pauses.
PAUSE="$STATE/PAUSE"
if [ -e "$PAUSE" ] || [ -L "$PAUSE" ]; then
  since="an unknown time"
  [ -e "$PAUSE" ] && since="$(date -u -r "$PAUSE" +%Y-%m-%dT%H:%M:%SZ)"
  echo "pr_shepherd_all.sh: paused since $since; nothing was run or written. Remove $PAUSE to resume."
  PAUSED=1
  exit 0
fi

SW probe "$STATE" || die "state folder $STATE is not writable; no repo was run and no report can be kept"
STAMP="$(date -u +%Y%m%dT%H%MZ)"
OUT="$STATE/report-$STAMP.txt"
CYCLE="$(date -u +%Y%m%dT%H%M%S)-$$"
export PR_OWNER_CYCLE="$CYCLE"
export PR_OWNER_DEADLINE="${PR_OWNER_DEADLINE:-$(($(date +%s) + 1200))}"
FAILED_FILE="$STATE/FAILED.list"
SW replace "$FAILED_FILE" < /dev/null || die "cannot write $FAILED_FILE; no repo was run"

REPORT=""
say() { REPORT="${REPORT}$*"$'\n'; }
# say_out: add captured command output, if any, to the report.
say_out() { [ -n "$1" ] && say "$1"; return 0; }
FAILURES=""
note_failure() {
  FAILURES="${FAILURES}$1"$'\n'
  SW append "$FAILED_FILE" "$1" || fail "cannot record failed repo $1 in $FAILED_FILE"
}
publish_report() {
  printf '%s' "$REPORT" | SW replace "$OUT" || fail "cannot write the report $OUT"
  printf '%s' "$REPORT" | SW replace "$STATE/latest.txt" || fail "cannot write $STATE/latest.txt"
}

say "PR shepherd run $STAMP"
canary="$("$PY" -c "import sys; sys.path.insert(0, sys.argv[1]); import bot_receipt, pr_shepherd, board_outbox, shepherd_watch" "$SCRIPTS" 2>&1)"
crc=$?
say_out "$canary"
if [ "$crc" -ne 0 ]; then
  say "SHEPHERD_CANARY_FAILED: pr_shepherd, bot_receipt, board_outbox or shepherd_watch does not import from $SCRIPTS"
  note_failure "canary"
else
  # LIST: one "REPO<tab>name<tab>checkout" line per repo; any other line is for the report.
  LIST=""
  if [ -n "${SHEPHERD_REPOS:-}" ]; then
    given=""
    for pair in $SHEPHERD_REPOS; do
      LIST="${LIST}REPO"$'\t'"${pair%%:*}"$'\t'"${pair#*:}"$'\n'
      given="${given}${given:+, }\"${pair%%:*}\""
    done
    # a list handed to this run is whole: it says so, as --repo-list does for one it derives
    SW probe "$STATE/cycle/$CYCLE" \
      && printf '{"complete": true, "repos": [%s], "errors": {}, "uncovered": [], "dropped": []}\n' "$given" \
        | SW replace "$STATE/cycle/$CYCLE/repo-list.json" \
      || fail "cannot write the repository list record"
  else
    LIST="$("$PY" "$SCRIPTS/pr_shepherd.py" --repo-list --also "$ALSO_SERVED" 2>&1)"
    [ "$?" -eq 0 ] || note_failure "repository list"
  fi
  # split in memory: a here-document would need a scratch file and could drop the whole list
  oldifs="$IFS"; IFS=$'\n'; set -f
  lines=($LIST)
  set +f; IFS="$oldifs"
  for line in "${lines[@]}"; do
    case "$line" in
      REPO$'\t'*) ;;
      *) say "$line"; continue ;;
    esac
    pair="${line#*$'\t'}"; repo="${pair%%$'\t'*}"; local_path="${pair#*$'\t'}"
    say ""
    say "=== $repo"
    out="$("$PY" "$SCRIPTS/pr_shepherd.py" --repo "$repo" --local "$local_path" 2>&1)"
    rc=$?
    say_out "$out"
    say "(exit $rc)"
    if [ "$rc" -ne 0 ]; then
      note_failure "$repo"
    fi
  done
  if [ -f "$STATE/cycle/$CYCLE/started" ]; then
    out="$("$PY" "$SCRIPTS/pr_shepherd.py" --finish 2>&1)"
    rc=$?
    # the view's header, then what was done, goes at the top of the run report
    REPORT="PR shepherd run $STAMP"$'\n'"$out"$'\n'"(view: $STATE/view.md, exit $rc)"$'\n'"${REPORT#*$'\n'}"
    [ "$rc" -eq 0 ] || note_failure "view"
  fi
fi
out="$("$PY" "$SCRIPTS/shepherd_watch.py" --mac-check 2>&1)"
rc=$?
say_out "$out"
[ "$rc" -eq 0 ] || note_failure "watcher check"
# Nothing having failed is not enough: a cycle that left no summary, or did not read everything,
# is not a clean run, so the alarm card is not closed on it.
if [ -z "$FAILURES" ]; then
  out="$("$PY" "$SCRIPTS/board_outbox.py" cycle-clean --summary "$STATE/cycle/$CYCLE/summary.json" 2>&1)"
  rc=$?
  say_out "$out"
  [ "$rc" -eq 0 ] || note_failure "incomplete cycle"
fi
publish_report

if [ -n "$FAILURES" ]; then
  RC=1
  echo "pr_shepherd_all.sh: failed: $(printf '%s' "$FAILURES" | tr '\n' ' ')(report: $OUT)" >&2
  JSON="$("$PY" -c 'import json, sys
s, r, f = sys.argv[1:4]
print(json.dumps({"stamp": s, "report": r, "failures": [l for l in f.splitlines() if l.strip()]}, indent=1))' "$STAMP" "$OUT" "$FAILURES")" \
    && printf '%s\n' "$JSON" | SW replace "$STATE/FAILED.json" \
    || fail "cannot write $STATE/FAILED.json"
  card="$("$PY" "$SCRIPTS/board_outbox.py" card --id MAC-SHEPHERD-FAILED --status todo \
    --title "PR shepherd failing: no receipts are being dispatched" \
    --note "Run $STAMP failed on: $(printf '%s' "$FAILURES" | tr '\n' ' '). Report: $OUT. Owner: macbook-lead repairs the installed gate scripts (git -C ~/.claude status) and reruns pr_shepherd_all.sh." 2>&1)"
  cardrc=$?
  say_out "$card"
  [ "$cardrc" -eq 0 ] || say "alarm card not held; the board and the outbox both refused it"
  SW remove "$FAILED_FILE" || fail "cannot remove $FAILED_FILE"
  publish_report
  exit "$RC"
fi
SW remove "$FAILED_FILE" || fail "cannot remove $FAILED_FILE"

# FAILED.json means "the alarm card is open". It goes only once the close card is held
# (on the board or in the outbox); a lost close is retried by the next clean run.
if [ -f "$STATE/FAILED.json" ]; then
  card="$("$PY" "$SCRIPTS/board_outbox.py" card --id MAC-SHEPHERD-FAILED --status done \
       --title "PR shepherd failing: no receipts are being dispatched" \
       --note "Run $STAMP completed cleanly." 2>&1)"
  cardrc=$?
  say_out "$card"
  if [ "$cardrc" -eq 0 ]; then
    SW remove "$STATE/FAILED.json" || fail "cannot remove $STATE/FAILED.json"
  else
    say "alarm close card not held; FAILED.json kept so the next run retries it"
  fi
fi
publish_report
exit "$RC"
