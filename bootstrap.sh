#!/bin/sh
# Library bootstrap — run on any machine to install or sync the Library.
# Fresh machine:  curl/clone this repo, then: sh bootstrap.sh
# Existing:       sh ~/.claude/bootstrap.sh   (just pulls)
set -e

REPO="https://github.com/CleanExpo/skills-library.git"
DEST="$HOME/.claude"

if [ -d "$DEST/.git" ]; then
  git -C "$DEST" pull --ff-only
  echo "Library synced: $DEST"
elif [ -d "$DEST" ]; then
  # ~/.claude exists but isn't a repo (existing Claude Code install) — adopt in place
  git -C "$DEST" init -q
  git -C "$DEST" remote add origin "$REPO"
  git -C "$DEST" fetch origin
  BRANCH=$(git -C "$DEST" remote show origin | sed -n 's/.*HEAD branch: //p')
  git -C "$DEST" checkout -f -B "$BRANCH" "origin/$BRANCH"
  echo "Library adopted into existing $DEST"
else
  git clone "$REPO" "$DEST"
  echo "Library installed: $DEST"
fi

# Install machine-local hooks that ship with the Library (idempotent)
if [ -f "$DEST/skills/forge/install/install-evidence-gate.py" ]; then
  python3 "$DEST/skills/forge/install/install-evidence-gate.py" || \
    echo "note: evidence-gate hook install skipped (see message above)"
fi

# Standards-claim egress interlock — PreToolUse gate that fails closed on an
# unverified standards claim in a publish tool-call (2026-07-15 CARSI incident).
if [ -f "$DEST/skills/standards-guard/install/install-standards-egress-gate.py" ]; then
  python3 "$DEST/skills/standards-guard/install/install-standards-egress-gate.py" || \
    echo "note: standards-egress-gate install skipped (see message above)"
fi

# Phone approval gate — the human-consent boundary for L3 (irreversible / secret /
# prod / destructive) tool calls. Installs the FILES only; it does not register the
# PreToolUse hook. The gate fails closed, so activating it on a machine whose Telegram
# backend is unreachable would block every destructive call behind a prompt that can
# never be answered. Same wired-is-not-synced class as the loop below: hooks/ is
# gitignored, so without this the gate does not exist on a fresh machine at all.
# Found by independent review at 498adfb3 (P0-PHONE-HOOK-NOT-INSTALLED).
if [ -f "$DEST/hooks/phone/install/install-phone-gate.py" ]; then
  python3 "$DEST/hooks/phone/install/install-phone-gate.py" || \
    echo "note: phone-gate install skipped (see message above)"
fi

# Four-layer enforcement loop — the reviewer/veto/rewrite hooks (Pi-CEO Board
# 2026-05-15). Copy-if-absent + idempotent settings wiring, so a machine that
# already runs the loop (the Mini) is untouched while a fresh one gets it wired.
# Fixes the 2026-07-16 root cause: hooks/ + settings.json are gitignored and
# never sync, so enforcement must be INSTALLED here, not assumed present.
if [ -f "$DEST/skills/enforcement-loop/install/install-enforcement-loop.py" ]; then
  python3 "$DEST/skills/enforcement-loop/install/install-enforcement-loop.py" || \
    echo "note: enforcement-loop install skipped (see message above)"
fi

# gstack (garrytan/gstack) at one pinned, reviewed commit, curated to an allowlist, for
# Claude Code and Codex. Its setup links are machine-absolute and gitignored, so this is
# what puts them on a fresh machine. Never touches settings.json (proven 2026-09-24).
if [ -f "$DEST/skills/adopt-gstack/install/install-gstack.sh" ]; then
  bash "$DEST/skills/adopt-gstack/install/install-gstack.sh" || \
    echo "note: gstack install skipped (see message above)"
fi

# Exact-SHA PR release gate — tests plus independent second-agent review must
# exist before any agent can push a branch or open/ready/merge a PR.
if [ -f "$DEST/skills/pr-release-gate/scripts/install_pr_release_gate.py" ]; then
  python3 "$DEST/skills/pr-release-gate/scripts/install_pr_release_gate.py" || \
    echo "note: pr-release-gate install skipped (see message above)"
fi

# Receipt auto-publisher (25/10/2026): posts earned nexus/release-receipt statuses once a PR's
# other checks are green, so a PR never sits BLOCKED because nobody re-ran `publish`.
# macOS launchd only; the installer skips elsewhere and refuses to touch a plist it did not write.
if [ -f "$DEST/skills/pr-release-gate/install/install-receipt-autopublish.py" ]; then
  python3 "$DEST/skills/pr-release-gate/install/install-receipt-autopublish.py" || \
    echo "note: receipt-autopublish install skipped (see message above)"
fi

# Keep-working installer: installs the lockout_handoff hook only. The keep-working Stop hook
# was removed by founder directive 12/11/2026 (board cards never prevent a session from
# ending); the installer removes any old registration and sets keep-working.on aside.
if [ -f "$DEST/skills/keep-working/install/install_keep_working.py" ]; then
  python3 "$DEST/skills/keep-working/install/install_keep_working.py" || \
    echo "note: keep-working hook install skipped (see message above)"
fi

# Orchestrator v1 (30/10/2026): read-only morning page on the Mac Mini. The installer acts only on
# a host named Phills-Mac-mini* and refuses while ~/.local/state/orchestrator/ORCHESTRATOR-DISABLED
# exists, so an uninstall stays uninstalled.
if [ -f "$DEST/skills/orchestrator/install/install_orchestrator.py" ]; then
  python3 "$DEST/skills/orchestrator/install/install_orchestrator.py" || \
    echo "note: orchestrator install skipped (see message above)"
