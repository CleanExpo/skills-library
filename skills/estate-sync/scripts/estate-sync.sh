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
# A session actively editing the estate must not have its work swept into a
# "chore(sync)" commit. Two guards, both overridable for tests only.
QUIET_SECS="${ESTATE_SYNC_QUIET_SECS:-300}"      # skip if anything changed this recently
HOLD_MAX_SECS="${ESTATE_SYNC_HOLD_MAX_SECS:-3600}"  # a forgotten hold expires, never blocks forever
HOLD="$REPO/.estate-sync-hold"
ts() { date '+%d/%m/%Y %H:%M:%S' }
log() { echo "[$(ts)] $1" >> "$LOG" }
now() { date +%s }
age_of() { echo $(( $(now) - $(stat -f %m "$1" 2>/dev/null || stat -c %Y "$1" 2>/dev/null || now) )) }

# Output-path invariant (2026-08-03, mirrors agent_mesh_health.py): every message this
# script emits flows through log(); the only raw e-cho sites are the log() and age_of()
# helper bodies, and no direct alert channel (c-url / o-sascript / notifier) may exist
# here. An edit adding an output path must update these counts deliberately, or this
# fails closed with the violation named in the log. The hyphenated spellings above and
# the bracket patterns below keep this block out of its own count — the first version
# of this check counted its own comment and failure message (caught by its positive
# control on the clean script).
EXPECTED_RAW_OUTPUT_SITES=2
ACTUAL_RAW=$(grep -c "ech[o] " "$0")
ACTUAL_ALERT=$(grep -c "cur[l] \|osascrip[t]\|terminal-notifie[r]" "$0")
if [ "$ACTUAL_RAW" -ne "$EXPECTED_RAW_OUTPUT_SITES" ] || [ "$ACTUAL_ALERT" -ne 0 ]; then
  log "FAIL: output-path invariant — $ACTUAL_RAW raw output sites (allow $EXPECTED_RAW_OUTPUT_SITES), $ACTUAL_ALERT alert-channel sites (allow 0); review the edit against this header"
  exit 1
fi

# Machine-local pre-hook (Mini reclaim, etc). Absent on other hosts — skip.
HOOK="$HOME/.local/bin/estate-sync-pre-hook.sh"
[ -f "$HOOK" ] && /bin/zsh "$HOOK" || true

cd "$REPO" || { log "FAIL: repo missing"; exit 1 }
git fetch origin main --quiet 2>>"$LOG" || { log "FAIL: fetch"; exit 1 }

BRANCH=$(git branch --show-current)
if [ "$BRANCH" != "main" ]; then
  log "skip: on branch $BRANCH (session working) — fetched only"
  exit 0
fi

# Freshness is sampled BEFORE the pull, and this ordering is the whole point.
# `git pull --rebase --autostash` stashes dirty tracked files, rebases, then pops — and the
# pop REWRITES those files, setting their mtime to now. Sampling afterwards therefore always
# measured the pop, never the human edit: the guard read "changed 0s ago" every cycle and
# skipped staging forever. Measured 2026-08-18 — cycles at 09:26, 09:41 and 09:53 all skipped
# the same file at 0-1s old, while 21 commits sat unpushed for eight days behind it, including
# the fixes to the release gate that was blocking the manual push.
PRE_SEEN=0
PRE_NEWEST=0
PRE_RECENT=""
PRE_CHANGED=$(git status --porcelain 2>>"$LOG" | sed 's/^...//')
if [ -n "$PRE_CHANGED" ]; then
  while IFS= read -r f; do
    [ -z "$f" ] && continue
    [ -e "$REPO/$f" ] || continue
    A=$(age_of "$REPO/$f")
    if [ "$PRE_SEEN" -eq 0 ] || [ "$A" -lt "$PRE_NEWEST" ]; then
      PRE_NEWEST=$A; PRE_RECENT="$f"; PRE_SEEN=1
    fi
  done <<< "$PRE_CHANGED"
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

# An explicit hold beats any heuristic: a session that knows it is mid-task takes
# it and the timer stays off its work. Capped by age so a crashed session cannot
# wedge the estate out of sync indefinitely — an expired hold is ignored and said so.
if [ -e "$HOLD" ]; then
  HOLD_AGE=$(age_of "$HOLD")
  if [ "$HOLD_AGE" -lt "$HOLD_MAX_SECS" ]; then
    log "skip: hold held for ${HOLD_AGE}s (<${HOLD_MAX_SECS}s) — session working; nothing staged"
    exit 0
  fi
  log "hold is stale (${HOLD_AGE}s >= ${HOLD_MAX_SECS}s) — ignoring it and syncing"
fi

