"""When a settings.json hook entry counts as installed: one rule for every installer (grill 18).

Review rounds 4, 5, 7 and 8 of grill 18 each found an installer that took a hook entry for the
installed gate when it was not one: a lookalike file name, an echo naming the file, then the exact
command with "async": true (an async hook cannot block) or "type": "prompt". Round 7 fixed one
installer; round 8 found the same rule copied in the other. So the rule lives here, once, and every
installer that registers a PreToolUse hook calls it (hooks/lib/test_hook_entry.py finds them).

Installed means: an item whose keys are exactly "matcher" and "hooks", under the exact matcher,
holding a hook entry whose keys are exactly "type" and "command", whose type is "command", and
whose command is the installer's own (same_command decides; the default is string equality).
Both shapes are allow-lists, so a hook field Claude Code adds later is never read as blocking by
accident. Anything else is not counted: the installer adds its own entry beside it, and a gate
that runs twice is safe.
"""
from __future__ import annotations

from typing import Callable, Iterable

ITEM_KEYS = frozenset({"matcher", "hooks"})
ENTRY_KEYS = frozenset({"type", "command"})


def entry(command: str) -> dict:
    """The one hook entry an installer writes."""
    return {"type": "command", "command": command}


def is_installed_entry(hook, same_command: Callable[[str], bool]) -> bool:
    return (isinstance(hook, dict) and set(hook) == ENTRY_KEYS and hook["type"] == "command"
            and isinstance(hook["command"], str) and bool(same_command(hook["command"])))


def installed(pre: list, matcher: str, same_command: Callable[[str], bool]) -> bool:
    return any(isinstance(item, dict) and set(item) == ITEM_KEYS and item["matcher"] == matcher
               and isinstance(item["hooks"], list)
               and any(is_installed_entry(h, same_command) for h in item["hooks"])
               for item in pre)


def ensure(pre: list, matchers: Iterable[str], command: str,
           same_command: Callable[[str], bool] | None = None) -> list[str]:
    """Append this installer's entry under every matcher where it is not installed.
    Returns the matchers it added, in order; an empty list means nothing changed."""
    same = same_command or (lambda c: c == command)
    added = [m for m in matchers if not installed(pre, m, same)]
    for m in added:
        pre.append({"matcher": m, "hooks": [entry(command)]})
    return added
