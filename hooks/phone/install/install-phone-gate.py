#!/usr/bin/env python3
"""Install the phone approval gate's FILES on this machine. Does NOT activate it.

WHY THIS EXISTS
---------------
Independent review at 498adfb3 (P0-PHONE-HOOK-NOT-INSTALLED): `hooks/phone/` was
committed, tested and registered in the handoff gate, but nothing installed it.
`bootstrap.sh` had no reference to it at all. Per AGENTS.md and the "wired is not
synced" law in CLAUDE.md, a hook that bootstrap does not install DOES NOT EXIST on a
fresh machine -- and `~/.claude/hooks/` is gitignored, so cloning the repo does not
put it there either. The gate that guards every destructive call was a file nobody
would ever run.

WHY IT DOES NOT REGISTER THE HOOK IN settings.json
--------------------------------------------------
Deliberate, and it is the safer half of the finding rather than a smaller fix.

pretooluse_gate fails CLOSED: when the backend is unreachable it returns 2 and BLOCKS
the call. That is correct on a machine where the Telegram companion is configured. On
a machine where it is not -- no TAO_PASSWORD, no backend, no phone paired -- every L3
call (rm -rf, force push, prod deploy, secret read) would block on an approval prompt
that can never arrive, with no way to answer it. Auto-registering this during
bootstrap would freeze destructive work on every machine in the fleet the moment they
next pull.

So installation and activation are separated: this puts the files where the hook can
run from, and a human turns it on once the backend is actually reachable on that
machine. Activation is a one-line settings edit, printed below.

Idempotent: copy-if-absent, never overwrite a machine's existing copy.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent          # <repo>/hooks/phone
DEST = Path.home() / ".claude" / "hooks" / "phone"

# The runtime files. Tests stay in the repo -- a machine does not need them to run
# the gate, and the handoff gate runs them from the checkout.
RUNTIME = (
    "_common.py",
    "pretooluse_gate.py",
    "posttooluse_progress.py",
    "session_lifecycle.py",
    "tier_classifier.py",
)


def main() -> int:
    if SRC.resolve() == DEST.resolve():
        print("phone-gate: source and destination are the same tree; nothing to do")
        return 0

    missing = [n for n in RUNTIME if not (SRC / n).is_file()]
    if missing:
        print(f"phone-gate: REFUSED - missing source file(s): {', '.join(missing)}",
              file=sys.stderr)
        return 1

    DEST.mkdir(parents=True, exist_ok=True)
    copied, kept = [], []
    for name in RUNTIME:
        target = DEST / name
        if target.exists():
            kept.append(name)
            continue
        shutil.copy2(SRC / name, target)
        target.chmod(0o755)
        copied.append(name)

    print(f"phone-gate: installed {len(copied)} file(s) to {DEST}"
          + (f" (kept {len(kept)} existing)" if kept else ""))
    print("phone-gate: NOT activated. The gate fails closed, so activating it on a")
    print("            machine whose Telegram backend is unreachable would block every")
    print("            L3 call with a prompt that can never be answered. To activate")
    print("            once the backend works here, add to settings.json hooks:")
    print('              "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command",')
    print(f'                "command": "python3 {DEST / "pretooluse_gate.py"}"}}]}}]')
    return 0


if __name__ == "__main__":
    sys.exit(main())
