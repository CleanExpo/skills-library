#!/bin/bash
INPUT=$(cat)

# MANDATORY loop guard — without this it never stops, ever
if [ "$(echo "$INPUT" | jq -r '.stop_hook_active')" = "true" ]; then
  exit 0
fi

# Any unchecked items left in the queue?
if grep -qE '^\s*-\s*\[ \]' QUEUE.md 2>/dev/null; then
  echo '{"decision":"block","reason":"Unchecked items remain in QUEUE.md. Take the next one and continue the operating loop. Do not stop."}'
fi
exit 0
