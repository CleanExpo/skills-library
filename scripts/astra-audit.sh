#!/bin/bash
# Cross-vendor auditor: GPT-6 Astra via Codex CLI. Usage: astra-audit.sh "<what changed and why>" [files...]
# Writes .overnight/audits/<ts>.md and copies it to .overnight/audits/latest.md
#
# ASTRA_BASE: ref to diff against. Defaults to HEAD~1 (unchanged behaviour).
#   Set it for a multi-commit branch, or the audit sees only the last commit:
#   ASTRA_BASE=origin/main astra-audit.sh "..."
SUMMARY="${1:?summary required}"; shift || true
mkdir -p .overnight/audits
TS="$(date +%Y%m%d-%H%M%S)"; OUT=".overnight/audits/$TS.md"; DIFF="/tmp/astra-diff-$TS.txt"
BASE="${ASTRA_BASE:-HEAD~1}"
if [ "$#" -gt 0 ]; then git diff "$BASE" -- "$@" > "$DIFF" 2>/dev/null; else git diff "$BASE" > "$DIFF" 2>/dev/null; fi
head -c 80000 "$DIFF" > "$DIFF.cut"
PROMPT="You are an independent senior QA + UX auditor. Another model (Claude) made a change to this repo.
CHANGE SUMMARY: $SUMMARY
DIFF (may be truncated):
$(cat "$DIFF.cut")
Audit as a customer-journey reviewer. Check: does it actually fix the stated problem, any regression risk,
missed edge cases, accessibility/mobile impact, and whether the evidence claimed is sufficient.
Reply in this exact format:
VERDICT: PASS | FAIL | CONCERNS
WHY: <3 lines max>
MUST FIX: <bullets or 'none'>
BETTER APPROACH: <if the change looks like a repeated failed attempt, propose a different one, else 'n/a'>"
MODEL="${ASTRA_MODEL:-gpt-6-astra}"
if ! codex exec --sandbox read-only -m "$MODEL" "$PROMPT" > "$OUT" 2> .overnight/audits/last.err; then
  echo "[astra-audit] $MODEL unavailable, falling back to Codex default model" >> .overnight/audits/last.err
  codex exec --sandbox read-only "$PROMPT" > "$OUT" 2>> .overnight/audits/last.err \
    || { echo "VERDICT: UNVERIFIED
WHY: codex exec failed — see .overnight/audits/last.err" > "$OUT"; }
fi
cp "$OUT" .overnight/audits/latest.md
grep -m1 '^VERDICT' "$OUT" || echo "VERDICT: UNVERIFIED (no verdict line)"
echo "audit: $OUT"
