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

# Someone is already serving. Stand by rather than racing them for the port — a second
# `serve` would exit immediately on bind failure and thrash under KeepAlive.
while curl -sf -m 2 "http://127.0.0.1:${PORT}/api/tags" >/dev/null 2>&1; do
  sleep 10
done

exec "$OLLAMA" serve
