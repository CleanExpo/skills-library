#!/bin/zsh
# install.sh - install or update the unattended Mac job queue from this skill. Idempotent.
#
#   zsh skills/mac-queue/scripts/install.sh
#
# - ~/bin/queue-runner.sh and ~/bin/queue-refresh are replaced only when the bytes differ. The
#   prior file is kept as <name>.bak-<timestamp>; the new one is written beside it, syntax-checked,
#   then moved over in one rename, so a runner that is executing keeps reading its old inode.
# - The launchd plist is embedded below (one file to review). It is rewritten only when it
#   differs, and launchd is reloaded only when nothing is running: unloading a job makes launchd
#   kill its process group, which would kill a job mid-run. A deferred reload is printed.
# - QUEUE_INSTALL_NO_LAUNCHCTL=1 skips launchctl entirely (tests).
# - launchd has one domain per user whatever HOME says, so a HOME that is not this account's own never
#   reaches the real launchctl: it must name a stand-in by full path in QUEUE_LAUNCHCTL, or it is refused.
set -eu
SRC="${0:A:h}"
BIN="$HOME/bin"
Q="$HOME/session-handoffs/queue"
AGENTS="$HOME/Library/LaunchAgents"
LABEL="com.unite.queue-runner"
PLIST="$AGENTS/$LABEL.plist"
STAMP="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BIN" "$Q/done" "$Q/log" "$Q/claims" "$Q/lanes" "$HOME/session-handoffs/work" "$AGENTS"

changed=()
put() {   # src dest checker
  local src="$1" dest="$2" check="$3"
  if [[ -f "$dest" ]] && cmp -s "$src" "$dest"; then print "unchanged: $dest"; return 0; fi
  cp "$src" "$dest.new"; chmod 755 "$dest.new"
  local ok=1
  case "$check" in
    zsh)    zsh -n "$dest.new" || ok=0 ;;
    python) python3 -c 'import ast,sys; ast.parse(open(sys.argv[1]).read())' "$dest.new" || ok=0 ;;
    *)      ok=0 ;;
  esac
  if (( ! ok )); then rm -f "$dest.new"; print "REFUSED: $dest.new failed its syntax check" >&2; return 1; fi
  local kept=""
  [[ -f "$dest" ]] && { cp -p "$dest" "$dest.bak-$STAMP"; kept=" (prior bytes kept as ${dest:t}.bak-$STAMP)"; }
  mv "$dest.new" "$dest"
  changed+=("$dest"); print "installed: $dest$kept"
}

put "$SRC/queue-runner.sh"   "$BIN/queue-runner.sh" zsh
put "$SRC/queue-refresh.py"  "$BIN/queue-refresh"   python

plist_body() {
cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/zsh</string>
    <string>$HOME/bin/queue-runner.sh</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>600</integer>
  <key>ProcessType</key><string>Standard</string>
  <key>StandardOutPath</key><string>$Q/log/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$Q/log/launchd.err.log</string>
</dict>
</plist>
EOF
}

TMP="$PLIST.new"
plist_body > "$TMP"
plutil -lint "$TMP" >/dev/null 2>&1 || { command -v plutil >/dev/null && { print "REFUSED: plist failed plutil -lint" >&2; rm -f "$TMP"; exit 1; }; }
plist_changed=0
if [[ -f "$PLIST" ]] && cmp -s "$TMP" "$PLIST"; then
  rm -f "$TMP"; print "unchanged: $PLIST"
else
  [[ -f "$PLIST" ]] && cp -p "$PLIST" "$PLIST.bak-$STAMP"
  mv "$TMP" "$PLIST"; plist_changed=1; print "installed: $PLIST"
  : > "$Q/.reload-pending"             # stays until launchd has loaded this plist (a reload can be deferred)
fi
[[ -e "$Q/.reload-pending" ]] && plist_changed=1

[[ -n "${QUEUE_INSTALL_NO_LAUNCHCTL:-}" ]] && { print "launchctl skipped (QUEUE_INSTALL_NO_LAUNCHCTL)"; exit 0; }

LAUNCHCTL=/bin/launchctl
account_home="$(eval "print -r -- ~$(/usr/bin/id -un)")"
if [[ "${HOME:A}" != "${account_home:A}" ]]; then
  LAUNCHCTL="${QUEUE_LAUNCHCTL:-}"
  if [[ "$LAUNCHCTL" != /* || ! -x "$LAUNCHCTL" || "$LAUNCHCTL" -ef /bin/launchctl ]]; then
    print "REFUSED: HOME is not this account's home, and QUEUE_LAUNCHCTL names no stand-in; launchd not touched" >&2
    exit 1
  fi
fi

bootstrap() {
  if ! "$LAUNCHCTL" bootstrap "gui/$(id -u)" "$PLIST"; then
    print "FAILED: launchctl bootstrap gui/$(id -u) $PLIST did not load $LABEL" >&2
    exit 1
  fi
  rm -f "$Q/.reload-pending"
  print "$1: $LABEL"
}
loaded=0
"$LAUNCHCTL" print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 && loaded=1
if (( loaded == 0 )); then
  bootstrap loaded
elif (( plist_changed )); then
  # Hold the runner's own supervisor lock while reloading, so no runner can start a job between
  # this check and the bootout. A runner that already holds it means a job may be running.
  zmodload zsh/system
  legacy="$(cat "$Q/.runner.lock/pid" 2>/dev/null || true)"
  if [[ "$legacy" == <-> ]] && kill -0 "$legacy" 2>/dev/null; then
    print "RELOAD DEFERRED: the previous runner is running a job (pid $legacy). Re-run this installer when the queue is idle."
  elif ! { : >> "$Q/.supervisor.flock"; zsystem flock -t 0 -f LOCK_FD "$Q/.supervisor.flock" 2>/dev/null; }; then
    print "RELOAD DEFERRED: the runner is running (it holds $Q/.supervisor.flock). Re-run this installer when the queue is idle."
  else
    "$LAUNCHCTL" bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    zsystem flock -u $LOCK_FD            # unloaded, so nothing can start; the new runner needs this lock
    bootstrap reloaded
  fi
else
  print "launchd: $LABEL already loaded with this plist; the next tick runs the new script"
fi
