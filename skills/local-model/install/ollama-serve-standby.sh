#!/bin/sh
# Stand-by supervisor for `ollama serve`.
#
# Ollama.app runs `ollama serve` as a CHILD of the Electron process, so quitting the
# app kills the model server. `com.ollama.ollama` does not fix this — its program is
# Squirrel, Electron's auto-updater, and it reports `job state = exited`. There is no
# keepalive for the server itself.
#
# This script is that keepalive. It must never fight the GUI app for port 11434, so it
# waits while something else is serving and takes over only when the port frees up.
# launchd restarts it (KeepAlive), so the cycle is: wait -> serve -> die -> restart.

OLLAMA=/usr/local/bin/ollama
PORT=11434
POLL_SECS=10
STRIKES=3

PROBE="http://127.0.0.1:${PORT}/api/tags"
healthy() { curl -sf -m 5 "$PROBE" >/dev/null 2>&1; }

# Someone is already serving. Stand by rather than racing them for the port — a second
# `serve` would exit immediately on bind failure and thrash under KeepAlive.
while healthy; do
  sleep "$POLL_SECS"
done

"$OLLAMA" serve &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null; exit 0' TERM INT

# Post-start liveness. The stand-by probe above only proves the port was free at start,
# so it cannot see a serve that comes up and later hangs: the process stays alive and
# keeps the port bound, which is exactly what launchd's KeepAlive checks, so nothing
# ever restarts it. Probe the API instead of the process, and exit non-zero on a
# sustained failure so KeepAlive brings up a fresh one. STRIKES tolerates a transient
# miss (and covers cold start, since the first probe lands POLL_SECS after launch).
fails=0
while kill -0 "$SERVER" 2>/dev/null; do
  sleep "$POLL_SECS"
  if healthy; then
    fails=0
    continue
  fi
  fails=$((fails + 1))
  echo "liveness probe failed ($fails/$STRIKES): $PROBE" >&2
  [ "$fails" -lt "$STRIKES" ] && continue
  echo "no answer for $((STRIKES * POLL_SECS))s — killing serve so launchd restarts it" >&2
  kill "$SERVER" 2>/dev/null
  sleep 2
  kill -9 "$SERVER" 2>/dev/null
  exit 1
done

# Server exited on its own; surface its status so launchd logs the real cause.
wait "$SERVER"
