#!/bin/bash
# SessionEnd hook: copy the ending session's transcript (and its subagent folder)
# to a durable archive, so Claude Code's cleanupPeriodDays sweep can never lose it.
# Destination: $CLAUDE_TRANSCRIPT_ARCHIVE, else the Storage Unit when mounted,
# else ~/.claude-transcript-archive. Copy only; never deletes. Always exits 0 so a
# failed archive never blocks session end; failures are logged.
set -u
payload=$(cat)
host=$(scutil --get LocalHostName 2>/dev/null || hostname -s)
if [ -n "${CLAUDE_TRANSCRIPT_ARCHIVE:-}" ]; then
  root="$CLAUDE_TRANSCRIPT_ARCHIVE"
elif [ -d "/Volumes/Storage Unit" ] && [ -w "/Volumes/Storage Unit" ]; then
  root="/Volumes/Storage Unit/_archive/transcripts"
else
  root="$HOME/.claude-transcript-archive"
fi
log="$HOME/.claude/logs/transcript-archive.log"
mkdir -p "$(dirname "$log")" 2>/dev/null

transcript=$(printf '%s' "$payload" | /usr/bin/python3 -c 'import json,sys
try: print(json.load(sys.stdin).get("transcript_path",""))
except Exception: print("")' 2>/dev/null)

if [ -z "$transcript" ] || [ ! -f "$transcript" ]; then
  echo "$(date -u +%FT%TZ) skip: no transcript in payload ($transcript)" >>"$log"
  exit 0
fi

project=$(basename "$(dirname "$transcript")")
dest="$root/$host/$USER/$project"
if mkdir -p "$dest" && cp -p "$transcript" "$dest/"; then
  side="${transcript%.jsonl}"
  [ -d "$side" ] && cp -Rp "$side" "$dest/" 2>>"$log"
  echo "$(date -u +%FT%TZ) ok: $transcript -> $dest" >>"$log"
else
  echo "$(date -u +%FT%TZ) FAIL: $transcript -> $dest" >>"$log"
fi
exit 0
