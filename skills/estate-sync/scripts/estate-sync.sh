#!/bin/zsh
# estate-sync — propagate skills-library updates in BOTH directions automatically.
# Runs via LaunchAgent every 15 min. Trunk-based: syncs main only; if the repo is
# on a feature branch (a session mid-work), it fetches but never disturbs the tree.
# Fail-safe: any rebase conflict aborts cleanly, logs, and skips the push.
set -u
# Overridable for tests only — the LaunchAgent never sets it, so production is
# unchanged. Without this the script can only be exercised against the real repo,
# i.e. by pushing to origin/main to find out whether it works.
REPO="${ESTATE_SYNC_REPO:-$HOME/.claude}"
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

# A tracked deletion is unresolved estate drift, not an in-sync state. Fail closed
# before staging or pushing anything; restoration/removal requires deliberate review.
DELETED=$(git diff --name-only --diff-filter=D HEAD -- 2>>"$LOG")
if [ $? -ne 0 ]; then
  log "FAIL: tracked deletion health check"
  exit 1
fi
if [ -n "$DELETED" ]; then
  log "HEALTH: tracked deletion(s) present — manual reconcile needed; push skipped"
  while IFS= read -r f; do log "tracked deletion: $f"; done <<< "$DELETED"
  exit 1
fi

# Safe selective push: gitignore allowlists sync paths; never stage DELETIONS
# (a symlinked-away skill dir reads as deleted — propagating that would strip
# skills off other machines) and never stage symlinks themselves.
git add --ignore-removal . 2>>"$LOG"
git diff --cached --name-only | while read -r f; do
  [ -L "$REPO/$f" ] && git restore --staged "$f" && log "unstaged symlink: $f"
done
# Never auto-commit CI config. Files under .github/workflows/ EXECUTE on push, so
# a workflow caught half-written by this 15-minute timer would both run and land
# red on main — and would do it unattended, with no human having decided the
# change was ready. CI changes must be deliberate.
# Asymmetric on purpose: the pull --rebase above still brings .github DOWN, so
# other machines receive workflows automatically. Only the unattended PUSH of
# local work-in-progress is suppressed. Logged, never silent — otherwise a real
# .github edit would sit dirty forever with no explanation.
# (.github/ was gitignored until 2026-07-16; unignoring it to add CI is what made
# this reachable.)
if ! git diff --cached --quiet -- .github 2>/dev/null; then
  if ! git restore --staged .github 2>>"$LOG"; then
    log "FAIL: could not unstage .github; commit and push skipped"
    exit 1
  fi
  log "skipped .github (CI config must be committed deliberately, not auto-synced)"
fi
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
