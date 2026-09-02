#!/usr/bin/env bash
# PreModelSwitch hook — refuse a switch onto a haiku-tier model.
#
# Contract (verified against the claude 2.1.251 binary's own hook metadata):
#   stdin  : JSON with from_model, to_model, requested_model, source,
#            context_tokens, prompt_cache_warm, recache_tokens,
#            recache_tokens_if_cold
#   exit 0 : switch proceeds
#   exit 2 : block the switch, stderr is shown to the user
#   other  : stderr shown to the user, switch proceeds
#
# to_model is the RESOLVED canonical id (e.g. "claude-haiku-4-5"), never the
# alias the user typed — that is in requested_model.
#
# The settings.json matcher already scopes this to haiku, but we re-check
# to_model here so the guard still holds if the (currently undocumented)
# matcher semantics change in a future release.
#
# source=auto|resume is deliberately NOT blocked: auto is an automatic
# fallback, and refusing it when the current model is failing wedges the
# session. Whether "auto" even reaches PreModelSwitch is unconfirmed; this
# branch is correct either way.

set -uo pipefail

LOG="${HOME}/.claude/hooks/block-downgrade.log"
payload=$(cat)

read -r to_model source_val < <(
  printf '%s' "$payload" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    d = {}
print(d.get("to_model") or "unknown", d.get("source") or "unknown")
' 2>/dev/null
) || { to_model="unknown"; source_val="unknown"; }

# Strip a trailing CR. On Windows python's print emits \r\n and `read -r` removes only the
# \n, so the LAST field arrives as $'auto\r'. Found 29/08/2026 by a behaviour matrix, not
# by review: `[ "$source_val" = "auto" ]` was false for every automatic fallback, so the
# auto/resume branch below had never once fired on this machine and every fallback to haiku
# was hard-blocked with exit 2 — the session-wedging this file says it will not do.
to_model="${to_model%$'\r'}"
source_val="${source_val%$'\r'}"

log() { printf '%s\t%s\tto=%s\tsource=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$to_model" "$source_val" >>"$LOG"; }

# An unreadable payload is NOT the same fact as "the target is not haiku", and until now
# both landed in the `*)` branch below and exited 0. A missing python3, malformed JSON or
# a renamed field therefore switched the guard off silently while logging ALLOW-not-haiku,
# which reads in the log exactly like a legitimate allow. Per the contract at the top of
# this file, exit 1 shows stderr to the user and still lets the switch proceed — so the
# blindness becomes visible without wedging a session whose current model may be failing.
if [ "$to_model" = "unknown" ]; then
  log BLIND-unreadable-payload
  echo "block-downgrade: could not read to_model from the hook payload — the downgrade guard did NOT run. Switch allowed; this guard is blind until that is fixed." >&2
  exit 1
fi

case "$to_model" in
  *haiku*) ;;
  *) log ALLOW-not-haiku; exit 0 ;;
esac

# NOTE: a CLAUDE_ALLOW_DOWNGRADE=1 escape hatch used to sit here and it was
# removed. An environment variable that switches a guard off is not an
# override, it is a bypass: anything able to set the variable is able to
# disable the check, and nothing in the log distinguishes a deliberate
# override from an attack. Same defect class as the
# ESTATE_SYNC_VISIBILITY_GUARD bypass closed in d507ee4.

if [ "$source_val" = "auto" ] || [ "$source_val" = "resume" ]; then
  log WARN-allowed-automatic
  echo "block-downgrade: allowing automatic switch to ${to_model} (source=${source_val}); not blocking a fallback." >&2
  exit 1
fi

# Single line on purpose: the client joins multi-line hook stderr with a
# replacement character, so a second echo renders as garbage in the UI.
log BLOCK
echo "block-downgrade: refusing switch to ${to_model} — haiku is not an approved working model for this estate. There is no environment override; change the model deliberately with /model, or edit this hook." >&2
exit 2
