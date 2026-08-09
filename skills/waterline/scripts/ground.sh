#!/usr/bin/env bash
# Phase 1 grounding, as a control with an exit code rather than a rule to remember.
#
#   ground.sh <project-root>
#
# Exit 0 = grounded. Exit 2 = the waterline gate could not be read; the caller MUST stop.
# Prints one GROUND line, then the recall section on stdout.
set -uo pipefail

ROOT="${1:-$PWD}"
SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GATE_HEADING='The Waterline — autonomy gate'

PROJECT="$(basename "$ROOT" | tr '[:upper:]' '[:lower:]')"
PACK="$SKILL_DIR/references/$PROJECT.md"
[ -r "$PACK" ] || PACK=""

# Resolve CONSTITUTION.md through the symlink the repo uses.
CONST=""
for c in "$ROOT/CONSTITUTION.md" "$ROOT/docs/governance/CONSTITUTION.md"; do
  [ -r "$c" ] && { CONST="$c"; break; }
done

if [ -z "$CONST" ] || ! grep -q "$GATE_HEADING" "$CONST"; then
  echo "GROUND project=$PROJECT pack=${PACK:-none} gate=MISSING"
  echo "STOP: no '$GATE_HEADING' section in ${CONST:-<no CONSTITUTION.md found>}." >&2
  echo "A gate quoted from memory is not a gate. Locate where it moved, then re-run." >&2
  exit 2
fi

echo "GROUND project=$PROJECT pack=${PACK:-none} gate=$CONST"
echo "--- waterline gate (read live, never cached) ---"
awk -v h="$GATE_HEADING" 'index($0,h){f=1} f&&/^### /&&!index($0,h){exit} f' "$CONST"

BRAIN="$HOME/2nd Brain/2nd Brain/_system/brain.js"
if [ -n "${2:-}" ] && [ -r "$BRAIN" ]; then
  echo "--- recall ---"
  node "$BRAIN" find "$2" 2>/dev/null || echo "recall{ go_external: true, reason: miss }"
fi