fi

# Supabase MCP write gate — the estate's review sequence hangs off Bash and git, so
# an MCP tool call reaches production without touching any of it. On 2026-07-28 an
# agent created a table in RestoreAssist prod through apply_migration with no branch,
# no PR, no review and no code artifact anywhere. Read tools stay open; writes are
# denied by default-deny allowlist.
if [ -f "$DEST/skills/supabase-write-gate/scripts/install_supabase_write_gate.py" ]; then
  python3 "$DEST/skills/supabase-write-gate/scripts/install_supabase_write_gate.py" || \
    echo "note: supabase-write-gate install skipped (see message above)"
fi

# Post-edit Prettier hook guard — `npx prettier --write "$CLAUDE_FILE_PATH"` in a
# repo's .codex/hooks.json formats the WHOLE TREE when that variable is unset,
# empty or a directory, and `2>/dev/null || true` hides it. On 2026-07-29 the
# RA-7090 branch was found with ~1,345 tracked files silently reformatted, and two
# independent reviews had run against a tree it may have rewritten underneath them.
# `.codex/` is gitignored everywhere, so this cannot travel in a commit — same
# wired-is-not-synced class as the hooks above. Idempotent: already-guarded files
# are left byte-identical.
if [ -f "$DEST/skills/estate-sync/scripts/repair_prettier_hooks.py" ]; then
  python3 "$DEST/skills/estate-sync/scripts/repair_prettier_hooks.py" || \
    echo "note: prettier-hook-guard skipped (see message above)"
fi

# Model-switch hooks (Claude Code >= 2.1.251). PreModelSwitch confirms a deliberate
# move off the Opus family; PostModelSwitch records EVERY change, including the
# source="auto" fallback and source="resume" cases that PreModelSwitch never sees
# and nothing can block. settings.json is gitignored, so these must be installed
# here or they exist on one machine only.
if [ -f "$DEST/scripts/install-model-switch-hooks.py" ]; then
  python3 "$DEST/scripts/install-model-switch-hooks.py" || \
    echo "note: model-switch hook install skipped (see message above)"
fi

# Repo-visibility guard. ~/.claude auto-pushes to CleanExpo/skills-library every 15 minutes.
# That repo is private as of 2026-08-29, and things were re-enabled on that basis. This fails
# loudly if it ever becomes public again. Fail-closed: unknown is never a pass, and it carries
# a positive control so a blocked network cannot masquerade as "private, all good".
if [ -f "$DEST/scripts/install-repo-visibility-guard.py" ]; then
  python3 "$DEST/scripts/install-repo-visibility-guard.py" || \
    echo "note: repo-visibility guard install skipped (see message above)"
fi

# Parse guard — reports a file left unparseable by a scripted edit, immediately.
# 2026-09-16: one script applied 66 mechanical lint fixes and left 14 files
# syntactically invalid; nothing said so until a ruff run minutes later, and it
# cost a full repair pass. hooks/parse-guard/ IS tracked in this repo (unlike the
# gitignored settings.json), so only the REGISTRATION needs installing here —
# without it the guard is present on a fresh machine and never runs.
if [ -f "$DEST/hooks/parse-guard/install/install-parse-guard.py" ]; then
  python3 "$DEST/hooks/parse-guard/install/install-parse-guard.py" || \
    echo "note: parse-guard install skipped (see message above)"
fi

# SYSTEM_STATE.md at session start (20/11/2026): writes a live snapshot of open and merged PRs,
# the board and WIP limit, the blocked queue and local work folders, so a session never acts on
# remembered state (an agent reported a PR unmerged an hour after it merged). settings.json is
# gitignored, so the SessionStart registration must be installed here. Idempotent, backs up first.
if [ -f "$DEST/skills/system-state/install/install_system_state.py" ]; then
  python3 "$DEST/skills/system-state/install/install_system_state.py" || \
    echo "note: system-state hook install skipped (see message above)"
fi

# Shared-knowledge scripts in ~/.local/bin (20/11/2026): the SessionStart/Stop hooks and the Mini's
# launchd job call ~/.local/bin/sot_hook.py and sot_compact.py. Those were hand-copied and drifted (the
# MacBook copy had no `board` mode). Copies only on a content change, backs up, verifies by sha256.
# Drift check for estate checks: install_shared_knowledge.py --check (exit 1 on drift).
if [ -f "$DEST/skills/shared-knowledge/install/install_shared_knowledge.py" ]; then
  python3 "$DEST/skills/shared-knowledge/install/install_shared_knowledge.py" || \
    echo "note: shared-knowledge script install skipped (see message above)"
fi

# Remove autogit hooks (RA-7038 hazard). Installers here only ever ADD hooks, so the
# Mac Mini kept autogit on three events long after the MacBook dropped it, and it
# was autogit, not the mesh runner, that committed RA-7794 (RA-7802, 28/09/2026).
if [ -f "$DEST/skills/estate-sync/scripts/strip_autogit_hooks.py" ]; then
  python3 "$DEST/skills/estate-sync/scripts/strip_autogit_hooks.py" "$DEST/settings.json" || \
    echo "note: autogit hook removal skipped (see message above)"
fi

# Report dangling skill symlinks (machine-local deps not present here)
for link in "$DEST"/skills/*; do
  if [ -L "$link" ] && [ ! -e "$link" ]; then
    echo "note: $(basename "$link") unavailable on this machine (dangling symlink)"
  fi
done
