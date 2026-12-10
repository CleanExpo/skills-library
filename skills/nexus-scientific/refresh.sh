#!/bin/sh
# Re-vendor the K-Dense scientific skills from upstream into library/.
# Review the diff, then commit to skills-library so every machine gets it
# on the next `sh ~/.claude/bootstrap.sh`.
set -e

UPSTREAM="https://github.com/K-Dense-AI/scientific-agent-skills.git"
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

echo "Fetching $UPSTREAM ..."
git clone --depth 1 --quiet "$UPSTREAM" "$TMP/src"

if [ ! -d "$TMP/src/skills" ]; then
  echo "error: upstream layout changed — no skills/ directory. Aborting." >&2
  exit 1
fi

echo "Re-vendoring library/ ..."
rm -rf "$HERE/library"
mkdir -p "$HERE/library"
rsync -a --exclude='.git' "$TMP/src/skills/" "$HERE/library/"
cp "$TMP/src/LICENSE.md" "$HERE/library/UPSTREAM-LICENSE.md"
git -C "$TMP/src" rev-parse HEAD > "$HERE/library/UPSTREAM-COMMIT"

# Founder rule (UNI-3835): no API-key model gateway. Drop the upstream items that
# call one, so a refresh cannot bring them back. See "Local changes to the
# vendored library" in SKILL.md.
rm -rf "$HERE/library/generate-image" "$HERE/library/scientific-schematics" "$HERE/library/infographics"
find "$HERE/library" -type f \( -name 'generate_schematic*.py' -o -name 'generate_image.py' \
  -o -name 'generate_infographic*.py' -o -name 'generate_slide_image*.py' \
  -o -name 'convert_with_ai.py' -o -name 'generate_market_visuals.py' \) -exec rm -f {} +

python3 "$HERE/build-index.py"

# The pattern is written with a bracket so this file does not match itself.
if grep -r -i -l -E 'open[-_]?rout[e]r' "$HERE/library" >&2; then
  echo "error: the upstream snapshot still names the gateway in the files above." >&2
  echo "Edit them as described in SKILL.md ('Local changes to the vendored library') before committing." >&2
  exit 1
fi

echo
echo "Vendored $(git -C "$TMP/src" rev-parse --short HEAD) — review with:"
echo "  git -C \"\$HOME/.claude\" status -s skills/nexus-scientific"
