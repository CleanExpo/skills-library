#!/usr/bin/env bash
# Proves the vendored Google Gemini skills are byte-identical to upstream at the
# pinned SHA (skill-watch: external-skills.json). Exit 0 = identical.
set -euo pipefail
SHA=32f0a3c7d56e1fe5f72e6b8205d6f00ec5c34212
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -r "$TMP"' EXIT
git -C "$TMP" init -q
git -C "$TMP" fetch -q --depth 1 https://github.com/google-gemini/gemini-skills "$SHA"
git -C "$TMP" checkout -q FETCH_HEAD
for s in gemini-api-dev gemini-live-api-dev; do
  diff -r -x LICENSE "$TMP/skills/$s" "$ROOT/skills/$s"
  cmp "$TMP/LICENSE" "$ROOT/skills/$s/LICENSE"
done
echo "vendored gemini skills identical to upstream @ $SHA"
