#!/usr/bin/env bash
# The ONLY place the codex challenge command line lives. Do not restate it elsewhere.
#
#   challenge.sh <round-dir> [design|code] [repo-path]
#
# Reads   <round-dir>/brief.md
# Writes  <round-dir>/report.json   (written by the codex CLI process, NOT the sandboxed
#                                    model — which is why --sandbox read-only works)
#         <round-dir>/run.log
# Prints  CLASS=<VERDICT|NO_VERDICT|QUOTA|CLASSIFIER_KILL|TIMEOUT> and exits 0 always;
#         the caller classifies, this script never decides a verdict.
set -uo pipefail

DIR="${1:?round-dir required}"
MODE="${2:-design}"
REPO="${3:-}"
SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CODEX="${CODEX_BIN:-$HOME/.local/bin/codex}"
LIMIT="${WATERLINE_TIMEOUT:-900}"

[ -r "$DIR/brief.md" ] || { echo "CLASS=NO_VERDICT reason=no-brief"; exit 0; }

# Design briefs run in a scratch dir with the user config dropped, so the challenger does
# not inherit ~/.codex/AGENTS.md ("Claude Code receives the same shared context on this
# workstation") or the same second-brain MCP corpus the author already read. Code-shaped
# briefs need the repo, and therefore DO inherit its AGENTS.md — the caller records that.
if [ "$MODE" = "code" ]; then
  CWD="${REPO:?repo-path required for code mode}"; ISOLATE=()
else
  CWD="$DIR"; ISOLATE=(--ignore-user-config)
fi

# Probe by executing, never by trusting a documented list. gpt-5.3-codex and
# gpt-5.6-terra-pro hard-fail 400 on a ChatGPT-plan account.
for MODEL in gpt-5.6-terra gpt-5.6-luna gpt-5.6-sol; do
  : > "$DIR/run.log"; rm -f "$DIR/report.json"

  "$CODEX" exec \
    --sandbox read-only \
    --skip-git-repo-check \
    "${ISOLATE[@]}" \
    -C "$CWD" \
    -m "$MODEL" \
    -c model_reasoning_effort=high \
    --output-schema "$SKILL_DIR/references/challenge-schema.json" \
    --output-last-message "$DIR/report.json" \
    - < "$DIR/brief.md" > "$DIR/run.log" 2>&1 &
  PID=$!

  WAITED=0
  while kill -0 "$PID" 2>/dev/null; do
    [ "$WAITED" -ge "$LIMIT" ] && { kill -9 "$PID" 2>/dev/null; wait "$PID" 2>/dev/null
      echo "CLASS=TIMEOUT model=$MODEL waited=${WAITED}s"; exit 0; }
    sleep 5; WAITED=$((WAITED + 5))
  done
  wait "$PID"; RC=$?

  # A 400 on this model means the plan does not serve it — fall through to the next.
  if grep -qiE '400|unsupported model|model_not_found' "$DIR/run.log" \
     && ! [ -s "$DIR/report.json" ]; then continue; fi

  if grep -qiE '429|rate limit|quota|usage limit' "$DIR/run.log"; then
    echo "CLASS=QUOTA model=$MODEL"; exit 0; fi

  # Classify the FAILURE first. A run that crashed cannot clear anything, however
  # well-formed the JSON it left behind — rule 3, silence/timeout/crash is not a pass.
  # This check used to sit below the verdict branch, so a 400 that still wrote a file
  # was cleared as VERDICT.
  # The partial log has twice held a real defect — the caller MUST read it before retrying.
  [ "$RC" -ne 0 ] && { echo "CLASS=CLASSIFIER_KILL model=$MODEL rc=$RC log=$DIR/run.log"; exit 0; }

  # Parseable is not valid. `{}` is legal JSON, and anchor.py reads its absent
  # blocking_findings as zero findings — i.e. a clean pass manufactured out of a failed
  # run. Require the schema's own required keys, read from the schema file rather than
  # restated here, so the check cannot drift away from the contract it enforces.
  VALID=1
  [ -s "$DIR/report.json" ] && python3 -c '
import json, sys
schema, report = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
sys.exit(1 if [k for k in schema["required"] if k not in report] else 0)
' "$SKILL_DIR/references/challenge-schema.json" "$DIR/report.json" 2>/dev/null && VALID=0

  [ "$VALID" -eq 0 ] && { echo "CLASS=VERDICT model=$MODEL"; exit 0; }
  echo "CLASS=NO_VERDICT model=$MODEL reason=empty-or-invalid-report"; exit 0
done

echo "CLASS=NO_VERDICT reason=no-model-served-by-plan"; exit 0
