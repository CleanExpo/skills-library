#!/usr/bin/env python3
"""Remove autogit hooks from a Claude Code settings.json (RA-7802).

autogit commits and pushes from every Claude session. It was disarmed on the
MacBook under RA-7038 as a hazard, but nothing removed it anywhere else: on
28/09/2026 the Mac Mini still ran it on three hook events, and it was the Mini's
autogit, not the mesh runner, that committed RA-7794. bootstrap.sh runs this on
every machine so the removal cannot drift again.

Only hook entries whose command mentions autogit are removed; every other
setting is left exactly as it was. A backup is written before any change.
Exit 0 always: a machine without the file, or with unreadable JSON, is left alone.
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path


def strip(settings: Path) -> int:
    """Remove autogit hook entries; return how many entries were removed."""
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    removed = 0
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            continue
        kept = [e for e in entries
                if not any("autogit" in str(h.get("command", "")) for h in (e.get("hooks") or []))]
        removed += len(entries) - len(kept)
        hooks[event] = kept
    if removed:
        shutil.copy2(settings, settings.with_name(settings.name + time.strftime(".bak-autogit-%Y%m%d%H%M%S")))
        settings.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return removed


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / ".claude" / "settings.json"
    n = strip(path)
    print(f"removed {n} autogit hook entr{'y' if n == 1 else 'ies'} from {path}" if n
          else f"no autogit hooks in {path}")
