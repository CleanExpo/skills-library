#!/bin/sh
# Library bootstrap — run on any machine to install or sync the Library.
# Fresh machine:  curl/clone this repo, then: sh bootstrap.sh
# Existing:       sh ~/.claude/bootstrap.sh   (just pulls)
set -e

REPO="https://github.com/CleanExpo/skills-library.git"
DEST="$HOME/.claude"

# One step, run or (with LIST=1) only named. The names in the last line come from the same list that
# runs, so they cannot drift from it. Exit 0 is installed or not for this machine, 3 is an installer
# that declined on purpose (the wrong platform, a person's own uninstall), and any other code, or a
# script that is not there, is a failure.
LIST=""; ALL=""; FAILED=""; DECLINED=""; COUNT=0; OK=0
step() {
  name=$(basename "$2")
  COUNT=$((COUNT + 1))
  ALL="$ALL $name"
  if [ -n "$LIST" ]; then return 0; fi
  if [ ! -f "$2" ]; then
    echo "bootstrap: $name FAILED: no file at $2"
    FAILED="$FAILED $name"
    return 0
  fi
  code=0
  "$@" || code=$?
  case $code in
    0) OK=$((OK + 1)) ;;
    3) echo "bootstrap: $name declined (exit 3, see its message above)"; DECLINED="$DECLINED $name" ;;
    *) echo "bootstrap: $name FAILED (exit $code, see its message above)"; FAILED="$FAILED $name" ;;
  esac
}

# The repository, brought up to date. `&&` chains, because `set -e` is off inside `if ! sync`.
# WHY is what the stop message says when this returns nonzero.
sync() {
  if [ -d "$DEST/.git" ]; then
    WHY="git pull failed, see its message above"
    if ! BRANCH=$(git -C "$DEST" symbolic-ref --short -q HEAD); then
      WHY="$DEST is not on a branch, so git has nothing to pull. Check out the branch it should follow"
    elif ! git -C "$DEST" rev-parse -q --verify "@{upstream}" >/dev/null 2>&1; then
      WHY="branch $BRANCH has no upstream, so git has nothing to pull. To give it one: git -C \"$DEST\" branch --set-upstream-to=origin/<branch to follow>"
    fi
    git -C "$DEST" pull --ff-only && echo "Library synced: $DEST"
  elif [ -d "$DEST" ]; then
    # ~/.claude exists but isn't a repo (existing Claude Code install) — adopt in place
    WHY="$DEST could not be adopted, see git's message above. Its new .git folder is incomplete: remove that folder before the next run"
    git -C "$DEST" init -q &&
    git -C "$DEST" remote add origin "$REPO" &&
    git -C "$DEST" fetch origin &&
    BRANCH=$(git -C "$DEST" remote show origin | sed -n 's/.*HEAD branch: //p') &&
    [ -n "$BRANCH" ] &&
    git -C "$DEST" checkout -f -B "$BRANCH" "origin/$BRANCH" &&
    echo "Library adopted into existing $DEST"
  else
    WHY="git clone failed, see its message above"
    git clone "$REPO" "$DEST" && echo "Library installed: $DEST"
  fi
}

