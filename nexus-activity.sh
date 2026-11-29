#!/usr/bin/env bash
# Stamp the Nexus activity file that the statusline reads for its live "working" indicator.
# Writes one line:  <epoch>|<text>.  Fast (bash builtins) — safe as a PostToolUse hook.
#
#   nexus-activity.sh "Unite-Group discovery"   # set specific text + refresh timestamp
#   nexus-activity.sh                            # TOUCH: refresh timestamp, KEEP last text
f="${HOME}/.claude/nexus-activity"
if [ "$#" -gt 0 ]; then
    txt="$*"
else
    [ -f "$f" ] && IFS='|' read -r _ txt < "$f"
    txt="${txt:-working}"
fi
txt="${txt//[$'\r\n']/ }"   # one line, whatever the text holds
{ printf '%s|%s\n' "${EPOCHSECONDS:-$(date +%s)}" "$txt" > "$f"; } 2>/dev/null
exit 0
