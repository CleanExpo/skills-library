#!/bin/sh
# Re-vendor the K-Dense scientific skills from upstream into library/.
# Review the diff, then commit to skills-library so every machine gets it
# on the next `sh ~/.claude/bootstrap.sh`.
set -e

UPSTREAM="https://github.com/K-Dense-AI/scientific-agent-skills.git"
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
TMP=$(mktemp -d)
# Staged beside library/ so the swap is two renames on one filesystem.
STAGE=$(mktemp -d "$HERE/.stage.XXXXXX")

cleanup() {
  # A swap that stopped half way puts the previous library/ back.
  if [ ! -e "$HERE/library" ] && [ -d "$STAGE/previous" ]; then
    if ! mv "$STAGE/previous" "$HERE/library"; then
      echo "error: could not restore library/; it is at $STAGE/previous" >&2
      rm -rf "$TMP"
      return
    fi
  fi
  rm -rf "$TMP" "$STAGE"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' HUP TERM

echo "Fetching $UPSTREAM ..."
git clone --depth 1 --quiet "$UPSTREAM" "$TMP/src"

if [ ! -d "$TMP/src/skills" ]; then
  echo "error: upstream layout changed — no skills/ directory. Aborting." >&2
  exit 1
fi

echo "Re-vendoring into a staging folder ..."
LIB="$STAGE/library"
mkdir -p "$LIB"
rsync -a --exclude='.git' "$TMP/src/skills/" "$LIB/"
cp "$TMP/src/LICENSE.md" "$LIB/UPSTREAM-LICENSE.md"
git -C "$TMP/src" rev-parse HEAD > "$LIB/UPSTREAM-COMMIT"

# build-index.py indexes the library/ beside itself, so run a copy inside the stage.
cp "$HERE/build-index.py" "$STAGE/build-index.py"
python3 "$STAGE/build-index.py"

# Checks and edits of the new snapshot go here, on "$LIB". One that exits non-zero
# leaves library/ as it was.

# ---- swap: only from here down may this script touch "$HERE/library" ----
if [ -e "$HERE/library" ]; then
  mv "$HERE/library" "$STAGE/previous"
fi
mv "$LIB" "$HERE/library"

echo
echo "Vendored $(git -C "$TMP/src" rev-parse --short HEAD) — review with:"
echo "  git -C \"\$HOME/.claude\" status -s skills/nexus-scientific"
