#!/usr/bin/env bash
# Proves the skills adapted from t3dotgg/tstack keep their licence and their pin.
#   - every adapted skill has NOTICE.md naming the pinned upstream commit and carrying the
#     MIT licence text (the MIT condition: the notice travels with substantial portions);
#   - the pin in skill-watch/external-skills.json is the same commit;
#   - babysit-pr/scripts/pr-wait is byte-identical to upstream at the pin (network: git fetch).
# Exit 0 = all hold. --self-test proves the check fails on a missing notice and on a one-byte
# edit to pr-wait, without touching the real tree. --offline skips the upstream fetch.
set -euo pipefail
SHA=b4260d887cf22bd26617cdf86847138577d46414
SKILLS="catch-up modernize full-stop file-pr takeover babysit-pr leaving-pr-comments"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

check() { # $1 = repo root to check, $2 = offline flag
  local root="$1" offline="$2" s
  for s in $SKILLS; do
    local n="$root/skills/$s/NOTICE.md"
    [ -f "$n" ] || { echo "MISSING NOTICE: skills/$s/NOTICE.md"; return 1; }
    grep -q "$SHA" "$n" || { echo "NOTICE WITHOUT PIN: skills/$s/NOTICE.md"; return 1; }
    grep -q "Copyright (c) 2026 Theo Browne" "$n" || { echo "NOTICE WITHOUT LICENCE: skills/$s/NOTICE.md"; return 1; }
    grep -q "Permission is hereby granted, free of charge" "$n" || { echo "NOTICE WITHOUT LICENCE TEXT: skills/$s/NOTICE.md"; return 1; }
  done
  python3 - "$root/skills/skill-watch/external-skills.json" "$SHA" <<'PY' || return 1
import json, sys
d = json.load(open(sys.argv[1]))
pins = [x for x in d["skills"] if x.get("name") == "tstack"]
if len(pins) != 1 or pins[0].get("pinned_sha") != sys.argv[2]:
    print("PIN MISMATCH: skill-watch/external-skills.json tstack entry"); sys.exit(1)
PY
  if [ "$offline" != "1" ]; then
    local tmp; tmp="$(mktemp -d)"
    git -C "$tmp" init -q
    git -C "$tmp" fetch -q --depth 1 https://github.com/t3dotgg/tstack "$SHA"
    git -C "$tmp" checkout -q FETCH_HEAD
    if ! cmp -s "$tmp/skills/babysit-pr/scripts/pr-wait" "$root/skills/babysit-pr/scripts/pr-wait"; then
      echo "PR-WAIT DIFFERS FROM UPSTREAM @ $SHA"; rm -rf "$tmp"; return 1
    fi
    rm -rf "$tmp"
  fi
  return 0
}

if [ "${1:-}" = "--self-test" ]; then
  tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
  mkdir -p "$tmp/skills"
  for s in $SKILLS skill-watch; do cp -R "$ROOT/skills/$s" "$tmp/skills/$s"; done
  check "$tmp" 1 >/dev/null || { echo "SELF-TEST BROKEN: clean copy failed"; exit 1; }
  rm "$tmp/skills/catch-up/NOTICE.md"
  if check "$tmp" 1 >/dev/null; then echo "SELF-TEST FAILED: missing NOTICE passed"; exit 1; fi
  cp "$ROOT/skills/catch-up/NOTICE.md" "$tmp/skills/catch-up/NOTICE.md"
  printf '#' >> "$tmp/skills/babysit-pr/scripts/pr-wait"
  if check "$tmp" 0 >/dev/null; then echo "SELF-TEST FAILED: edited pr-wait passed"; exit 1; fi
  echo "self-test ok: missing notice and edited pr-wait both fail"
  exit 0
fi

offline=0; [ "${1:-}" = "--offline" ] && offline=1
check "$ROOT" "$offline"
echo "tstack adaptations: notices and pin present$([ $offline = 1 ] || echo "; pr-wait identical to upstream @ ${SHA:0:7}")"
