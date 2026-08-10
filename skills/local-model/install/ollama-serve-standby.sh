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

PIDFILE="$HOME/.ollama/logs/standby-serve.pid"

PROBE="http://127.0.0.1:${PORT}/api/tags"
healthy() { curl -sf -m 5 "$PROBE" >/dev/null 2>&1; }

# Identity of a pid beyond its number. A pid is reusable, and a loose match on the string
# "ollama" would also match the GUI app's own server — the one process this script must
# never fight. Start time is the discriminator: it is set at fork and a recycled pid gets
# a new one.
#
# Start time ONLY, deliberately. Including the command line looked stronger and was in fact
# fatal: `ps` reports the pre-exec command right after `&`, and the command line changes
# again once the binary resolves its own path, so a recorded command never matched the live
# one and the whole reclaim path was silently dead. Start time is stable across exec.
# LC_ALL=C so the two calls cannot disagree on date formatting: a locale change between
# writing the pidfile and reading it back would otherwise read as a different process.
identify() { LC_ALL=C ps -p "$1" -o lstart= 2>/dev/null; }

# Reclaim an orphan from a previous supervisor. This script used to `exec`, so it BECAME
# the server and could not orphan one; supervising it as a child reintroduced that class.
# launchd escalates SIGTERM to an untrappable SIGKILL, and the trap below cannot run then,
# so a killed supervisor can leave `ollama serve` alive holding the port. A HEALTHY orphan
# is doing its job — the stand-by loop below waits for it. A HUNG one is the exact state
# this whole script exists to clear, and nothing else will ever clear it. We signal only a
# process whose recorded identity still matches exactly, so neither pid reuse nor another
# ollama on this machine can be hit by mistake.
if [ -f "$PIDFILE" ]; then
  orphan=$(sed -n 1p "$PIDFILE" 2>/dev/null)
  recorded=$(sed -n 2p "$PIDFILE" 2>/dev/null)
  if [ -n "$orphan" ] && [ -n "$recorded" ] \
     && [ "$(identify "$orphan")" = "$recorded" ] && ! healthy; then
    echo "reclaiming hung orphan serve (pid $orphan) left by a previous supervisor" >&2
    kill "$orphan" 2>/dev/null
    sleep 2
    kill -9 "$orphan" 2>/dev/null
  fi
  rm -f "$PIDFILE"
fi

# Someone is already serving. Stand by rather than racing them for the port — a second
# `serve` would exit immediately on bind failure and thrash under KeepAlive.
while healthy; do
  sleep "$POLL_SECS"
done

"$OLLAMA" serve &
SERVER=$!
# The installer creates this directory, but a wrapper that cannot write the pidfile
# silently loses its only handle on the orphan, so do not depend on that.
mkdir -p "$(dirname "$PIDFILE")" 2>/dev/null
printf '%s\n%s\n' "$SERVER" "$(identify "$SERVER")" > "$PIDFILE"
trap 'kill "$SERVER" 2>/dev/null; rm -f "$PIDFILE"; exit 0' TERM INT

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
    # Decay rather than reset. A flat reset lets a server that answers one probe in three
    # flap forever without ever reaching STRIKES, which is the failure this loop is for.
    [ "$fails" -gt 0 ] && fails=$((fails - 1))
    continue
  fi
  fails=$((fails + 1))
  echo "liveness probe failed ($fails/$STRIKES): $PROBE" >&2
  [ "$fails" -lt "$STRIKES" ] && continue
  echo "no answer for $((STRIKES * POLL_SECS))s — killing serve so launchd restarts it" >&2
  kill "$SERVER" 2>/dev/null
  sleep 2
  kill -9 "$SERVER" 2>/dev/null
  rm -f "$PIDFILE"
  exit 1
done

# Server exited on its own; surface its status so launchd logs the real cause.
rm -f "$PIDFILE"
wait "$SERVER"
