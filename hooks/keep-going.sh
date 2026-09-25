#!/bin/bash
# Backlog continuation is optional and scoped to a human-armed session.
# This is scheduling only; release and protected-action gates run separately.
INPUT=$(cat)
SESSION=$(printf '%s' "$INPUT" | jq -er '.session_id | select(type == "string" and length > 0)' 2>/dev/null) || exit 0
ACTIVE=$(printf '%s' "$INPUT" | jq -r '.stop_hook_active' 2>/dev/null)
[ "$ACTIVE" = "true" ] && exit 0
[ -n "${PICEO_CONTINUE_SESSION_ID:-}" ] || exit 0
[ "$SESSION" = "$PICEO_CONTINUE_SESSION_ID" ] || exit 0
case "${PICEO_CONTINUE_QUEUE:-}" in /*) ;; *) exit 0 ;; esac
if grep -qE '^[[:space:]]*-[[:space:]]*\[ \]' "$PICEO_CONTINUE_QUEUE" 2>/dev/null; then
  printf '%s\n' '{"decision":"block","reason":"The explicitly armed session queue has unfinished items. Continue only within its authorised scope; preserve all approval and release gates."}'
fi
exit 0