# Quiescence. `git add .` below sweeps whatever is on disk at this instant, so a
# file written seconds ago by a running session becomes a chore(sync) commit —
# the change lands under a message that explains nothing and the author's own
# commit finds nothing left to record. Observed twice on 2026-07-29 (14:35:43,
# 14:50:56), each time taking work an agent was midway through committing.
# This is the same argument the .github suppression below already makes; the only
# thing special about .github was that its half-written state also executes.
# Skipping the whole cycle rather than the recent files is deliberate: staging a
# subset would commit a partial change set, which is worse than waiting 15 minutes.
# SEEN is the sentinel, not NEWEST. A file written in the same second this runs has an
# age of exactly 0, and using 0 to mean "nothing measured" silently disables the guard
# for the freshest possible edit — precisely the case it exists to catch. t13 caught this.
# Uses the PRE-pull sample above, never a fresh stat: after --autostash pops, every dirty
# tracked file reads as 0s old regardless of when a human last touched it.
SEEN=$PRE_SEEN
NEWEST=$PRE_NEWEST
RECENT="$PRE_RECENT"
if [ "$SEEN" -eq 1 ] && [ "$NEWEST" -lt "$QUIET_SECS" ]; then
  log "skip: ${RECENT} changed ${NEWEST}s ago (<${QUIET_SECS}s) — session may be mid-edit; nothing staged"
  exit 0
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
# Never auto-commit ENFORCEMENT code, for the same reason as .github above and more
# so. A workflow that lands wrong is red and visible; a gate that lands wrong is
# GREEN and silently changes what every agent on every machine is allowed to do.
# These files decide whether a push is permitted, whether a spec may become code,
# and whether a production write is refused — a half-written one propagating on a
# 15-minute timer is the failure this whole repo exists to prevent.
# Concrete: on 2026-07-29 a concurrent agent modified pr_release_gate.py and it was
# staged for unattended push to all three machines with no review.
# Asymmetric on purpose, exactly like .github: pull --rebase still brings gate
# changes DOWN, so a reviewed change still reaches every machine automatically.
# Only the unattended PUSH of local work-in-progress is suppressed. Logged, never
# silent, so a real gate edit does not sit dirty forever unexplained — commit it by
# hand, which is the point.
ENFORCEMENT_PATHS=(
  "bootstrap.sh"
  "skills/pr-release-gate/scripts"
  "skills/engineering-requirements/scripts"
  "skills/supabase-write-gate/scripts"
  "skills/enforcement-loop/install"
  # Same class as enforcement-loop/install directly above: this directory installs
  # 04_evidence_gate.py and its hook_failure dependency into ~/.claude/hooks/ and
  # registers the gate in settings.json. A half-written copy propagating on the
  # 15-minute timer changes what every agent on every machine may claim as verified,
  # and does it green. The omission was found on 2026-08-29 while fixing three
  # silent fail-open paths in that gate.
  "skills/forge/install"
)
for p in "${ENFORCEMENT_PATHS[@]}"; do
  if ! git diff --cached --quiet -- "$p" 2>/dev/null; then
    if ! git restore --staged "$p" 2>>"$LOG"; then
      log "FAIL: could not unstage $p; commit and push skipped"
      exit 1
    fi
    log "skipped $p (enforcement code must be committed deliberately, not auto-synced)"
  fi
done
if ! git diff --cached --quiet; then
  git commit --quiet -m "chore(sync): $(hostname -s) auto-sync $(ts)" 2>>"$LOG"
  log "committed local changes"
fi

# skills-library is exempted from the pr-release-gate receipt requirement itself
# (pr_release_gate.py, commit b3e01d9, 19/07/2026: "automation-synced sync repo").
# That exemption is about not requiring the heavyweight PR+independent-review
# machinery for THIS repo's routine housekeeping — it is not a licence for this
# timer to ship a deliberate commit an interactive session left on main mid-decision.
# Only this script's OWN auto-sync commits (pure machine-state drift, decided by
# nobody, reviewed by nothing) are safe to push unattended. Any other commit ahead
# of origin/main was authored by a session that made a choice — branch it, PR it,
# push it themselves — and this cron is not that choice.
# Concrete: on 06/08/2026 an interactive session's own `git commit` landed on local
# main and this script pushed it to origin within one 15-minute cycle, with no
# review of any kind, before the session had decided how to release it.
AHEAD=$(git log origin/main..main --format='%H%x09%s' 2>>"$LOG")
if [ $? -ne 0 ]; then
  log "FAIL: could not enumerate commits ahead of origin/main"
  exit 1
fi
if [ -n "$AHEAD" ]; then
  HELD=0
  while IFS=$'\t' read -r sha subject; do
    [ -z "$sha" ] && continue
    case "$subject" in
      "chore(sync): "*" auto-sync "*) ;;
      *)
        log "  held: ${sha:0:12} $subject"
        HELD=1
        ;;
    esac
  done <<< "$AHEAD"
  if [ "$HELD" -eq 1 ]; then
    log "skip: non-sync commit(s) ahead of origin/main — a session must push these deliberately; auto-push skipped"
    exit 0
  fi
  if git push origin main --quiet 2>>"$LOG"; then
    log "pushed to origin/main"
  else
    log "FAIL: push (will retry next cycle)"
    exit 1
  fi
fi
log "ok: in sync"
