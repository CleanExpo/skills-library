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
POLL="${WATERLINE_POLL:-5}"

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

  # Elapsed comes from SECONDS rather than an accumulator, so POLL may be fractional.
  # It matters: the poll tick is a floor on every invocation, and at 5s the test suite
  # became slow enough that an independent reviewer could not finish a gate run inside
  # its own command timeout. A review that cannot run the suite is not a review.
  START=$SECONDS
  while kill -0 "$PID" 2>/dev/null; do
    [ "$((SECONDS - START))" -ge "$LIMIT" ] && { kill -9 "$PID" 2>/dev/null
      wait "$PID" 2>/dev/null
      echo "CLASS=TIMEOUT model=$MODEL waited=$((SECONDS - START))s"; exit 0; }
    sleep "$POLL"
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

  # Parseable is not valid, and neither is key-present. `{}` decodes; so does a payload
  # carrying all six keys with `verdict: "NOT-A-VERDICT"` and `blocking_findings: {}`.
  # Both mint the zero-findings clearance this gate exists to withhold, so the FULL
  # schema is enforced, once, in validate_report.py against the schema file itself.
  # The validator's detail quotes key names the challenger chose. It is written to a file
  # and NEVER interpolated into the line below: this script's contract with its caller is
  # one CLASS= line, and text that reaches it can forge one. A newline once appended a
  # second `CLASS=VERDICT`; stripping newlines then left `CLASS=VERDICT` sitting inside
  # the reason for a token grep to find. Every field on the line is now a value this
  # script chose.
  VALID=1
  if [ -s "$DIR/report.json" ]; then
    python3 "$SKILL_DIR/scripts/validate_report.py" "$DIR/report.json" \
      2> "$DIR/validate.log" && VALID=0
  fi

  [ "$VALID" -eq 0 ] && { echo "CLASS=VERDICT model=$MODEL"; exit 0; }
  echo "CLASS=NO_VERDICT model=$MODEL reason=invalid-report detail=$DIR/validate.log"
  exit 0
done

echo "CLASS=NO_VERDICT reason=no-model-served-by-plan"; exit 0
