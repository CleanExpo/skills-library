#!/usr/bin/env python3
"""Install AND activate the phone approval gate on this machine — or do nothing.

WHY THIS EXISTS
---------------
Independent review at 498adfb3 (P0-PHONE-HOOK-NOT-INSTALLED): `hooks/phone/` was
committed, tested and registered in the handoff gate, but nothing installed it.
Per AGENTS.md and the "wired is not synced" law in CLAUDE.md, a hook that bootstrap
does not install DOES NOT EXIST on a fresh machine -- and `~/.claude/hooks/` is
gitignored, so cloning the repo does not put it there either.

WHY IT IS ALL-OR-NOTHING
------------------------
The first version separated installation from activation: it copied the files and
printed instructions for a human to register the hook later. Independent review at
1b083a1c overruled that trade in two findings, and it was right in both:

  P0-FRESH-INSTALL-IS-DELIBERATELY-INERT
      "documentation does not turn an absent PreToolUse registration into a consent
      boundary." A bootstrapped machine had the gate's files and ran every L3 call
      unguarded, while `ls ~/.claude/hooks/phone/` made it look protected.

  P0-INSTALLER-PRESERVES-KNOWN-FAIL-OPEN-RUNTIME
      Copy-if-absent. Pre-populating only pretooluse_gate.py with the old
      return-1-on-Deny version produced "installed 4 file(s) ... (kept 1 existing)":
      the one file the fix was for was the one file preserved, and its four
      companions updated around it. shutil.copy2 also follows symlinks.

The reason activation was withheld was real: this gate fails CLOSED, so registering
it on a machine with no reachable Telegram backend blocks every L3 call on a prompt
that can never be answered. The resolution (founder, 31/08/2026) is not to pick a
side but to remove the bad state:

    backend reachable here?
      YES -> install all 5 runtime files AND register PreToolUse   => ACTIVE
      NO  -> write NOTHING, exit 1 saying why                      => absent

A machine is therefore gated or it is plainly not. "Files present, boundary absent"
is no longer a state this installer can produce. bootstrap.sh tolerates the non-zero
exit with a note, so a machine without the companion still bootstraps.

Idempotent: content-compared, not existence-compared, and registering twice leaves
exactly one entry.

Proven by hooks/phone/test_installer.py.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

# Where the home folder is has one owner. It stops when HOME and the Windows profile differ (UNI-3643).
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "hooks" / "lib"))
from user_home import user_home  # noqa: E402

SRC = Path(__file__).resolve().parent.parent          # <repo>/hooks/phone
HOME = Path(user_home())
DEST = HOME / ".claude" / "hooks" / "phone"
SETTINGS = HOME / ".claude" / "settings.json"
GATE_FILE = "pretooluse_gate.py"

# The runtime files. Tests stay in the repo -- a machine does not need them to run
# the gate, and the handoff gate runs them from the checkout.
RUNTIME = (
    "_common.py",
    "pretooluse_gate.py",
    "posttooluse_progress.py",
    "session_lifecycle.py",
    "tier_classifier.py",
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def preflight() -> tuple[bool, str]:
    """Can this machine actually reach the approval backend?

    Answered by attempting a real login through _common.get_token(), which proves
    the backend answers AND the credential on this machine works. The password is
    resolved and used inside _common; nothing here reads or prints it, per the
    credential-custody rule that as few things as possible should touch a secret.
    """
    sys.path.insert(0, str(SRC))
    try:
        from _common import backend_base, get_token
    except Exception as exc:
        return False, f"the gate's own modules do not import here ({type(exc).__name__}: {exc})"
    try:
        base = backend_base()
        token = get_token()
    except Exception as exc:
        return False, f"backend probe raised {type(exc).__name__}: {exc}"
    if not token:
        return False, (f"no session from {base} — the companion backend is not "
                       "reachable here, or TAO_PASSWORD is not set on this machine")
    return True, base


def register(gate_path: Path) -> str:
    """Add the PreToolUse entry to settings.json. Returns what it did.

    Merges. settings.json is per-machine and gitignored, and it carries unrelated
    configuration that must survive; a file that cannot be parsed is left alone and
    reported rather than replaced with a fresh one.
    """
    cfg: dict = {}
    if SETTINGS.is_file():
        raw = SETTINGS.read_text() or "{}"
        try:
            cfg = json.loads(raw)
        except ValueError as exc:
            raise RuntimeError(f"{SETTINGS} is not valid JSON ({exc}); refusing to "
                               "overwrite a settings file this installer cannot read")
        if not isinstance(cfg, dict):
            raise RuntimeError(f"{SETTINGS} is JSON {type(cfg).__name__}, not an object")

    hooks = cfg.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise RuntimeError("settings.json 'hooks' is not an object")
    entries = hooks.setdefault("PreToolUse", [])
    if not isinstance(entries, list):
        raise RuntimeError("settings.json hooks.PreToolUse is not a list")

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for h in entry.get("hooks") or []:
            if isinstance(h, dict) and GATE_FILE in str(h.get("command", "")):
                return "already registered"

    entries.append({
        "matcher": "*",
        "hooks": [{"type": "command", "command": f"python3 {gate_path}"}],
    })
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n")
    os.replace(tmp, SETTINGS)
    return "registered"


def main() -> int:
    if SRC.resolve() == DEST.resolve():
        print("phone-gate: source and destination are the same tree; nothing to do")
        return 0

    missing = [n for n in RUNTIME if not (SRC / n).is_file()]
    if missing:
        print(f"phone-gate: REFUSED - missing source file(s): {', '.join(missing)}",
              file=sys.stderr)
        return 1

    # A symlinked target is a write primitive aimed wherever it points. copy2
    # follows it, so the previous version wrote the gate's contents through.
    links = [n for n in RUNTIME if (DEST / n).is_symlink()]
    if links:
        print(f"phone-gate: REFUSED - symlinked target(s) in {DEST}: {', '.join(links)}. "
              "Writing through a symlink puts hook code somewhere this installer did "
              "not choose. Remove them and re-run.", file=sys.stderr)
        return 1

    # PREFLIGHT BEFORE ANY WRITE. Everything below this line either happens
    # completely or does not happen at all.
    ok, detail = preflight()
    if not ok:
        print(f"phone-gate: NOT INSTALLED - {detail}.", file=sys.stderr)
        print("            This gate fails closed, so activating it where the backend "
              "cannot be\n            reached would block every L3 call on a prompt "
              "nobody can answer. Files\n            without a registration would look "
              "protected while gating nothing, so\n            neither is done. Configure "
              "TAO_PASSWORD and the companion backend here,\n            then re-run this "
              "installer.", file=sys.stderr)
        return 1

    # Stage every file and verify it before a single one lands, so a failure
    # part-way through cannot leave mixed versions on the machine.
    DEST.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DEST.parent) as stage_dir:
        stage = Path(stage_dir)
        for name in RUNTIME:
            shutil.copy2(SRC / name, stage / name)
            (stage / name).chmod(0o755)
            if digest(stage / name) != digest(SRC / name):
                print(f"phone-gate: REFUSED - staged {name} does not match source",
                      file=sys.stderr)
                return 1
        changed = []
        for name in RUNTIME:
            target = DEST / name
            if target.is_file() and digest(target) == digest(SRC / name):
                continue
            os.replace(stage / name, target)
            changed.append(name)

    try:
        what = register(DEST / GATE_FILE)
    except RuntimeError as exc:
        print(f"phone-gate: files installed but NOT activated - {exc}", file=sys.stderr)
        return 1

    print(f"phone-gate: ACTIVE at {DEST} "
          f"({len(changed)} file(s) updated, {len(RUNTIME) - len(changed)} already current; "
          f"{what})")
    print(f"phone-gate: backend {detail} answered, so every L3 tool call on this "
          f"machine now\n            waits for approval on the phone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
