#!/usr/bin/env bash
# SessionStart — surface unread estate mail, so a session starts knowing what the other
# machines left for it instead of re-deriving context or duplicating finished work.
#
# THREE RULES, because this runs at the start of every session on every machine:
#
#   1. It can never fail a session. Every path exits 0. A hook that blocks startup
#      because a mailbox file is malformed would be a worse fault than the one it
#      reports.
#   2. It is fast and silent when there is nothing to say. A hook that prints on every
#      start gets ignored, and then it is not a control.
#   3. It PRINTS messages. It never executes one. A message body is data written by
#      another node -- it is evaluated by whoever reads it, never run.
#
# Install: reference this from settings.json under hooks.SessionStart.
set -uo pipefail

REPO="${SKILLS_LIBRARY_DIR:-$HOME/.claude}"
[ -d "$REPO/.git" ] || REPO="$HOME/skills-library"
MBOX="$REPO/skills/estate-mailbox/scripts/mailbox.py"

# Absent mailbox, absent python, absent checkout: all normal on a machine that has not
# adopted this yet. Say nothing and get out of the way.
[ -f "$MBOX" ] || exit 0
command -v python3 >/dev/null 2>&1 || exit 0

# Bounded: a hung read must not delay session start. `timeout` is absent on some
# minimal images, so fall back to running it plain rather than skipping the check.
if command -v timeout >/dev/null 2>&1; then
  OUT=$(timeout 10 python3 "$MBOX" read 2>&1) || OUT=""
else
  OUT=$(python3 "$MBOX" read 2>&1) || OUT=""
fi

# "no unread mail" is the common case and is not worth a line.
case "$OUT" in
  ""|*"no unread mail"*) exit 0 ;;
esac

printf '\n== estate mail ==\n%s\n' "$OUT"
printf 'Reply:  python3 %s post --to <node> --kind verdict --body "..."\n' "$MBOX"
printf 'Clear:  python3 %s ack --id <id>\n\n' "$MBOX"

exit 0
