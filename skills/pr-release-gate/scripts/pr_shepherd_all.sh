#!/bin/bash
# Runs pr_shepherd.py over every release-gated repo and keeps the latest report at
# ~/.local/state/pr-shepherd/latest.txt (history in report-<UTC>.txt). Driven every
# 30 minutes by ~/Library/LaunchAgents/com.unite.pr-shepherd.plist. Safe steps only:
# see pr_shepherd.py's docstring. Never merges, pushes or edits code.
export PATH="/Users/phillmcgurk/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
unset GIT_ASKPASS
STATE="$HOME/.local/state/pr-shepherd"
mkdir -p "$STATE"
STAMP="$(date -u +%Y%m%dT%H%MZ)"
OUT="$STATE/report-$STAMP.txt"
SCRIPT="$HOME/.claude/skills/pr-release-gate/scripts/pr_shepherd.py"
{
  echo "PR shepherd run $STAMP"
  for pair in "CleanExpo/Unite-Group:$HOME/Unite-Group" \
              "CleanExpo/RestoreAssist:$HOME/RestoreAssist" \
              "CleanExpo/CARSI:$HOME/CARSI" \
              "CleanExpo/Pi-Dev-Ops:$HOME/Pi-Dev-Ops"; do
    repo="${pair%%:*}"; local_path="${pair#*:}"
    echo
    echo "=== $repo"
    /usr/bin/python3 "$SCRIPT" --repo "$repo" --local "$local_path"
    echo "(exit $?)"
  done
} > "$OUT" 2>&1
cp "$OUT" "$STATE/latest.txt"
