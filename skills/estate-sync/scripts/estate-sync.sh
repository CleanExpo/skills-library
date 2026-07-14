#!/bin/zsh
# estate-sync — propagate skills-library updates in BOTH directions automatically.
# Runs via LaunchAgent every 15 min. Trunk-based: syncs main only; if the repo is
# on a feature branch (a session mid-work), it fetches but never disturbs the tree.
# Fail-safe: any rebase conflict aborts cleanly, logs, and skips the push.
set -u
REPO="$HOME/.claude"
LOG="$REPO/logs/estate-sync.log"
ts() { date '+%d/%m/%Y %H:%M:%S' }
log() { echo "[$(ts)] $1" >> "$LOG" }

cd "$REPO" || { log "FAIL: repo missing"; exit 1 }
git fetch origin main --quiet 2>>"$LOG" || { log "FAIL: fetch"; exit 1 }

BRANCH=$(git branch --show-current)
if [ "$BRANCH" != "main" ]; then
  log "skip: on branch $BRANCH (session working) — fetched only"
  exit 0
fi

if ! git pull --rebase --autostash origin main --quiet 2>>"$LOG"; then
  git rebase --abort 2>/dev/null
  log "CONFLICT: pull --rebase failed — manual reconcile needed; push skipped"
  exit 1
fi

# Safe selective push: gitignore allowlists sync paths; never stage DELETIONS
# (a symlinked-away skill dir reads as deleted — propagating that would strip
# skills off other machines) and never stage symlinks themselves.
git add --ignore-removal . 2>>"$LOG"
git diff --cached --name-only | while read -r f; do
  [ -L "$REPO/$f" ] && git restore --staged "$f" && log "unstaged symlink: $f"
done
if ! git diff --cached --quiet; then
  git commit --quiet -m "chore(sync): $(hostname -s) auto-sync $(ts)" 2>>"$LOG"
  log "committed local changes"
fi
if [ -n "$(git log origin/main..main --oneline 2>/dev/null)" ]; then
  if git push origin main --quiet 2>>"$LOG"; then
    log "pushed to origin/main"
  else
    log "FAIL: push (will retry next cycle)"
    exit 1
  fi
fi
log "ok: in sync"
