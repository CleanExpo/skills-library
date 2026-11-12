#!/usr/bin/env python3
"""Idempotently install the keep-working hooks on this machine (Windows or macOS).

- The Stop hook keep_working.py is deliberately NOT installed or registered (founder directive
  12/11/2026): board cards never prevent a session from ending. On a machine that still has
  it registered, the registration is removed and ~/.claude/state/keep-working.on is set aside.
- PostToolUseFailure hook lockout_handoff.py -> ~/.claude/hooks/PostToolUseFailure/10_lockout_handoff.py
  (writes a handoff file when auto mode locks a session, so the next chat resumes by itself).

Probes each copy before registering it and backs up settings.json before changing it.
Run by bootstrap.sh, or directly: python3 ~/.claude/skills/keep-working/install/install_keep_working.py
"""
from __future__ import annotations
import json, os, shlex, shutil, subprocess, sys, time
from pathlib import Path

HOME = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
SKILL = HOME / ".claude" / "skills" / "keep-working" / "hooks"
# The keep_working.py Stop hook is NOT installed (founder directive 12/11/2026: "open board cards
# must never prevent a session from ending"). Boards track work; they do not control whether a
# conversation may end. Do not add it back to this list and do not recreate keep-working.on.
HOOKS = [  # (source, destination, settings event)
    (SKILL / "lockout_handoff.py", HOME / ".claude" / "hooks" / "PostToolUseFailure" / "10_lockout_handoff.py",
     "PostToolUseFailure"),
]
SETTINGS = HOME / ".claude" / "settings.json"
MARKER = HOME / ".claude" / "state" / "keep-working.on"
PY = r"C:/Program Files/Python311/python.exe" if os.name == "nt" else "/usr/bin/env python3"


def command(dst: Path) -> str:
    return f'"{PY}" "{dst.as_posix()}"' if os.name == "nt" else f'{PY} "{dst}"'


def probe(path: Path) -> str | None:
    """The copy must answer {} without error and print nothing or valid JSON."""
    exe = [PY] if os.name == "nt" else ["/usr/bin/env", "python3"]
    r = subprocess.run(exe + [str(path)], input="{}", capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        return f"{path.name} exited {r.returncode}: {r.stderr.strip()[:200]}"
    if r.stdout.strip():
        try:
            json.loads(r.stdout)
        except ValueError:
            return f"{path.name} printed non-JSON: {r.stdout.strip()[:120]!r}"
    return None


RETIRED = "06_keep_working.py"  # the old Stop hook; any registration of it is removed


def runs_retired(command: str) -> bool:
    """True only when the script this command runs is the retired hook itself. A command that
    merely mentions the filename (for example as an argument to another hook) is not matched."""
    try:  # non-POSIX split keeps Windows backslashes; quotes are stripped below
        parts = [p.strip("\"'") for p in shlex.split(command, posix=False)]
    except ValueError:
        parts = command.split()
    script = next((p for p in parts if p.lower().endswith(".py")), "")
    return Path(script.replace("\\", "/")).name == RETIRED


def retire_registration(s: dict) -> int:
    """Remove Stop entries that run the retired hook; drop Stop groups left empty."""
    groups = s.get("hooks", {}).get("Stop")
    if not groups:
        return 0
    removed, kept_groups = 0, []
    for g in groups:
        hooks = g.get("hooks", [])
        kept = [h for h in hooks if not runs_retired(h.get("command", ""))]
        removed += len(hooks) - len(kept)
        if kept or not hooks:
            kept_groups.append(dict(g, hooks=kept) if hooks else g)
    s["hooks"]["Stop"] = kept_groups
    return removed


def main() -> int:
    if MARKER.exists():  # set aside, not deleted, so it can be inspected
        aside = MARKER.with_name(f"keep-working.on.removed-{time.strftime('%Y%m%d%H%M%S')}")
        MARKER.rename(aside)
        print(f"keep-working.on set aside as {aside.name}")
    for src, dst, _ in HOOKS:
        if not src.exists():
            print(f"skip: {src} not found"); return 0
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(".install-tmp-" + dst.name)
        shutil.copyfile(src, tmp)
        reason = probe(tmp)
        if reason:
            tmp.unlink(missing_ok=True)
            print(f"FAIL: {reason}; {dst.name} not installed"); return 1
        os.replace(tmp, dst)
    if not SETTINGS.exists():
        print("note: no settings.json; hooks copied, not registered"); return 0
    s = json.loads(SETTINGS.read_text(encoding="utf-8"))
    removed = retire_registration(s)
    added = []
    for _, dst, event in HOOKS:
        groups = s.setdefault("hooks", {}).setdefault(event, [])
        if not any(dst.name in h.get("command", "") for g in groups for h in g.get("hooks", [])):
            groups.append({"hooks": [{"type": "command", "command": command(dst), "timeout": 10}]})
            added.append(dst.name)
    if not added and not removed:
        print("already installed + registered"); return 0
    backup = SETTINGS.with_name(f"settings.json.bak-keep-working-{time.strftime('%Y%m%d%H%M%S')}")
    shutil.copyfile(SETTINGS, backup)
    SETTINGS.write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    json.loads(SETTINGS.read_text(encoding="utf-8"))  # validity check
    done = [f"installed + registered {', '.join(added)}"] if added else []
    if removed:
        done.append(f"removed {removed} {RETIRED} registration(s)")
    print(f"{'; '.join(done)}; backup {backup.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
