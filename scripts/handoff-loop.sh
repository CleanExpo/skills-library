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
PLATFORM_GATES=""

# A gate that CANNOT RUN here is not a gate that FAILED here, and this script
# could not tell them apart. On Windows (Git Bash) the suite reported
# "BLOCKED — 10 failing gates"; every one of them was the platform. A reader saw
# ten defects. There were none.
#
# The danger is not the noise, it is the habituation: once the red is known to
# be routine, nobody reads it, and a REAL failure walks through behind the
# platform ones. A run that cannot execute the suite has no opinion about the
# code and must say so in those words.
#
# Classified by MEASURED EVIDENCE, not a hardcoded list of gate names - that
# would go stale the moment a gate is added, which is the same staleness defect
# one level up. If a gate's own output names a missing POSIX-only module, that
# gate is declared PLATFORM-UNAVAILABLE. The verdict stays NON-ZERO: never 0,
# never a pass.
# DELIBERATELY NARROW. Only two signatures mean "this could not run here":
# a missing POSIX-only module, and a missing POSIX-only interpreter. Both mean
# the code never executed.
#
# Encoding errors ('charmap' codec) and missing os.O_* attributes are NOT in
# this list, though they also only appear on Windows. They mean the code RAN
# and broke, which is a portability defect - and the cp1252 case in particular
# is a real bug class in this estate: it is what made four hooks read
# transcripts blind while exiting 0. Classifying those as "platform" would
# suppress the exact defect family this repo exists to catch. They stay FAILED.
POSIX_ONLY_RE="No module named '(fcntl|termios|pwd|grp|posix|resource|syslog)'|(zsh|bash|sh|make|xargs|dtrace): command not found|os\.(O_NOFOLLOW|O_DIRECTORY|supports_dir_fd) is unavailable"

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
  elif echo "$out" | grep -Eq "$POSIX_ONLY_RE"; then
    # Cannot run here. Not a defect in the code under test.
    local mod
    mod=$(echo "$out" | grep -Eo "$POSIX_ONLY_RE" | head -1)
    PLATFORM_GATES="${PLATFORM_GATES}\n  - ${name}  (${mod})"
    echo "PLATFORM-UNAVAILABLE (exit ${rc}) — ${mod}; this gate cannot run on $(uname -s)"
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
  gate "lint: zsh syntax (live LaunchAgent script)" zsh -n skills-library/estate-sync/scripts/estate-sync.sh
  gate "lint: bash syntax (this script)" bash -n scripts/handoff-loop.sh

  # tests.
  gate "tests: installer properties"   python3 skills/enforcement-loop/install/test_install_enforcement_loop.py
  gate "tests: reviewer fail-closed"   python3 skills/enforcement-loop/install/test_reviewer.py
  gate "tests: symlink integrity"      python3 skills-library/estate-sync/scripts/test_symlinks.py
  gate "tests: estate-sync .github"    python3 skills-library/estate-sync/scripts/test_estate_sync.py
  gate "tests: prettier-hook guard"    python3 skills-library/estate-sync/scripts/test_repair_prettier_hooks.py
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
  # The Supabase write gate is the only thing between an agent and ten ACTIVE_HEALTHY
  # projects, and its controls were never registered here either. Worse, the shell suite
  # they replace pointed at a username that does not exist on this machine, so `python3
  # <missing file>` exited 2 and every MUST-BLOCK case "passed" against a hook that never
  # loaded. Same wired-but-never-exercised class as the release-gate suite above.
  gate "tests: supabase write gate"    python3 skills/supabase-write-gate/tests/test_supabase_write_gate.py
  # The phone approval gate is the human-consent boundary for every L3 tool call, and
  # NONE of its four suites were registered here — including test_payload_gate.py, which
  # shipped with the 29/08 fail-open fix and has therefore never run in any gate. The
  # same wired-but-never-exercised class as the three entries above it. Found when an
  # independent review at 81c300d3 caught the gate returning 1 on an explicit human
  # Deny: exit 2 blocks a PreToolUse call, every other non-zero lets the tool RUN.
  gate "tests: phone gate status paths" python3 hooks/phone/test_gate_status_paths.py
  gate "tests: phone payload gate"     python3 hooks/phone/test_payload_gate.py
  gate "tests: phone tier classifier"  python3 hooks/phone/test_tier_classifier.py
  gate "tests: phone backend allowlist" python3 hooks/phone/test_backend_allowlist.py
  # The CLASS control. The four suites above each pin one instance of the same defect:
  # a non-2 exit is a non-blocking error, so a crashing gate is an approving gate. Five
  # were fixed one line at a time across three rounds, each introduced while fixing the
  # last. This one asserts no input escapes {0, 2} at all, including an import-time
  # failure no in-process test can observe.
  gate "tests: phone gate exit-code class" python3 hooks/phone/test_gate_exit_code_class.py
  # The installer decides whether a machine is gated. Left untested it shipped two P0s:
  # copy-if-absent preserved the exact fail-open runtime this branch fixes, and a fresh
  # install left the consent boundary unregistered.
  gate "tests: phone gate installer"   python3 hooks/phone/test_installer.py
  # The control that proves the activation check can FAIL. Registered alongside it,
  # never instead of it: a check nobody has watched return each verdict is not evidence.
  gate "tests: phone gate activation control" python3 hooks/phone/check_phone_gate_active.py --self-test

  # audits.
  # The positive control is the load-bearing one: it sabotages the code on purpose and proves each
  # test can still return non-null. Per CLAUDE.md, a null result is not evidence until you have
  # proven the check can fail. An ANCHOR MISSING here means a refactor moved the code and the
  # control is disarmed — green from the tests above would then be meaningless.
  gate "audit: positive control" python3 skills/enforcement-loop/install/positive_control.py

  # estate-sync strands non-chore(sync) commits with exit 0 (estate-sync.sh:215), so a machine
  # holding work reports healthy on every 15-minute cycle, forever. Measured 2026-08-29: the Mac
  # Mini held 37 commits over 11 days, including `efe1613 fix(hooks): close two fail-open holes
  # in the enforcement gates` — while every other machine ran the worse, silently-fail-open copy
  # of that same gate. A backlog nobody is told about is a leak, not a queue.
  # Is the phone gate actually RUNNING on this machine, or just present? Independent review
  # at 1b083a1c rejected the install-without-activate trade outright: "documentation does not
  # turn an absent PreToolUse registration into a consent boundary." install-phone-gate.py now
  # preflights the backend and is all-or-nothing — reachable installs AND registers (ACTIVE),
  # unreachable writes nothing (absent). It can no longer produce INERT. That verdict is kept
  # because a machine installed by the older version can still BE inert, and this is what says
  # so. Reports absent/INERT/ACTIVE; FAILS only on BROKEN — registered but the named script
  # missing, so every tool call loads a hook that cannot run.
  gate "audit: phone gate activation" python3 hooks/phone/check_phone_gate_active.py
  gate "audit: unpushed backlog" python3 scripts/check-unpushed-backlog.py --repo .

  if python3 -c 'import yaml' 2>/dev/null; then
    gate "audit: workflow YAML parses" python3 -c \
      "import yaml; d=yaml.safe_load(open('.github/workflows/enforcement-loop.yml')); print('steps:', sum(len(j.get('steps',[])) for j in d['jobs'].values()))"
  else
    skip "audit: workflow YAML parses" "pyyaml absent (see deps gate)"
  fi

  # The gate above proves the workflow PARSES. It says nothing about whether the paths
  # inside it point at anything. 29d3254 moved skills/estate-sync/ to skills-library/,
  # .github/ is deliberately excluded from estate-sync, so seven references went stale
  # and stayed syntactically perfect — the parse gate was green throughout. Two of the
  # seven were `paths:` trigger filters, which fail SILENTLY: a glob matching nothing
  # just stops firing the workflow, and CI would only have reported the rest after the
  # very push that shipped the breakage.
  if python3 -c 'import yaml' 2>/dev/null; then
    gate "audit: workflow paths resolve" python3 scripts/check-workflow-paths.py
  else
    skip "audit: workflow paths resolve" "pyyaml absent (see deps gate)"
  fi

  PLATFORM_COUNT=0
  if [ -n "$PLATFORM_GATES" ]; then
    PLATFORM_COUNT=$(printf '%b' "$PLATFORM_GATES" | grep -c '  - ')
  fi

  echo
  echo "=== ${PASS} passed, ${SKIP} skipped, ${FAIL} failed, ${PLATFORM_COUNT} platform-unavailable"
  if [ $FAIL -gt 0 ]; then
    printf 'BLOCKED — failing gate(s):%b\n' "$FAILED_GATES"
    echo "Do not write a green handoff. Fix the gate above, or write a BLOCKED handoff whose"
    echo "first command is the fix + re-run."
  elif [ "$PLATFORM_COUNT" -gt 0 ]; then
    # NOT a pass, and deliberately not "BLOCKED" either: nothing is broken and
    # there is nothing here to fix. The verdict is simply unavailable from this
    # machine, and saying so is the whole point.
    printf 'VERDICT UNAVAILABLE ON THIS PLATFORM (%s) — gate(s) that could not run:%b\n' \
      "$(uname -s)" "$PLATFORM_GATES"
    echo "These need a POSIX interpreter. Nothing above is evidence of a defect, and"
    echo "nothing above is evidence of correctness either — the suite did not run."
    echo "The classifier is deliberately narrow: only a missing POSIX module or a"
    echo "missing POSIX interpreter counts. An encoding error or a missing os.O_*"
    echo "attribute means the code RAN and broke, so it stays a FAILURE — the cp1252"
    echo "case is a real defect family here, not an excuse."
    echo "Run it where it CAN run and read that verdict:"
    echo "    ssh macmini \"cd ~/.claude && sh scripts/handoff-loop.sh\""
    echo "Exiting non-zero: an unavailable verdict must never be read as a green one."
  else
    echo "READY — no gate failed. Skips are listed above with reasons; they are not passes."
  fi
  # Non-zero for either reason. A platform-unavailable run is recorded as its own
  # exit code (3) so a caller can tell "this machine cannot answer" from
  # "this machine says no" — the same 3-vs-4 distinction the review gate needed.
  # The EXIT CODE, not the failure COUNT. The old tail was `[ "$FAIL" -eq 0 ]`,
  # which flattens every non-zero tally to 1 - so writing 3 here produced exit 1
  # anyway and the distinction never reached the caller. Caught by a positive
  # control on the Mini that expected 3 and got 1: the verdict text was right
  # and the exit code was wrong, which is the pair this whole run is about.
  if [ $FAIL -gt 0 ]; then echo "1" > "$TALLY"
  elif [ "$PLATFORM_COUNT" -gt 0 ]; then echo "3" > "$TALLY"
  else echo "0" > "$TALLY"; fi
} 2>&1 | tee "$LOG"

EXIT_CODE=$(cat "$TALLY")

# The skills read the log path off the last line. Keep it last.
echo "$LOG"

# 0 = READY, 1 = BLOCKED (a gate failed), 3 = VERDICT UNAVAILABLE ON THIS
# PLATFORM. Every non-zero code still fails closed for a caller that only tests
# for success, so this cannot turn a red into a green - it only lets a caller
# that cares tell "this machine cannot answer" from "this machine says no".
exit "$EXIT_CODE"
