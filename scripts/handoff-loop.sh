#!/usr/bin/env bash
#
# handoff-loop.sh — the definition-of-done gate runner for skills-library.
#
# WHY THIS FILE EXISTS. `skills/session-handoff/SKILL.md` and
# `skills/resume-from-handoff/SKILL.md` have both named `scripts/handoff-loop.sh` as their
# Phase 0 gate since they were written. It never existed. `git log --all -- scripts/handoff-loop.sh`
# was empty, `scripts/` was not in the tree, and `.gitignore`'s deny-all `*` never unignored it —
# so every /session-handoff and /resume-from-handoff in this repo silently took the skills' own
# "script absent -> run detected equivalents" fallback, with no signal that it had. It worked,
# but the gate the skills described was not there.
#
# That is the seventh instance of this repo's recurring bug, after FABLE_PLAYBOOK.md, hooks/,
# .github/, the absolute symlinks, and docs/session-handoffs/: infrastructure that cannot sync is
# infrastructure that silently does not exist. Hence the paired `!scripts/` + `!scripts/**` in
# .gitignore — without both, git will not descend into the ignored directory to find this file,
# and it reaches no other machine.
#
# WHAT IT GATES. The skills describe a generic pipeline (deps -> generated-files -> type -> lint
# -> tests -> build -> audits). This repo is a skills library: shell + Python, no compiler, no
# bundler, nothing to build. Rather than fake those gates, each one below either maps onto this
# repo's real equivalent or is SKIPPED with a stated reason. A SKIP is not a pass; the tallies at
# the bottom keep them separate, and a reader can see exactly what was not checked.
#
# NOT GATED: whether the enforcement reviewers JUDGE WELL. That needs a live model and is only
# observable on a real machine. Green here means the checks ran and are armed — never that the
# thing they check is good.
#
# Usage:
#   scripts/handoff-loop.sh            # run every gate (~11s)
#   scripts/handoff-loop.sh --quick    # accepted for interface compatibility; see below
#   scripts/handoff-loop.sh --full     # accepted for interface compatibility; see below
#
# On --quick / --full: the skills document these for repos with slow suites (install deps, trim
# a long build). This repo's full run is ~11 seconds measured, so there is nothing worth trimming
# and no dependency step worth gating behind a flag. Both flags run the same gates and say so out
# loud rather than silently doing nothing — a flag that quietly no-ops is a trap for the next
# reader. If this suite ever grows slow, split it here and delete this paragraph.
#
# Exit 0 = READY (no gate failed). Non-zero = BLOCKED (name the failing gate; do not claim green).
# Last line printed is the log path, per the skills' contract.

set -uo pipefail   # deliberately NOT -e: a failing gate must be recorded and tallied, not abort

MODE="full"
case "${1:-}" in
  --quick) MODE="quick" ;;
  --full)  MODE="full" ;;
  "")      ;;
  *) echo "usage: $(basename "$0") [--quick|--full]" >&2; exit 2 ;;
esac

REPO_ROOT=$(git rev-parse --show-toplevel 2>/dev/null) || {
  echo "FATAL: not inside a git repo — handoff-loop.sh gates a working tree" >&2; exit 2
}
cd "$REPO_ROOT" || exit 2

TS=$(date +%Y%m%d-%H%M%S)
LOG_DIR=".handoff-logs"
LOG="$LOG_DIR/handoff-${TS}.log"
mkdir -p "$LOG_DIR"

PASS=0; SKIP=0; FAIL=0
FAILED_GATES=""

# The gate block below is piped to `tee`, which runs it in a SUBSHELL — so PASS/SKIP/FAIL
# incremented inside it are lost to this shell on exit. The tally is therefore persisted to a
# temp file and read back for the exit code. Without this the script would exit 0 even with a
# red gate, which is the exact failure mode it exists to prevent.
TALLY=$(mktemp)
trap 'rm -f "$TALLY"' EXIT

# gate <name> <command...> — runs the command, tees its tail to the log, tallies the result.
gate() {
  local name="$1"; shift
  echo "--- gate: ${name} ---"
  local out rc
  out=$("$@" 2>&1); rc=$?
  echo "$out" | tail -3
  if [ $rc -eq 0 ]; then
    PASS=$((PASS + 1))
  else
    FAIL=$((FAIL + 1))
    FAILED_GATES="${FAILED_GATES}\n  - ${name}"
    echo "FAILED (exit ${rc})"
  fi
}

# skip <name> <reason> — a gate this repo genuinely has no toolchain for. Reason is mandatory:
# an unexplained skip is indistinguishable from a gate that was quietly dropped.
skip() {
  echo "--- gate: $1 ---"
  echo "SKIPPED — $2"
  SKIP=$((SKIP + 1))
}