steps() {
# Install machine-local hooks that ship with the Library (idempotent)
step python3 "$DEST/skills/forge/install/install-evidence-gate.py"

# Standards-claim egress interlock — PreToolUse gate that fails closed on an
# unverified standards claim in a publish tool-call (2026-07-15 CARSI incident).
step python3 "$DEST/skills/standards-guard/install/install-standards-egress-gate.py"

# Phone approval gate — the human-consent boundary for L3 (irreversible / secret /
# prod / destructive) tool calls. Installs the FILES only; it does not register the
# PreToolUse hook. The gate fails closed, so activating it on a machine whose Telegram
# backend is unreachable would block every destructive call behind a prompt that can
# never be answered. Same wired-is-not-synced class as the loop below: hooks/ is
# gitignored, so without this the gate does not exist on a fresh machine at all.
# Found by independent review at 498adfb3 (P0-PHONE-HOOK-NOT-INSTALLED).
step python3 "$DEST/hooks/phone/install/install-phone-gate.py"

# Four-layer enforcement loop — the reviewer/veto/rewrite hooks (Pi-CEO Board
# 2026-05-15). Copy-if-absent + idempotent settings wiring, so a machine that
# already runs the loop (the Mini) is untouched while a fresh one gets it wired.
# Fixes the 2026-07-16 root cause: hooks/ + settings.json are gitignored and
# never sync, so enforcement must be INSTALLED here, not assumed present.
step python3 "$DEST/skills/enforcement-loop/install/install-enforcement-loop.py"

# unite-loop-breaker plugin: says whether the local unite-group marketplace holds the reviewed
# copy, and writes nothing. Never add --go-live here: that flag changes the live guard at once, in
# open sessions too, so a person decides when (UNI-3648). Windows and macOS. On another system, on a Mac
# without that marketplace, and when a change waits for that person, it exits 3: declined.
step python3 "$DEST/hooks/unite-loop-breaker/install/install-unite-loop-breaker.py"

# gstack (garrytan/gstack) at one pinned, reviewed commit, curated to an allowlist, for
# Claude Code and Codex. Its setup links are machine-absolute and gitignored, so this is
# what puts them on a fresh machine. Never touches settings.json (proven 2026-09-24).
step bash "$DEST/skills/adopt-gstack/install/install-gstack.sh"

# Release copy (UNI-3944): the gate's files cut from origin/main into ~/.claude-release/<sha>,
# checked and read-only, plus the launcher the pre-push hook and launchd jobs call. It runs
# before the two installers below, which refuse without it. A conflicted ~/.claude no longer
# changes the gate that runs; each bootstrap advances the copy to the fetched origin/main.
step python3 "$DEST/skills/pr-release-gate/scripts/release_copy.py" install --repo "$DEST"

# Exact-SHA PR release gate — tests plus independent second-agent review must
# exist before any agent can push a branch or open/ready/merge a PR.
step python3 "$DEST/skills/pr-release-gate/scripts/install_pr_release_gate.py"

# Receipt auto-publisher (25/10/2026): posts earned nexus/release-receipt statuses once a PR's
# other checks are green, so a PR never sits BLOCKED because nobody re-ran `publish`.
# macOS launchd only; the installer skips elsewhere and refuses to touch a plist it did not write.
step python3 "$DEST/skills/pr-release-gate/install/install-receipt-autopublish.py"
# Daily receipt sweep (UNI-4097): queues the PRs nobody owns a receipt for. Skips a Mac with no job queue.
step python3 "$DEST/skills/pr-release-gate/install/install-receipt-autopublish.py" --sweep

# Keep-working installer: installs the lockout_handoff hook only. The keep-working Stop hook
# was removed by founder directive 12/11/2026 (board cards never prevent a session from
# ending); the installer removes any old registration and sets keep-working.on aside.
step python3 "$DEST/skills/keep-working/install/install_keep_working.py"

# Orchestrator v1 (30/10/2026): read-only morning page on the Mac Mini. The installer acts only on
# a host named Phills-Mac-mini* and refuses while ~/.local/state/orchestrator/ORCHESTRATOR-DISABLED
# exists, so an uninstall stays uninstalled.
step python3 "$DEST/skills/orchestrator/install/install_orchestrator.py"

# Supabase MCP write gate — the estate's review sequence hangs off Bash and git, so
# an MCP tool call reaches production without touching any of it. On 2026-07-28 an
# agent created a table in RestoreAssist prod through apply_migration with no branch,
# no PR, no review and no code artifact anywhere. Read tools stay open; writes are
# denied by default-deny allowlist.
step python3 "$DEST/skills/supabase-write-gate/scripts/install_supabase_write_gate.py"

# Post-edit Prettier hook guard — `npx prettier --write "$CLAUDE_FILE_PATH"` in a
# repo's .codex/hooks.json formats the WHOLE TREE when that variable is unset,
# empty or a directory, and `2>/dev/null || true` hides it. On 2026-07-29 the
# RA-7090 branch was found with ~1,345 tracked files silently reformatted, and two
# independent reviews had run against a tree it may have rewritten underneath them.
# `.codex/` is gitignored everywhere, so this cannot travel in a commit — same
# wired-is-not-synced class as the hooks above. Idempotent: already-guarded files
# are left byte-identical.
step python3 "$DEST/skills/estate-sync/scripts/repair_prettier_hooks.py"

# Model-switch hooks (Claude Code >= 2.1.251). PreModelSwitch confirms a deliberate
# move off the Opus family; PostModelSwitch records EVERY change, including the
# source="auto" fallback and source="resume" cases that PreModelSwitch never sees
# and nothing can block. settings.json is gitignored, so these must be installed
# here or they exist on one machine only.
step python3 "$DEST/scripts/install-model-switch-hooks.py"

# Repo-visibility guard. ~/.claude auto-pushes to CleanExpo/skills-library every 15 minutes.
# That repo is private as of 2026-08-29, and things were re-enabled on that basis. This fails
# loudly if it ever becomes public again. Fail-closed: unknown is never a pass, and it carries
# a positive control so a blocked network cannot masquerade as "private, all good".
step python3 "$DEST/scripts/install-repo-visibility-guard.py"

# Codex standalone updater, report only (UNI-3934). `codex update` refuses on the standalone layout, so a new
# release (and its new models) stays hidden until someone updates by hand. --check writes nothing and exits 3
# (declined, never a failure) on a machine without that layout or without GitHub. To update: run the script
# without --check (it runs Codex's own install.sh at the release tag); to undo: --rollback VERSION.
step python3 "$DEST/scripts/update-codex-standalone.py" --check

# Parse guard — reports a file left unparseable by a scripted edit, immediately.
# 2026-09-16: one script applied 66 mechanical lint fixes and left 14 files
# syntactically invalid; nothing said so until a ruff run minutes later, and it
# cost a full repair pass. hooks/parse-guard/ IS tracked in this repo (unlike the
# gitignored settings.json), so only the REGISTRATION needs installing here —
# without it the guard is present on a fresh machine and never runs.
step python3 "$DEST/hooks/parse-guard/install/install-parse-guard.py"

# SYSTEM_STATE.md at session start (20/11/2026): writes a live snapshot of open and merged PRs,
# the board and WIP limit, the blocked queue and local work folders, so a session never acts on
# remembered state (an agent reported a PR unmerged an hour after it merged). settings.json is
# gitignored, so the SessionStart registration must be installed here. Idempotent, backs up first.
step python3 "$DEST/skills/system-state/install/install_system_state.py"

# Remove autogit hooks (RA-7038 hazard). Installers here only ever ADD hooks, so the
# Mac Mini kept autogit on three events long after the MacBook dropped it, and it
# was autogit, not the mesh runner, that committed RA-7794 (RA-7802, 28/09/2026).
step python3 "$DEST/skills/estate-sync/scripts/strip_autogit_hooks.py" "$DEST/settings.json"
}

if ! sync; then
  LIST=1
  steps
  echo "bootstrap: $WHY."
  echo "bootstrap: STOPPED before any installer ran. Not installed or refreshed:$ALL"
  exit 1
fi
steps

# Report dangling skill symlinks (machine-local deps not present here)
for link in "$DEST"/skills/*; do
  if [ -L "$link" ] && [ ! -e "$link" ]; then
    echo "note: $(basename "$link") unavailable on this machine (dangling symlink)"
  fi
done

# The last line is the result, and the exit code agrees with it. On the Windows PC two guard
# installers crashed, a note scrolled past, and this exited 0 (UNI-3639).
if [ -n "$FAILED" ]; then
  echo "bootstrap: FAILED:$FAILED ($OK of $COUNT steps ran${DECLINED:+; declined:$DECLINED}). What failed is not installed or not up to date."
  exit 1
elif [ -n "$DECLINED" ]; then
  echo "bootstrap: $OK of $COUNT steps ran; declined on purpose:$DECLINED"
else
  echo "bootstrap: all $COUNT steps ran"
fi
