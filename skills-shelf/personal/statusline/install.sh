#!/usr/bin/env bash
# Install the shared status line into one Claude profile. Idempotent.
# usage: install.sh [config-dir]   (default: $CLAUDE_CONFIG_DIR or ~/.claude)
set -euo pipefail
src="$(cd "$(dirname "$0")" && pwd)/statusline.py"
cfg="${1:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}}"
py="$(command -v python3)"
[ -f "$src" ] && [ -n "$py" ] && command -v jq >/dev/null || { echo "FAIL: need statusline.py, python3 and jq"; exit 1; }
mkdir -p "$cfg"
install -m 755 "$src" "$cfg/statusline.py"
s="$cfg/settings.json"
[ -f "$s" ] || echo '{}' > "$s"
cp "$s" "$s.bak-statusline-$(date +%Y%m%d-%H%M%S)"
t="$(mktemp "$cfg/.settings.XXXXXX")"
jq --arg cmd "$py $cfg/statusline.py" '.statusLine = {type: "command", command: $cmd, padding: 0, refreshInterval: 5}' "$s" > "$t"
mv -f "$t" "$s"
echo "OK $cfg -> $(jq -r .statusLine.command "$s")"
