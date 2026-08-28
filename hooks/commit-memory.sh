#!/usr/bin/env bash
# Auto-commit + push the Claude auto-memory repo on Stop.
# Silent and best-effort: never fails the session (always exits 0).
d="/c/Users/Disaster Recovery 4/.claude/projects/C--Users-Disaster-Recovery-4/memory"
cd "$d" 2>/dev/null || exit 0
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0
# Nothing changed -> nothing to do (avoids empty commits).
[ -z "$(git status --porcelain)" ] && exit 0
git add -A >/dev/null 2>&1
git commit -q -m "auto: memory sync $(date -u +%Y-%m-%dT%H:%M:%SZ)" >/dev/null 2>&1
git push -q origin HEAD:main >/dev/null 2>&1
exit 0