{
  echo "handoff gate run ${TS}  repo=${REPO_ROOT}  mode=${MODE}"
  if [ "$MODE" = "quick" ]; then
    echo "NOTE: --quick runs the same gates as a full run. The suite is ~11s; there is nothing"
    echo "      to trim. Flag accepted for interface compatibility with the handoff skills."
  fi
  echo

  # Clean cache bloat the Python gates leave behind. Scoped to __pycache__ under skills/ — this
  # script must never delete anything a human might want.
  CACHES=$(find skills -name '__pycache__' -type d 2>/dev/null | wc -l | tr -d ' ')
  find skills -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null
  echo "--- clean: removed ${CACHES} __pycache__ dir(s) ---"
  echo

  # deps. pyyaml is this repo's only external Python dependency (the workflow-parse gate needs
  # it). Everything else is stdlib, so there is no install step to gate behind --full.
  if python3 -c 'import yaml' 2>/dev/null; then
    echo "--- gate: deps ---"; echo "pyyaml present; all other gates are stdlib-only"; PASS=$((PASS + 1))
  else
    skip "deps" "pyyaml absent — the workflow-parse gate below will skip too. Install: pip3 install pyyaml"
  fi

  skip "generated-files-current" "no codegen in this repo — nothing is generated from a source of truth"
  skip "type" "no typed language and no mypy config — shell + untyped Python only"
  skip "production build" "no build step — a skills library ships its source; there is no artifact"

  # lint. zsh -n on the live LaunchAgent script is the real equivalent here: estate-sync.sh runs
  # unattended every 15 minutes on three machines, so a syntax error in it is a production fault.
  gate "lint: zsh syntax (live LaunchAgent script)" zsh -n skills/estate-sync/scripts/estate-sync.sh
  gate "lint: bash syntax (this script)" bash -n scripts/handoff-loop.sh

  # tests.
  gate "tests: installer properties"   python3 skills/enforcement-loop/install/test_install_enforcement_loop.py
  gate "tests: reviewer fail-closed"   python3 skills/enforcement-loop/install/test_reviewer.py
  gate "tests: symlink integrity"      python3 skills/estate-sync/scripts/test_symlinks.py
  gate "tests: estate-sync .github"    python3 skills/estate-sync/scripts/test_estate_sync.py
  gate "tests: prettier-hook guard"    python3 skills/estate-sync/scripts/test_repair_prettier_hooks.py
  gate "tests: citation verifier"      python3 skills/pr-release-gate/tests/test_verify_reviewer_citations.py
  # The release gate's OWN suite was never registered here, so the 17 tests covering the
  # thing that gates every release did not run on any release (found while fixing #30 —
  # the same wired-but-never-exercised class as #30 itself, and as t7 before it).
  gate "tests: pr-release-gate"        python3 skills/pr-release-gate/tests/test_pr_release_gate.py
  gate "tests: waterline anchor"       python3 skills/waterline/tests/test_anchor.py
  gate "tests: waterline scripts"      python3 skills/waterline/tests/test_scripts.py
  gate "tests: crew"                   python3 skills/crew/tests/test_crew.py
  # Registered alongside the suite, not instead of it. The crew controls guard three findings
  # from the brief's challenge rounds, and a control nobody has seen fail is not evidence —
  # two of these five mutants survived on first run and the tests were too weak, not the code.
  gate "tests: crew mutation controls" python3 skills/crew/tests/mutate_crew.py

  # audits.
  # The positive control is the load-bearing one: it sabotages the code on purpose and proves each
  # test can still return non-null. Per CLAUDE.md, a null result is not evidence until you have
  # proven the check can fail. An ANCHOR MISSING here means a refactor moved the code and the
  # control is disarmed — green from the tests above would then be meaningless.
  gate "audit: positive control" python3 skills/enforcement-loop/install/positive_control.py

  if python3 -c 'import yaml' 2>/dev/null; then
    gate "audit: workflow YAML parses" python3 -c \
      "import yaml; d=yaml.safe_load(open('.github/workflows/enforcement-loop.yml')); print('steps:', sum(len(j.get('steps',[])) for j in d['jobs'].values()))"
  else
    skip "audit: workflow YAML parses" "pyyaml absent (see deps gate)"
  fi

  echo
  echo "=== ${PASS} passed, ${SKIP} skipped, ${FAIL} failed"
  if [ $FAIL -gt 0 ]; then
    printf 'BLOCKED — failing gate(s):%b\n' "$FAILED_GATES"
    echo "Do not write a green handoff. Fix the gate above, or write a BLOCKED handoff whose"
    echo "first command is the fix + re-run."
  else
    echo "READY — no gate failed. Skips are listed above with reasons; they are not passes."
  fi
  echo "$FAIL" > "$TALLY"
} 2>&1 | tee "$LOG"

FAIL=$(cat "$TALLY")

# The skills read the log path off the last line. Keep it last.
echo "$LOG"

[ "$FAIL" -eq 0 ]
