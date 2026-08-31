#!/usr/bin/env python3
"""Report whether the phone approval gate is ACTIVE on THIS machine.

WHY THIS EXISTS
---------------
`install-phone-gate.py` installs the gate's files but deliberately does not register
the PreToolUse hook, because the gate fails closed -- measured 31/08/2026:

    phone-companion: backend unreachable (0). Blocking.
    EXIT=2

so auto-registering it on a machine with no reachable Telegram backend would block
every L3 call behind a prompt nobody can answer.

That trade closes "the files do not exist on a fresh machine" and leaves a worse
shape open: a machine with the files present and the hook unregistered LOOKS
protected and is not. CLAUDE.md's wired-is-not-synced law is about enforcement
RUNNING, not files existing -- "confirm it is registered in *this machine's*
settings.json and prove it fires with a positive control". An installed-inert gate
is exactly the assumption that law forbids.

So the absence is made VISIBLE rather than assumed either way.

WHAT IT FAILS ON, AND WHAT IT ONLY REPORTS
------------------------------------------
Exiting non-zero on "not activated" would fire on every machine that has correctly
chosen not to activate, and a check that cries wolf on the normal case gets ignored --
which is how a real signal dies. So:

    REPORTED (exit 0)   absent            no files, not registered. Nothing claims protection.
    REPORTED (exit 0)   INERT             files present, hook NOT registered. Visible, not fatal.
    REPORTED (exit 0)   ACTIVE            files present and registered.

    FAILS   (exit 1)    BROKEN            registered, but the script it names is MISSING.
                                          Every tool call then runs a hook that cannot
                                          load. That is incoherent state, not a choice.

The BROKEN case is the one nobody chooses and nobody would notice.

    --self-test   prove this check can return each verdict (positive control)
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

GATE_FILE = "pretooluse_gate.py"


def settings_paths(home: Path) -> list[Path]:
    base = home / ".claude"
    return [base / "settings.json", base / "settings.local.json"]


def registered_commands(home: Path) -> list[str]:
    """Every PreToolUse hook command string this machine has configured."""
    found: list[str] = []
    for path in settings_paths(home):
        if not path.is_file():
            continue
        try:
            cfg = json.loads(path.read_text() or "{}")
        except (ValueError, OSError):
            # A settings file that cannot be parsed is not evidence of registration.
            continue
        if not isinstance(cfg, dict):
            continue
        hooks = cfg.get("hooks")
        if not isinstance(hooks, dict):
            continue
        for entry in hooks.get("PreToolUse") or []:
            if not isinstance(entry, dict):
                continue
            for h in entry.get("hooks") or []:
                if isinstance(h, dict) and isinstance(h.get("command"), str):
                    found.append(h["command"])
    return found


def classify(home: Path) -> tuple[str, str]:
    """Return (verdict, detail). Verdict in absent / INERT / ACTIVE / BROKEN."""
    installed = (home / ".claude" / "hooks" / "phone" / GATE_FILE)
    cmds = [c for c in registered_commands(home) if GATE_FILE in c]

    if cmds and not installed.is_file():
        return "BROKEN", (
            f"registered in settings ({cmds[0][:70]}) but {installed} is MISSING — "
            "every tool call runs a hook that cannot load")
    if cmds:
        return "ACTIVE", f"registered and present at {installed}"
    if installed.is_file():
        return "INERT", (
            f"files present at {installed.parent} but NO PreToolUse registration — "
            "this machine is NOT gated. The installer no longer produces this state "
            "(it installs and registers together, or writes nothing), so this is a "
            "hand-made or pre-31/08/2026 install: re-run "
            "hooks/phone/install/install-phone-gate.py")
    return "absent", "not installed and not registered on this machine"


def self_test() -> int:
    """Prove each verdict is reachable. A check nobody has seen fail is not evidence."""
    results = []
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)

        # absent
        h = root / "a"
        (h / ".claude").mkdir(parents=True)
        results.append(("absent", classify(h)[0]))

        # INERT — file present, no registration
        h = root / "b"
        (h / ".claude" / "hooks" / "phone").mkdir(parents=True)
        (h / ".claude" / "hooks" / "phone" / GATE_FILE).write_text("#\n")
        results.append(("INERT", classify(h)[0]))

        # ACTIVE — file present and registered
        h = root / "c"
        (h / ".claude" / "hooks" / "phone").mkdir(parents=True)
        (h / ".claude" / "hooks" / "phone" / GATE_FILE).write_text("#\n")
        (h / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command",
             "command": f"python3 ~/.claude/hooks/phone/{GATE_FILE}"}]}]}}))
        results.append(("ACTIVE", classify(h)[0]))

        # BROKEN — registered, file missing
        h = root / "d"
        (h / ".claude").mkdir(parents=True)
        (h / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command",
             "command": f"python3 ~/.claude/hooks/phone/{GATE_FILE}"}]}]}}))
        results.append(("BROKEN", classify(h)[0]))

    bad = [(want, got) for want, got in results if want != got]
    for want, got in results:
        print(f"  {'OK ' if want == got else 'BAD'} expected {want:<7} got {got}")
    if bad:
        print(f"SELF-TEST FAILED: {bad}")
        return 1
    print(f"self-test: all {len(results)} verdicts reachable")
    return 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()

    verdict, detail = classify(Path.home())
    print(f"phone-gate: {verdict} — {detail}")
    if verdict == "BROKEN":
        return 1
    if verdict == "INERT":
        print("            NOT a failure: a machine may correctly choose not to activate.")
        print("            Reported so the estate never assumes protection it does not have.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
